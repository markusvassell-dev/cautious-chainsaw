"""Operator-editable settings.

Spec item 10: "Make all important settings configurable from the dashboard rather than
hard-coded." Everything in `app/config.py` comes from the environment, which is right for
deployment-level values — database URLs, credentials, storage backends — but wrong for the
ones a partner wants to change on a Tuesday afternoon: the review mode, the confidence
threshold, the work-item name patterns, the quiet period.

A key/value table rather than a column per setting. The alternative — a one-row settings
table with a column each — needs a migration every time the firm wants a new knob, which
in practice means the knob does not get added and someone edits an environment variable
and redeploys instead. That is exactly the outcome spec item 10 exists to prevent.

Values are stored as JSON so a setting can be a string, a number, a boolean or a list
without inventing a type column and parsing it by hand.

**The environment stays the floor, not the ceiling.** A row here overrides the
corresponding environment value; an absent row means the environment applies. So a fresh
deployment behaves exactly as configured, and every override is a deliberate act with a
row, an author and an audit event behind it.
"""

from __future__ import annotations

from datetime import UTC, datetime
from typing import Any

from sqlalchemy import JSON, DateTime, ForeignKey, String, Text
from sqlalchemy.orm import Mapped, mapped_column, relationship

from app.db import Base
from app.models.user import User


def utcnow() -> datetime:
    return datetime.now(UTC)


class Setting(Base):
    __tablename__ = "settings"

    key: Mapped[str] = mapped_column(String(80), primary_key=True)
    # JSON, so a setting can be a list of patterns or a number without a type column.
    value: Mapped[Any] = mapped_column(JSON, nullable=False)

    note: Mapped[str] = mapped_column(Text, default="", nullable=False)
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), default=utcnow, onupdate=utcnow, nullable=False
    )
    updated_by_id: Mapped[int | None] = mapped_column(
        ForeignKey("users.id", ondelete="SET NULL"), nullable=True
    )

    updated_by: Mapped[User | None] = relationship()

    def __repr__(self) -> str:  # pragma: no cover - debugging aid
        return f"<Setting {self.key}={self.value!r}>"
