"""Admin user management (spec item 7: create users, remove users, change passwords)."""

from __future__ import annotations

from datetime import UTC, datetime

from fastapi import APIRouter, Depends, HTTPException, Request, status
from sqlalchemy import select
from sqlalchemy.orm import Session

from app.core.audit import write_audit_event
from app.core.deps import require_admin
from app.core.security import hash_password, password_problems
from app.db import get_db
from app.models.audit import AuditAction
from app.models.user import User
from app.schemas import (
    AdminPasswordResetRequest,
    UserCreateRequest,
    UserRead,
    UserUpdateRequest,
)

router = APIRouter(prefix="/api/users", tags=["users"])


def _get_user_or_404(db: Session, user_id: int) -> User:
    user = db.get(User, user_id)
    if user is None:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="User not found")
    return user


@router.get("", response_model=list[UserRead])
def list_users(
    db: Session = Depends(get_db),
    _: User = Depends(require_admin),
) -> list[User]:
    return list(db.scalars(select(User).order_by(User.email)))


@router.post("", response_model=UserRead, status_code=status.HTTP_201_CREATED)
def create_user(
    payload: UserCreateRequest,
    request: Request,
    db: Session = Depends(get_db),
    admin: User = Depends(require_admin),
) -> User:
    email = payload.email.lower().strip()
    if db.scalar(select(User).where(User.email == email)):
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT, detail="A user with that email already exists"
        )

    problems = password_problems(payload.password)
    if problems:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail=f"Password {'; '.join(problems)}",
        )

    user = User(
        email=email,
        full_name=payload.full_name.strip(),
        password_hash=hash_password(payload.password),
        role=payload.role,
        # The admin knows this password, so the new user is required to replace it.
        must_change_password=True,
    )
    db.add(user)
    db.flush()

    write_audit_event(
        db,
        action=AuditAction.USER_CREATED,
        actor=admin,
        target_type="user",
        target_id=user.id,
        summary=f"Created user {user.email} with role {user.role.value}",
        detail={"role": user.role.value},
        request=request,
    )
    db.commit()
    return user


@router.patch("/{user_id}", response_model=UserRead)
def update_user(
    user_id: int,
    payload: UserUpdateRequest,
    request: Request,
    db: Session = Depends(get_db),
    admin: User = Depends(require_admin),
) -> User:
    user = _get_user_or_404(db, user_id)
    changes: dict[str, object] = {}

    if payload.full_name is not None and payload.full_name != user.full_name:
        changes["full_name"] = payload.full_name
        user.full_name = payload.full_name.strip()

    if payload.role is not None and payload.role != user.role:
        if user.id == admin.id:
            # Without this an admin can lock the last admin out of the system.
            raise HTTPException(
                status_code=status.HTTP_400_BAD_REQUEST,
                detail="You cannot change your own role",
            )
        changes["role"] = {"from": user.role.value, "to": payload.role.value}
        user.role = payload.role

    if payload.is_active is not None and payload.is_active != user.is_active:
        if user.id == admin.id and not payload.is_active:
            raise HTTPException(
                status_code=status.HTTP_400_BAD_REQUEST,
                detail="You cannot deactivate your own account",
            )
        changes["is_active"] = payload.is_active
        user.is_active = payload.is_active
        if not payload.is_active:
            # Revoke live sessions immediately rather than waiting for expiry.
            now = datetime.now(UTC)
            for session in user.sessions:
                if session.revoked_at is None:
                    session.revoked_at = now

    if not changes:
        return user

    action = (
        AuditAction.USER_DEACTIVATED
        if changes.get("is_active") is False
        else AuditAction.USER_UPDATED
    )
    write_audit_event(
        db,
        action=action,
        actor=admin,
        target_type="user",
        target_id=user.id,
        summary=f"Updated {user.email}: {', '.join(changes)}",
        detail=changes,
        request=request,
    )
    db.commit()
    return user


@router.post("/{user_id}/password", response_model=UserRead)
def admin_reset_password(
    user_id: int,
    payload: AdminPasswordResetRequest,
    request: Request,
    db: Session = Depends(get_db),
    admin: User = Depends(require_admin),
) -> User:
    """Admin-set password. The user is forced to change it at next login."""
    user = _get_user_or_404(db, user_id)

    problems = password_problems(payload.new_password)
    if problems:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail=f"Password {'; '.join(problems)}",
        )

    user.password_hash = hash_password(payload.new_password)
    user.must_change_password = True

    now = datetime.now(UTC)
    for session in user.sessions:
        if session.revoked_at is None:
            session.revoked_at = now

    write_audit_event(
        db,
        action=AuditAction.PASSWORD_CHANGED,
        actor=admin,
        target_type="user",
        target_id=user.id,
        summary=f"{admin.email} reset the password for {user.email}",
        detail={"forced_change": True, "sessions_revoked": True},
        request=request,
    )
    db.commit()
    return user
