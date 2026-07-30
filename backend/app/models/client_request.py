"""Missing-information requests, routed through a member of staff.

Karbon's API cannot send a client an email, so the firm's decision is that the app emails
the **responsible employee** with a ready-to-send message, and the employee sends it on.

That turns out better than the original spec: no automated message reaches a client
without a person reading it first, which satisfies spec item 14's "human flags go only to
the internal team" more strongly than the original design did.

The status flow is deliberately explicit:

    draft -> sent_to_staff -> marked_sent_to_client -> resolved

`marked_sent_to_client` is set by a person, because the system genuinely cannot know
whether the employee sent the email. Inferring it would make the queue lie, and a queue
nobody trusts gets ignored.
"""

from __future__ import annotations

import enum
from datetime import UTC, datetime

from sqlalchemy import JSON, DateTime, Enum, ForeignKey, Index, String, Text
from sqlalchemy.orm import Mapped, mapped_column, relationship

from app.db import Base
from app.models.user import User


def utcnow() -> datetime:
    return datetime.now(UTC)


class ClientRequestStatus(str, enum.Enum):
    DRAFT = "draft"
    SENT_TO_STAFF = "sent_to_staff"
    MARKED_SENT_TO_CLIENT = "marked_sent_to_client"
    RESOLVED = "resolved"
    CANCELLED = "cancelled"


class ClientRequest(Base):
    __tablename__ = "client_requests"

    id: Mapped[int] = mapped_column(primary_key=True)

    client_ref: Mapped[str] = mapped_column(String(120), index=True, nullable=False)
    client_name: Mapped[str] = mapped_column(String(300), default="")
    work_item_ref: Mapped[str] = mapped_column(String(120), index=True, default="")
    work_item_title: Mapped[str] = mapped_column(String(400), default="")

    status: Mapped[ClientRequestStatus] = mapped_column(
        Enum(ClientRequestStatus, native_enum=False, length=30),
        default=ClientRequestStatus.DRAFT,
        index=True,
        nullable=False,
    )

    # What the client needs to provide. Plain descriptions, no internal technical detail —
    # this list is rendered into the message the client eventually reads.
    missing_items: Mapped[list] = mapped_column(JSON, default=list, nullable=False)

    # The message the employee sends on, already client-ready.
    draft_subject: Mapped[str] = mapped_column(String(400), default="")
    draft_body: Mapped[str] = mapped_column(Text, default="")

    # Who it went to, and why them. "Why did this land with me?" should be answerable.
    assigned_to_id: Mapped[int | None] = mapped_column(
        ForeignKey("users.id", ondelete="SET NULL"), index=True, nullable=True
    )
    assignment_reason: Mapped[str] = mapped_column(String(200), default="")

    # Which notification channels actually delivered, e.g. ["smtp", "karbon_note"].
    delivered_via: Mapped[list] = mapped_column(JSON, default=list, nullable=False)

    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), default=utcnow, index=True, nullable=False
    )
    # Nothing is sent before this. Spec item 8: batch into one clear message rather than
    # emailing after every single upload.
    quiet_period_ends_at: Mapped[datetime | None] = mapped_column(
        DateTime(timezone=True), nullable=True
    )
    sent_to_staff_at: Mapped[datetime | None] = mapped_column(
        DateTime(timezone=True), nullable=True
    )
    marked_sent_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    marked_sent_by_id: Mapped[int | None] = mapped_column(
        ForeignKey("users.id", ondelete="SET NULL"), nullable=True
    )
    resolved_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)

    assigned_to: Mapped[User | None] = relationship(foreign_keys=[assigned_to_id])
    marked_sent_by: Mapped[User | None] = relationship(foreign_keys=[marked_sent_by_id])

    @property
    def is_open(self) -> bool:
        return self.status not in (
            ClientRequestStatus.RESOLVED,
            ClientRequestStatus.CANCELLED,
        )

    def __repr__(self) -> str:  # pragma: no cover - debugging aid
        return f"<ClientRequest {self.client_ref} ({self.status.value})>"


Index("ix_client_requests_open", ClientRequest.client_ref, ClientRequest.status)
