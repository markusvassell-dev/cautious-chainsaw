"""Karbon work items in scope for automated bookkeeping.

A local mirror of the Karbon work items whose titles match the configured patterns
(spec item 4). It exists for three reasons:

* **Polling needs state.** Karbon's published webhook events do not include document
  uploads, so document detection is a poll. A poll needs to know what it saw last time.
* **Scope is editable.** A work item can be pinned in or out of scope by hand without
  fighting the pattern matcher.
* **Failures need somewhere to live.** A sync error against one client's work item must
  not be invisible, and must not stop the others.
"""

from __future__ import annotations

import enum
from datetime import UTC, datetime

from sqlalchemy import Boolean, DateTime, Enum, Index, Integer, String, Text
from sqlalchemy.orm import Mapped, mapped_column

from app.db import Base
from app.models.client import ReviewMode


def utcnow() -> datetime:
    return datetime.now(UTC)


class SyncState(str, enum.Enum):
    NEVER_SYNCED = "never_synced"
    OK = "ok"
    FAILED = "failed"


class WorkItem(Base):
    __tablename__ = "work_items"

    id: Mapped[int] = mapped_column(primary_key=True)

    # Karbon's own key. Unique, because it is the identity that matters.
    karbon_key: Mapped[str] = mapped_column(String(120), unique=True, index=True, nullable=False)
    title: Mapped[str] = mapped_column(String(400), default="", nullable=False)

    client_ref: Mapped[str] = mapped_column(String(120), default="", index=True)
    client_name: Mapped[str] = mapped_column(String(300), default="")
    assignee_email: Mapped[str] = mapped_column(String(320), default="")
    karbon_status: Mapped[str] = mapped_column(String(120), default="")

    # Whether this item is processed. Set by pattern matching on discovery, but an admin
    # can override it — hence a stored column rather than a computed property.
    in_scope: Mapped[bool] = mapped_column(Boolean, default=True, index=True, nullable=False)
    scope_is_pinned: Mapped[bool] = mapped_column(Boolean, default=False, nullable=False)
    matched_pattern: Mapped[str] = mapped_column(String(120), default="")

    # The most specific level of the review-mode hierarchy (spec item 3: globally, per
    # client, and per work item). Null means "inherit from the client, then the firm".
    review_mode: Mapped[ReviewMode | None] = mapped_column(
        Enum(ReviewMode, native_enum=False, length=30), nullable=True
    )

    sync_state: Mapped[SyncState] = mapped_column(
        Enum(SyncState, native_enum=False, length=20),
        default=SyncState.NEVER_SYNCED,
        nullable=False,
    )
    last_synced_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    last_sync_error: Mapped[str] = mapped_column(Text, default="")
    documents_ingested: Mapped[int] = mapped_column(Integer, default=0, nullable=False)

    first_seen_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), default=utcnow, nullable=False
    )

    def __repr__(self) -> str:  # pragma: no cover - debugging aid
        return f"<WorkItem {self.karbon_key} {self.title!r}>"


Index("ix_work_items_scope_sync", WorkItem.in_scope, WorkItem.sync_state)
