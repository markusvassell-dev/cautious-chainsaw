"""The rule: this application never sends anything to a client.

Karbon's API cannot email clients, so the firm's decision is that missing-information
requests go to the responsible employee, who then emails the client themselves.

That makes one invariant load-bearing — **every outbound recipient must be an active user
of this system** — and an invariant that important should not depend on every future
contributor remembering it. So every send passes through
`assert_internal_recipients_only`, and a recipient that is not a known internal user
raises rather than being silently dropped.

Silently dropping would be worse than raising: the message would appear to have been sent,
the queue would show it delivered, and nobody would find out until a client received
something they should not have.
"""

from __future__ import annotations

import logging
from collections.abc import Iterable

from sqlalchemy import func, select
from sqlalchemy.orm import Session

from app.models.user import User

logger = logging.getLogger(__name__)


class ExternalRecipientBlocked(RuntimeError):
    """An outbound message named a recipient who is not an internal user.

    Raised rather than filtered. The caller has a bug, and a bug that leaks client
    correspondence should stop the send, not quietly reshape it.
    """


def assert_internal_recipients_only(db: Session, recipients: Iterable[str]) -> list[str]:
    """Verify every recipient is an active user of this system.

    Returns the normalised address list on success. Raises `ExternalRecipientBlocked`
    on the first address that is not an active internal user — which includes every
    client address, by construction rather than by a blocklist.
    """
    addresses = [address.strip().lower() for address in recipients if address and address.strip()]
    if not addresses:
        raise ExternalRecipientBlocked("No recipients supplied.")

    known = set(
        db.scalars(
            select(func.lower(User.email)).where(
                func.lower(User.email).in_(addresses),
                User.is_active.is_(True),
            )
        )
    )

    unknown = [address for address in addresses if address not in known]
    if unknown:
        # Log the count, not the addresses — a rejected client address is exactly the
        # kind of thing that should not end up in application logs.
        logger.error(
            "Blocked an outbound message: %d recipient(s) are not active internal users.",
            len(unknown),
        )
        raise ExternalRecipientBlocked(
            f"{len(unknown)} recipient(s) are not active users of this system. This "
            "application only sends to internal staff; a client is contacted by an "
            "employee, never automatically."
        )

    return addresses
