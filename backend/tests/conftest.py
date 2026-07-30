"""Test fixtures.

The environment is configured *before* any application module is imported, because
`app.db` builds the engine at import time from the settings. Setting these afterwards
would silently connect the tests to whatever DATABASE_URL the developer happens to have.
"""

from __future__ import annotations

import os
import tempfile
from collections.abc import Iterator
from pathlib import Path

import pytest

_TMP_DB = Path(tempfile.gettempdir()) / "cba_test.sqlite3"
_TMP_DB.unlink(missing_ok=True)

os.environ.update(
    {
        "DATABASE_URL": f"sqlite:///{_TMP_DB}",
        "SECRET_KEY": "test-secret-key-not-used-in-production",
        "ENVIRONMENT": "test",
        "REDIS_URL": "redis://localhost:6379/15",
        # No bootstrap admin: tests create their own users explicitly.
        "BOOTSTRAP_ADMIN_EMAIL": "",
        "BOOTSTRAP_ADMIN_PASSWORD": "",
        # No Karbon credentials: the capability endpoint must degrade gracefully.
        "KARBON_BEARER_TOKEN": "",
        "KARBON_ACCESS_KEY": "",
    }
)

from fastapi.testclient import TestClient  # noqa: E402
from sqlalchemy.orm import Session  # noqa: E402

from app.core.security import hash_password  # noqa: E402
from app.db import Base, SessionLocal, engine  # noqa: E402
from app.main import app  # noqa: E402
from app.models.user import Role, User  # noqa: E402

ADMIN_PASSWORD = "AdminPassw0rd!"
STAFF_PASSWORD = "StaffPassw0rd!"


@pytest.fixture(autouse=True)
def _fresh_database() -> Iterator[None]:
    """Every test gets a clean schema, so tests cannot leak state into each other."""
    Base.metadata.drop_all(bind=engine)
    Base.metadata.create_all(bind=engine)
    yield
    Base.metadata.drop_all(bind=engine)


@pytest.fixture
def db() -> Iterator[Session]:
    session = SessionLocal()
    try:
        yield session
    finally:
        session.close()


@pytest.fixture
def client() -> Iterator[TestClient]:
    with TestClient(app) as test_client:
        yield test_client


def _make_user(db: Session, email: str, password: str, role: Role) -> User:
    user = User(
        email=email,
        full_name=email.split("@")[0].title(),
        password_hash=hash_password(password),
        role=role,
    )
    db.add(user)
    db.commit()
    db.refresh(user)
    return user


@pytest.fixture
def admin_user(db: Session) -> User:
    return _make_user(db, "admin@example.com", ADMIN_PASSWORD, Role.ADMIN)


@pytest.fixture
def staff_user(db: Session) -> User:
    return _make_user(db, "staff@example.com", STAFF_PASSWORD, Role.STAFF)


@pytest.fixture
def viewer_user(db: Session) -> User:
    return _make_user(db, "viewer@example.com", STAFF_PASSWORD, Role.VIEWER)


def login(client: TestClient, email: str, password: str) -> None:
    """Log in, leaving the session cookie on the client for subsequent requests."""
    response = client.post("/api/auth/login", json={"email": email, "password": password})
    assert response.status_code == 200, response.text


@pytest.fixture
def admin_client(client: TestClient, admin_user: User) -> TestClient:
    login(client, admin_user.email, ADMIN_PASSWORD)
    return client


@pytest.fixture
def staff_client(client: TestClient, staff_user: User) -> TestClient:
    login(client, staff_user.email, STAFF_PASSWORD)
    return client
