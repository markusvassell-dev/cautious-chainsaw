#!/usr/bin/env python3
"""Karbon API capability probe — Phase 0.

The Client Bookkeeping Automation design assumes Karbon can do six things. Three of
them were unverified when the spec was written:

  1. Read work items                                  (expected: supported)
  2. Enumerate documents attached to a work item      (expected: supported)
  3. Upload a document and link it to a work item     (expected: supported)
  4. Fire a webhook when a document is uploaded       (UNVERIFIED - the primary trigger)
  5. Send an email to a client                        (UNVERIFIED - likely unsupported)
  6. Create an internal task or notification          (UNVERIFIED)

This script answers all six against a real tenant, with evidence, before any of those
assumptions get baked into the architecture. If (4) turns out to be unsupported the
worker must poll instead of subscribing; if (5) is unsupported the missing-information
email flow needs a different design decision from the firm.

The probe does not assume it knows Karbon's endpoint paths. It asks the service:
first via the OData ``$metadata`` document (which, if present, is the authoritative
list of every entity set and action the tenant exposes), then by trying candidate
paths and reporting exactly what each one returned.

SAFETY: read-only by default. The upload test is skipped unless you pass both
``--allow-write`` and ``--work-item-id``, so running this against production Karbon
cannot modify client work by accident.

Usage
-----
    python scripts/karbon_probe.py                        # read-only console report
    python scripts/karbon_probe.py --markdown             # capability matrix for docs/
    python scripts/karbon_probe.py --json                 # machine-readable
    python scripts/karbon_probe.py --allow-write --work-item-id <KEY>

Credentials come from the environment (or a .env file in the repo root):
    KARBON_APPLICATION_ID, KARBON_ACCESS_KEY, KARBON_BASE_URL

Karbon issues an Application ID (register an application in the developer portal) and
an Access Key (Settings > Connected Apps > Manage). Both go on every request, one as
`Authorization: Bearer` and the other as the `AccessKey` header — but Karbon documents
this inconsistently, so the probe tries both arrangements and reports which works.
"""

from __future__ import annotations

import argparse
import json
import os
import re
import sys
from collections.abc import Iterable
from dataclasses import dataclass, field
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

try:
    import httpx
except ImportError:  # pragma: no cover - dependency guidance
    sys.exit("httpx is required: pip install httpx  (or: pip install -e backend/)")


DEFAULT_BASE_URL = "https://api.karbonhq.com/v3"
REQUEST_TIMEOUT = 30.0

# Karbon issues two credentials and documents them inconsistently, so the probe tries
# both arrangements rather than assuming one.
APP_ID_AS_BEARER = "app_id_as_bearer"
ACCESS_KEY_AS_BEARER = "access_key_as_bearer"

# Work item title fragments that mark an item as in scope (spec item 4).
DEFAULT_WORK_ITEM_PATTERNS = [
    "client-bookkeeping",
    "client bookkeeping",
    "bookkeeping",
    "corporate bookkeeping",
    "T2 bookkeeping",
    "corporate tax bookkeeping",
]

# Status vocabulary for probe results.
SUPPORTED = "SUPPORTED"
UNSUPPORTED = "UNSUPPORTED"
UNKNOWN = "UNKNOWN"
SKIPPED = "SKIPPED"
ERROR = "ERROR"

_STATUS_MARK = {
    SUPPORTED: "yes",
    UNSUPPORTED: "no",
    UNKNOWN: "unclear",
    SKIPPED: "skipped",
    ERROR: "error",
}


# ---------------------------------------------------------------------------
# Result plumbing
# ---------------------------------------------------------------------------


@dataclass
class ProbeResult:
    """One capability question and what the API actually said about it."""

    key: str
    question: str
    status: str = UNKNOWN
    detail: str = ""
    evidence: list[str] = field(default_factory=list)
    consequence: str = ""

    def add(self, line: str) -> None:
        self.evidence.append(line)

    def as_dict(self) -> dict[str, Any]:
        return {
            "key": self.key,
            "question": self.question,
            "status": self.status,
            "detail": self.detail,
            "evidence": self.evidence,
            "consequence": self.consequence,
        }


