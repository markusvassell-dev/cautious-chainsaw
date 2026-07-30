"""SMTP channel — emails a member of staff.

Works with Microsoft 365, Google Workspace, Postmark, or any SMTP relay. The recipient
is always an internal user; `assert_internal_recipients_only` enforces that and the
send does not proceed without it.
"""

from __future__ import annotations

import logging
import smtplib
from email.message import EmailMessage

from sqlalchemy.orm import Session

from app.config import get_settings
from app.notifications.base import NotificationChannel, NotificationResult
from app.notifications.guard import assert_internal_recipients_only

logger = logging.getLogger(__name__)


class SmtpChannel(NotificationChannel):
    name = "smtp"

    def __init__(self, db: Session) -> None:
        self.db = db
        self.settings = get_settings()

    def is_configured(self) -> bool:
        return self.settings.smtp_configured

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
                detail="SMTP is not configured (set SMTP_HOST and SMTP_FROM_ADDRESS).",
            )

        # Outside the try/except below on purpose: a blocked recipient is a bug to
        # surface, not a delivery failure to record and move past.
        verified = assert_internal_recipients_only(self.db, recipients)

        message = EmailMessage()
        message["From"] = self.settings.smtp_from_address
        message["To"] = ", ".join(verified)
        message["Subject"] = subject
        message.set_content(body)

        try:
            with smtplib.SMTP(self.settings.smtp_host, self.settings.smtp_port, timeout=30) as smtp:
                if self.settings.smtp_use_tls:
                    smtp.starttls()
                if self.settings.smtp_username:
                    smtp.login(self.settings.smtp_username, self.settings.smtp_password)
                smtp.send_message(message)
        except (smtplib.SMTPException, OSError) as exc:
            logger.exception("SMTP delivery failed")
            return NotificationResult(channel=self.name, delivered=False, detail=str(exc))

        logger.info("Sent staff notification to %d recipient(s) via SMTP", len(verified))
        return NotificationResult(
            channel=self.name, delivered=True, detail=f"{len(verified)} recipient(s)"
        )
