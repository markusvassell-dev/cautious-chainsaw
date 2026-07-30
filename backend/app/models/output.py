"""Generated output packages and their journey back to Karbon.

This is the only table in the system that tracks something leaving the firm. Everything
else — documents, runs, decisions, flags — is internal. An output package ends up in the
client's Karbon Documents tab, which makes it the one place where a mistake is visible
outside the building, and the model reflects that.

**Generation and upload are separate states, not one.** A package can be generated,
downloaded, read and rejected without ever being uploaded, and that is the normal path
under human review. Collapsing them into a single "done" flag would make "we produced it
but held it" unrepresentable, which is exactly the state the review modes exist to create.

**Upload is recorded even when it fails.** `upload_state` distinguishes "never tried",
"failed" and "uploaded", and a failure keeps its error. A package whose upload failed must
not look identical to one nobody has tried to upload — the first needs attention, the
second is waiting for a decision.
"""

from __future__ import annotations

import enum
from datetime import UTC, datetime

from sqlalchemy import JSON, DateTime, Enum, ForeignKey, Index, Integer, String, Text
from sqlalchemy.orm import Mapped, mapped_column, relationship

from app.db import Base
from app.models.document import Document
from app.models.run import BookkeepingRun
from app.models.user import User


def utcnow() -> datetime:
    return datetime.now(UTC)


class OutputState(str, enum.Enum):
    """Where the package is in its life, from the firm's point of view."""

    GENERATED = "generated"  # the workbook exists and is downloadable
    APPROVED = "approved"  # a reviewer has signed it off
    REJECTED = "rejected"  # a reviewer has refused it; it will not be uploaded
    SUPERSEDED = "superseded"  # a later package for the same run replaced it


class UploadState(str, enum.Enum):
    NOT_ATTEMPTED = "not_attempted"
    UPLOADED = "uploaded"
    FAILED = "failed"
    # Karbon's upload capability is unverified by the Phase 0 probe. If the tenant cannot
    # accept uploads, that is a different fact from a failed attempt and gets its own state
    # so nobody spends an afternoon retrying something that was never going to work.
    UNSUPPORTED = "unsupported"


class OutputPackage(Base):
    __tablename__ = "output_packages"

    id: Mapped[int] = mapped_column(primary_key=True)

    run_id: Mapped[int] = mapped_column(
        ForeignKey("bookkeeping_runs.id", ondelete="CASCADE"), index=True, nullable=False
    )
    # Denormalised so the package is still traceable if the run is ever purged, and so the
    # outputs list does not need a join to say which client it belongs to.
    work_item_ref: Mapped[str] = mapped_column(String(120), index=True, nullable=False)
    client_ref: Mapped[str] = mapped_column(String(120), index=True, default="", nullable=False)
    client_name: Mapped[str] = mapped_column(String(300), default="", nullable=False)

    # The workbook itself lives in the document store like any other file, so it is
    # content-addressed, downloadable through the existing endpoint, and deletable through
    # the existing privacy path.
    document_id: Mapped[int | None] = mapped_column(
        ForeignKey("documents.id", ondelete="SET NULL"), nullable=True
    )
    filename: Mapped[str] = mapped_column(String(400), default="", nullable=False)
    size_bytes: Mapped[int] = mapped_column(Integer, default=0, nullable=False)
    sha256: Mapped[str] = mapped_column(String(64), default="", nullable=False)

    state: Mapped[OutputState] = mapped_column(
        Enum(OutputState, native_enum=False, length=20),
        default=OutputState.GENERATED,
        index=True,
        nullable=False,
    )

    # The gate as it stood when this package was generated. Kept on the package rather than
    # read from the run, because the run's verdict is from when the run finished and flags
    # get resolved afterwards — the workbook and this record must agree with each other.
    validation: Mapped[dict] = mapped_column(JSON, default=dict, nullable=False)
    validation_passed: Mapped[bool] = mapped_column(default=False, nullable=False)

    upload_state: Mapped[UploadState] = mapped_column(
        Enum(UploadState, native_enum=False, length=20),
        default=UploadState.NOT_ATTEMPTED,
        index=True,
        nullable=False,
    )
    karbon_document_id: Mapped[str] = mapped_column(String(120), default="", nullable=False)
    upload_error: Mapped[str] = mapped_column(Text, default="", nullable=False)
    uploaded_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    uploaded_by_id: Mapped[int | None] = mapped_column(
        ForeignKey("users.id", ondelete="SET NULL"), nullable=True
    )

    generated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), default=utcnow, index=True, nullable=False
    )
    generated_by_id: Mapped[int | None] = mapped_column(
        ForeignKey("users.id", ondelete="SET NULL"), nullable=True
    )
    decided_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    decided_by_id: Mapped[int | None] = mapped_column(
        ForeignKey("users.id", ondelete="SET NULL"), nullable=True
    )
    decision_note: Mapped[str] = mapped_column(Text, default="", nullable=False)

    run: Mapped[BookkeepingRun] = relationship()
    document: Mapped[Document | None] = relationship()
    generated_by: Mapped[User | None] = relationship(foreign_keys=[generated_by_id])
    decided_by: Mapped[User | None] = relationship(foreign_keys=[decided_by_id])
    uploaded_by: Mapped[User | None] = relationship(foreign_keys=[uploaded_by_id])

    @property
    def is_uploaded(self) -> bool:
        return self.upload_state is UploadState.UPLOADED

    def __repr__(self) -> str:  # pragma: no cover - debugging aid
        return f"<OutputPackage {self.id} run={self.run_id} {self.state.value}>"


Index("ix_output_packages_run_state", OutputPackage.run_id, OutputPackage.state)
