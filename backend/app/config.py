"""Application configuration.

Everything is read from the environment. Nothing is hard-coded, per spec item 10
("make all important settings configurable rather than hard-coded") — the values that
operators change at runtime live in the database and are edited from the Settings page;
the values here are the deployment-level ones that belong to the environment.
"""

from __future__ import annotations

from functools import lru_cache

from pydantic import Field, field_validator
from pydantic_settings import BaseSettings, SettingsConfigDict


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
    cors_origins: list[str] = Field(default_factory=lambda: ["http://localhost:5173"])
    session_lifetime_minutes: int = 720

    # --- Data stores ------------------------------------------------------
    database_url: str = "postgresql+psycopg://bookkeeping:bookkeeping@localhost:5432/bookkeeping"
    redis_url: str = "redis://localhost:6379/0"

    # --- Karbon -----------------------------------------------------------
    karbon_base_url: str = "https://api.karbonhq.com/v3"
    karbon_bearer_token: str = ""
    karbon_access_key: str = ""
    karbon_work_item_patterns: list[str] = Field(
        default_factory=lambda: [
            "client-bookkeeping",
            "client bookkeeping",
            "bookkeeping",
            "corporate bookkeeping",
            "T2 bookkeeping",
            "corporate tax bookkeeping",
        ]
    )

    # --- AI (Phase 4) -----------------------------------------------------
    anthropic_api_key: str = ""
    ai_model: str = "claude-opus-5"

    # --- Bootstrap admin --------------------------------------------------
    bootstrap_admin_email: str = ""
    bootstrap_admin_password: str = ""

    @field_validator("cors_origins", "karbon_work_item_patterns", mode="before")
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

    @property
    def is_production(self) -> bool:
        return self.environment.lower() in {"production", "prod"}

    @property
    def karbon_configured(self) -> bool:
        return bool(self.karbon_bearer_token and self.karbon_access_key)


@lru_cache
def get_settings() -> Settings:
    return Settings()