def redact(text: str) -> str:
    """Strip anything that looks like a credential out of console/doc output."""
    text = re.sub(r"(Bearer\s+)[A-Za-z0-9._\-]+", r"\1<redacted>", text)
    text = re.sub(r"(AccessKey[\"'\s:=]+)[A-Za-z0-9._\-]+", r"\1<redacted>", text)
    return text


def load_dotenv(path: Path) -> None:
    """Minimal .env loader so the probe runs without extra dependencies."""
    if not path.is_file():
        return
    for raw in path.read_text(encoding="utf-8").splitlines():
        line = raw.strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        key, _, value = line.partition("=")
        key = key.strip()
        value = value.strip().strip('"').strip("'")
        # Real environment always wins over the file.
        os.environ.setdefault(key, value)


# ---------------------------------------------------------------------------
# HTTP layer
# ---------------------------------------------------------------------------


class KarbonProbeClient:
    """Thin HTTP wrapper that records every call it makes.

    Starts with no auth headers set: `probe_auth` works out which of the two credential
    arrangements Karbon accepts, then calls `use_header_mode` to lock it in for the rest
    of the run.
    """

    def __init__(self, base_url: str, application_id: str, access_key: str) -> None:
        self.base_url = base_url.rstrip("/")
        self.application_id = application_id
        self.access_key = access_key
        self.header_mode: str | None = None
        self._client = httpx.Client(
            timeout=REQUEST_TIMEOUT,
            headers={"Accept": "application/json"},
            follow_redirects=True,
        )
        self.rate_limit_headers: dict[str, str] = {}

    def headers_for(self, mode: str) -> dict[str, str]:
        bearer, key = (
            (self.application_id, self.access_key)
            if mode == APP_ID_AS_BEARER
            else (self.access_key, self.application_id)
        )
        return {"Authorization": f"Bearer {bearer}", "AccessKey": key}

    def use_header_mode(self, mode: str) -> None:
        """Apply a header arrangement to every subsequent request."""
        self.header_mode = mode
        self._client.headers.update(self.headers_for(mode))

    def close(self) -> None:
        self._client.close()

    def get(self, path: str, **params: Any) -> httpx.Response | None:
        return self._request("GET", path, params=params or None)

    def get_with_headers(
        self, path: str, headers: dict[str, str], **params: Any
    ) -> httpx.Response | None:
        """A GET with an explicit header set, for testing credential arrangements."""
        return self._request("GET", path, params=params or None, headers=headers)

    def post(self, path: str, **kwargs: Any) -> httpx.Response | None:
        return self._request("POST", path, **kwargs)

    def _request(self, method: str, path: str, **kwargs: Any) -> httpx.Response | None:
        url = path if path.startswith("http") else f"{self.base_url}/{path.lstrip('/')}"
        try:
            response = self._client.request(method, url, **kwargs)
        except httpx.HTTPError as exc:
            print(f"    ! {method} {path} -> transport error: {exc}", file=sys.stderr)
            return None
        self._capture_rate_limits(response)
        return response

    def _capture_rate_limits(self, response: httpx.Response) -> None:
        for header, value in response.headers.items():
            lowered = header.lower()
            if "ratelimit" in lowered or lowered == "retry-after":
                self.rate_limit_headers[header] = value


def describe(response: httpx.Response | None, path: str) -> str:
    """One-line evidence string for a single request."""
    if response is None:
        return f"{path} -> no response (transport error)"
    note = ""
    if response.status_code == 200:
        payload = safe_json(response)
        if isinstance(payload, dict):
            items = payload.get("value")
            if isinstance(items, list):
                note = f", {len(items)} item(s) in `value`"
            elif payload:
                note = f", keys: {', '.join(list(payload)[:6])}"
    return f"{path} -> HTTP {response.status_code}{note}"


