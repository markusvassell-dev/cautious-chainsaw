"""Login throttling.

The application is public by URL, so `/api/auth/login` is reachable by anyone who finds
the domain. Without a limit, the only thing slowing a password-guessing attack is bcrypt's
cost factor — which is real, but it is not a rate limit.

This counts recent failures from the **audit log** rather than introducing a separate
store. Every failed login already writes an audit event, so the data exists; using it
means the throttle survives a restart, works across multiple API instances without shared
in-memory state, and is visible to anyone reading the audit trail. Redis would be faster,
but a login attempt is already dominated by a bcrypt hash, so a single indexed count query
is not the bottleneck.

Two separate limits, because they catch different attacks:

* **Per email** — someone guessing one account's password.
* **Per IP** — someone spraying one common password across many accounts, which never
  trips a per-email limit.
"""

from __future__ import annotations

import logging
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta

from sqlalchemy import func, select
from sqlalchemy.orm import Session

from app.models.audit import AuditAction, AuditEvent

logger = logging.getLogger(__name__)

# Deliberately generous: a person who has genuinely forgotten their password should not be
# locked out, while a script trying thousands of passwords is stopped early.
WINDOW = timedelta(minutes=15)
MAX_FAILURES_PER_EMAIL = 8
MAX_FAILURES_PER_IP = 30


@dataclass(frozen=True, slots=True)
class RateLimitDecision:
    allowed: bool
    reason: str = ""
    retry_after_seconds: int = 0


def _count_failures(db: Session, since: datetime, *, email: str = "", ip: str = "") -> int:
    query = select(func.count(AuditEvent.id)).where(
        AuditEvent.action == AuditAction.LOGIN_FAILED,
        AuditEvent.occurred_at >= since,
    )
    if email:
        query = query.where(func.lower(AuditEvent.actor_email) == email.lower())
    if ip:
        query = query.where(AuditEvent.ip_address == ip)
    return db.scalar(query) or 0


def check_login_allowed(db: Session, *, email: str, ip: str) -> RateLimitDecision:
    """Whether this login attempt may proceed.

    Called before the password is verified, so a throttled attempt costs no bcrypt work.
    """
    since = datetime.now(UTC) - WINDOW
    retry_after = int(WINDOW.total_seconds())

    if email:
        failures = _count_failures(db, since, email=email)
        if failures >= MAX_FAILURES_PER_EMAIL:
            logger.warning("Login throttled: %d recent failures for an account", failures)
            return RateLimitDecision(
                allowed=False,
                reason="too_many_failures_for_account",
                retry_after_seconds=retry_after,
            )

    if ip:
        failures = _count_failures(db, since, ip=ip)
        if failures >= MAX_FAILURES_PER_IP:
            logger.warning("Login throttled: %d recent failures from one address", failures)
            return RateLimitDecision(
                allowed=False,
                reason="too_many_failures_from_address",
                retry_after_seconds=retry_after,
            )

    return RateLimitDecision(allowed=True)
