"""AI bookkeeping runs, decisions, journal entries and review flags.

This is the evidence layer. Spec safeguard 2 requires **every** AI decision to record its
source document, reasoning summary, confidence level, the rule or prior-year source used,
and whether it was automatic or human-approved — so those are columns, not a JSON blob
someone might forget to populate.

Two structural choices carry most of the weight:

**Journal entries are a header plus lines.** A journal entry balances or it does not, and
that is a property of the whole entry, not of any line. Storing lines separately is what
makes "debits equal credits" checkable in SQL rather than by trusting whatever wrote the
row.

**Flags block, or they do not, and it is recorded per flag.** Spec item 10 says unknown
items must not destroy the process — processing continues and only *final upload* is
blocked. A flag therefore carries `is_blocking`, and the run stays usable while blocking
flags are open.
"""

from __future__ import annotations

import enum
from datetime import UTC, datetime
from decimal import Decimal

from sqlalchemy import (
    JSON,
    DateTime,
    Enum,
    ForeignKey,
    Index,
    Integer,
    Numeric,
    String,
    Text,
)
from sqlalchemy.orm import Mapped, mapped_column, relationship

from app.db import Base
from app.models.user import User


def utcnow() -> datetime:
    return datetime.now(UTC)


class RunStatus(str, enum.Enum):
    QUEUED = "queued"
    RUNNING = "running"
    NEEDS_REVIEW = "needs_review"  # finished, but a human must approve before upload
    READY = "ready"  # finished, validated, nothing blocking
    FAILED = "failed"
    CANCELLED = "cancelled"


class DecisionOrigin(str, enum.Enum):
    """Spec safeguard 2: "whether it was automatic or human-approved"."""

    AUTOMATIC = "automatic"
    HUMAN_APPROVED = "human_approved"
    HUMAN_CORRECTED = "human_corrected"


class ReviewStatus(str, enum.Enum):
    PENDING = "pending"
    APPROVED = "approved"
    REJECTED = "rejected"


class FlagKind(str, enum.Enum):
    """The six conditions spec safeguard 3 says must stop and flag, plus variance."""

    MISSING_DOCUMENT = "missing_document"
    UNREADABLE_FILE = "unreadable_file"
    UNKNOWN_ACCOUNT = "unknown_account"
    UNCERTAIN_ENTRY = "uncertain_entry"
    UNBALANCED_ENTRY = "unbalanced_entry"
    LOW_CONFIDENCE = "low_confidence"
    PRIOR_YEAR_VARIANCE = "prior_year_variance"


class FlagStatus(str, enum.Enum):
    OPEN = "open"
    RESOLVED = "resolved"
    DISMISSED = "dismissed"


class BookkeepingRun(Base):
    __tablename__ = "bookkeeping_runs"

    id: Mapped[int] = mapped_column(primary_key=True)

    work_item_ref: Mapped[str] = mapped_column(String(120), index=True, nullable=False)
    work_item_title: Mapped[str] = mapped_column(String(400), default="", nullable=False)
    client_ref: Mapped[str] = mapped_column(String(120), index=True, default="", nullable=False)
    client_name: Mapped[str] = mapped_column(String(300), default="", nullable=False)

    status: Mapped[RunStatus] = mapped_column(
        Enum(RunStatus, native_enum=False, length=20),
        default=RunStatus.QUEUED,
        index=True,
        nullable=False,
    )

    # Which period of account this run belongs to. Nullable because a client may have no
    # periods configured yet, and a run must not be blocked by configuration nobody has
    # done — but the date checks and the whole trial balance depend on it.
    fiscal_period_id: Mapped[int | None] = mapped_column(
        ForeignKey("fiscal_periods.id", ondelete="SET NULL"), index=True, nullable=True
    )

    # Which baseline this run compared against, and how it was chosen. Answering "why did
    # it book it that way?" starts here.
    prior_year_package_id: Mapped[int | None] = mapped_column(
        ForeignKey("prior_year_packages.id", ondelete="SET NULL"), nullable=True
    )
    baseline_reason: Mapped[str] = mapped_column(String(300), default="", nullable=False)

    # What the run actually saw, so a later reader is not guessing.
    documents_considered: Mapped[int] = mapped_column(Integer, default=0, nullable=False)
    documents_unreadable: Mapped[int] = mapped_column(Integer, default=0, nullable=False)
    prior_year_documents: Mapped[int] = mapped_column(Integer, default=0, nullable=False)

    model: Mapped[str] = mapped_column(String(80), default="", nullable=False)
    confidence_threshold: Mapped[Decimal | None] = mapped_column(Numeric(4, 3), nullable=True)
    average_confidence: Mapped[Decimal | None] = mapped_column(Numeric(4, 3), nullable=True)

    review_mode: Mapped[str] = mapped_column(String(30), default="", nullable=False)
    validation: Mapped[dict] = mapped_column(JSON, default=dict, nullable=False)
    summary: Mapped[str] = mapped_column(Text, default="", nullable=False)
    error: Mapped[str] = mapped_column(Text, default="", nullable=False)

    started_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), default=utcnow, index=True, nullable=False
    )
    finished_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    triggered_by_id: Mapped[int | None] = mapped_column(
        ForeignKey("users.id", ondelete="SET NULL"), nullable=True
    )

    approved_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    approved_by_id: Mapped[int | None] = mapped_column(
        ForeignKey("users.id", ondelete="SET NULL"), nullable=True
    )

    decisions: Mapped[list[AIDecision]] = relationship(
        back_populates="run", cascade="all, delete-orphan"
    )
    journal_entries: Mapped[list[JournalEntry]] = relationship(
        back_populates="run", cascade="all, delete-orphan"
    )
    flags: Mapped[list[ReviewFlag]] = relationship(
        back_populates="run", cascade="all, delete-orphan"
    )
    triggered_by: Mapped[User | None] = relationship(foreign_keys=[triggered_by_id])
    approved_by: Mapped[User | None] = relationship(foreign_keys=[approved_by_id])

    @property
    def duration_seconds(self) -> float | None:
        if self.finished_at is None:
            return None
        return (self.finished_at - self.started_at).total_seconds()

    def __repr__(self) -> str:  # pragma: no cover - debugging aid
        return f"<BookkeepingRun {self.id} {self.work_item_ref} {self.status.value}>"