def safe_json(response: httpx.Response) -> Any:
    try:
        return response.json()
    except (ValueError, json.JSONDecodeError):
        return None


def items_of(response: httpx.Response | None) -> list[dict[str, Any]]:
    """Pull the collection out of an OData-style response body."""
    if response is None or response.status_code != 200:
        return []
    payload = safe_json(response)
    if isinstance(payload, dict):
        value = payload.get("value")
        if isinstance(value, list):
            return [item for item in value if isinstance(item, dict)]
        return [payload]
    if isinstance(payload, list):
        return [item for item in payload if isinstance(item, dict)]
    return []


def first_present(item: dict[str, Any], *names: str) -> Any:
    """Case-insensitive lookup across candidate field names."""
    lowered = {k.lower(): v for k, v in item.items()}
    for name in names:
        if name.lower() in lowered:
            return lowered[name.lower()]
    return None


# ---------------------------------------------------------------------------
# Probes
# ---------------------------------------------------------------------------


def probe_auth(client: KarbonProbeClient) -> tuple[ProbeResult, bool]:
    """Work out which header arrangement Karbon accepts. Everything else depends on it.

    Karbon issues an Application ID and an Access Key. Its documentation is inconsistent
    about which one goes in `Authorization: Bearer` and which in the `AccessKey` header,
    so we try both rather than guess and spend an afternoon reading 401s.
    """
    result = ProbeResult(
        key="auth",
        question="Which credential arrangement authenticates against the Karbon API?",
        consequence="Nothing else can be probed until this passes.",
    )

    reached_the_api = False

    for mode in (APP_ID_AS_BEARER, ACCESS_KEY_AS_BEARER):
        description = (
            "Application ID as Bearer, Access Key as AccessKey"
            if mode == APP_ID_AS_BEARER
            else "Access Key as Bearer, Application ID as AccessKey"
        )
        response = client.get_with_headers("Users", client.headers_for(mode), **{"$top": 1})
        result.add(f"[{description}] {describe(response, 'Users?$top=1')}")

        # Any HTTP response at all — including a 401 — means the request arrived and
        # Karbon answered. No response means it never got there, which is a different
        # problem with a different fix.
        reached_the_api = reached_the_api or response is not None

        if response is not None and response.status_code == 200:
            client.use_header_mode(mode)
            result.status = SUPPORTED
            result.detail = (
                f"Authenticated with {description}. "
                f"Set KARBON_HEADER_MODE={mode} to skip this negotiation at runtime."
            )
            return result, True

    result.status = UNSUPPORTED
    if not reached_the_api:
        # Never blame the credentials for a network failure. Nothing was authenticated
        # because nothing was asked — a corporate proxy, an egress policy or a firewall
        # refusing the connection produces exactly this, and sending somebody to re-check
        # keys that are perfectly good is the least helpful thing this script could do.
        result.detail = (
            f"Could not reach {client.base_url} at all — every attempt failed before "
            "Karbon could answer, so this says nothing about whether the credentials are "
            "right. Check outbound network access to the Karbon API from this machine "
            "(proxy, firewall or egress policy), then run the probe again. The transport "
            "errors above name the underlying failure."
        )
    else:
        result.detail = (
            "Karbon answered but refused both arrangements. Check that "
            "KARBON_APPLICATION_ID and KARBON_ACCESS_KEY are both correct and that API "
            "access is enabled for this tenant. The Application ID comes from registering "
            "an application in the Karbon developer portal; the Access Key from "
            "Settings > Connected Apps > Manage."
        )
    return result, False


