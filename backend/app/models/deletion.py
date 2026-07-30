"""The record that a deletion happened.

Spec item 12: deletion "should remove stored raw source files and learning examples where
allowed, while keeping a minimal audit record that deletion occurred." This table is that
record, and it is the one thing in the system explicitly designed to outlive the data it
describes.

**Minimal means minimal.** It holds what was removed, how much of it, who asked, when, and
why — and nothing about the contents. A deletion record listing the account names it
destroyed would defeat the deletion. The counts are enough to answer "was this actually
carried out?", which is what a privacy request needs to be auditable.

**It is never deleted itself.** There is no endpoint that removes one, and a later deletion
covering the same client does not touch earlier records. A privacy centre whose own history
could be erased would be worth nothing to the person who asked for the erasure.
"""

from __future__ import annotations

import enum
from datetime import UTC, datetime

from sqlalchemy import JSON, DateTime, Enum, ForeignKey, Index, Integer, String, Text
from sqlalchemy.orm import Mapped, mapped_column, relationship

from app.db import Base
from app.models.user import User


def utcnow() -> datetime:
    return datetime.now(UTC)


class DeletionScope(str, enum.Enum):
    """What a deletion covers. Narrower is safer, so these are offered narrowest first."""

    DOCUMENT = "document"  # one file's bytes
    RUN = "run"  # one bookkeeping run and everything it produced
    WORK_ITEM = "work_item"  # one engagement: its documents, runs and outputs
    CLIENT = "client"  # everything held for one client


class DeletionRecord(Base):
    __tablename__ = "deletion_records"

    id: Mapped[int] = mapped_column(primary_key=True)

    scope: Mapped[DeletionScope] = mapped_column(
        Enum(DeletionScope, native_enum=False, length=20), index=True, nullable=False
    )
    # The target as text, not a foreign key: the row it pointed at is gone by design, and a
    # foreign key would either block the deletion or null itself and lose the record.
    target: Mapped[str] = mapped_column(String(200), default="", nullable=False)
    target_label: Mapped[str] = mapped_column(String(300), default="", nullable=False)

    reason: Mapped[str] = mapped_column(Text, nullable=False)

    # Counts only. What was removed, never what it said.
    documents_purged: Mapped[int] = mapped_column(Integer, default=0, nullable=False)
    bytes_purged: Mapped[int] = mapped_column(Integer, default=0, nullable=False)
    runs_deleted: Mapped[int] = mapped_column(Integer, default=0, nullable=False)
    journal_entries_deleted: Mapped[int] = mapped_column(Integer, default=0, nullable=False)
    decisions_deleted: Mapped[int] = mapped_column(Integer, default=0, nullable=False)
    flags_deleted: Mapped[int] = mapped_column(Integer, default=0, nullable=False)
    outputs_deleted: Mapped[int] = mapped_column(Integer, default=0, nullable=False)
    client_requests_deleted: Mapped[int] = mapped_column(Integer, default=0, nullable=False)
    rules_deleted: Mapped[int] = mapped_column(Integer, default=0, nullable=False)
    # Firm-wide rules that came from this client's corrections but were kept, because they
    # are firm policy now and removing them would silently rebook other clients.
    rules_retained: Mapped[int] = mapped_column(Integer, default=0, nullable=False)

    # Anything the deletion could not do, so a privacy response is honest about it.
    warnings: Mapped[list] = mapped_column(JSON, default=list, nullable=False)

    requested_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), default=utcnow, index=True, nullable=False
    )
    requested_by_id: Mapped[int | None] = mapped_column(
        ForeignKey("users.id", ondelete="SET NULL"), nullable=True
    )
    # Denormalised: the record has to survive the user record being removed too.
    requested_by_email: Mapped[str] = mapped_column(String(320), default="", nullable=False)

    requested_by: Mapped[User | None] = relationship()

    @property
    def total_removed(self) -> int:
        return (
            self.documents_purged
            + self.runs_deleted
            + self.outputs_deleted
            + self.client_requests_deleted
            + self.rules_deleted
        )

    def __repr__(self) -> str:  # pragma: no cover - debugging aid
        return f"<DeletionRecord {self.id} {self.scope.value} {self.target!r}>"


Index("ix_deletion_records_scope_target", DeletionRecord.scope, DeletionRecord.target)
