"""Authentication and authorisation dependencies.

The spec is explicit that there is no access without login (item 7) and that all API
routes are protected (item 15). That is enforced here by making authentication the
*default*: `app.main` mounts the protected router with `Depends(get_current_user)`, and
the small number of genuinely public routes (login, health) live on a separate router.
A new endpoint is therefore protected unless someone deliberately puts it in the public
router — the safe thing happens when you do nothing.
"""

from __future__ import annotations

from datetime import UTC, datetime

from fastapi import Cookie, Depends, HTTPException, Request, status
from sqlalchemy import select
from sqlalchemy.orm import Session

from app.core.security import SESSION_COOKIE_NAME, hash_session_token
from app.db import get_db
from app.models.user import Role, User, UserSession

CREDENTIALS_ERROR = HTTPException(
    status_code=status.HTTP_401_UNAUTHORIZED,
    detail="Not authenticated",
    headers={"WWW-Authenticate": "Cookie"},
)


def get_current_session(
    db: Session = Depends(get_db),
    cba_session: str | None = Cookie(default=None, alias=SESSION_COOKIE_NAME),
) -> UserSession:
    if not cba_session:
        raise CREDENTIALS_ERROR

    token_hash = hash_session_token(cba_session)
    session = db.scalar(select(UserSession).where(UserSession.token_hash == token_hash))
    if session is None or not session.is_valid:
        raise CREDENTIALS_ERROR
    return session


def get_current_user(session: UserSession = Depends(get_current_session)) -> User:
    user = session.user
    if user is None or not user.is_active:
        # Deactivating an account revokes access on the next request, not on token expiry.
        raise CREDENTIALS_ERROR
    return user


def require_role(minimum: Role):
    """Dependency factory enforcing a minimum role.

    Roles are a hierarchy (viewer < staff < reviewer < admin), so `require_role(REVIEWER)`
    admits reviewers and admins.
    """

    def _check(user: User = Depends(get_current_user)) -> User:
        if not user.role.at_least(minimum):
            raise HTTPException(
                status_code=status.HTTP_403_FORBIDDEN,
                detail=f"Requires {minimum.value} role or higher",
            )
        return user

    return _check


require_admin = require_role(Role.ADMIN)
require_reviewer = require_role(Role.REVIEWER)
require_staff = require_role(Role.STAFF)


def touch_session(db: Session, session: UserSession) -> None:
    """Record that a session was used. Cheap, and useful in the audit trail."""
    session.user.last_login_at = session.user.last_login_at or datetime.now(UTC)
    db.flush()


def get_request_ip(request: Request) -> str:
    forwarded = request.headers.get("x-forwarded-for", "")
    if forwarded:
        return forwarded.split(",")[0].strip()
    return request.client.host if request.client else ""