def probe_metadata(client: KarbonProbeClient) -> tuple[ProbeResult, list[str]]:
    """Karbon v3 is OData-shaped; $metadata is the authoritative capability list.

    If this returns a document, it tells us definitively which entity sets, actions
    and functions the tenant exposes — which beats guessing endpoint paths.
    """
    result = ProbeResult(
        key="metadata",
        question="Does the tenant expose an OData $metadata / service document?",
        consequence=(
            "If present, this is the authoritative list of every endpoint available — "
            "use it to resolve any capability this probe reports as unclear."
        ),
    )
    entity_names: list[str] = []

    for path in ("$metadata", ""):
        response = client.get(path)
        result.add(describe(response, path or "/ (service root)"))
        if response is None or response.status_code != 200:
            continue

        body = response.text
        # XML EDMX form.
        names = re.findall(r'<EntitySet\s+Name="([^"]+)"', body)
        names += re.findall(r'<(?:Action|Function)\s+Name="([^"]+)"', body)
        # JSON service-document form.
        if not names:
            payload = safe_json(response)
            if isinstance(payload, dict):
                for entry in payload.get("value", []) or []:
                    if isinstance(entry, dict) and entry.get("name"):
                        names.append(str(entry["name"]))

        if names:
            entity_names = sorted(set(names))
            result.status = SUPPORTED
            result.detail = f"Discovered {len(entity_names)} named entity sets/operations."
            preview = ", ".join(entity_names[:25])
            result.add(f"names: {preview}{' …' if len(entity_names) > 25 else ''}")
            return result, entity_names

    if result.status == UNKNOWN:
        result.status = UNSUPPORTED
        result.detail = (
            "No metadata or service document returned. Endpoint discovery falls back "
            "to probing candidate paths (below)."
        )
    return result, entity_names


def probe_work_items(
    client: KarbonProbeClient, patterns: list[str]
) -> tuple[ProbeResult, dict[str, Any] | None]:
    """Read work items and check the flexible name matching from spec item 4."""
    result = ProbeResult(
        key="work_items",
        question="Can we list Work items and match them by the configured name patterns?",
        consequence="This is how in-scope engagements are discovered.",
    )
    response = client.get("WorkItems", **{"$top": 200})
    result.add(describe(response, "WorkItems?$top=200"))
    work_items = items_of(response)

    if not work_items:
        result.status = UNSUPPORTED if response is not None else ERROR
        result.detail = "Could not list work items — see evidence."
        return result, None

    result.status = SUPPORTED
    lowered_patterns = [p.lower() for p in patterns]
    matches: list[dict[str, Any]] = []
    for item in work_items:
        title = str(first_present(item, "Title", "Name", "WorkTitle") or "")
        if any(pattern in title.lower() for pattern in lowered_patterns):
            matches.append(item)

    result.detail = (
        f"Listed {len(work_items)} work item(s); {len(matches)} matched the configured "
        f"bookkeeping name patterns."
    )
    result.add(f"patterns tried: {', '.join(patterns)}")
    for item in matches[:5]:
        title = first_present(item, "Title", "Name", "WorkTitle")
        key = first_present(item, "WorkItemKey", "Key", "Id")
        result.add(f"match: {title!r} (key={key})")
    if work_items and not matches:
        sample = [str(first_present(i, "Title", "Name", "WorkTitle")) for i in work_items[:5]]
        result.status = UNKNOWN
        result.detail += (
            " No matches — the patterns may need adjusting for this tenant's naming."
        )
        result.add(f"sample titles present: {sample}")

    # Record which field names this tenant actually uses; Phase 2 needs them.
    result.add(f"work item fields: {', '.join(sorted(work_items[0])[:20])}")
    return result, (matches[0] if matches else work_items[0])


