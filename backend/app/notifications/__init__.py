"""Staff notification.

This package only ever reaches internal staff. There is no client-facing channel, and
`guard.assert_internal_recipients_only` makes that structural rather than conventional.
"""

from __future__ import annotations

import logging

from sqlalchemy.orm import Session

from app.notifications.base import NotificationChannel, NotificationResult
from app.notifications.guard import ExternalRecipientBlocked, assert_internal_recipients_only
from app.notifications.karbon_note import KarbonNoteChannel
from app.notifications.smtp import SmtpChannel

logger = logging.getLogger(__name__)

__all__ = [
    "ExternalRecipientBlocked",
    "KarbonNoteChannel",
    "NotificationChannel",
    "NotificationResult",
    "SmtpChannel",
    "assert_internal_recipients_only",
    "get_channels",
    "notify_staff",
]


def get_channels(db: Session) -> list[NotificationChannel]:
    """Every channel that is configured and able to send."""
    candidates: list[NotificationChannel] = [SmtpChannel(db), KarbonNoteChannel(db)]
    return [channel for channel in candidates if channel.is_configured()]


def notify_staff(
    db: Session,
    *,
    recipients: list[str],
    subject: str,
    body: str,
    context: dict | None = None,
) -> list[NotificationResult]:
    """Send through every configured channel.

    Deliberately best-effort across channels: one failing transport should not stop the
    others. But a blocked recipient propagates — that is a bug, not a delivery problem.

    With no channel configured this returns an empty list, and the caller still records
    the request in the dashboard queue so nothing is lost.
    """
    # Checked here, before the channel loop, so the rule holds even when no channel is
    # configured. If it only ran inside channels, a bad recipient would pass unnoticed on
    # an instance without SMTP — and then start failing the day someone configured it.
    assert_internal_recipients_only(db, recipients)

    channels = get_channels(db)
    if not channels:
        logger.warning(
            "No notification channel configured; the request is queued in the dashboard only."
        )
        return []

    results: list[NotificationResult] = []
    for channel in channels:
        try:
            results.append(
                channel.send(recipients=recipients, subject=subject, body=body, context=context)
            )
        except ExternalRecipientBlocked:
            raise
        except Exception as exc:  # noqa: BLE001 - one bad channel must not stop the rest
            logger.exception("Notification channel %s raised", channel.name)
            results.append(
                NotificationResult(channel=channel.name, delivered=False, detail=str(exc))
            )
    return results
