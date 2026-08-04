"""What this process thinks it is, printed once at start-up.

A container that fails its health check tells you almost nothing: the platform reports
"service unavailable" and the log is whatever the process managed to say before it stopped.
Most of the time the answer is a single fact — bound to the wrong port, pointed at the
wrong database, missing the dashboard build — and none of those facts are otherwise
written down anywhere.

So one line, every boot, naming the things that are wrong often enough to be worth
checking first. **Never a credential**: the database URL is reduced to host and name, and
keys are reported as set or not set, never echoed.
"""

from __future__ import annotations

import os
from urllib.parse import urlparse

from app.config import Settings
from app.core.security import password_problems


def redact_database_url(url: str) -> str:
    """`postgresql+psycopg://user:pw@host:5432/db` becomes `host:5432/db`.

    The whole point of logging it is to answer "is it talking to the database I think it
    is", and the credentials in it answer nothing.
    """
    if not url:
        return "(unset)"
    if url.startswith("sqlite"):
        # sqlite:////abs/path — no credentials to lose, and the path is the useful part.
        return url
    try:
        parsed = urlparse(url)
    except ValueError:
        return "(unparseable)"
    host = parsed.hostname or "?"
    port = f":{parsed.port}" if parsed.port else ""
    name = (parsed.path or "").lstrip("/") or "?"
    return f"{host}{port}/{name}"


def startup_summary(settings: Settings, *, dashboard_mounted: bool) -> str:
    """One line describing the deployment, safe to log anywhere."""
    port = os.environ.get("PORT", "(unset — the server picks its own default)")

    # "Set" is not the same as "usable". A bootstrap password that fails the complexity
    # rules creates no account at all, and the only symptom is "Incorrect email or
    # password" on a login nobody can pass — so say which of the two this is.
    if not settings.bootstrap_admin_email or not settings.bootstrap_admin_password:
        bootstrap = "NOT set — no admin will be created"
    else:
        problems = password_problems(settings.bootstrap_admin_password)
        bootstrap = (
            f"set but the PASSWORD IS REJECTED ({'; '.join(problems)}) — no admin created"
            if problems
            else "set"
        )
    return (
        "starting: "
        f"environment={settings.environment} "
        f"PORT={port} "
        f"database={redact_database_url(settings.database_url)} "
        f"documents={settings.document_store_backend} "
        f"dashboard={'served by this process' if dashboard_mounted else 'not served here'} "
        f"cookie_samesite={settings.session_cookie_samesite} "
        f"cors={','.join(settings.cors_origins) or '(none)'} "
        f"karbon={'configured' if settings.karbon_configured else 'not configured'} "
        f"ai={'configured' if settings.anthropic_api_key else 'not configured'} "
        f"bootstrap_admin={bootstrap}"
    )
