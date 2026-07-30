"""First-run bootstrap admin creation."""

from __future__ import annotations

import pytest
from sqlalchemy import select
from sqlalchemy.orm import Session

from app.config import get_settings
from app.core.bootstrap import ensure_bootstrap_admin
from app.core.security import verify_password
from app.models.user import Role, User

GOOD_PASSWORD = "BootstrapPass1"


@pytest.fixture
def bootstrap_env(monkeypatch: pytest.MonkeyPatch):
    """Set bootstrap variables and clear the settings cache so they take effect."""

    def configure(email: str, password: str) -> None:
        monkeypatch.setenv("BOOTSTRAP_ADMIN_EMAIL", email)
        monkeypatch.setenv("BOOTSTRAP_ADMIN_PASSWORD", password)
        get_settings.cache_clear()

    yield configure
    get_settings.cache_clear()


def test_creates_an_admin_when_configured(db: Session, bootstrap_env) -> None:
    bootstrap_env("founder@example.com", GOOD_PASSWORD)

    user = ensure_bootstrap_admin(db)
    assert user is not None
    assert user.role is Role.ADMIN
    # The admin knows this password, so it must be replaced at first login.
    assert user.must_change_password is True
    assert verify_password(GOOD_PASSWORD, user.password_hash)


def test_is_idempotent_and_never_resets_an_existing_password(
    db: Session, bootstrap_env
) -> None:
    bootstrap_env("founder@example.com", GOOD_PASSWORD)
    first = ensure_bootstrap_admin(db)
    assert first is not None

    # Simulate the user having changed their password, then a restart.
    first.password_hash = "$2b$12$alreadychangedbythisuserxxxxxxxxxxxxxxxxxxxxxxxxxxxxxx"
    db.commit()

    again = ensure_bootstrap_admin(db)
    assert again is not None and again.id == first.id
    assert not verify_password(GOOD_PASSWORD, again.password_hash)
    assert db.scalars(select(User)).all() == [first]


def test_does_nothing_when_not_configured(db: Session, bootstrap_env) -> None:
    bootstrap_env("", "")
    assert ensure_bootstrap_admin(db) is None
    assert db.scalars(select(User)).all() == []


def test_rejects_a_weak_bootstrap_password(db: Session, bootstrap_env) -> None:
    bootstrap_env("founder@example.com", "short")
    assert ensure_bootstrap_admin(db) is None
    assert db.scalars(select(User)).all() == []


def test_rejects_an_email_the_login_endpoint_would_refuse(db: Session, bootstrap_env) -> None:
    """A `.test` address passes the model but is rejected by EmailStr at login.

    Creating it anyway would produce an admin account nobody can ever use.
    """
    bootstrap_env("owner@firm.test", GOOD_PASSWORD)
    assert ensure_bootstrap_admin(db) is None
    assert db.scalars(select(User)).all() == []