def probe_documents(
    client: KarbonProbeClient, work_item: dict[str, Any] | None
) -> ProbeResult:
    """Can we enumerate documents on a work item, and is there a timestamp to poll on?"""
    result = ProbeResult(
        key="documents_read",
        question="Can we enumerate documents attached to a Work item?",
        consequence=(
            "Required to detect what the client has uploaded. A per-document modified "
            "timestamp also makes polling viable if webhooks turn out not to cover uploads."
        ),
    )
    if not work_item:
        result.status = SKIPPED
        result.detail = "No work item available to inspect."
        return result

    key = first_present(work_item, "WorkItemKey", "Key", "Id")
    if not key:
        result.status = SKIPPED
        result.detail = "Work item has no recognisable key field."
        return result

    candidates = [
        f"WorkItems/{key}/Documents",
        f"WorkItems/{key}/Attachments",
        f"Documents?$filter=WorkItemKey eq '{key}'",
        "Documents?$top=5",
        "DocumentUploads?$top=5",
    ]
    for path in candidates:
        response = client.get(path)
        result.add(describe(response, path))
        if response is not None and response.status_code == 200:
            docs = items_of(response)
            result.status = SUPPORTED
            result.detail = f"Documents readable via `{path}` ({len(docs)} returned)."
            if docs:
                fields = sorted(docs[0])
                result.add(f"document fields: {', '.join(fields[:20])}")
                stamp = first_present(
                    docs[0], "ModifiedDate", "LastModified", "UpdatedAt", "CreatedDate"
                )
                if stamp:
                    result.add(f"timestamp field present (e.g. {stamp!r}) — polling is viable")
                else:
                    result.add("NO timestamp field found — polling would need a full diff")
            return result

    result.status = UNSUPPORTED
    result.detail = "No candidate document endpoint responded successfully."
    return result


def probe_webhooks(client: KarbonProbeClient, entity_names: Iterable[str]) -> ProbeResult:
    """The critical unknown: does Karbon fire a webhook on document upload?"""
    result = ProbeResult(
        key="webhook_document_events",
        question="Does Karbon offer a webhook event for document/attachment uploads?",
        consequence=(
            "If NO, the spec's 'detect when documents are uploaded' trigger must be "
            "implemented as a polling loop in the Celery worker instead of a subscription. "
            "This decides the worker's whole design — resolve it before Phase 2."
        ),
    )
    doc_words = ("document", "attachment", "file", "upload")

    named = [n for n in entity_names if any(w in n.lower() for w in ("webhook", "subscription"))]
    if named:
        result.add(f"metadata names webhook-related sets: {', '.join(named)}")

    endpoint_found = False
    for path in ("WebhookSubscriptions", "Webhooks", "Subscriptions", "EventSubscriptions"):
        response = client.get(path)
        result.add(describe(response, path))
        if response is None or response.status_code != 200:
            continue
        endpoint_found = True
        body = response.text.lower()
        hits = sorted({w for w in doc_words if w in body})
        subs = items_of(response)
        result.add(f"`{path}` readable, {len(subs)} existing subscription(s)")
        for sub in subs[:5]:
            result.add(f"  existing: {json.dumps(sub, default=str)[:200]}")
        if hits:
            result.status = SUPPORTED
            result.detail = (
                f"`{path}` mentions document-related event term(s): {', '.join(hits)}. "
                "Confirm the exact event name before relying on it."
            )
            return result

    if endpoint_found:
        result.status = UNKNOWN
        result.detail = (
            "A webhook endpoint exists but nothing in its response referenced documents "
            "or attachments. Karbon's published event list covers notes, contacts, "
            "organizations, client groups, work items, users and invoices — none of which "
            "is a document upload. Treat polling as the default and confirm with Karbon "
            "support before designing around a document webhook."
        )
    else:
        result.status = UNSUPPORTED
        result.detail = (
            "No webhook management endpoint responded. Either subscriptions are configured "
            "outside the API (admin console / Zapier) or they are unavailable to this "
            "tenant. Plan for polling."
        )
    return result