class AIDecision(Base):
    """One recorded decision. Spec safeguard 2, field for field."""

    __tablename__ = "ai_decisions"

    id: Mapped[int] = mapped_column(primary_key=True)
    run_id: Mapped[int] = mapped_column(
        ForeignKey("bookkeeping_runs.id", ondelete="CASCADE"), index=True, nullable=False
    )

    subject: Mapped[str] = mapped_column(String(400), default="", nullable=False)
    decision: Mapped[str] = mapped_column(Text, default="", nullable=False)
    reasoning: Mapped[str] = mapped_column(Text, default="", nullable=False)
    confidence: Mapped[Decimal] = mapped_column(Numeric(4, 3), default=0, nullable=False)

    # The evidence. `source_document_id` is a real foreign key so a deleted document
    # cannot silently orphan the justification for an entry.
    source_document_id: Mapped[int | None] = mapped_column(
        ForeignKey("documents.id", ondelete="SET NULL"), nullable=True
    )
    source_document_name: Mapped[str] = mapped_column(String(400), default="", nullable=False)
    # "prior year: 2024 workpapers, Wages account" or "rule: Stripe fees → Bank charges"
    basis: Mapped[str] = mapped_column(String(400), default="", nullable=False)

    origin: Mapped[DecisionOrigin] = mapped_column(
        Enum(DecisionOrigin, native_enum=False, length=20),
        default=DecisionOrigin.AUTOMATIC,
        nullable=False,
    )
    reviewed_by_id: Mapped[int | None] = mapped_column(
        ForeignKey("users.id", ondelete="SET NULL"), nullable=True
    )
    reviewed_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)

    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), default=utcnow, nullable=False
    )

    run: Mapped[BookkeepingRun] = relationship(back_populates="decisions")


