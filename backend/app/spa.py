"""Serving the built dashboard from the API process.

**Why this exists.** Running the dashboard and the API as two Railway services means two
domains, and two domains means the session cookie has to be `SameSite=None` and the API
has to allow a cross-origin caller. Both are workable — see `docs/deployment.md` — but
each is a setting somebody has to get right, and getting either wrong produces a login
that succeeds and then silently fails on every request afterwards.

Serving both from one origin removes the whole class of problem. The cookie stays `Lax`,
which is what stops a third-party page making an authenticated request for a logged-in
user; CORS never comes into it; and the dashboard's fetches are same-origin, exactly as
they already are in development where Vite proxies `/api`.

**This is inert unless `FRONTEND_DIST_PATH` points at a real build.** Left unset — which
is the case in development and in the two-service deployment — nothing below is mounted
and the app behaves as it always has.
"""

from __future__ import annotations

import logging
from pathlib import Path

from fastapi import FastAPI, HTTPException, Request, status
from fastapi.responses import FileResponse
from fastapi.staticfiles import StaticFiles

logger = logging.getLogger(__name__)

#: Prefixes the API owns. A request under one of these must never be answered with the
#: dashboard's HTML: an unknown `/api/...` path is a 404 in JSON, and turning it into a
#: 200 with an HTML body would have every client parse a page as if it were data.
API_PREFIXES: tuple[str, ...] = (
    "/api",
    "/health",
    "/docs",
    "/redoc",
    "/openapi.json",
)

#: The dashboard's own policy. The API's `default-src 'none'` is right for JSON and file
#: downloads and would stop the dashboard loading its own bundle, so the document response
#: carries a policy scoped to what the dashboard actually needs.
#:
#: `style-src` allows inline styles because MUI's styling engine injects them at runtime;
#: `script-src` deliberately does not, so no inline script can run. `connect-src 'self'`
#: is the point of serving from one origin — the dashboard can reach its own API and
#: nothing else.
SPA_CSP = (
    "default-src 'self'; "
    "script-src 'self'; "
    "style-src 'self' 'unsafe-inline'; "
    "img-src 'self' data:; "
    "font-src 'self' data:; "
    "connect-src 'self'; "
    "frame-ancestors 'none'; "
    "base-uri 'self'; "
    "form-action 'self'"
)


def resolve_asset(root: Path, relative: str) -> Path | None:
    """The file `relative` names inside `root`, or None if it is not one.

    None covers three cases that are all "serve the shell instead": an empty path, a path
    that is not a file, and a path that resolves outside `root`.

    The containment check is defence in depth rather than the only line: the ASGI stack
    normalises `..` out of a request path before any of this runs, so a traversal cannot
    currently arrive here intact. It is kept because that is a property of the server in
    front, not of this function, and because it is one comparison.
    """
    if not relative:
        return None
    base = root.resolve()
    candidate = (base / relative).resolve()
    if not candidate.is_relative_to(base):
        return None
    return candidate if candidate.is_file() else None


def mount_dashboard(app: FastAPI, dist_path: str) -> bool:
    """Serve the built dashboard from `dist_path`. Returns whether anything was mounted.

    Call this *after* every API router is registered. The catch-all below is what makes
    client-side routing work — a browser asked to open `/runs` directly has to receive the
    application shell rather than a 404 — and a catch-all registered early would shadow
    the routes it is supposed to fall behind.
    """
    if not dist_path:
        return False

    root = Path(dist_path)
    index = root / "index.html"
    if not index.is_file():
        logger.warning(
            "FRONTEND_DIST_PATH is %s but there is no index.html there; "
            "the dashboard will not be served from this process.",
            dist_path,
        )
        return False

    assets = root / "assets"
    if assets.is_dir():
        # Hashed filenames, so these can be cached hard. `html=False` keeps this mount
        # strictly about static files.
        app.mount("/assets", StaticFiles(directory=assets), name="assets")

    @app.get("/{full_path:path}", include_in_schema=False)
    def dashboard(request: Request, full_path: str) -> FileResponse:
        path = "/" + full_path
        if path.startswith(API_PREFIXES):
            # Let an unknown API path be what it is. Answering it with the dashboard
            # would turn every typo'd endpoint into a 200 full of HTML.
            raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Not found")

        # A real file — favicon, logo, manifest — is served as itself. Anything else is
        # a client-side route and gets the shell.
        asset = resolve_asset(root, full_path)
        if asset is not None:
            return FileResponse(asset)

        return FileResponse(index, headers={"Content-Security-Policy": SPA_CSP})

    logger.info("Serving the dashboard from %s", dist_path)
    return True
