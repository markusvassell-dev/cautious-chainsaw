"""Prior-year baseline packages.

Spec item 1 sets the hard constraint: **do not require a prior-year trial balance.** The
baseline is whatever prior-year material exists — workpapers, bookkeeping spreadsheets,
PDFs, CSVs, prior journal entries, supporting schedules, notes. A trial balance is used
if one is there and never demanded.

Spec item 5 sets the selection rule: search the same client's completed prior bookkeeping
or T2/corporate-tax work items, take the most recent, and let an admin pin or override.

A package is a *set* of documents, not one file, which is why membership is its own
table. The same document can legitimately belong to more than one package — a shared
schedule referenced by both the 2023 and 2024 packages — and copying bytes per package
would defeat the content-addressed store.
"""

from __future__ import annotations

import enum
from datetime import UTC, datetime

from sqlalchemy import DateTime, Enum, ForeignKey, Index, String, Text, UniqueConstraint
from sqlalchemy.orm import Mapped, mapped_column, relationship

from app.db import Base
from app.models.document import Document
from app.models.user import User


def utcnow() -> datetime:
    return datetime.now(UTC)


class PackageSource(str, enum.Enum):
    """Where a baseline came from — which is also how much to trust it unattended."""

    DISCOVERED = "discovered"  # found by searching the client's prior Karbon work items
    MANUAL_UPLOAD = "manual_upload"  # a team member assembled it deliberately


class PriorYearPackage(Base):
    __tablename__ = "prior_year_packages"

    id: Mapped[int] = mapped_column(primary_key=True)

    client_ref: Mapped[str] = mapped_column(String(120), index=True, nullable=False)
    label: Mapped[str] = mapped_column(String(300), default="", nullable=False)
    # Free text, not an integer: fiscal years are "2024", "FY24", "2024-25" depending on
    # the jurisdiction, and spec item 13 says this system is not one jurisdiction.
    tax_year: Mapped[str] = mapped_column(String(20), default="", index=True, nullable=False)

    source: Mapped[PackageSource] = mapped_column(
        Enum(PackageSource, native_enum=False, length=20),
        default=PackageSource.MANUAL_UPLOAD,
        nullable=False,
    )
    # The Karbon work item this was discovered from, when it was discovered.
    source_work_item_ref: Mapped[str] = mapped_column(String(120), default="", nullable=False)
    source_work_item_title: Mapped[str] = mapped_column(String(400), default="", nullable=False)

    # An admin's explicit choice. At most one pinned package per client, enforced in the
    # service layer rather than by constraint, because "at most one row where a flag is
    # true" is not expressible portably across SQLite and PostgreSQL.
    is_pinned: Mapped[bool] = mapped_column(default=False, nullable=False)
    pinned_by_id: Mapped[int | None] = mapped_column(
        ForeignKey("users.id", ondelete="SET NULL"), nullable=True
    )
    pinned_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)

    # When the prior-year work was completed, as Karbon reports it. Drives "most recent".
    period_end: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)

    notes: Mapped[str] = mapped_column(Text, default="", nullable=False)
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), default=utcnow, index=True, nullable=False
    )
    created_by_id: Mapped[int | None] = mapped_column(
        ForeignKey("users.id", ondelete="SET NULL"), nullable=True
    )

    documents: Mapped[list[PriorYearDocument]] = relationship(
        back_populates="package", cascade="all, delete-orphan"
    )
    pinned_by: Mapped[User | None] = relationship(foreign_keys=[pinned_by_id])

    def __repr__(self) -> str:  # pragma: no cover - debugging aid
        pinned = " pinned" if self.is_pinned else ""
        return f"<PriorYearPackage {self.client_ref} {self.tax_year!r}{pinned}>"


class PriorYearDocument(Base):
    """Membership: which stored documents make up a package."""

    __tablename__ = "prior_year_documents"
    __table_args__ = (
        UniqueConstraint("package_id", "document_id", name="uq_prior_year_package_document"),
    )

    id: Mapped[int] = mapped_column(primary_key=True)
    package_id: Mapped[int] = mapped_column(
        ForeignKey("prior_year_packages.id", ondelete="CASCADE"), index=True, nullable=False
    )
    document_id: Mapped[int] = mapped_column(
        ForeignKey("documents.id", ondelete="CASCADE"), index=True, nullable=False
    )
    # What this file is within the package, as far as we can tell. Advisory only —
    # nothing downstream requires any particular role to be present (spec item 1).
    role: Mapped[str] = mapped_column(String(60), default="", nullable=False)

    package: Mapped[PriorYearPackage] = relationship(back_populates="documents")
    document: Mapped[Document] = relationship()


Index("ix_prior_year_client_pinned", PriorYearPackage.client_ref, PriorYearPackage.is_pinned)