def probe_client_email(client: KarbonProbeClient, entity_names: Iterable[str]) -> ProbeResult:
    """The other critical unknown: can the API send an email to a client?"""
    result = ProbeResult(
        key="client_email",
        question="Can the API send an email to a client contact through Karbon?",
        consequence=(
            "Spec item 7 requires missing-information emails to go out through Karbon, and "
            "item 13 forbids external email services. If this is unsupported, those two "
            "requirements conflict and the firm has to choose: post a Karbon Note and rely "
            "on Karbon's own notification behaviour, or permit an external mail provider."
        ),
    )
    named = [
        n for n in entity_names if any(w in n.lower() for w in ("email", "mail", "message"))
    ]
    if named:
        result.add(f"metadata names mail-related sets/actions: {', '.join(named)}")
        result.status = UNKNOWN
        result.detail = (
            "Mail-related names appear in the service metadata — inspect them directly "
            "before concluding either way."
        )

    for path in ("Emails", "Messages", "Notes"):
        response = client.get(path, **{"$top": 1})
        result.add(describe(response, f"{path}?$top=1"))

    if result.status == UNKNOWN and named:
        return result

    # Notes exist and are readable, but a Note is a timeline entry, not an outbound email.
    result.status = UNSUPPORTED
    result.detail = (
        "No send-email capability found. `Notes` is readable and can record a message on "
        "the client timeline, but creating a Note is not the same as sending the client an "
        "email. Escalate this to the firm as a design decision — do not silently substitute "
        "a Note for the email the spec describes."
    )
    return result


def probe_internal_tasks(client: KarbonProbeClient, entity_names: Iterable[str]) -> ProbeResult:
    """Can we raise an internal flag to the team through Karbon (spec item 9)?"""
    result = ProbeResult(
        key="internal_tasks",
        question="Can the API create an internal task or notification for a team member?",
        consequence=(
            "Internal flags must reach the team. If Karbon cannot receive them, the "
            "dashboard flag queue becomes the only channel and needs its own notification."
        ),
    )
    named = [
        n
        for n in entity_names
        if any(w in n.lower() for w in ("task", "todo", "checklist", "notification"))
    ]
    if named:
        result.add(f"metadata names task-related sets: {', '.join(named)}")

    for path in ("Tasks", "WorkItemTasks", "ToDos", "Checklists", "Notes"):
        response = client.get(path, **{"$top": 1})
        result.add(describe(response, f"{path}?$top=1"))
        if response is not None and response.status_code == 200:
            result.status = SUPPORTED
            result.detail = (
                f"`{path}` is readable — a write test is still needed to confirm creation. "
                "At minimum, a Note on the work item can carry an internal flag."
            )
            return result

    result.status = UNKNOWN
    result.detail = "No task-like endpoint responded; fall back to the dashboard flag queue."
    return result


def probe_contact_email(
    client: KarbonProbeClient, work_item: dict[str, Any] | None
) -> ProbeResult:
    """Resolve a work item to a client contact and an email address (spec item 7)."""
    result = ProbeResult(
        key="contact_resolution",
        question="Can a Work item be resolved to a client contact with an email address?",
        consequence="Determines whether the configurable recipient selector has data to work with.",
    )
    if not work_item:
        result.status = SKIPPED
        result.detail = "No work item available."
        return result

    client_key = first_present(
        work_item, "ClientKey", "ClientId", "ContactKey", "OrganizationKey"
    )
    client_type = str(first_present(work_item, "ClientType", "ContactType") or "").lower()
    result.add(f"work item client reference: key={client_key!r} type={client_type!r}")

    if not client_key:
        result.status = UNKNOWN
        result.detail = "Work item exposes no client reference field."
        return result

    paths = [f"Contacts/{client_key}", f"Organizations/{client_key}"]
    if "organi" in client_type:
        paths.reverse()

    for path in paths:
        response = client.get(path)
        result.add(describe(response, path))
        if response is None or response.status_code != 200:
            continue
        payload = safe_json(response) or {}
        blob = json.dumps(payload, default=str)
        emails = sorted(set(re.findall(r"[\w.+-]+@[\w-]+\.[\w.]+", blob)))
        if emails:
            result.status = SUPPORTED
            result.detail = f"Resolved via `{path}` with {len(emails)} email address(es)."
            local, _, domain = emails[0].partition("@")
            result.add(f"first address (masked): {local[:2]}***@{domain}")
        else:
            result.status = UNKNOWN
            result.detail = f"Resolved via `{path}` but found no email address on the record."
        return result

    result.status = UNSUPPORTED
    result.detail = "Could not resolve the work item's client to a contact record."
    return result


