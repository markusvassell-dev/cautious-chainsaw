"""Learned classification rules.

Spec item 10 and safeguard 6: when a human corrects an AI classification, the correction
becomes a rule, scoped to this work item, this client going forward, or — with admin
approval — every client. Rules are searchable, versioned and auditable.

Three decisions shape this table.

**Scope is a hierarchy, and the most specific wins.** A firm-wide rule saying "Stripe fees
go to Bank charges" is a good default. A client who books them to Merchant fees needs to
override it, not argue with it. Resolution walks work item → client → firm-wide and stops
at the first match, so a narrower rule always beats a broader one.

**Editing creates a version, it does not mutate.** A rule that silently changed under a
reviewer's feet would make every past run unexplainable: "why was this booked there?"
has to stay answerable months later, and the answer is the rule *as it was then*. So an
edit supersedes the old row and links back to it, and nothing is ever overwritten.

**A firm-wide rule starts proposed, not active.** Spec item 11 requires admin approval
before a rule applies to all clients. That is enforced by the status column and checked
where rules are read, so a proposal cannot leak into another client's books by being
forgotten in a review queue.
"""

from __future__ import annotations

import enum
from datetime import UTC, datetime
from decimal import Decimal

from sqlalchemy import JSON, DateTime, Enum, ForeignKey, Index, Integer, Numeric, String, Text
from sqlalchemy.orm import Mapped, mapped_column, relationship

from app.db import Base
from app.models.user import User


def utcnow() -> datetime:
    return datetime.now(UTC)


class RuleScope(str, enum.Enum):
    """Who a rule applies to. Ordered narrowest first — see `SCOPE_PRECEDENCE`."""

    WORK_ITEM = "work_item"
    CLIENT = "client"
    FIRM_WIDE = "firm_wide"


# Narrowest first. Resolution stops at the first match, so a client rule beats a firm-wide
# one and a work-item rule beats both.
SCOPE_PRECEDENCE: tuple[RuleScope, ...] = (
    RuleScope.WORK_ITEM,
    RuleScope.CLIENT,
    RuleScope.FIRM_WIDE,
)


class RuleStatus(str, enum.Enum):
    PROPOSED = "proposed"  # firm-wide, waiting for an admin
    ACTIVE = "active"
    REJECTED = "rejected"  # an admin declined it
    SUPERSEDED = "superseded"  # a later version replaced it
    RETIRED = "retired"  # switched off deliberately


class MatchField(str, enum.Enum):
    """What the rule looks at.

    Deliberately small. A rule language with operators and precedence would be more
    expressive and much harder for a reviewer to predict, and a rule nobody can predict is
    a rule nobody should trust with a client's books.
    """

    DESCRIPTION = "description"  # the transaction description on a journal line
    ACCOUNT_NAME = "account_name"  # what the AI called the account


