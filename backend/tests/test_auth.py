"""Authentication: login, sessions, logout, password change.

Spec item 16 requires tests for login and role permissions; item 15 requires that no
route is reachable without a session. These tests assert both.
"""

from __future__ import annotations

import pytest
from fastapi.testclient import TestClient
from pydantic import ValidationError
from sqlalchemy import select
from sqlalchemy.orm import Session

from app.config import Settings, get_settings
from app.core.security import SESSION_COOKIE_NAME, hash_password, verify_password
from app.models.audit import AuditAction, AuditEvent
from app.models.user import User, UserSession
from tests.conftest import ADMIN_PASSWORD, STAFF_PASSWORD


def test_login_succeeds_and_sets_httponly_cookie(client: TestClient, admin_user: User) -> None:
    response = client.post(
        "/api/auth/login", json={"email": admin_user.email, "password": ADMIN_PASSWORD}
    )
    assert response.status_code == 200
    assert response.json()["email"] == admin_user.email
    # Neither the password nor its hash may ever come back in a response.
    assert ADMIN_PASSWORD not in response.text
    assert "password_hash" not in response.json()

    cookie_header = response.headers.get("set-cookie", "")
    assert SESSION_COOKIE_NAME in cookie_header
    assert "HttpOnly" in cookie_header


def test_login_with_wrong_password_is_rejected(client: TestClient, admin_user: User) -> None:
    response = client.post(
        "/api/auth/login", json={"email": admin_user.email, "password": "wrong-password"}
    )
    assert response.status_code == 401
    assert SESSION_COOKIE_NAME not in response.headers.get("set-cookie", "")


def test_unknown_email_and_wrong_password_are_indistinguishable(
    client: TestClient, admin_user: User
) -> None:
    """The login endpoint must not reveal which email addresses have accounts."""
    unknown = client.post(
        "/api/auth/login", json={"email": "nobody@example.com", "password": "whatever123ABC"}
    )
    wrong = client.post(
        "/api/auth/login", json={"email": admin_user.email, "password": "whatever123ABC"}
    )
    assert unknown.status_code == wrong.status_code == 401
    assert unknown.json() == wrong.json()


def test_inactive_user_cannot_log_in(client: TestClient, db: Session, staff_user: User) -> None:
    staff_user.is_active = False
    db.commit()

    response = client.post(
        "/api/auth/login", json={"email": staff_user.email, "password": STAFF_PASSWORD}
    )
    assert response.status_code == 401


def test_protected_route_requires_session(client: TestClient) -> None:
    assert client.get("/api/auth/me").status_code == 401
    assert client.get("/api/users").status_code == 401
    assert client.get("/api/audit").status_code == 401


def test_health_endpoints_are_public(client: TestClient) -> None:
    assert client.get("/health").status_code == 200
    assert client.get("/health/ready").status_code == 200


def test_logout_revokes_the_session(client: TestClient, admin_user: User) -> None:
    client.post("/api/auth/login", json={"email": admin_user.email, "password": ADMIN_PASSWORD})
    assert client.get("/api/auth/me").status_code == 200

    assert client.post("/api/auth/logout").status_code == 204
    # The cookie is cleared client-side, but the server-side revocation is what matters:
    # replaying the old token must not work.
    assert client.get("/api/auth/me").status_code == 401


def test_revoked_session_token_is_rejected_even_if_replayed(
    client: TestClient, db: Session, admin_user: User
) -> None:
    login = client.post(
        "/api/auth/login", json={"email": admin_user.email, "password": ADMIN_PASSWORD}
    )
    token = login.cookies.get(SESSION_COOKIE_NAME)
    assert token

    session = db.scalars(select(UserSession)).one()
    session.revoked_at = session.created_at
    db.commit()

    replay = client.get("/api/auth/me", cookies={SESSION_COOKIE_NAME: token})
    assert replay.status_code == 401


def test_deactivating_a_user_revokes_access_immediately(
    client: TestClient, db: Session, staff_user: User
) -> None:
    client.post("/api/auth/login", json={"email": staff_user.email, "password": STAFF_PASSWORD})
    assert client.get("/api/auth/me").status_code == 200

    staff_user.is_active = False
    db.commit()

    assert client.get("/api/auth/me").status_code == 401


