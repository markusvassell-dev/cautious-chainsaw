"""Client records and the settings that resolve against them.

Client rows are created by the system, not by a person. A firm with 200 clients should
not have to type 200 rows in before automation works, so `ensure_client` is called from
Karbon sync and from run creation, and the settings page edits rows that already exist.

`effective_settings` is the one function worth reading. Spec item 3 requires review mode
to be configurable "globally, per client, and per Work item", and item 10 adds a
per-client confidence threshold. Resolution runs most specific first and reports **where
each value came from**, so the settings page can say "inherited from the firm default"
rather than showing a value with no explanation of why changing the global setting did
nothing.
"""

from __future__ import annotations

import logging
from dataclasses import dataclass
from decimal import Decimal

from sqlalchemy import select
from sqlalchemy.orm import Session

from app.models.client import Client, ReviewMode
from app.models.work_item import WorkItem
from app.services.settings import get_value as get_setting

logger = logging.getLogger(__name__)


@dataclass(frozen=True, slots=True)
class EffectiveSettings:
    review_mode: ReviewMode
    review_mode_source: str
    confidence_threshold: Decimal
    confidence_threshold_source: str
    variance_threshold_amount: Decimal
    variance_threshold_percent: Decimal
    variance_source: str
    automation_paused: bool
    paused_reason: str

    @property
    def requires_human_review_always(self) -> bool:
        return self.review_mode is ReviewMode.HUMAN_REVIEW_REQUIRED

    @property
    def may_auto_upload(self) -> bool:
        return self.review_mode is ReviewMode.AUTO_UPLOAD


def default_review_mode(db: Session) -> ReviewMode:
    """The firm-wide setting, falling back safely if it is misconfigured.

    Read through the settings service, so a change made on the Automation settings page
    actually reaches every client that has not overridden it — a stored setting nothing
    reads looks like it worked and does nothing.

    An unrecognised value resolves to "human review when flags exist" rather than to
    auto-upload. A typo must never be the reason an unreviewed package reached a client's
    Karbon file.
    """
    configured = str(get_setting(db, "default_review_mode") or "").strip().lower()
    try:
        return ReviewMode(configured)
    except ValueError:
        if configured:
            logger.warning(
                "The firm review mode %r is not valid; using human_review_when_flags.",
                configured,
            )
        return ReviewMode.HUMAN_REVIEW_WHEN_FLAGS


def ensure_client(db: Session, client_ref: str, name: str = "") -> Client | None:
    """Get or create the client row. Returns None for a blank reference.

    A blank reference is not an error worth raising — Karbon occasionally returns work
    items with no client key, and one malformed record should not stop a sync.
    """
    if not client_ref:
        return None

    client = db.scalar(select(Client).where(Client.client_ref == client_ref))
    if client is None:
        client = Client(client_ref=client_ref, name=name or client_ref)
        db.add(client)
        db.flush()
        return client

    if name and not client.name:
        client.name = name
    return client


def effective_settings(
    db: Session, client_ref: str, work_item: WorkItem | None = None
) -> EffectiveSettings:
    """Resolve settings for one work item: work item, then client, then firm default."""
    client = (
        db.scalar(select(Client).where(Client.client_ref == client_ref)) if client_ref else None
    )

    review_mode: ReviewMode | None = None
    review_source = ""

    if work_item is not None and work_item.review_mode is not None:
        review_mode = work_item.review_mode
        review_source = "work item"
    elif client is not None and client.review_mode is not None:
        review_mode = client.review_mode
        review_source = f"client {client.name or client.client_ref}"

    if review_mode is None:
        review_mode = default_review_mode(db)
        review_source = "firm default"

    threshold: Decimal | None = None
    threshold_source = ""
    if client is not None and client.confidence_threshold is not None:
        threshold = Decimal(str(client.confidence_threshold))
        threshold_source = f"client {client.name or client.client_ref}"
    if threshold is None:
        threshold = Decimal(str(get_setting(db, "ai_confidence_threshold")))
        threshold_source = "firm default"

    # The two variance thresholds resolve together and are reported with one source,
    # because a client that sets one almost always means to set the pair — reporting
    # "amount from the client, percent from the firm" would describe a state nobody chose.
    variance_amount: Decimal | None = None
    variance_percent: Decimal | None = None
    variance_source = ""
    if client is not None and (
        client.variance_threshold_amount is not None
        or client.variance_threshold_percent is not None
    ):
        variance_source = f"client {client.name or client.client_ref}"
        if client.variance_threshold_amount is not None:
            variance_amount = Decimal(str(client.variance_threshold_amount))
        if client.variance_threshold_percent is not None:
            variance_percent = Decimal(str(client.variance_threshold_percent))

    if variance_amount is None:
        variance_amount = Decimal(str(get_setting(db, "variance_threshold_amount")))
        variance_source = variance_source or "firm default"
    if variance_percent is None:
        variance_percent = Decimal(str(get_setting(db, "variance_threshold_percent")))
        variance_source = variance_source or "firm default"

    paused = bool(client and client.automation_paused)
    return EffectiveSettings(
        review_mode=review_mode,
        review_mode_source=review_source,
        confidence_threshold=threshold,
        confidence_threshold_source=threshold_source,
        variance_threshold_amount=variance_amount,
        variance_threshold_percent=variance_percent,
        variance_source=variance_source,
        automation_paused=paused,
        paused_reason=(client.pause_reason if paused and client else ""),
    )