class JournalEntry(Base):
    """A prepared entry. Balance is a property of this row's lines, not of any one line."""

    __tablename__ = "journal_entries"

    id: Mapped[int] = mapped_column(primary_key=True)
    run_id: Mapped[int] = mapped_column(
        ForeignKey("bookkeeping_runs.id", ondelete="CASCADE"), index=True, nullable=False
    )

    entry_date: Mapped[str] = mapped_column(String(20), default="", nullable=False)
    memo: Mapped[str] = mapped_column(Text, default="", nullable=False)
    source_document_id: Mapped[int | None] = mapped_column(
        ForeignKey("documents.id", ondelete="SET NULL"), nullable=True
    )
    source_document_name: Mapped[str] = mapped_column(String(400), default="", nullable=False)
    confidence: Mapped[Decimal] = mapped_column(Numeric(4, 3), default=0, nullable=False)
    review_status: Mapped[ReviewStatus] = mapped_column(
        Enum(ReviewStatus, native_enum=False, length=20),
        default=ReviewStatus.PENDING,
        nullable=False,
    )
    reviewed_by_id: Mapped[int | None] = mapped_column(
        ForeignKey("users.id", ondelete="SET NULL"), nullable=True
    )
    reviewed_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    review_note: Mapped[str] = mapped_column(Text, default="", nullable=False)

    # --- Correction by a person -------------------------------------------
    # An accountant who finds the model booked $1,240 to the wrong account needs to fix
    # that line, not throw the entry away and retype it. What the model originally
    # proposed is snapshotted the first time an entry is changed, so the file can always
    # answer "what did the AI actually say, before anyone touched it?" — which is the
    # question that matters if the work is ever questioned.
    edited_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    edited_by_id: Mapped[int | None] = mapped_column(
        ForeignKey("users.id", ondelete="SET NULL"), nullable=True
    )
    edit_note: Mapped[str] = mapped_column(Text, default="", nullable=False)
    original_proposal: Mapped[dict | None] = mapped_column(JSON, nullable=True)

    lines: Mapped[list[JournalLine]] = relationship(
        back_populates="entry", cascade="all, delete-orphan", order_by="JournalLine.id"
    )
    run: Mapped[BookkeepingRun] = relationship(back_populates="journal_entries")
    edited_by: Mapped[User | None] = relationship(foreign_keys=[edited_by_id])

    @property
    def was_edited(self) -> bool:
        return self.edited_at is not None

    @property
    def total_debit(self) -> Decimal:
        return sum((line.debit for line in self.lines), Decimal("0"))

    @property
    def total_credit(self) -> Decimal:
        return sum((line.credit for line in self.lines), Decimal("0"))

    @property
    def balances(self) -> bool:
        return self.total_debit == self.total_credit


class JournalLine(Base):
    """Core workflow item 5 lists the required columns; they are all here."""

    __tablename__ = "journal_lines"

    id: Mapped[int] = mapped_column(primary_key=True)
    entry_id: Mapped[int] = mapped_column(
        ForeignKey("journal_entries.id", ondelete="CASCADE"), index=True, nullable=False
    )

    account_name: Mapped[str] = mapped_column(String(300), default="", nullable=False)
    account_code: Mapped[str] = mapped_column(String(60), default="", nullable=False)
    # Numeric, not float. Money compared with floats is money that fails to balance for
    # reasons nobody can explain.
    debit: Mapped[Decimal] = mapped_column(Numeric(18, 2), default=0, nullable=False)
    credit: Mapped[Decimal] = mapped_column(Numeric(18, 2), default=0, nullable=False)
    description: Mapped[str] = mapped_column(Text, default="", nullable=False)

    entry: Mapped[JournalEntry] = relationship(back_populates="lines")


class ReviewFlag(Base):
    """Internal only. Spec item 14: human flags never reach a client.

    There is no client-visible representation of this table anywhere in the application,
    and `app/notifications/guard.py` makes that structural rather than a matter of care.
    """

    __tablename__ = "review_flags"

    id: Mapped[int] = mapped_column(primary_key=True)
    run_id: Mapped[int] = mapped_column(
        ForeignKey("bookkeeping_runs.id", ondelete="CASCADE"), index=True, nullable=False
    )

    kind: Mapped[FlagKind] = mapped_column(
        Enum(FlagKind, native_enum=False, length=30), index=True, nullable=False
    )
    status: Mapped[FlagStatus] = mapped_column(
        Enum(FlagStatus, native_enum=False, length=20),
        default=FlagStatus.OPEN,
        index=True,
        nullable=False,
    )
    # Whether this alone should stop the completed package being uploaded (spec item 10).
    is_blocking: Mapped[bool] = mapped_column(default=True, nullable=False)

    title: Mapped[str] = mapped_column(String(400), default="", nullable=False)
    detail: Mapped[str] = mapped_column(Text, default="", nullable=False)
    suggestion: Mapped[str] = mapped_column(Text, default="", nullable=False)
    confidence: Mapped[Decimal | None] = mapped_column(Numeric(4, 3), nullable=True)

    source_document_id: Mapped[int | None] = mapped_column(
        ForeignKey("documents.id", ondelete="SET NULL"), nullable=True
    )
    source_document_name: Mapped[str] = mapped_column(String(400), default="", nullable=False)

    resolution: Mapped[str] = mapped_column(Text, default="", nullable=False)
    resolved_by_id: Mapped[int | None] = mapped_column(
        ForeignKey("users.id", ondelete="SET NULL"), nullable=True
    )
    resolved_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), default=utcnow, index=True, nullable=False
    )

    run: Mapped[BookkeepingRun] = relationship(back_populates="flags")
    resolved_by: Mapped[User | None] = relationship(foreign_keys=[resolved_by_id])


Index("ix_runs_work_item_status", BookkeepingRun.work_item_ref, BookkeepingRun.status)
Index("ix_flags_run_status", ReviewFlag.run_id, ReviewFlag.status)
