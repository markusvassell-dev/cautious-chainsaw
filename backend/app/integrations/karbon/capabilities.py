"""Runtime Karbon capability test.

Spec item 6: "Still implement a capability test so the app confirms the available Karbon
actions before using them." This is that test — a fast, read-only check the app runs at
startup and on demand, so no phase ever attempts an action Karbon cannot perform.

It is deliberately narrower than `scripts/karbon_probe.py`. The probe is the exhaustive
Phase 0 discovery tool: it tries many candidate endpoints, can write a test file, and
produces the documentation. This module answers only "what may I attempt right now?" and
has to be cheap enough to call from a request handler.
"""

from __future__ import annotations

import logging
from dataclasses import asdict, dataclass
from datetime import UTC, datetime, timedelta

from app.integrations.karbon.client import KarbonClient, KarbonError, KarbonNotConfigured

logger = logging.getLogger(__name__)

SUPPORTED = "supported"
UNSUPPORTED = "unsupported"
UNKNOWN = "unknown"
NOT_CONFIGURED = "not_configured"

# Results are cached so hitting the settings page does not hammer Karbon.
CACHE_TTL = timedelta(minutes=15)


@dataclass(slots=True)
class Capability:
    key: str
    question: str
    status: str
    detail: str = ""
    consequence: str = ""

    def as_dict(self) -> dict:
        return asdict(self)


@dataclass(slots=True)
class CapabilitySnapshot:
    configured: bool
    checked_at: datetime | None
    capabilities: list[Capability]

    @property
    def blocking(self) -> list[str]:
        """Capabilities that are not confirmed available."""
        return [c.key for c in self.capabilities if c.status in (UNSUPPORTED, UNKNOWN)]


_cache: tuple[datetime, CapabilitySnapshot] | None = None


def _probe(client: KarbonClient) -> list[Capability]:
    capabilities: list[Capability] = []

    # 1. Can we read work items at all?
    try:
        response = client.get("WorkItems", **{"$top": 1})
        if response.ok:
            capabilities.append(
                Capability(
                    key="read_work_items",
                    question="Read Karbon Work items",
                    status=SUPPORTED,
                    detail="WorkItems endpoint responded successfully.",
                    consequence="Required to discover in-scope engagements.",
                )
            )
        else:
            capabilities.append(
                Capability(
                    key="read_work_items",
                    question="Read Karbon Work items",
                    status=UNSUPPORTED,
                    detail=f"WorkItems returned HTTP {response.status_code}.",
                    consequence="Nothing can be processed until this works.",
                )
            )
    except KarbonError as exc:
        capabilities.append(
            Capability(
                key="read_work_items",
                question="Read Karbon Work items",
                status=UNSUPPORTED,
                detail=str(exc),
                consequence="Nothing can be processed until this works.",
            )
        )
        return capabilities  # No point probing further.

    # 2. Documents on a work item.
    doc_status, doc_detail = UNKNOWN, "No work item available to inspect."
    items = client.get("WorkItems", **{"$top": 1}).items
    if items:
        key = items[0].get("WorkItemKey") or items[0].get("Key") or items[0].get("Id")
        if key:
            for path in (f"WorkItems/{key}/Documents", f"WorkItems/{key}/Attachments"):
                try:
                    response = client.get(path)
                except KarbonError:
                    continue
                if response.ok:
                    doc_status = SUPPORTED
                    doc_detail = f"Documents readable via {path}."
                    break
                doc_status = UNSUPPORTED
                doc_detail = f"{path} returned HTTP {response.status_code}."
    capabilities.append(
        Capability(
            key="read_documents",
            question="Enumerate documents on a Work item",
            status=doc_status,
            detail=doc_detail,
            consequence="Required to detect what the client has uploaded.",
        )
    )

    # 3. Webhook subscriptions — specifically, is there a document-upload event?
    hook_status, hook_detail = UNSUPPORTED, "No webhook management endpoint responded."
    for path in ("WebhookSubscriptions", "Webhooks", "Subscriptions"):
        try:
            response = client.get(path)
        except KarbonError:
            continue
        if response.ok:
            body = str(response.payload).lower()
            if any(word in body for word in ("document", "attachment", "upload")):
                hook_status = SUPPORTED
                hook_detail = f"{path} references document events."
            else:
                hook_status = UNKNOWN
                hook_detail = (
                    f"{path} is readable but lists no document event. Karbon's published "
                    "events cover notes, contacts, organizations, client groups, work items, "
                    "users and invoices — document uploads are not among them. Use polling."
                )
            break
    capabilities.append(
        Capability(
            key="document_upload_webhook",
            question="Receive a webhook when a document is uploaded",
            status=hook_status,
            detail=hook_detail,
            consequence=(
                "If unavailable, the worker must poll for new documents instead of "
                "subscribing. This decides the worker's design."
            ),
        )
    )

    # 4. Client email. Treated as unsupported until proven otherwise — the safe default,
    #    because silently substituting a Note for an email would be wrong.
    capabilities.append(
        Capability(
            key="send_client_email",
            question="Send an email to a client through Karbon",
            status=UNKNOWN,
            detail=(
                "Not confirmed against the v3 API. A Note records a message on the client "
                "timeline but is not the same as sending an email. Run "
                "scripts/karbon_probe.py and record the finding before Phase 6."
            ),
            consequence=(
                "Spec item 7 requires client emails through Karbon and item 13 forbids "
                "external mail services. If Karbon cannot send, the firm must choose."
            ),
        )
    )

    # 5. Upload — verified by the Phase 0 probe's write test, not here. Attempting a write
    #    from a runtime health check would put junk in a client's Documents tab.
    capabilities.append(
        Capability(
            key="upload_document",
            question="Upload a completed package back to a Work item",
            status=UNKNOWN,
            detail=(
                "Not tested at runtime by design — verifying it requires writing a file to "
                "a real work item. Confirm with: "
                "python scripts/karbon_probe.py --allow-write --work-item-id <SANDBOX_KEY>"
            ),
            consequence="This is how completed bookkeeping is returned. Non-negotiable.",
        )
    )

    return capabilities