def probe_upload(
    client: KarbonProbeClient, work_item_id: str | None, allow_write: bool
) -> ProbeResult:
    """Upload a small test file. Gated — this is the only probe that writes."""
    result = ProbeResult(
        key="document_upload",
        question="Can we upload a document and link it to a Work item?",
        consequence="This is how the completed bookkeeping package is returned. Non-negotiable.",
    )
    if not allow_write or not work_item_id:
        result.status = SKIPPED
        result.detail = (
            "Write test skipped (default). Re-run with --allow-write --work-item-id <KEY> "
            "against a work item you are willing to have a test file attached to."
        )
        return result

    payload = b"Client Bookkeeping Automation - capability probe test file. Safe to delete.\n"
    filename = f"probe-test-{datetime.now(UTC):%Y%m%dT%H%M%SZ}.txt"

    attempts = [
        (
            f"WorkItems/{work_item_id}/Documents",
            {"files": {"file": (filename, payload, "text/plain")}},
        ),
        (
            "Documents",
            {
                "json": {
                    "WorkItemKey": work_item_id,
                    "FileName": filename,
                    "ContentType": "text/plain",
                    "Body": payload.decode(),
                }
            },
        ),
        (
            "DocumentUploads",
            {"files": {"file": (filename, payload, "text/plain")}},
        ),
    ]
    for path, kwargs in attempts:
        response = client.post(path, **kwargs)
        result.add(describe(response, f"POST {path}"))
        if response is not None and response.status_code in (200, 201, 202, 204):
            result.status = SUPPORTED
            result.detail = (
                f"Uploaded `{filename}` via `{path}` (HTTP {response.status_code}). "
                "Delete the test file from Karbon when you are done."
            )
            return result

    result.status = UNSUPPORTED
    result.detail = "No upload attempt succeeded — see evidence for each response."
    return result


def probe_rate_limits(client: KarbonProbeClient) -> ProbeResult:
    result = ProbeResult(
        key="rate_limits",
        question="What rate limiting does the API advertise?",
        consequence="Sets the polling interval and the worker's concurrency ceiling.",
    )
    if client.rate_limit_headers:
        result.status = SUPPORTED
        result.detail = "Rate limit headers observed."
        for header, value in sorted(client.rate_limit_headers.items()):
            result.add(f"{header}: {value}")
    else:
        result.status = UNKNOWN
        result.detail = (
            "No rate limit headers seen across the probe's requests. Assume conservative "
            "limits and add backoff to the Karbon client regardless."
        )
    return result


# ---------------------------------------------------------------------------
# Reporting
# ---------------------------------------------------------------------------


def render_console(results: list[ProbeResult]) -> str:
    lines = ["", "Karbon API capability probe", "=" * 60, ""]
    for res in results:
        lines.append(f"[{_STATUS_MARK[res.status].upper():>7}]  {res.question}")
        if res.detail:
            lines.append(f"           {res.detail}")
        for item in res.evidence:
            lines.append(f"             - {item}")
        lines.append("")
    return redact("\n".join(lines))


def render_markdown(results: list[ProbeResult]) -> str:
    stamp = datetime.now(UTC).strftime("%Y-%m-%d %H:%M UTC")
    out = [
        "# Karbon capability matrix",
        "",
        "> Generated by `scripts/karbon_probe.py`. Regenerate after any Karbon API change:",
        "> `python scripts/karbon_probe.py --markdown > docs/karbon-capabilities.md`",
        "",
        f"**Probed:** {stamp}",
        "",
        "## Summary",
        "",
        "| Capability | Result | Notes |",
        "|---|---|---|",
    ]
    for res in results:
        detail = res.detail.replace("\n", " ").replace("|", "\\|")
        out.append(f"| {res.question} | **{_STATUS_MARK[res.status]}** | {detail} |")

    out += ["", "## Detail", ""]
    for res in results:
        out += [f"### {res.question}", "", f"**Result:** {_STATUS_MARK[res.status]}", ""]
        if res.detail:
            out += [res.detail, ""]
        if res.consequence:
            out += [f"**Why it matters:** {res.consequence}", ""]
        if res.evidence:
            out += ["<details><summary>Evidence</summary>", "", "```"]
            out += res.evidence
            out += ["```", "", "</details>", ""]

    unresolved = [r for r in results if r.status in (UNKNOWN, UNSUPPORTED)]
    out += ["## Open decisions", ""]
    if unresolved:
        for res in unresolved:
            out.append(f"- **{res.question}** — {_STATUS_MARK[res.status]}. {res.consequence}")
    else:
        out.append("- None. Every probed capability resolved as supported.")
    out.append("")
    return redact("\n".join(out))


