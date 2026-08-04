"""What ends up inside the deployed image.

This file exists because of a specific failure. The root `.dockerignore` carried
`**/storage/`, meant to keep a developer's local document directory out of the image. It
also matched `backend/app/storage/` — the document-store package — so the build succeeded,
the container started, the migrations ran, and then the process died with
`ModuleNotFoundError: No module named 'app.storage'`.

Nothing in a normal test suite touches `.dockerignore`, and the mistake is invisible until
a deploy. So the packaging rules are asserted here directly, against the same source tree
the image is built from.
"""

from __future__ import annotations

import re
from pathlib import Path

import pytest

from app.config import Settings
from app.startup import redact_database_url, startup_summary

REPO = Path(__file__).resolve().parents[2]


def load_patterns(dockerignore: Path) -> list[str]:
    return [
        line.strip()
        for line in dockerignore.read_text().splitlines()
        if line.strip() and not line.strip().startswith("#")
    ]


def is_ignored(relative: str, patterns: list[str]) -> bool:
    """Whether Docker would exclude `relative` from the build context.

    Docker applies every pattern in order and the last match wins, which is what makes a
    later `!negation` able to re-include something. `**` spans path segments; a single `*`
    does not.
    """
    excluded = False
    for pattern in patterns:
        negated = pattern.startswith("!")
        body = pattern.lstrip("!").rstrip("/")
        regex = (
            "^"
            + re.escape(body)
            .replace(r"\*\*/", "(?:.*/)?")
            .replace(r"\*\*", ".*")
            .replace(r"\*", "[^/]*")
            + "(/.*)?$"
        )
        if re.match(regex, relative):
            excluded = not negated
    return excluded


def excluded_sources(dockerignore: Path, roots: list[Path], prefix: Path) -> list[str]:
    """Every Python source under `roots` that `dockerignore` would drop."""
    patterns = load_patterns(dockerignore)
    dropped = []
    for root in roots:
        for path in sorted(root.rglob("*.py")):
            relative = str(path.relative_to(prefix))
            parents = [
                str(parent.relative_to(prefix))
                for parent in path.parents
                if parent != prefix and prefix in parent.parents or parent == prefix
            ]
            if is_ignored(relative, patterns) or any(
                is_ignored(parent, patterns) for parent in parents if parent != "."
            ):
                dropped.append(relative)
    return dropped


def test_the_root_image_contains_every_backend_source_file() -> None:
    """The single-service image is built from the repository root."""
    dropped = excluded_sources(
        REPO / ".dockerignore",
        [REPO / "backend" / "app", REPO / "backend" / "worker"],
        REPO,
    )
    assert dropped == [], (
        "These source files would be missing from the deployed image, which builds and "
        f"then fails on import: {dropped}"
    )


def test_the_backend_only_image_contains_every_backend_source_file() -> None:
    """`backend/Dockerfile` is built with `backend/` as its context."""
    backend = REPO / "backend"
    dropped = excluded_sources(
        backend / ".dockerignore",
        [backend / "app", backend / "worker"],
        backend,
    )
    assert dropped == [], f"Missing from the backend image: {dropped}"


@pytest.mark.parametrize(
    "dockerignore",
    [Path(".dockerignore"), Path("backend/.dockerignore")],
)
def test_a_secret_or_a_client_document_is_never_copied_in(dockerignore: Path) -> None:
    """The reason these files exist. A build context is a directory, not the git index.

    `.env` is gitignored, so it never reaches a git-based deploy — but `docker build`
    copies the working directory, so an untracked secret would be sent without this.
    """
    patterns = load_patterns(REPO / dockerignore)
    prefix = "backend/" if dockerignore == Path(".dockerignore") else ""

    assert is_ignored(f"{prefix}.env", patterns)
    assert is_ignored(f"{prefix}storage", patterns)
    assert is_ignored(f"{prefix}storage/clients/acme/statement.pdf", patterns)
    assert is_ignored(f"{prefix}local.sqlite3", patterns)
    # ...without taking the package that shares the name.
    assert not is_ignored(f"{prefix}app/storage", patterns)
    assert not is_ignored(f"{prefix}app/storage/s3.py", patterns)


# --- What the container says about itself ---------------------------------


def test_the_startup_line_never_carries_a_credential() -> None:
    """It is written to a platform log, so it has to be safe to paste anywhere.

    Three deploys in a row failed with nothing in the log but a repeated traceback, and
    the fix each time turned on one fact — which port, which database, which build. This
    line carries those facts, which means it must carry no secrets.
    """
    settings = Settings(
        database_url="postgresql+psycopg://bookuser:sup3rsecret@db.internal:5432/railway",
        secret_key="a-real-signing-key",
        anthropic_api_key="sk-ant-not-a-real-key",
        karbon_access_key="karbon-secret",
        bootstrap_admin_password="TempPassw0rd",
    )
    line = startup_summary(settings, dashboard_mounted=True)

    for secret in (
        "sup3rsecret",
        "bookuser",
        "a-real-signing-key",
        "sk-ant-not-a-real-key",
        "karbon-secret",
        "TempPassw0rd",
    ):
        assert secret not in line, f"{secret!r} leaked into the start-up log"

    # Still useful: the host and database name are the point of logging it at all.
    assert "db.internal:5432/railway" in line
    assert "ai=configured" in line


def test_a_sqlite_url_survives_redaction_intact() -> None:
    """No credentials to lose, and the path is the only informative part."""
    assert redact_database_url("sqlite:////data/app.sqlite3") == "sqlite:////data/app.sqlite3"


def test_an_unset_database_url_says_so() -> None:
    assert redact_database_url("") == "(unset)"


def test_a_rejected_bootstrap_password_is_reported_as_rejected() -> None:
    """"Set" and "usable" are different, and only one of them lets anybody log in.

    A bootstrap password that fails the complexity rules creates no account, and the only
    symptom is "Incorrect email or password" on a login that cannot be passed — with both
    variables visibly set in the dashboard. Saying "configured" there would be a lie that
    costs somebody an afternoon.
    """
    rejected = Settings(
        bootstrap_admin_email="admin@example.com",
        bootstrap_admin_password="PICK_A_STRONG_TEMP_PASSWORD",  # no lower case, no digit
    )
    line = startup_summary(rejected, dashboard_mounted=False)
    assert "PASSWORD IS REJECTED" in line
    assert "must contain at least one digit" in line
    # The password itself still never appears.
    assert "PICK_A_STRONG_TEMP_PASSWORD" not in line

    accepted = Settings(
        bootstrap_admin_email="admin@example.com",
        bootstrap_admin_password="Fine1Password",
    )
    assert "bootstrap_admin=set" in startup_summary(accepted, dashboard_mounted=False)
