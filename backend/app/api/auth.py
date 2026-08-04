"""Login, logout, session identity, and password change."""

from __future__ import annotations

from datetime import UTC, datetime

from fastapi import APIRouter, Depends, HTTPException, Request, Response, status
from sqlalchemy import select
from sqlalchemy.orm import Session

from app.config import get_settings
from app.core.audit import client_ip, write_audit_event
from app.core.deps import get_current_session, get_current_user
from app.core.rate_limit import check_login_allowed
from app.core.security import (
    SESSION_COOKIE_NAME,
    generate_session_token,
    hash_password,
    hash_session_token,
    password_problems,
    session_expiry,
    verify_password,
)
from app.db import get_db
from app.models.audit import AuditAction
from app.models.user import User, UserSession
from app.schemas import LoginRequest, PasswordChangeRequest, UserRead

public_router = APIRouter(prefix="/api/auth", tags=["auth"])
router = APIRouter(prefix="/api/auth", tags=["auth"])

# Deliberately vague: the same message for an unknown email and a wrong password, so the
# endpoint cannot be used to enumerate which email addresses have accounts.
INVALID_CREDENTIALS = HTTPException(
    status_code=status.HTTP_401_UNAUTHORIZED,
    detail="Incorrect email or password",
)

# A real bcrypt hash of a random value, computed once at import. Login verifies against
# this when the email is unknown so that the request does the same work either way and
# response timing does not reveal whether an account exists.
_DUMMY_HASH = hash_password(generate_session_token())


def _set_session_cookie(response: Response, token: str) -> None:
    settings = get_settings()
    response.set_cookie(
        key=SESSION_COOKIE_NAME,
        value=token,
        httponly=True,  # not readable from JavaScript
        # HTTPS-only once deployed. `SameSite=None` is meaningless without it — browsers
        # reject the pair — so a cross-domain deployment is an HTTPS deployment.
        secure=settings.is_production or settings.session_cookie_samesite == "none",
        samesite=settings.session_cookie_samesite,  # type: ignore[arg-type]
        max_age=settings.session_lifetime_minutes * 60,
        path="/",
    )


@public_router.post("/login", response_model=UserRead)
def login(
    payload: LoginRequest,
    request: Request,
    response: Response,
    db: Session = Depends(get_db),
) -> User:
    settings = get_settings()
    email = payload.email.lower().strip()

    # Checked before any password work, so a throttled attempt costs no bcrypt time.
    decision = check_login_allowed(db, email=email, ip=client_ip(request))
    if not decision.allowed:
        write_audit_event(
            db,
            action=AuditAction.LOGIN_THROTTLED,
            actor_email=email,
            summary="Login attempt throttled",
            detail={"reason": decision.reason},
            request=request,
            commit=True,
        )
        raise HTTPException(
            status_code=status.HTTP_429_TOO_MANY_REQUESTS,
            # Same wording as a normal failure, so the throttle does not become an
            # oracle telling an attacker which accounts exist or are under attack.
            detail="Too many failed attempts. Please try again later.",
            headers={"Retry-After": str(decision.retry_after_seconds)},
        )

    user = db.scalar(select(User).where(User.email == email))

    # Verify even when the user does not exist, so response timing does not leak
    # whether the address is registered.
    password_ok = verify_password(payload.password, user.password_hash if user else _DUMMY_HASH)

    if user is None or not password_ok or not user.is_active:
        reason = (
            "unknown_email"
            if user is None
            else ("inactive_account" if not user.is_active else "bad_password")
        )
        write_audit_event(
            db,
            action=AuditAction.LOGIN_FAILED,
            actor_email=email,
            summary="Failed login attempt",
            detail={"reason": reason},
            request=request,
            commit=True,  # must persist even though the request fails
        )
        raise INVALID_CREDENTIALS

    token = generate_session_token()
    db.add(
        UserSession(
            user_id=user.id,
            token_hash=hash_session_token(token),
            expires_at=session_expiry(settings.session_lifetime_minutes),
            user_agent=request.headers.get("user-agent", "")[:400],
            ip_address=(request.client.host if request.client else "")[:64],
        )
    )
    user.last_login_at = datetime.now(UTC)

    write_audit_event(
        db,
        action=AuditAction.LOGIN_SUCCEEDED,
        actor=user,
        target_type="user",
        target_id=user.id,
        summary=f"{user.email} logged in",
        request=request,
    )
    db.commit()

    _set_session_cookie(response, token)
    return user


@router.post("/logout", status_code=status.HTTP_204_NO_CONTENT)
def logout(
    request: Request,
    response: Response,
    session: UserSession = Depends(get_current_session),
    db: Session = Depends(get_db),
) -> None:
    session.revoked_at = datetime.now(UTC)
    write_audit_event(
        db,
        action=AuditAction.LOGOUT,
        actor=session.user,
        target_type="user",
        target_id=session.user_id,
        summary=f"{session.user.email} logged out",
        request=request,
    )
    db.commit()
    # Set on the injected response so the header survives; returning a new Response
    # here would discard the cookie deletion.
    # The attributes have to match the ones it was set with, or the browser treats it as a
    # different cookie and leaves the original in place. The session is revoked server-side
    # either way, but a stale cookie left in the jar is a loose end nobody wants to explain.
    settings = get_settings()
    response.delete_cookie(
        SESSION_COOKIE_NAME,
        path="/",
        secure=settings.is_production or settings.session_cookie_samesite == "none",
        samesite=settings.session_cookie_samesite,  # type: ignore[arg-type]
        httponly=True,
    )


@router.get("/me", response_model=UserRead)
def me(user: User = Depends(get_current_user)) -> User:
    return user


@router.post("/password", response_model=UserRead)
def change_password(
    payload: PasswordChangeRequest,
    request: Request,
    user: User = Depends(get_current_user),
    db: Session = Depends(get_db),
) -> User:
    if not verify_password(payload.current_password, user.password_hash):
        write_audit_event(
            db,
            action=AuditAction.LOGIN_FAILED,
            actor=user,
            summary="Password change rejected: current password incorrect",
            detail={"reason": "bad_current_password"},
            request=request,
            commit=True,
        )
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST, detail="Current password is incorrect"
        )

    problems = password_problems(payload.new_password)
    if problems:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail=f"New password {'; '.join(problems)}",
        )

    user.password_hash = hash_password(payload.new_password)
    user.must_change_password = False

    # Every other session for this user is revoked — a password change should end any
    # session an attacker might already hold.
    now = datetime.now(UTC)
    for other in user.sessions:
        if other.revoked_at is None:
            other.revoked_at = now

    write_audit_event(
        db,
        action=AuditAction.PASSWORD_CHANGED,
        actor=user,
        target_type="user",
        target_id=user.id,
        summary=f"{user.email} changed their password",
        detail={"other_sessions_revoked": True},
        request=request,
    )
    db.commit()
    return user