# ---------------------------------------------------------------------------
# Entry point
# ---------------------------------------------------------------------------


def main() -> int:
    parser = argparse.ArgumentParser(description="Probe the Karbon API for the capabilities "
                                                 "this application depends on.")
    parser.add_argument("--markdown", action="store_true", help="emit the docs capability matrix")
    parser.add_argument("--json", action="store_true", help="emit machine-readable results")
    parser.add_argument(
        "--allow-write",
        action="store_true",
        help="permit the upload test (writes a small file to Karbon)",
    )
    parser.add_argument(
        "--work-item-id",
        help="work item key to use as the upload target; required with --allow-write",
    )
    args = parser.parse_args()

    load_dotenv(Path(__file__).resolve().parent.parent / ".env")

    # KARBON_BEARER_TOKEN is the pre-rename name, still accepted so an existing .env works.
    application_id = (
        os.environ.get("KARBON_APPLICATION_ID", "") or os.environ.get("KARBON_BEARER_TOKEN", "")
    ).strip()
    access_key = os.environ.get("KARBON_ACCESS_KEY", "").strip()
    base_url = os.environ.get("KARBON_BASE_URL", DEFAULT_BASE_URL).strip()

    if not application_id or not access_key:
        print(
            "KARBON_APPLICATION_ID and KARBON_ACCESS_KEY must both be set.\n"
            "Copy .env.example to .env and fill them in, or export them in your shell.\n"
            "\n"
            "  Application ID  register an application in the Karbon developer portal\n"
            "  Access Key      Karbon > Settings > Connected Apps > Manage\n"
            "\n"
            "The probe works out which one belongs in which header for you.",
            file=sys.stderr,
        )
        return 2

    if args.allow_write and not args.work_item_id:
        print("--allow-write requires --work-item-id <KEY>.", file=sys.stderr)
        return 2

    patterns = [
        p.strip()
        for p in os.environ.get(
            "KARBON_WORK_ITEM_PATTERNS", ",".join(DEFAULT_WORK_ITEM_PATTERNS)
        ).split(",")
        if p.strip()
    ]

    client = KarbonProbeClient(base_url, application_id, access_key)
    results: list[ProbeResult] = []
    try:
        auth_result, authenticated = probe_auth(client)
        results.append(auth_result)
        if not authenticated:
            print(render_console(results))
            return 1

        metadata_result, entity_names = probe_metadata(client)
        results.append(metadata_result)

        work_item_result, work_item = probe_work_items(client, patterns)
        results.append(work_item_result)

        results.append(probe_documents(client, work_item))
        results.append(probe_webhooks(client, entity_names))
        results.append(probe_contact_email(client, work_item))
        results.append(probe_client_email(client, entity_names))
        results.append(probe_internal_tasks(client, entity_names))
        results.append(probe_upload(client, args.work_item_id, args.allow_write))
        results.append(probe_rate_limits(client))
    finally:
        client.close()

    if args.json:
        print(json.dumps([r.as_dict() for r in results], indent=2))
    elif args.markdown:
        print(render_markdown(results))
    else:
        print(render_console(results))

    blocking = [r for r in results if r.status in (UNSUPPORTED, ERROR)]
    return 1 if blocking else 0


if __name__ == "__main__":
    raise SystemExit(main())
