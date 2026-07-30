"""Role-based access control and admin user management (spec items 7 and 8)."""

from __future__ import annotations

from fastapi.testclient import TestClient
from sqlalchemy import select
from sqlalchemy.orm import Session

from app.models.user import Role, User, UserSession
from tests.conftest import ADMIN_PASSWORD, STAFF_PASSWORD, login


def test_role_hierarchy_is_ordered() -> None:
    assert Role.ADMIN.at_least(Role.REVIEWER)
    assert Role.REVIEWER.at_least(Role.STAFF)
    assert Role.STAFF.at_least(Role.VIEWER)
    assert not Role.VIEWER.at_least(Role.STAFF)
    assert not Role.STAFF.at_least(Role.ADMIN)


def test_staff_cannot_reach_admin_routes(staff_client: TestClient) -> None:
    assert staff_client.get("/api/users").status_code == 403
    assert (
        staff_client.post(
            "/api/users",
            json={"email": "new@example.com", "password": "NewUserPass1", "role": "staff"},
        ).status_code
        == 403
    )


def test_viewer_cannot_reach_reviewer_routes(client: TestClient, viewer_user: User) -> None:
    login(client, viewer_user.email, STAFF_PASSWORD)
    assert client.get("/api/audit").status_code == 403
    assert client.get("/api/karbon/capabilities").status_code == 403
    # But the viewer can still see who they are.
    assert client.get("/api/auth/me").status_code == 200


def test_admin_can_list_and_create_users(admin_client: TestClient, db: Session) -> None:
    assert admin_client.get("/api/users").status_code == 200

    response = admin_client.post(
        "/api/users",
        json={
            "email": "Reviewer@Example.com",
            "full_name": "Ray Reviewer",
            "password": "ReviewerPass1",
            "role": "reviewer",
        },
    )
    assert response.status_code == 201
    body = response.json()
    assert body["email"] == "reviewer@example.com"  # normalised to lower case
    assert body["role"] == "reviewer"
    # An admin-chosen password must be replaced by the user.
    assert body["must_change_password"] is True

    created = db.scalar(select(User).where(User.email == "reviewer@example.com"))
    assert created is not None and created.password_hash != "ReviewerPass1"


def test_creating_a_duplicate_user_is_rejected(admin_client: TestClient, admin_user: User) -> None:
    response = admin_client.post(
        "/api/users",
        json={"email": admin_user.email, "password": "AnotherPass1", "role": "staff"},
    )
    assert response.status_code == 409


def test_weak_passwords_are_rejected_on_user_creation(admin_client: TestClient) -> None:
    response = admin_client.post(
        "/api/users",
        json={"email": "weak@example.com", "password": "password", "role": "staff"},
    )
    assert response.status_code == 400


def test_admin_cannot_lock_themselves_out(admin_client: TestClient, admin_user: User) -> None:
    demote = admin_client.patch(f"/api/users/{admin_user.id}", json={"role": "viewer"})
    assert demote.status_code == 400

    deactivate = admin_client.patch(f"/api/users/{admin_user.id}", json={"is_active": False})
    assert deactivate.status_code == 400


def test_deactivating_a_user_revokes_their_sessions(
    admin_client: TestClient, client: TestClient, db: Session, staff_user: User
) -> None:
    victim = TestClient(client.app)
    victim.post("/api/auth/login", json={"email": staff_user.email, "password": STAFF_PASSWORD})
    assert victim.get("/api/auth/me").status_code == 200

    response = admin_client.patch(f"/api/users/{staff_user.id}", json={"is_active": False})
    assert response.status_code == 200

    assert victim.get("/api/auth/me").status_code == 401
    sessions = db.scalars(select(UserSession).where(UserSession.user_id == staff_user.id)).all()
    assert all(session.revoked_at is not None for session in sessions)


def test_admin_password_reset_forces_change_and_revokes_sessions(
    admin_client: TestClient, client: TestClient, db: Session, staff_user: User
) -> None:
    victim = TestClient(client.app)
    victim.post("/api/auth/login", json={"email": staff_user.email, "password": STAFF_PASSWORD})

    response = admin_client.post(
        f"/api/users/{staff_user.id}/password", json={"new_password": "AdminSetPass1"}
    )
    assert response.status_code == 200
    assert response.json()["must_change_password"] is True
    assert victim.get("/api/auth/me").status_code == 401

    # The new password works.
    fresh = TestClient(client.app)
    assert (
        fresh.post(
            "/api/auth/login",
            json={"email": staff_user.email, "password": "AdminSetPass1"},
        ).status_code
        == 200
    )


def test_admin_can_promote_another_user(
    admin_client: TestClient, db: Session, staff_user: User
) -> None:
    response = admin_client.patch(f"/api/users/{staff_user.id}", json={"role": "reviewer"})
    assert response.status_code == 200
    db.expire_all()
    assert db.get(User, staff_user.id).role is Role.REVIEWER


def test_user_responses_never_include_password_hash(admin_client: TestClient) -> None:
    body = admin_client.get("/api/users").text
    assert "password_hash" not in body
    assert "$2b$" not in body
    assert ADMIN_PASSWORD not in body
