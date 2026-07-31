"""Who prepared the file, who reviewed it, and who signed it off.

The run already carries a single `approved_by`, which answers "did somebody say yes". A
real engagement file answers a different question: *which* people, in which capacities, on
which dates. That is the record that matters if the work is ever looked at again — by the
firm's own quality review, by a successor accountant, or by the CRA.

Three capacities, in the order they happen. The names are the ones a practice actually
uses:

* **Preparer** — did the work.
* **Reviewer** — checked it.
* **Partner** — takes responsibility for the file leaving the firm.

Not every engagement needs all three, and this table does not insist on any of them. What
it does insist on is that a sign-off names a person and a moment, and that the same person
cannot occupy two capacities on one file — a review you performed on your own work is not
a review, and letting one login satisfy both would make the record say something untrue.
"""

from __future__ import annotations

import enum
from datetime import UTC, datetime

from sqlalchemy import DateTime, Enum, ForeignKey, String, Text, UniqueConstraint
from sqlalchemy.orm import Mapped, mapped_column, relationship

from app.db import Base
from app.models.user import User


def utcnow() -> datetime:
    return datetime.now(UTC)


class SignOffRole(str, enum.Enum):
    PREPARER = "preparer"
    REVIEWER = "reviewer"
    PARTNER = "partner"


#: The order they appear in on a file, which is not alphabetical.
SIGN_OFF_ORDER: tuple[SignOffRole, ...] = (
    SignOffRole.PREPARER,
    SignOffRole.REVIEWER,
    SignOffRole.PARTNER,
)


class RunSignOff(Base):
    """One capacity signed on one run."""

    __tablename__ = "run_sign_offs"
    __table_args__ = (
        # One sign-off per capacity per run. Signing again replaces the existing row
        # rather than appending, so the file shows who holds the capacity now.
        UniqueConstraint("run_id", "role", name="uq_run_sign_offs_run_role"),
    )

    id: Mapped[int] = mapped_column(primary_key=True)
    run_id: Mapped[int] = mapped_column(
        ForeignKey("bookkeeping_runs.id", ondelete="CASCADE"), index=True, nullable=False
    )
    role: Mapped[SignOffRole] = mapped_column(
        Enum(SignOffRole, native_enum=False, length=20), nullable=False
    )

    signed_by_id: Mapped[int | None] = mapped_column(
        ForeignKey("users.id", ondelete="SET NULL"), nullable=True
    )
    # Denormalised for the same reason the audit trail denormalises it: the record has to
    # survive the user row being removed.
    signed_by_email: Mapped[str] = mapped_column(String(320), default="", nullable=False)
    signed_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), default=utcnow, nullable=False
    )
    note: Mapped[str] = mapped_column(Text, default="", nullable=False)

    signed_by: Mapped[User | None] = relationship(foreign_keys=[signed_by_id])

    def __repr__(self) -> str:  # pragma: no cover - debugging aid
        return f"<RunSignOff run={self.run_id} {self.role.value} {self.signed_by_email}>"