class Rule(Base):
    __tablename__ = "rules"

    id: Mapped[int] = mapped_column(primary_key=True)

    scope: Mapped[RuleScope] = mapped_column(
        Enum(RuleScope, native_enum=False, length=20), index=True, nullable=False
    )
    # Set according to scope: a client rule carries client_ref, a work-item rule carries
    # both. A firm-wide rule carries neither.
    client_ref: Mapped[str] = mapped_column(String(120), default="", index=True, nullable=False)
    work_item_ref: Mapped[str] = mapped_column(
        String(120), default="", index=True, nullable=False
    )

    match_field: Mapped[MatchField] = mapped_column(
        Enum(MatchField, native_enum=False, length=20),
        default=MatchField.DESCRIPTION,
        nullable=False,
    )
    # Case-insensitive substring. Stored as the reviewer typed it so the rule list reads
    # the way they wrote it; matching lowercases both sides.
    match_text: Mapped[str] = mapped_column(String(300), nullable=False)

    account_name: Mapped[str] = mapped_column(String(300), nullable=False)
    account_code: Mapped[str] = mapped_column(String(60), default="", nullable=False)
    note: Mapped[str] = mapped_column(Text, default="", nullable=False)

    # --- Conditions -------------------------------------------------------
    # A rule that fires on every match is often too blunt. "Book Staples to office
    # supplies" is right for a £40 receipt and wrong for a £4,000 one that is capital.
    # Null means unbounded at that end.
    min_amount: Mapped[Decimal | None] = mapped_column(Numeric(18, 2), nullable=True)
    max_amount: Mapped[Decimal | None] = mapped_column(Numeric(18, 2), nullable=True)

    # --- Splits -----------------------------------------------------------
    # A phone bill that is 60% office and 40% shareholder personal is one transaction and
    # two accounts, and it recurs every month for years. Stored as JSON because the
    # allocations are only ever read as a set and never queried individually:
    #     [{"account_code": "6300", "account_name": "Telephone", "percent": 60}, ...]
    # Empty means the rule books the whole amount to `account_name`, as before.
    allocations: Mapped[list | None] = mapped_column(JSON, nullable=True)

    status: Mapped[RuleStatus] = mapped_column(
        Enum(RuleStatus, native_enum=False, length=20),
        default=RuleStatus.ACTIVE,
        index=True,
        nullable=False,
    )

    # --- Versioning -------------------------------------------------------
    version: Mapped[int] = mapped_column(Integer, default=1, nullable=False)
    supersedes_id: Mapped[int | None] = mapped_column(
        ForeignKey("rules.id", ondelete="SET NULL"), nullable=True
    )

    # --- Provenance: which correction produced this rule ------------------
    source_run_id: Mapped[int | None] = mapped_column(
        ForeignKey("bookkeeping_runs.id", ondelete="SET NULL"), nullable=True
    )
    source_flag_id: Mapped[int | None] = mapped_column(
        ForeignKey("review_flags.id", ondelete="SET NULL"), nullable=True
    )
    source_entry_id: Mapped[int | None] = mapped_column(
        ForeignKey("journal_entries.id", ondelete="SET NULL"), nullable=True
    )

    # --- People and time --------------------------------------------------
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), default=utcnow, index=True, nullable=False
    )
    created_by_id: Mapped[int | None] = mapped_column(
        ForeignKey("users.id", ondelete="SET NULL"), nullable=True
    )
    decided_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    decided_by_id: Mapped[int | None] = mapped_column(
        ForeignKey("users.id", ondelete="SET NULL"), nullable=True
    )
    decision_note: Mapped[str] = mapped_column(Text, default="", nullable=False)

    # How often this rule has actually changed an entry. A rule that never fires is either
    # wrong or obsolete, and both are worth being able to see.
    times_applied: Mapped[int] = mapped_column(Integer, default=0, nullable=False)
    last_applied_at: Mapped[datetime | None] = mapped_column(
        DateTime(timezone=True), nullable=True
    )

    created_by: Mapped[User | None] = relationship(foreign_keys=[created_by_id])
    decided_by: Mapped[User | None] = relationship(foreign_keys=[decided_by_id])
    supersedes: Mapped[Rule | None] = relationship(remote_side=[id])

    @property
    def is_live(self) -> bool:
        """Whether this rule currently affects anything."""
        return self.status is RuleStatus.ACTIVE

    @property
    def scope_label(self) -> str:
        if self.scope is RuleScope.WORK_ITEM:
            return f"work item {self.work_item_ref}"
        if self.scope is RuleScope.CLIENT:
            return f"client {self.client_ref}"
        return "firm-wide"

    def matches(
        self, description: str, account_name: str, amount: Decimal | None = None
    ) -> bool:
        """Whether this rule applies to one journal line.

        `amount` is the line's gross value. Passing None means "no amount to test", and a
        rule with an amount condition then does *not* match — a condition that silently
        stops applying when the caller forgets to supply the figure would be worse than
        one that refuses to guess.
        """
        if not self.match_text:
            return False
        needle = self.match_text.strip().lower()
        haystack = (
            description if self.match_field is MatchField.DESCRIPTION else account_name
        )
        if needle not in (haystack or "").lower():
            return False

        if self.min_amount is None and self.max_amount is None:
            return True
        if amount is None:
            return False
        if self.min_amount is not None and amount < self.min_amount:
            return False
        if self.max_amount is not None and amount > self.max_amount:
            return False
        return True

    @property
    def splits(self) -> list[dict]:
        """The allocations, as a clean list. Empty when the rule books to one account."""
        return [item for item in (self.allocations or []) if isinstance(item, dict)]

    @property
    def is_split(self) -> bool:
        return len(self.splits) > 1

    @property
    def condition_label(self) -> str:
        """How the amount condition reads to a person, or "" when there is none."""
        if self.min_amount is not None and self.max_amount is not None:
            return f"between {self.min_amount} and {self.max_amount}"
        if self.min_amount is not None:
            return f"over {self.min_amount}"
        if self.max_amount is not None:
            return f"under {self.max_amount}"
        return ""

    def __repr__(self) -> str:  # pragma: no cover - debugging aid
        return f"<Rule {self.id} v{self.version} {self.scope.value} {self.match_text!r}>"


# The read path: live rules for a client, and the queue of firm-wide proposals.
Index("ix_rules_scope_status", Rule.scope, Rule.status)
Index("ix_rules_client_status", Rule.client_ref, Rule.status)
