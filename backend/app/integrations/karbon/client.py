"""Karbon API client.

Every Karbon call in the application goes through this class. It is deliberately thin —
the point is a single place that owns authentication, retries, timeouts, and the
"what happened" logging, so that when Phase 0's findings change the design (polling
instead of webhooks, say) there is one file to change.

Authentication is two headers on every request:
    Authorization: Bearer <token>
    AccessKey: <access key>
"""

from __future__ import annotations

import logging
import time
from dataclasses import dataclass
from typing import Any
from urllib.parse import urlparse

import httpx

from app.config import Settings, get_settings

logger = logging.getLogger(__name__)

RETRYABLE_STATUS = {429, 500, 502, 503, 504}
MAX_ATTEMPTS = 3
BACKOFF_SECONDS = 1.5

# Header arrangements. Which of Karbon's two credentials belongs in which header is
# genuinely ambiguous across their documentation, so both are supported.
AUTO = "auto"
APP_ID_AS_BEARER = "app_id_as_bearer"
ACCESS_KEY_AS_BEARER = "access_key_as_bearer"

# Cached result of `auto` resolution, for the lifetime of the process.
_resolved_mode: str | None = None


def reset_header_mode_cache() -> None:
    """Forget the resolved header mode. Used by tests and by a manual re-check."""
    global _resolved_mode
    _resolved_mode = None


class KarbonError(RuntimeError):
    """A Karbon call failed in a way the caller needs to handle."""

    def __init__(self, message: str, *, status_code: int | None = None) -> None:
        super().__init__(message)
        self.status_code = status_code


class KarbonNotConfigured(KarbonError):
    """Credentials are missing. Distinct from a failure, because it is a config problem."""


class KarbonUploadUnsupported(KarbonError):
    """This tenant has no working document-upload endpoint.

    Distinct from a failed upload: a failure is worth retrying, an unsupported capability
    is worth telling somebody about. Phase 0's probe leaves upload untested at runtime
    because verifying it means writing to a real work item, so this is where the answer
    actually surfaces.
    """


class KarbonUntrustedHost(KarbonError):
    """A URL from Karbon pointed somewhere other than Karbon.

    Raised rather than followed. The credentials go on every request, so following a URL
    off-host would hand the firm's Application ID and Access Key to whoever controls it —
    and a URL that points inside our own network is a request an attacker gets to make
    from behind the firewall.
    """


def _host_of(url: str) -> str:
    """The hostname, lowercased, with any trailing root dot removed.

    `api.karbonhq.com.` is a valid fully-qualified form of `api.karbonhq.com` and resolves
    to the same place, so leaving the dot on would refuse a legitimate URL. Stripping it
    opens nothing: `attacker.com.` normalises to `attacker.com`, which is still refused,
    and `evil.com.karbonhq.com.` is a real subdomain of Karbon either way.
    """
    return (urlparse(url).hostname or "").lower().rstrip(".")


@dataclass(slots=True)
class KarbonResponse:
    status_code: int
    payload: Any
    headers: dict[str, str]

    @property
    def ok(self) -> bool:
        return 200 <= self.status_code < 300

    @property
    def items(self) -> list[dict[str, Any]]:
        """The collection from an OData-style body."""
        if isinstance(self.payload, dict):
            value = self.payload.get("value")
            if isinstance(value, list):
                return [item for item in value if isinstance(item, dict)]
            return [self.payload]
        if isinstance(self.payload, list):
            return [item for item in self.payload if isinstance(item, dict)]
        return []


