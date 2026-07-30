"""Login throttling.

The application is public by URL, so an unthrottled login endpoint is a password-guessing
target. These tests cover both limits and, importantly, that throttling does not become an
oracle telling an attacker which accounts exist.
"""

from __future__ import annotations

from fastapi.testclient import TestClient
from sqlalchemy import select
from sqlalchemy.orm import Session

from app.core.rate_limit import MAX_FAILURES_PER_EMAIL, check_login_allowed
from app.models.audit import AuditAction, AuditEvent
from app.models.user import User
from tests.conftest import ADMIN_PASSWORD


def fail_login(client: TestClient, email: str, password: str = "definitely-wrong") -> int:
    return client.post("/api/auth/login", json={"email": email, "password": password}).status_code


def test_a_fresh_account_is_allowed(db: Session, admin_user: User) -> None:
    assert check_login_allowed(db, email=admin_user.email, ip="1.2.3.4").allowed is True


def test_repeated_failures_throttle_the_account(client: TestClient, admin_user: User) -> None:
    for _ in range(MAX_FAILURES_PER_EMAIL):
        assert fail_login(client, admin_user.email) == 401

    # The next attempt is refused before the password is even checked.
    assert fail_login(client, admin_user.email) == 429


def test_a_throttled_account_is_refused_even_with_the_correct_password(
    client: TestClient, admin_user: User
) -> None:
    """The throttle is not bypassable by finally guessing right."""
    for _ in range(MAX_FAILURES_PER_EMAIL):
        fail_login(client, admin_user.email)

    response = client.post(
        "/api/auth/login", json={"email": admin_user.email, "password": ADMIN_PASSWORD}
    )
    assert response.status_code == 429
    assert response.headers.get("retry-after")


def test_throttling_one_account_does_not_lock_out_another(
    client: TestClient, admin_user: User, staff_user: User
) -> None:
    """A per-email limit must not become a denial of service against everyone else."""
    for _ in range(MAX_FAILURES_PER_EMAIL):
        fail_login(client, admin_user.email)
    assert fail_login(client, admin_user.email) == 429

    # A different account, from the same test client, still gets a normal 401.
    assert fail_login(client, staff_user.email) == 401


def test_throttle_message_does_not_reveal_whether_the_account_exists(
    client: TestClient, admin_user: User
) -> None:
    for _ in range(MAX_FAILURES_PER_EMAIL):
        fail_login(client, admin_user.email)
    known = client.post(
        "/api/auth/login", json={"email": admin_user.email, "password": "x"}
    )

    for _ in range(MAX_FAILURES_PER_EMAIL):
        fail_login(client, "nobody@example.com")
    unknown = client.post(
        "/api/auth/login", json={"email": "nobody@example.com", "password": "x"}
    )

    assert known.status_code == unknown.status_code == 429
    assert known.json() == unknown.json()


def test_throttled_attempts_are_audited(client: TestClient, db: Session, admin_user: User) -> None:
    for _ in range(MAX_FAILURES_PER_EMAIL + 1):
        fail_login(client, admin_user.email)

    events = db.scalars(
        select(AuditEvent).where(AuditEvent.action == AuditAction.LOGIN_THROTTLED)
    ).all()
    assert events
    assert events[0].detail["reason"] == "too_many_failures_for_account"


def test_successful_login_still_works_below_the_limit(
    client: TestClient, admin_user: User
) -> None:
    for _ in range(MAX_FAILURES_PER_EMAIL - 1):
        fail_login(client, admin_user.email)

    response = client.post(
        "/api/auth/login", json={"email": admin_user.email, "password": ADMIN_PASSWORD}
    )
    assert response.status_code == 200
