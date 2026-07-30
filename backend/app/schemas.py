"""Request and response models.

Note what is absent: no schema exposes `password_hash`, and no schema echoes a password
back. The only place a password appears is as write-only input.
"""

from __future__ import annotations

from datetime import datetime

from pydantic import BaseModel, ConfigDict, EmailStr, Field

from app.models.user import Role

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
