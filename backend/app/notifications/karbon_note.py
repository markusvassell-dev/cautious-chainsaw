"""Karbon note channel — posts an internal note on the work item.

Redundant with SMTP on purpose. If the capability probe finds notes unreliable on your
tenant the email still lands, and if SMTP is not configured yet the note still puts the
request somewhere a person will see it.

A note is internal to the firm's Karbon workspace, so this does not contact the client.
"""

from __future__ import annotations

import logging

from sqlalchemy.orm import Session

from app.integrations.karbon.client import KarbonClient, KarbonError
from app.notifications.base import NotificationChannel, NotificationResult
from app.notifications.guard import assert_internal_recipients_only

logger = logging.getLogger(__name__)


class KarbonNoteChannel(NotificationChannel):
    name = "karbon_note"

    def __init__(self, db: Session, client: KarbonClient | None = None) -> None:
        self.db = db
        self.client = client or KarbonClient()

    def is_configured(self) -> bool:
        return self.client.configured

    def send(
        self,
        *,
        recipients: list[str],
        subject: str,
        body: str,
        context: dict | None = None,
    ) -> NotificationResult:
        if not self.is_configured():
            return NotificationResult(
                channel=self.name,
                delivered=False,
                detail="Karbon credentials are not configured.",
            )

        # The note is internal, but the recipients are still named in it, so they go
        # through the same check as any other channel.
        assert_internal_recipients_only(self.db, recipients)

        work_item_ref = (context or {}).get("work_item_ref")
        if not work_item_ref:
            return NotificationResult(
                channel=self.name,
                delivered=False,
                detail="No work item reference, so there is nothing to attach a note to.",
            )

        try:
            response = self.client.request(
                "POST",
                "Notes",
                json_body={"Subject": subject, "Body": body, "WorkItemKey": work_item_ref},
            )
        except KarbonError as exc:
            logger.warning("Karbon note failed: %s", exc)
            return NotificationResult(channel=self.name, delivered=False, detail=str(exc))

        if not response.ok:
            return NotificationResult(
                channel=self.name,
                delivered=False,
                detail=(
                    f"Karbon returned HTTP {response.status_code}. If this persists, run "
                    "scripts/karbon_probe.py to confirm notes are writable on this tenant."
                ),
            )

        return NotificationResult(
            channel=self.name, delivered=True, detail=f"Note added to {work_item_ref}"
        )
