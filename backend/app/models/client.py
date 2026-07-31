"""Per-client configuration.

Spec item 13 is the reason this table has a country and a tax type on it: "the app should
not be Canada-only… configurable by country, tax type, client type, and bookkeeping
workflow." T2 is one workflow among several, not the shape of the schema.

Everything settable here is an **override**, not a value. `review_mode` and
`confidence_threshold` are nullable, and null means "use the firm-wide setting". That
distinction matters: if per-client rows stored a copy of the global default, changing the
firm-wide setting would silently fail to apply to every client already configured, and
nobody would notice until an output uploaded that should have been held for review.
"""

from __future__ import annotations

import enum
from datetime import UTC, datetime

from sqlalchemy import DateTime, Enum, Numeric, String, Text
from sqlalchemy.orm import Mapped, mapped_column

from app.db import Base


def utcnow() -> datetime:
    return datetime.now(UTC)


class ReviewMode(str, enum.Enum):
    """Spec item 3 / core workflow item 7."""

    AUTO_UPLOAD = "auto_upload"
    HUMAN_REVIEW_REQUIRED = "human_review_required"
    HUMAN_REVIEW_WHEN_FLAGS = "human_review_when_flags"


class Client(Base):
    """A client the firm does bookkeeping for.

    Rows are created by Karbon sync as work items are discovered, so this table fills
    itself; the settings on it are what a human edits.
    """

    __tablename__ = "clients"

    id: Mapped[int] = mapped_column(primary_key=True)

    # Karbon's key for the client. The join key for everything else in the system.
    client_ref: Mapped[str] = mapped_column(String(120), unique=True, index=True, nullable=False)
    name: Mapped[str] = mapped_column(String(300), default="", nullable=False)

    # --- Jurisdiction and workflow (spec item 13) -------------------------
    # ISO 3166-1 alpha-2, defaulted to Canada because that is where the first engagements
    # are — not because the system assumes it.
    country: Mapped[str] = mapped_column(String(2), default="CA", nullable=False)
    tax_type: Mapped[str] = mapped_column(String(60), default="", nullable=False)
    client_type: Mapped[str] = mapped_column(String(60), default="", nullable=False)
    bookkeeping_workflow: Mapped[str] = mapped_column(String(80), default="", nullable=False)
    fiscal_year_end: Mapped[str] = mapped_column(String(5), default="", nullable=False)  # MM-DD

    # --- Overrides (null means "inherit the firm-wide setting") -----------
    review_mode: Mapped[ReviewMode | None] = mapped_column(
        Enum(ReviewMode, native_enum=False, length=30), nullable=True
    )
    confidence_threshold: Mapped[float | None] = mapped_column(Numeric(4, 3), nullable=True)
    # How far an account must move against last year before somebody looks at it. A
    # different question from confidence, and one that varies enormously by client: a
    # $1,000 swing is nothing to a manufacturer and a whole quarter to a consultancy.
    variance_threshold_amount: Mapped[float | None] = mapped_column(
        Numeric(18, 2), nullable=True
    )
    variance_threshold_percent: Mapped[float | None] = mapped_column(
        Numeric(6, 2), nullable=True
    )

    # --- Automation state (spec safeguard 4: pause / resume) --------------
    automation_paused: Mapped[bool] = mapped_column(default=False, nullable=False)
    pause_reason: Mapped[str] = mapped_column(Text, default="", nullable=False)

    notes: Mapped[str] = mapped_column(Text, default="", nullable=False)
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), default=utcnow, nullable=False
    )
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), default=utcnow, onupdate=utcnow, nullable=False
    )

    def __repr__(self) -> str:  # pragma: no cover - debugging aid
        return f"<Client {self.client_ref} {self.name!r}>"
