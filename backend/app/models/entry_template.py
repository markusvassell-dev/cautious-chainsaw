"""Standard year-end entries.

Every year-end has the same handful of entries: amortization, accrued liabilities, the
bonus accrual, management fees, the income tax provision, clearing HST and payroll. They
are the same accounts in the same shape every year, and only the amounts change.

Before this, the engine had to rediscover them from documents each time — which it cannot
reliably do, because most of them are not *in* the documents. An amortization entry exists
because the accountant knows the policy, not because a receipt says so.

A template is a named set of lines with optional amounts. Applying it creates an ordinary
pending journal entry on a run, which the accountant then edits like any other. That is
deliberately the whole design: templates do not need their own review path, their own
approval, or their own arithmetic, because the entry they produce already has all three.

**Amounts are nullable, and null means "fill this in".** A management fee is the same
figure every year; an amortization charge is not. Forcing a number on a template that
cannot have one would either invent an amount or make the template unusable.
"""

from __future__ import annotations

import enum
from datetime import UTC, datetime
from decimal import Decimal

from sqlalchemy import (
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


class TemplateScope(str, enum.Enum):
    """Firm-wide templates are the standard set; a client template is that client's own."""

    CLIENT = "client"
    FIRM_WIDE = "firm_wide"


class EntryTemplate(Base):
    __tablename__ = "entry_templates"
    __table_args__ = (Index("ix_entry_templates_scope_client", "scope", "client_ref"),)

    id: Mapped[int] = mapped_column(primary_key=True)
    scope: Mapped[TemplateScope] = mapped_column(
        Enum(TemplateScope, native_enum=False, length=20),
        default=TemplateScope.CLIENT,
        nullable=False,
    )
    #: Empty for a firm-wide template.
    client_ref: Mapped[str] = mapped_column(String(120), default="", index=True, nullable=False)

    name: Mapped[str] = mapped_column(String(200), nullable=False)
    description: Mapped[str] = mapped_column(Text, default="", nullable=False)
    #: The memo the created entry carries. Falls back to the template name.
    memo: Mapped[str] = mapped_column(String(400), default="", nullable=False)

    is_active: Mapped[bool] = mapped_column(default=True, nullable=False)
    times_applied: Mapped[int] = mapped_column(Integer, default=0, nullable=False)
    last_applied_at: Mapped[datetime | None] = mapped_column(
        DateTime(timezone=True), nullable=True
    )

    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), default=utcnow, nullable=False
    )
    created_by_id: Mapped[int | None] = mapped_column(
        ForeignKey("users.id", ondelete="SET NULL"), nullable=True
    )
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), default=utcnow, onupdate=utcnow, nullable=False
    )

    lines: Mapped[list[EntryTemplateLine]] = relationship(
        back_populates="template",
        cascade="all, delete-orphan",
        order_by="EntryTemplateLine.position",
    )
    created_by: Mapped[User | None] = relationship(foreign_keys=[created_by_id])

    @property
    def is_complete(self) -> bool:
        """Whether every line has an amount, so applying it produces a balanced entry.

        An incomplete template is still useful — it is a shape to fill in — but the
        difference matters when deciding whether to warn on apply.
        """
        return all(line.has_amount for line in self.lines)

    @property
    def balances(self) -> bool:
        debit = sum((line.debit or Decimal("0")) for line in self.lines)
        credit = sum((line.credit or Decimal("0")) for line in self.lines)
        return debit == credit

    def __repr__(self) -> str:  # pragma: no cover - debugging aid
        return f"<EntryTemplate {self.name!r} {self.scope.value}>"


class EntryTemplateLine(Base):
    __tablename__ = "entry_template_lines"

    id: Mapped[int] = mapped_column(primary_key=True)
    template_id: Mapped[int] = mapped_column(
        ForeignKey("entry_templates.id", ondelete="CASCADE"), index=True, nullable=False
    )
    position: Mapped[int] = mapped_column(Integer, default=0, nullable=False)

    account_code: Mapped[str] = mapped_column(String(60), default="", nullable=False)
    account_name: Mapped[str] = mapped_column(String(300), default="", nullable=False)
    #: Null means "the accountant fills this in when the template is applied".
    debit: Mapped[Decimal | None] = mapped_column(Numeric(18, 2), nullable=True)
    credit: Mapped[Decimal | None] = mapped_column(Numeric(18, 2), nullable=True)
    description: Mapped[str] = mapped_column(Text, default="", nullable=False)

    template: Mapped[EntryTemplate] = relationship(back_populates="lines")

    @property
    def has_amount(self) -> bool:
        return bool(self.debit) or bool(self.credit)
