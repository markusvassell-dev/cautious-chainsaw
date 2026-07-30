"""Notification channel interface."""

from __future__ import annotations

from abc import ABC, abstractmethod
from dataclasses import dataclass


@dataclass(frozen=True, slots=True)
class NotificationResult:
    channel: str
    delivered: bool
    detail: str = ""


class NotificationChannel(ABC):
    """A way to reach a member of staff.

    Every implementation must verify its recipients before sending. Channels are the
    only code that touches an outbound address, so that is where the check belongs —
    and `notify_staff` checks again up front, so the rule holds even with no channel
    configured.
    """

    name: str = "unnamed"

    @abstractmethod
    def is_configured(self) -> bool:
        """Whether this channel has what it needs to send."""

    @abstractmethod
    def send(
        self,
        *,
        recipients: list[str],
        subject: str,
        body: str,
        context: dict | None = None,
    ) -> NotificationResult:
        """Deliver a message. Must not raise on delivery failure — return a result."""