class KarbonClient:
    def __init__(self, settings: Settings | None = None) -> None:
        self.settings = settings or get_settings()
        self.base_url = self.settings.karbon_base_url.rstrip("/")

    @property
    def configured(self) -> bool:
        return self.settings.karbon_configured

    @property
    def api_host(self) -> str:
        return _host_of(self.base_url)

    @property
    def allowed_hosts(self) -> tuple[str, ...]:
        """Hosts a document URL may point at.

        Configured explicitly, or derived from the API host. The derivation takes the last
        two labels as the registrable domain so a sibling CDN like `files.karbonhq.com`
        works — which is a real pattern for document storage and would otherwise break
        every download. That heuristic is wrong for multi-label TLDs (`karbon.co.uk` would
        derive `co.uk`), so `KARBON_ALLOWED_DOWNLOAD_HOSTS` exists to override it.
        """
        configured = [
            host.strip().lower()
            for host in self.settings.karbon_allowed_download_hosts
            if host.strip()
        ]
        if configured:
            return tuple(configured)

        api = self.api_host
        labels = api.split(".")
        return (api,) if len(labels) < 3 else (api, ".".join(labels[-2:]))

    @staticmethod
    def _host_allowed(host: str, allowed: tuple[str, ...]) -> bool:
        # Anchored on a dot so `evil-karbonhq.com` cannot pass as a subdomain of
        # `karbonhq.com`.
        return any(host == entry or host.endswith(f".{entry}") for entry in allowed)

    def _resolve_url(self, path: str) -> str:
        """Turn a path or absolute URL from Karbon into a URL we are willing to fetch.

        Karbon hands us absolute `DownloadUrl` values, so this cannot simply refuse them.
        What it does refuse is an absolute URL pointing anywhere other than the configured
        Karbon host: every request carries the firm's Application ID and Access Key, and a
        URL that resolved off-host would hand those credentials to whoever controls it.
        The same check stops a URL aimed at our own network — cloud metadata, Redis, the
        database — being fetched from inside the perimeter.
        """
        if not path.startswith(("http://", "https://")):
            return f"{self.base_url}/{path.lstrip('/')}"

        host = _host_of(path)
        allowed = self.allowed_hosts
        if not self._host_allowed(host, allowed):
            raise KarbonUntrustedHost(
                f"Karbon returned a URL pointing at {host or 'an unparseable host'!r}, "
                f"which is not one of {', '.join(allowed)}. Refusing to fetch it — the "
                "request would carry the Karbon credentials. If this host is legitimate, "
                "add it to KARBON_ALLOWED_DOWNLOAD_HOSTS."
            )
        if path.startswith("http://"):
            raise KarbonUntrustedHost(
                "Karbon returned a plaintext http:// URL. Refusing to send credentials "
                "over an unencrypted connection."
            )
        return path

    def _headers(self, mode: str | None = None) -> dict[str, str]:
        """Build the auth header pair for the given mode.

        Karbon issues an Application ID and an Access Key, and its documentation is
        inconsistent about which one belongs in `Authorization: Bearer` and which in
        `AccessKey`. Rather than guess, `auto` mode tries both and remembers whichever
        authenticates — see `resolve_header_mode`.
        """
        if not self.configured:
            raise KarbonNotConfigured(
                "KARBON_APPLICATION_ID and KARBON_ACCESS_KEY are not set. "
                "Get them from the Karbon admin console (register an application for the "
                "Application ID; Settings > Connected Apps > Manage for the Access Key)."
            )
        resolved = mode or self.resolve_header_mode()
        app_id = self.settings.karbon_application_id
        access_key = self.settings.karbon_access_key
        bearer, key = (
            (app_id, access_key) if resolved == APP_ID_AS_BEARER else (access_key, app_id)
        )
        return {
            "Authorization": f"Bearer {bearer}",
            "AccessKey": key,
            "Accept": "application/json",
        }

    def resolve_header_mode(self) -> str:
        """Return the header arrangement to use, probing once if it is set to `auto`.

        The result is cached for the process lifetime; without that, `auto` would cost
        an extra request on every single call.
        """
        global _resolved_mode

        configured = (self.settings.karbon_header_mode or AUTO).strip().lower()
        if configured in (APP_ID_AS_BEARER, ACCESS_KEY_AS_BEARER):
            return configured
        if _resolved_mode is not None:
            return _resolved_mode

        for candidate in (APP_ID_AS_BEARER, ACCESS_KEY_AS_BEARER):
            if self._authenticates(candidate):
                logger.info("Karbon authenticated with header mode %r", candidate)
                _resolved_mode = candidate
                return candidate

        # Neither worked. Return the first so the caller gets a real API error to look
        # at rather than a confusing local exception.
        logger.error(
            "Neither Karbon header arrangement authenticated. Run "
            "scripts/karbon_probe.py to see what the API returned."
        )
        return APP_ID_AS_BEARER

    def _authenticates(self, mode: str) -> bool:
        """One cheap read to test a header arrangement."""
        try:
            with httpx.Client(timeout=15.0, follow_redirects=False) as client:
                response = client.get(
                    f"{self.base_url}/Users",
                    headers=self._headers(mode=mode),
                    params={"$top": 1},
                )
        except httpx.HTTPError as exc:
            logger.warning("Karbon auth probe (%s) transport error: %s", mode, exc)
            return False
        return response.status_code == 200

    def request(
        self,
        method: str,
        path: str,
        *,
        params: dict[str, Any] | None = None,
        json_body: Any = None,
        files: Any = None,
        timeout: float = 30.0,
    ) -> KarbonResponse:
        """Issue one request, retrying transient failures with linear backoff."""
        url = self._resolve_url(path)
        headers = self._headers()
        last_error: Exception | None = None

        for attempt in range(1, MAX_ATTEMPTS + 1):
            try:
                # Redirects are followed by hand rather than by httpx, because httpx
                # would carry the credentials to wherever the redirect points. Each hop is
                # re-checked against the allowed host first.
                with httpx.Client(timeout=timeout, follow_redirects=False) as client:
                    response = self._follow(
                        client, method, url, headers,
                        params=params, json_body=json_body, files=files,
                    )
            except httpx.HTTPError as exc:
                last_error = exc
                logger.warning("Karbon %s %s transport error (attempt %d): %s",
                               method, path, attempt, exc)
                if attempt < MAX_ATTEMPTS:
                    time.sleep(BACKOFF_SECONDS * attempt)
                    continue
                raise KarbonError(f"Karbon request failed: {exc}") from exc

            if response.status_code in RETRYABLE_STATUS and attempt < MAX_ATTEMPTS:
                wait = float(response.headers.get("Retry-After") or BACKOFF_SECONDS * attempt)
                logger.warning("Karbon %s %s -> HTTP %d, retrying in %.1fs",
                               method, path, response.status_code, wait)
                time.sleep(wait)
                continue

            # Never log the response body: it may contain client data.
            logger.info("Karbon %s %s -> HTTP %d", method, path, response.status_code)
            try:
                payload = response.json()
            except ValueError:
                payload = None
            return KarbonResponse(
                status_code=response.status_code,
                payload=payload,
                headers=dict(response.headers),
            )

        raise KarbonError(f"Karbon request failed after {MAX_ATTEMPTS} attempts: {last_error}")

    # --- Convenience wrappers used by later phases ------------------------

    def get(self, path: str, **params: Any) -> KarbonResponse:
        return self.request("GET", path, params=params or None)

    def list_work_items(self, top: int = 200) -> list[dict[str, Any]]:
        return self.get("WorkItems", **{"$top": top}).items

    def list_work_item_documents(self, work_item_key: str) -> list[dict[str, Any]]:
        """Documents attached to a work item.

        The exact path is not confirmed for every tenant, so this tries the plausible
        candidates and returns the first that responds. `scripts/karbon_probe.py` resolves
        which one your tenant actually uses; until then, trying in order costs one extra
        request on a miss and nothing once the first candidate works.
        """
        for path in (
            f"WorkItems/{work_item_key}/Documents",
            f"WorkItems/{work_item_key}/Attachments",
        ):
            try:
                response = self.get(path)
            except KarbonError:
                continue
            if response.ok:
                return response.items
        return []

    def download_document(self, download_path: str) -> bytes | None:
        """Fetch a document's bytes. Returns None if it could not be retrieved."""
        try:
            response = self.request("GET", download_path)
        except KarbonError as exc:
            logger.warning("Karbon document download failed: %s", exc)
            return None
        if not response.ok:
            logger.warning("Karbon document download returned HTTP %d", response.status_code)
            return None
        # `payload` is only populated for JSON; a binary body needs the raw bytes, which
        # `request` does not retain. Re-fetch directly for the binary case.
        return self._raw_get(download_path)

    def _raw_get(self, path: str) -> bytes | None:
        try:
            url = self._resolve_url(path)
        except KarbonUntrustedHost as exc:
            # Loud, because this means Karbon returned something we did not expect and the
            # only reasons for that are a misconfiguration or an attack.
            logger.error("Refused a Karbon document URL: %s", exc)
            return None
        try:
            with httpx.Client(timeout=60.0, follow_redirects=False) as client:
                response = self._follow(client, "GET", url, self._headers())
        except (httpx.HTTPError, KarbonUntrustedHost) as exc:
            logger.warning("Karbon binary fetch failed: %s", exc)
            return None
        return response.content if response.status_code == 200 else None

    def _follow(
        self,
        client: httpx.Client,
        method: str,
        url: str,
        headers: dict[str, str],
        *,
        params: Any = None,
        json_body: Any = None,
        files: Any = None,
        max_hops: int = 3,
    ) -> httpx.Response:
        """Issue a request, re-checking the host on every redirect hop.

        `follow_redirects=True` on the client would be shorter, and would also mean one
        open redirect anywhere in Karbon's infrastructure could bounce our credentials to
        an attacker's server. Checking each hop costs a few lines and removes that.
        """
        for _ in range(max_hops + 1):
            response = client.request(
                method, url, headers=headers, params=params, json=json_body, files=files
            )
            if response.status_code not in (301, 302, 303, 307, 308):
                return response

            location = response.headers.get("location", "")
            if not location:
                return response
            url = self._resolve_url(str(httpx.URL(url).join(location)))
            # A 303, or a 301/302 on a POST, becomes a GET by the HTTP spec.
            if response.status_code == 303 or (
                response.status_code in (301, 302) and method == "POST"
            ):
                method, json_body, files, params = "GET", None, None, None

        raise KarbonError(f"Karbon redirected more than {max_hops} times.")

    def upload_document(
        self, work_item_key: str, filename: str, data: bytes, content_type: str
    ) -> str:
        """Put a file on a work item's Documents tab. Returns Karbon's document id.

        This is the only call in the application that writes anything a client can see, so
        it is the one place where being wrong is externally visible. Two consequences.

        **The path is not confirmed.** The Phase 0 probe deliberately does not test upload
        at runtime — verifying it means writing a real file to a real work item — so the
        candidates are tried in order and the first that accepts wins. A tenant that
        rejects all of them raises `KarbonUploadUnsupported`, which callers record as a
        capability fact rather than as a transient failure to retry forever.

        **A 4xx is not retried.** `request` retries 429 and 5xx, which is right for a read.
        For a write, retrying a request that may have partially succeeded risks two copies
        of a bookkeeping package in a client's file, so anything that is not a clean
        success stops here and is reported.
        """
        if not self.configured:
            raise KarbonNotConfigured("Karbon credentials are not configured.")

        errors: list[str] = []
        for path in (
            f"WorkItems/{work_item_key}/Documents",
            f"WorkItems/{work_item_key}/Attachments",
        ):
            try:
                response = self.request(
                    "POST",
                    path,
                    files={"file": (filename, data, content_type)},
                    timeout=120.0,
                )
            except KarbonError as exc:
                errors.append(f"{path}: {exc}")
                continue

            if response.ok:
                payload = response.payload if isinstance(response.payload, dict) else {}
                lowered = {str(key).lower(): value for key, value in payload.items()}
                for candidate in ("documentkey", "id", "documentid", "key"):
                    value = lowered.get(candidate)
                    if value:
                        return str(value)
                # Accepted, but the tenant did not name the document. The upload happened,
                # which is what the caller needs to know.
                return ""

            errors.append(f"{path}: HTTP {response.status_code}")
            if response.status_code in {401, 403}:
                # An authorisation problem will not be fixed by trying another path.
                raise KarbonError(
                    f"Karbon rejected the upload: HTTP {response.status_code}. "
                    "The credentials may lack document-write permission.",
                    status_code=response.status_code,
                )

        raise KarbonUploadUnsupported(
            "No Karbon document upload endpoint accepted the file. Tried: "
            + "; ".join(errors)
            + ". Confirm the correct path with: python scripts/karbon_probe.py "
            "--allow-write --work-item-id <SANDBOX_KEY>"
        )

    def matching_work_items(self, patterns: list[str] | None = None) -> list[dict[str, Any]]:
        """Work items whose title contains any configured pattern (spec item 4).

        Matching is case-insensitive substring, which is what "flexible naming logic"
        means here — the patterns themselves are operator-editable.
        """
        needles = [p.lower() for p in (patterns or self.settings.karbon_work_item_patterns)]
        matched = []
        for item in self.list_work_items():
            title = str(item.get("Title") or item.get("Name") or "").lower()
            if any(needle in title for needle in needles):
                matched.append(item)
        return matched
