"""Serving the dashboard from the API process.

The deployment this supports is one service on one origin, which is what keeps the session
cookie `SameSite=Lax` and takes CORS out of the picture entirely. These tests are about the
seam that arrangement creates: a catch-all route that has to serve the application shell
for client-side routes without ever answering for the API.
"""

from __future__ import annotations

from pathlib import Path

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from app.spa import SPA_CSP, mount_dashboard, resolve_asset

INDEX = "<!doctype html><html><body><div id='root'></div></body></html>"


@pytest.fixture
def dist(tmp_path: Path) -> Path:
    """A minimal built dashboard."""
    (tmp_path / "index.html").write_text(INDEX)
    assets = tmp_path / "assets"
    assets.mkdir()
    (assets / "index-abc123.js").write_text("console.log('bundle')")
    (tmp_path / "logo.svg").write_text("<svg/>")
    return tmp_path


def build(dist_path: str) -> tuple[FastAPI, bool]:
    """An app with one API route, plus the dashboard mounted after it."""
    app = FastAPI()

    @app.get("/api/things")
    def things() -> dict[str, str]:
        return {"ok": "yes"}

    @app.get("/health")
    def health() -> dict[str, str]:
        return {"status": "ok"}

    mounted = mount_dashboard(app, dist_path)
    return app, mounted


def test_nothing_is_mounted_without_a_path() -> None:
    """Development and the two-service deployment both leave this switched off."""
    app, mounted = build("")
    assert mounted is False
    assert TestClient(app).get("/some/client/route").status_code == 404


def test_a_missing_build_is_reported_rather_than_half_mounted(tmp_path: Path) -> None:
    """Pointing at an empty directory must not produce a half-working dashboard."""
    app, mounted = build(str(tmp_path))
    assert mounted is False


def test_a_client_side_route_gets_the_application_shell(dist: Path) -> None:
    """Opening /runs directly has to work — that is what client-side routing means."""
    app, mounted = build(str(dist))
    assert mounted
    response = TestClient(app).get("/runs")
    assert response.status_code == 200
    assert "<div id='root'>" in response.text


def test_the_root_serves_the_shell(dist: Path) -> None:
    app, _ = build(str(dist))
    assert "<div id='root'>" in TestClient(app).get("/").text


def test_an_unknown_api_path_is_a_404_and_not_the_dashboard(dist: Path) -> None:
    """The whole risk of a catch-all, in one test.

    Answering an unknown `/api/...` with the shell would turn every mistyped endpoint into
    a 200 carrying HTML, and every client would parse a web page as if it were data.
    """
    client = TestClient(build(str(dist))[0])
    response = client.get("/api/does-not-exist")
    assert response.status_code == 404
    assert "<div id='root'>" not in response.text


@pytest.mark.parametrize("path", ["/api/x", "/health/x", "/docs/x", "/openapi.json"])
def test_no_api_prefix_is_shadowed_by_the_dashboard(path: str, dist: Path) -> None:
    client = TestClient(build(str(dist))[0])
    assert "<div id='root'>" not in client.get(path).text


def test_the_real_api_still_answers(dist: Path) -> None:
    """The catch-all falls *behind* the routers, so registered routes are untouched."""
    client = TestClient(build(str(dist))[0])
    assert client.get("/api/things").json() == {"ok": "yes"}
    assert client.get("/health").json() == {"status": "ok"}


def test_a_real_file_is_served_as_itself(dist: Path) -> None:
    """A favicon or a logo is a file, not a client-side route."""
    client = TestClient(build(str(dist))[0])
    assert client.get("/logo.svg").text == "<svg/>"
    assert client.get("/assets/index-abc123.js").text == "console.log('bundle')"


def test_the_shell_carries_a_policy_that_permits_its_own_bundle(dist: Path) -> None:
    """The API's `default-src 'none'` would stop the dashboard loading at all.

    It is right for JSON and downloads and wrong for a document that has to fetch its own
    scripts, so the shell carries its own policy — still no inline script, still no frame.
    """
    response = TestClient(build(str(dist))[0]).get("/runs")
    policy = response.headers["content-security-policy"]
    assert policy == SPA_CSP
    assert "script-src 'self'" in policy
    assert "'unsafe-inline'" not in policy.split("style-src")[0]
    assert "frame-ancestors 'none'" in policy


def test_a_path_cannot_escape_the_build_directory(dist: Path) -> None:
    """Asset resolution is tested directly, because HTTP cannot reach the case.

    Starlette normalises `..` out of a request path before routing, so a traversal never
    arrives at the handler intact and a test through the client would pass whether or not
    the containment check existed — it would look like a security test and assert nothing.
    The check is worth keeping regardless: it depends on the server in front behaving, and
    this asserts it rather than assuming it.
    """
    outside = dist.parent / "outside-secret.txt"
    outside.write_text("do not serve me")

    assert resolve_asset(dist, "../outside-secret.txt") is None
    assert resolve_asset(dist, "assets/../../outside-secret.txt") is None
    # A file genuinely inside still resolves.
    assert resolve_asset(dist, "logo.svg") == (dist / "logo.svg").resolve()
    # Not a file, and nothing at all, both fall through to the shell.
    assert resolve_asset(dist, "assets") is None
    assert resolve_asset(dist, "") is None
