"""Client document metadata.

Bytes live in the document store; this table is everything else — where a file came
from, what it is for, and what happened to it.

The deletion design is the part worth reading. Spec item 12 requires deletion to remove
the stored raw file while keeping "a minimal audit record that deletion occurred", so a
delete purges the bytes and turns this row into a tombstone: the hash, size and reason
survive, the content does not. The row is never removed, because removing it would
destroy the record that the file ever existed.
"""

from __future__ import annotations

import enum
from datetime import UTC, datetime

from sqlalchemy import BigInteger, Boolean, DateTime, Enum, ForeignKey, Index, String, Text
from sqlalchemy.orm import Mapped, mapped_column, relationship

from app.db import Base
from app.models.user import User


def utcnow() -> datetime:
    return datetime.now(UTC)


class DocumentSource(str, enum.Enum):
    """How a document arrived."""

    KARBON = "karbon"  # pulled from a Karbon work item
    MANUAL_UPLOAD = "manual_upload"  # a team member uploaded it
    GENERATED = "generated"  # produced by this system (Phase 5 output packages)


class DocumentKind(str, enum.Enum):
    """What the document is for, in bookkeeping terms."""

    CURRENT_YEAR_SOURCE = "current_year_source"
    PRIOR_YEAR_BASELINE = "prior_year_baseline"
    SUPPORTING = "supporting"
    GENERATED_OUTPUT = "generated_output"


class Document(Base):
    __tablename__ = "documents"

    id: Mapped[int] = mapped_column(primary_key=True)

    # --- Content identity -------------------------------------------------
    # SHA-256 of the bytes. Also the basis of the storage key, so identical uploads
    # share one stored object, and the hash is checkable for integrity later.
    sha256: Mapped[str] = mapped_column(String(64), index=True, nullable=False)
    storage_key: Mapped[str] = mapped_column(String(500), nullable=False)
    filename: Mapped[str] = mapped_column(String(400), nullable=False)
    content_type: Mapped[str] = mapped_column(String(150), nullable=False)
    size_bytes: Mapped[int] = mapped_column(BigInteger, nullable=False)

    # --- Provenance -------------------------------------------------------
    source: Mapped[DocumentSource] = mapped_column(
        Enum(DocumentSource, native_enum=False, length=20), nullable=False
    )
    kind: Mapped[DocumentKind] = mapped_column(
        Enum(DocumentKind, native_enum=False, length=30),
        default=DocumentKind.CURRENT_YEAR_SOURCE,
        nullable=False,
    )
    client_ref: Mapped[str] = mapped_column(String(120), default="", index=True)
    work_item_ref: Mapped[str] = mapped_column(String(120), default="", index=True)
    karbon_document_id: Mapped[str] = mapped_column(String(120), default="")
    tax_year: Mapped[str] = mapped_column(String(20), default="")

    uploaded_by_id: Mapped[int | None] = mapped_column(
        ForeignKey("users.id", ondelete="SET NULL"), nullable=True
    )
    received_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), default=utcnow, index=True, nullable=False
    )

    # --- Tombstone (spec item 12) ----------------------------------------
    is_deleted: Mapped[bool] = mapped_column(Boolean, default=False, index=True, nullable=False)
    deleted_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    deleted_by_id: Mapped[int | None] = mapped_column(
        ForeignKey("users.id", ondelete="SET NULL"), nullable=True
    )
    deletion_reason: Mapped[str] = mapped_column(Text, default="")

    uploaded_by: Mapped[User | None] = relationship(foreign_keys=[uploaded_by_id])
    deleted_by: Mapped[User | None] = relationship(foreign_keys=[deleted_by_id])

    def __repr__(self) -> str:  # pragma: no cover - debugging aid
        state = "deleted" if self.is_deleted else "stored"
        return f"<Document {self.filename!r} ({state})>"


# The queries that matter: everything for a work item, and everything for a client.
Index("ix_documents_work_item_live", Document.work_item_ref, Document.is_deleted)
Index("ix_documents_client_live", Document.client_ref, Document.is_deleted)