def get_capabilities(*, force_refresh: bool = False) -> CapabilitySnapshot:
    """Return the current capability snapshot, cached for `CACHE_TTL`."""
    global _cache

    now = datetime.now(UTC)
    if not force_refresh and _cache is not None:
        checked_at, snapshot = _cache
        if now - checked_at < CACHE_TTL:
            return snapshot

    client = KarbonClient()
    if not client.configured:
        snapshot = CapabilitySnapshot(
            configured=False,
            checked_at=None,
            capabilities=[
                Capability(
                    key="credentials",
                    question="Are Karbon credentials configured?",
                    status=NOT_CONFIGURED,
                    detail=(
                        "KARBON_APPLICATION_ID and KARBON_ACCESS_KEY are not set. The "
                        "Application ID comes from registering an application in the "
                        "Karbon developer portal; the Access Key from Karbon under "
                        "Settings > Connected Apps > Manage."
                    ),
                    consequence="No Karbon capability can be confirmed without credentials.",
                )
            ],
        )
        _cache = (now, snapshot)
        return snapshot

    try:
        capabilities = _probe(client)
    except KarbonNotConfigured as exc:
        capabilities = [
            Capability(
                key="credentials",
                question="Are Karbon credentials configured?",
                status=NOT_CONFIGURED,
                detail=str(exc),
            )
        ]
    except KarbonError as exc:
        logger.exception("Karbon capability probe failed")
        capabilities = [
            Capability(
                key="probe",
                question="Could the capability probe reach Karbon?",
                status=UNSUPPORTED,
                detail=str(exc),
                consequence="Check credentials and network egress from this service.",
            )
        ]

    snapshot = CapabilitySnapshot(configured=True, checked_at=now, capabilities=capabilities)
    _cache = (now, snapshot)
    return snapshot


def reset_cache() -> None:
    """Drop the cached snapshot. Used by tests and by the manual refresh endpoint."""
    global _cache
    _cache = None
