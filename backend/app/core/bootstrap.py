"""First-run bootstrap.

A freshly deployed instance has no users, and every route requires a login — so without
this there would be no way in. `BOOTSTRAP_ADMIN_EMAIL` / `BOOTSTRAP_ADMIN_PASSWORD` create
exactly one admin, once.

It is idempotent and it never overwrites an existing account: if the email already exists,
nothing happens. Leaving the variables set after first login does not silently reset the
password, and removing them does not break anything.
"""

from __future__ import annotations

import logging

from email_validator import EmailNotValidError, validate_email
from sqlalchemy import select
from sqlalchemy.orm import Session

from app.config import get_settings
from app.core.audit import write_audit_event
from app.core.security import hash_password, password_problems
from app.models.audit import AuditAction
from app.models.user import Role, User

logger = logging.getLogger(__name__)


def ensure_bootstrap_admin(db: Session) -> User | None:
    """Create the initial admin if configured and no such user exists."""
    settings = get_settings()
    email = settings.bootstrap_admin_email.lower().strip()
    password = settings.bootstrap_admin_password

    if not email or not password:
        if db.scalar(select(User).limit(1)) is None:
            logger.warning(
                "No users exist and BOOTSTRAP_ADMIN_EMAIL/BOOTSTRAP_ADMIN_PASSWORD are not "
                "set — nobody can log in. Set both and restart."
            )
        return None

    existing = db.scalar(select(User).where(User.email == email))
    if existing is not None:
        logger.info("Bootstrap admin %s already exists; leaving it untouched.", email)
        return existing

    # The login endpoint validates the address with EmailStr. Checking it here too stops
    # us creating an admin account that can never log in — reserved TLDs like `.test`
    # are the usual way to trip this.
    try:
        validate_email(email, check_deliverability=False)
    except EmailNotValidError as exc:
        logger.error(
            "BOOTSTRAP_ADMIN_EMAIL %r is not a valid address (%s). No admin created — "
            "the login endpoint would reject it.",
            email,
            exc,
        )
        return None

    problems = password_problems(password)
    if problems:
        logger.error(
            "BOOTSTRAP_ADMIN_PASSWORD rejected: %s. No admin created.", "; ".join(problems)
        )
        return None

    user = User(
        email=email,
        full_name="Bootstrap Administrator",
        password_hash=hash_password(password),
        role=Role.ADMIN,
        must_change_password=True,
    )
    db.add(user)
    db.flush()

    write_audit_event(
        db,
        action=AuditAction.USER_CREATED,
        actor=user,
        target_type="user",
        target_id=user.id,
        summary=f"Bootstrap admin {email} created on first start",
        detail={"role": Role.ADMIN.value, "source": "bootstrap"},
    )
    db.commit()
    logger.info("Created bootstrap admin %s — change this password at first login.", email)
    return user
