"""Application configuration.

Everything is read from the environment. Nothing is hard-coded, per spec item 10
("make all important settings configurable rather than hard-coded") — the values that
operators change at runtime live in the database and are edited from the Settings page;
the values here are the deployment-level ones that belong to the environment.
"""

from __future__ import annotations

import logging
from functools import lru_cache
from typing import Annotated

from pydantic import Field, field_validator, model_validator
from pydantic_settings import BaseSettings, NoDecode, SettingsConfigDict

logger = logging.getLogger(__name__)

#: A list read from one comma-separated environment variable.
#:
#: `NoDecode` is the load-bearing part. Without it pydantic-settings sees a `list` field,
#: assumes the environment holds JSON, and calls `json.loads` on the raw string *before*
#: any validator runs — so `CORS_ORIGINS=https://app.example.com` does not fall back to
#: comma splitting, it raises `SettingsError` and the process dies at import time. Opting
#: out of that decoding is what lets `_split_csv` below see the string at all.
CsvList = Annotated[list[str], NoDecode]


class Settings(BaseSettings):
    model_config = SettingsConfigDict(
        env_file=".env",
        env_file_encoding="utf-8",
        extra="ignore",
        case_sensitive=False,
    )

    # --- Core -------------------------------------------------------------
    secret_key: str = Field(
        default="dev-only-insecure-key-change-me",
        description="Signing/entropy source. Must be overridden outside development.",
    )
    environment: str = "development"
    log_level: str = "INFO"
    cors_origins: CsvList = Field(default_factory=lambda: ["http://localhost:5173"])
    # Whether an X-Forwarded-For header may be believed. True behind Railway's router,
    # which is the normal deployment. Set it False if the app is ever reachable directly:
    # a client can send any XFF it likes, and the login rate limiter counts per IP.
    trust_proxy_headers: bool = True
    session_lifetime_minutes: int = 720
    #: `SameSite` on the session cookie. `lax` is right when the dashboard and the API
    #: answer on the same origin, and it is the safer default because it is what stops a
    #: third-party page making an authenticated request on a logged-in user's behalf.
    #:
    #: Set it to `none` when they are on **different** domains — which is what the
    #: standard Railway deployment gives you, since two `*.up.railway.app` subdomains are
    #: different sites. Under `lax` a cross-site `fetch` simply omits the cookie, so login
    #: appears to succeed and every request after it is a 401. `none` requires HTTPS.
    session_cookie_samesite: str = "lax"
    #: Where the built dashboard lives, when this process is serving it as well as the
    #: API. Empty — the default, and what development uses — means it serves the API only
    #: and Vite serves the dashboard. Set by the root Dockerfile, which builds both into
    #: one image so that a deployment is one service on one origin. See `app/spa.py`.
    frontend_dist_path: str = ""

    # --- Data stores ------------------------------------------------------
    database_url: str = "postgresql+psycopg://bookkeeping:bookkeeping@localhost:5432/bookkeeping"
    redis_url: str = "redis://localhost:6379/0"

    # --- Karbon -----------------------------------------------------------
    # Karbon issues two values: an Application ID (register an app in the developer
    # portal) and an Access Key (Settings > Connected Apps > Manage). Both go on every
    # request, one as `Authorization: Bearer`, the other as the `AccessKey` header —
    # but Karbon's own documentation is inconsistent about which is which, so
    # `karbon_header_mode` lets us settle it empirically instead of guessing.
    karbon_base_url: str = "https://api.karbonhq.com/v3"
    karbon_application_id: str = ""
    karbon_access_key: str = ""
    # Deprecated alias kept so an already-deployed environment does not break.
    karbon_bearer_token: str = ""
    karbon_header_mode: str = "auto"  # auto | app_id_as_bearer | access_key_as_bearer
    # Hosts we will fetch a Karbon document URL from. Every request carries the firm's
    # credentials, so an absolute URL pointing anywhere else is refused rather than
    # followed. Left empty this is derived from KARBON_BASE_URL — the API host plus other
    # subdomains of the same registrable domain, which covers a CDN like
    # `files.karbonhq.com`. Set it explicitly if your tenant serves documents from a
    # different domain, or if the derivation is wrong for your TLD (it assumes the last
    # two labels are the registrable domain, which is wrong for e.g. `karbon.co.uk`).
    karbon_allowed_download_hosts: CsvList = Field(default_factory=list)
    karbon_work_item_patterns: CsvList = Field(
        default_factory=lambda: [
            "client-bookkeeping",
            "client bookkeeping",
            "bookkeeping",
            "corporate bookkeeping",
            "T2 bookkeeping",
            "corporate tax bookkeeping",
        ]
    )

    # --- Document storage -------------------------------------------------
    # `local` writes to a directory (development, or a Railway volume attached to a
    # single service). `s3` targets any S3-compatible endpoint (Cloudflare R2,
    # Backblaze B2, AWS S3, MinIO) and is the only option both the API and the worker
    # can share, because a Railway volume attaches to exactly one service.
    document_store_backend: str = "local"
    document_storage_path: str = "./storage/documents"
    s3_bucket: str = ""
    s3_endpoint_url: str = ""
    s3_region: str = "auto"
    s3_access_key_id: str = ""
    s3_secret_access_key: str = ""

    max_document_size_mb: int = 50
    # Capacity target for monitoring, not a hard cap. ~10,000 documents is roughly
    # 15-25 GB for a typical accounting workload.
    document_capacity_target: int = 10_000

    # --- Notifications ----------------------------------------------------
    # The application never emails a client. It emails the responsible employee, who
    # sends the message on. See app/notifications/guard.py.
    smtp_host: str = ""
    smtp_port: int = 587
    smtp_username: str = ""
    smtp_password: str = ""
    smtp_from_address: str = ""
    smtp_use_tls: bool = True
    default_staff_email: str = ""
    missing_info_quiet_period_minutes: int = 30

    # --- AI bookkeeping engine (Phase 4) ----------------------------------
    anthropic_api_key: str = ""
    ai_model: str = "claude-opus-5"
    ai_max_output_tokens: int = 16_000
    # Total characters of document text sent in one prompt. Bounds cost and latency;
    # documents beyond it are listed but not read, and that omission is recorded on the
    # run rather than passing silently.
    ai_max_prompt_chars: int = 400_000
    ai_timeout_seconds: int = 600
    # Below this, a decision is flagged for human review (spec safeguard 3). Per-client
    # overrides live on the `clients` table; this is the firm-wide default.
    ai_confidence_threshold: float = 0.75

    # How much an account has to move against the prior year before it is worth a look.
    # A different question from AI confidence: this is about the size of a change, not
    # about how sure the model was. Both have to be exceeded — see app/services/variance.py.
    variance_threshold_amount: float = 1000.0
    variance_threshold_percent: float = 10.0
    # Firm-wide review mode, overridable per client and per work item (spec item 3).
    default_review_mode: str = "human_review_when_flags"

    # --- Prior-year baseline (Phase 3) ------------------------------------
    # Titles that mark a *completed prior-year* work item worth mining for a baseline.
    # Separate from the current-year patterns: "T2" and "corporate tax" belong here
    # because a finished tax engagement is a good baseline but not a bookkeeping job.
    prior_year_work_item_patterns: CsvList = Field(
        default_factory=lambda: [
            "bookkeeping",
            "T2",
            "corporate tax",
            "year end",
            "year-end",
            "financial statements",
        ]
    )
    # Karbon statuses that mean "finished". Matched case-insensitively as substrings.
    prior_year_completed_statuses: CsvList = Field(
        default_factory=lambda: ["completed", "complete", "closed", "done", "filed"]
    )

    # --- Bootstrap admin --------------------------------------------------
    bootstrap_admin_email: str = ""
    bootstrap_admin_password: str = ""

    @field_validator(
        "cors_origins",
        "karbon_work_item_patterns",
        "karbon_allowed_download_hosts",
        "prior_year_work_item_patterns",
        "prior_year_completed_statuses",
        mode="before",
    )
    @classmethod
    def _split_csv(cls, value: object) -> object:
        """Accept comma-separated strings from the environment."""
        if isinstance(value, str):
            return [item.strip() for item in value.split(",") if item.strip()]
        return value

    @field_validator("database_url", mode="before")
    @classmethod
    def _normalise_database_url(cls, value: object) -> object:
        """Railway hands out `postgres://` URLs; SQLAlchemy 2 wants an explicit driver."""
        if isinstance(value, str):
            if value.startswith("postgres://"):
                return value.replace("postgres://", "postgresql+psycopg://", 1)
            if value.startswith("postgresql://"):
                return value.replace("postgresql://", "postgresql+psycopg://", 1)
        return value

    @field_validator("session_cookie_samesite", mode="before")
    @classmethod
    def _check_samesite(cls, value: object) -> object:
        if isinstance(value, str):
            lowered = value.strip().lower()
            if lowered not in {"lax", "strict", "none"}:
                raise ValueError(
                    f"SESSION_COOKIE_SAMESITE must be lax, strict or none — got {value!r}"
                )
            return lowered
        return value

    @model_validator(mode="after")
    def _warn_if_the_session_cookie_cannot_reach_the_dashboard(self) -> Settings:
        """Say so at boot when the cookie policy and the CORS policy disagree.

        Allowing a cross-origin dashboard while holding the cookie at `lax` produces the
        single most confusing failure this app can have: login returns 200, the cookie is
        set and then never sent again, and every screen reports that the session expired.
        The two settings are related and nothing else would connect them, so this is worth
        a line in the log rather than an afternoon.
        """
        if not self.is_production or self.session_cookie_samesite != "lax":
            return self

        external = [
            origin
            for origin in self.cors_origins
            if origin and "localhost" not in origin and "127.0.0.1" not in origin
        ]
        if external:
            logger.warning(
                "CORS_ORIGINS allows %s but SESSION_COOKIE_SAMESITE is 'lax', so the "
                "browser will not send the session cookie on requests from there. Set "
                "SESSION_COOKIE_SAMESITE=none if the dashboard is on a different domain "
                "from the API, or serve both from one origin.",
                ", ".join(external),
            )
        return self

    @model_validator(mode="after")
    def _accept_deprecated_bearer_token(self) -> Settings:
        """Let an existing deployment keep working after the credential rename.

        Phase 1 shipped `KARBON_BEARER_TOKEN`. Karbon actually calls the value an
        Application ID, so that is the name going forward — but silently dropping the
        old variable would break a running deployment on the next deploy.
        """
        if self.karbon_bearer_token and not self.karbon_application_id:
            object.__setattr__(self, "karbon_application_id", self.karbon_bearer_token)
            logger.warning(
                "KARBON_BEARER_TOKEN is deprecated; rename it to KARBON_APPLICATION_ID."
            )
        return self

    @property
    def is_production(self) -> bool:
        return self.environment.lower() in {"production", "prod"}

    @property
    def karbon_configured(self) -> bool:
        return bool(self.karbon_application_id and self.karbon_access_key)

    @property
    def smtp_configured(self) -> bool:
        return bool(self.smtp_host and self.smtp_from_address)

    @property
    def max_document_size_bytes(self) -> int:
        return self.max_document_size_mb * 1024 * 1024


@lru_cache
def get_settings() -> Settings:
    return Settings()
