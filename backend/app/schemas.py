"""Request and response models.

Note what is absent: no schema exposes `password_hash`, and no schema echoes a password
back. The only place a password appears is as write-only input.
"""

from __future__ import annotations

from datetime import datetime

from pydantic import BaseModel, ConfigDict, EmailStr, Field

from app.models.document import DocumentKind, DocumentSource
from app.models.user import Role
from app.models.work_item import SyncState

# --- Auth -----------------------------------------------------------------


class LoginRequest(BaseModel):
    email: EmailStr
    password: str = Field(min_length=1)


class PasswordChangeRequest(BaseModel):
    current_password: str = Field(min_length=1)
    new_password: str = Field(min_length=1)


# --- Users ----------------------------------------------------------------


class UserRead(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: int
    email: EmailStr
    full_name: str
    role: Role
    is_active: bool
    must_change_password: bool
    created_at: datetime
    last_login_at: datetime | None


class UserCreateRequest(BaseModel):
    email: EmailStr
    full_name: str = ""
    password: str = Field(min_length=1)
    role: Role = Role.STAFF


class UserUpdateRequest(BaseModel):
    full_name: str | None = None
    role: Role | None = None
    is_active: bool | None = None


class AdminPasswordResetRequest(BaseModel):
    new_password: str = Field(min_length=1)


# --- Audit ----------------------------------------------------------------


class AuditEventRead(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: int
    occurred_at: datetime
    action: str
    actor_email: str
    target_type: str
    target_id: str
    summary: str
    detail: dict

    @classmethod
    def from_event(cls, event) -> AuditEventRead:
        return cls(
            id=event.id,
            occurred_at=event.occurred_at,
            action=event.action.value,
            actor_email=event.actor_email,
            target_type=event.target_type,
            target_id=event.target_id,
            summary=event.summary,
            detail=event.detail or {},
        )


# --- Karbon capabilities --------------------------------------------------


class CapabilityRead(BaseModel):
    key: str
    question: str
    status: str
    detail: str
    consequence: str


class CapabilityReport(BaseModel):
    configured: bool
    checked_at: datetime | None
    capabilities: list[CapabilityRead]
    blocking: list[str] = Field(
        default_factory=list,
        description="Capability keys that are unsupported or unresolved.",
    )


# --- Documents ------------------------------------------------------------


class DocumentRead(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: int
    filename: str
    content_type: str
    size_bytes: int
    sha256: str
    source: DocumentSource
    kind: DocumentKind
    client_ref: str
    work_item_ref: str
    tax_year: str
    received_at: datetime
    is_deleted: bool
    deleted_at: datetime | None
    deletion_reason: str


class DocumentDeleteRequest(BaseModel):
    reason: str = Field(
        min_length=3,
        max_length=500,
        description="Why this is being deleted. Recorded permanently in the audit trail.",
    )


class StorageUsageRead(BaseModel):
    backend: str
    object_count: int
    total_bytes: int
    total_megabytes: float
    live_documents: int
    deleted_documents: int
    capacity_target: int
    percent_of_target: float
    detail: str = ""


# --- Work items -----------------------------------------------------------


class WorkItemRead(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: int
    karbon_key: str
    title: str
    client_ref: str
    client_name: str
    assignee_email: str
    karbon_status: str
    in_scope: bool
    scope_is_pinned: bool
    matched_pattern: str
    sync_state: SyncState
    last_synced_at: datetime | None
    last_sync_error: str
    documents_ingested: int
    first_seen_at: datetime


class WorkItemScopeUpdate(BaseModel):
    in_scope: bool
    # Pinning stops the next discovery run from undoing a deliberate decision.
    pin: bool = True


class SyncResult(BaseModel):
    skipped: int = 0
    synced: int = 0
    failed: int = 0
    documents: int = 0
    error: str = ""


# --- Client requests (missing information, routed via staff) --------------


class MissingItem(BaseModel):
    """One thing the client needs to provide.

    Written in plain language: this text is rendered into the message the client reads,
    so it must not carry internal technical detail.
    """

    description: str = Field(min_length=1, max_length=500)
    period: str = Field(default="", max_length=100)


class ClientRequestCreate(BaseModel):
    client_ref: str = Field(min_length=1, max_length=120)
    client_name: str = Field(default="", max_length=300)
    work_item_ref: str = Field(default="", max_length=120)
    work_item_title: str = Field(default="", max_length=400)
    missing_items: list[MissingItem]
    assignee_email: str = Field(default="", max_length=320)


class MarkSentRequest(BaseModel):
    note: str = Field(default="", max_length=500)


class ClientRequestRead(BaseModel):
    id: int
    client_ref: str
    client_name: str
    work_item_ref: str
    work_item_title: str
    status: str
    missing_items: list[dict]
    draft_subject: str
    draft_body: str
    assigned_to_email: str | None
    assignment_reason: str
    delivered_via: list[str]
    created_at: datetime
    quiet_period_ends_at: datetime | None
    sent_to_staff_at: datetime | None
    marked_sent_at: datetime | None

    @classmethod
    def from_model(cls, model) -> ClientRequestRead:
        return cls(
            id=model.id,
            client_ref=model.client_ref,
            client_name=model.client_name,
            work_item_ref=model.work_item_ref,
            work_item_title=model.work_item_title,
            status=model.status.value,
            missing_items=list(model.missing_items or []),
            draft_subject=model.draft_subject,
            draft_body=model.draft_body,
            assigned_to_email=model.assigned_to.email if model.assigned_to else None,
            assignment_reason=model.assignment_reason,
            delivered_via=list(model.delivered_via or []),
            created_at=model.created_at,
            quiet_period_ends_at=model.quiet_period_ends_at,
            sent_to_staff_at=model.sent_to_staff_at,
            marked_sent_at=model.marked_sent_at,
        )
