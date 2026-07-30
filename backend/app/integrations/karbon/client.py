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

import httpx

from app.config import Settings, get_settings

logger = logging.getLogger(__name__)

RETRYABLE_STATUS = {429, 500, 502, 503, 504}
MAX_ATTEMPTS = 3
BACKOFF_SECONDS = 1.5


class KarbonError(RuntimeError):
    """A Karbon call failed in a way the caller needs to handle."""

    def __init__(self, message: str, *, status_code: int | None = None) -> None:
        super().__init__(message)
        self.status_code = status_code


class KarbonNotConfigured(KarbonError):
    """Credentials are missing. Distinct from a failure, because it is a config problem."""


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

    def _headers(self) -> dict[str, str]:
        if not self.configured:
            raise KarbonNotConfigured(
                "KARBON_BEARER_TOKEN and KARBON_ACCESS_KEY are not set. "
                "Set them in the environment before calling Karbon."
            )
        return {
            "Authorization": f"Bearer {self.settings.karbon_bearer_token}",
            "AccessKey": self.settings.karbon_access_key,
            "Accept": "application/json",
        }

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
        url = path if path.startswith("http") else f"{self.base_url}/{path.lstrip('/')}"
        headers = self._headers()
        last_error: Exception | None = None

        for attempt in range(1, MAX_ATTEMPTS + 1):
            try:
                with httpx.Client(timeout=timeout, follow_redirects=True) as client:
                    response = client.request(
                        method, url, headers=headers, params=params, json=json_body, files=files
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