def test_password_is_hashed_never_stored_in_plaintext(db: Session, admin_user: User) -> None:
    stored = db.get(User, admin_user.id)
    assert stored is not None
    assert stored.password_hash != ADMIN_PASSWORD
    assert ADMIN_PASSWORD not in stored.password_hash
    assert stored.password_hash.startswith("$2b$")
    assert verify_password(ADMIN_PASSWORD, stored.password_hash)


def test_long_passwords_are_not_truncated_at_72_bytes() -> None:
    """bcrypt truncates at 72 bytes; the SHA-256 pre-hash is what prevents that."""
    base = "A1" + "x" * 100
    assert not verify_password(base + "DIFFERENT_TAIL", hash_password(base + "ORIGINAL_TAIL"))


def test_change_password_rejects_wrong_current_password(staff_client: TestClient) -> None:
    response = staff_client.post(
        "/api/auth/password",
        json={"current_password": "not-the-password", "new_password": "BrandNewPass1"},
    )
    assert response.status_code == 400


def test_change_password_enforces_complexity(staff_client: TestClient) -> None:
    response = staff_client.post(
        "/api/auth/password",
        json={"current_password": STAFF_PASSWORD, "new_password": "short"},
    )
    assert response.status_code == 400
    assert "at least" in response.json()["detail"]


def test_change_password_succeeds_and_revokes_other_sessions(
    client: TestClient, db: Session, staff_user: User
) -> None:
    # Two independent logins for the same user.
    other = TestClient(client.app)
    other.post("/api/auth/login", json={"email": staff_user.email, "password": STAFF_PASSWORD})
    client.post("/api/auth/login", json={"email": staff_user.email, "password": STAFF_PASSWORD})
    assert other.get("/api/auth/me").status_code == 200

    response = client.post(
        "/api/auth/password",
        json={"current_password": STAFF_PASSWORD, "new_password": "ReplacementPass1"},
    )
    assert response.status_code == 200

    # The other session is dead, and the new password works.
    assert other.get("/api/auth/me").status_code == 401
    db.expire_all()
    assert verify_password("ReplacementPass1", db.get(User, staff_user.id).password_hash)


def test_failed_login_is_audited_even_though_the_request_fails(
    client: TestClient, db: Session, admin_user: User
) -> None:
    client.post("/api/auth/login", json={"email": admin_user.email, "password": "wrong"})
    events = db.scalars(
        select(AuditEvent).where(AuditEvent.action == AuditAction.LOGIN_FAILED)
    ).all()
    assert len(events) == 1
    assert events[0].actor_email == admin_user.email
    # The attempted password must not be recorded.
    assert "wrong" not in str(events[0].detail)


def test_the_session_cookie_can_be_set_for_a_cross_domain_dashboard(
    client: TestClient, admin_user: User, monkeypatch: pytest.MonkeyPatch
) -> None:
    """`SameSite=Lax` silently breaks a split-domain deployment, so `none` has to work.

    On the standard Railway setup the dashboard and the API get two different
    `*.up.railway.app` subdomains, which are different sites. Under `lax` the browser
    accepts the cookie at login and then never sends it again, so every screen reports an
    expired session and the logs show nothing wrong. This is the escape hatch, and it has
    to carry `Secure` — browsers reject `SameSite=None` without it.
    """
    get_settings.cache_clear()
    monkeypatch.setenv("SESSION_COOKIE_SAMESITE", "none")
    try:
        response = client.post(
            "/api/auth/login", json={"email": admin_user.email, "password": ADMIN_PASSWORD}
        )
        assert response.status_code == 200
        header = response.headers.get("set-cookie", "")
        assert "samesite=none" in header.lower()
        assert "Secure" in header
        assert "HttpOnly" in header
    finally:
        get_settings.cache_clear()


def test_lax_is_the_default_and_does_not_ask_for_secure_in_development(
    client: TestClient, admin_user: User
) -> None:
    """The safer setting stays the default; only a deliberate change relaxes it."""
    get_settings.cache_clear()
    response = client.post(
        "/api/auth/login", json={"email": admin_user.email, "password": ADMIN_PASSWORD}
    )
    header = response.headers.get("set-cookie", "")
    assert "samesite=lax" in header.lower()
    assert "Secure" not in header  # development is plain HTTP


def test_a_nonsense_samesite_is_refused_at_startup(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """A typo here would silently fall back to a browser default. Fail loudly instead."""
    get_settings.cache_clear()
    monkeypatch.setenv("SESSION_COOKIE_SAMESITE", "sometimes")
    try:
        with pytest.raises(ValidationError):
            Settings()
    finally:
        get_settings.cache_clear()
