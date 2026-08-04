"""FastAPI application entry point.

Route protection is by construction, not by discipline. There are two routers:

* ``public_router`` — the handful of endpoints that must work without a session
  (health probes and login).
* every other router — mounted with ``Depends(get_current_user)`` at include time, so a
  new endpoint is authenticated unless somebody deliberately puts it in the public router.

That ordering matters: spec item 15 requires all API routes to be protected, and a scheme
where you have to remember to add a dependency eventually meets someone who forgets.
"""

from __future__ import annotations

import logging
from contextlib import asynccontextmanager

from fastapi import Depends, FastAPI
from fastapi.middleware.cors import CORSMiddleware

from app.api import (
    auth,
    automation,
    client_requests,
    clients,
    documents,
    ledger,
    outputs,
    privacy,
    rules,
    runs,
    system,
    tax,
    users,
    work_items,
    yearend,
)
from app.config import get_settings
from app.core.bootstrap import ensure_bootstrap_admin
from app.core.deps import get_current_user
from app.core.http import HSTS_HEADER, SECURITY_HEADERS
from app.db import SessionLocal
from app.spa import mount_dashboard
from app.startup import startup_summary

settings = get_settings()

logging.basicConfig(
    level=getattr(logging, settings.log_level.upper(), logging.INFO),
    format="%(asctime)s %(levelname)-8s %(name)s: %(message)s",
)
logger = logging.getLogger(__name__)


@asynccontextmanager
async def lifespan(app: FastAPI):
    # First, before anything that can fail. A container that never becomes healthy is
    # otherwise silent about what it was configured to be — see app/startup.py.
    logger.info(startup_summary(settings, dashboard_mounted=_serving_dashboard))

    if settings.is_production and settings.secret_key.startswith("dev-only"):
        raise RuntimeError(
            "SECRET_KEY is still the development default in a production environment. "
            "Set a real value before starting."
        )
    with SessionLocal() as db:
        try:
            ensure_bootstrap_admin(db)
        except Exception:  # noqa: BLE001 - never block startup on bootstrap
            logger.exception("Bootstrap admin creation failed; continuing startup.")
    yield


app = FastAPI(
    title="Client Bookkeeping Automation",
    description=(
        "Automates corporate bookkeeping review, completion, journal-entry preparation "
        "and document return through Karbon."
    ),
    version="0.1.0",
    lifespan=lifespan,
)

@app.middleware("http")
async def security_headers(request, call_next):
    """Attach the security headers to every response, including errors.

    Middleware rather than per-route, because the response that matters most is the one
    nobody remembered to think about.
    """
    response = await call_next(request)
    for header, value in SECURITY_HEADERS.items():
        response.headers.setdefault(header, value)
    if settings.is_production:
        header, value = HSTS_HEADER
        response.headers.setdefault(header, value)
    return response


app.add_middleware(
    CORSMiddleware,
    allow_origins=settings.cors_origins,
    allow_credentials=True,  # required for the session cookie
    allow_methods=["*"],
    allow_headers=["*"],
)

# Public: no session required.
app.include_router(system.public_router)
app.include_router(auth.public_router)

# Everything else: authenticated by default.
protected = [
    auth.router,
    users.router,
    system.router,
    documents.router,
    documents.storage_router,
    client_requests.router,
    work_items.router,
    clients.router,
    clients.packages_router,
    ledger.periods_router,
    ledger.accounts_router,
    ledger.trial_balance_router,
    yearend.templates_router,
    yearend.sign_off_router,
    yearend.variance_router,
    tax.gifi_router,
    tax.cca_router,
    tax.t2_router,
    tax.hst_router,
    tax.rates_router,
    runs.router,
    runs.entries_router,
    runs.flags_router,
    outputs.router,
    rules.router,
    automation.router,
    privacy.router,
]
for router in protected:
    app.include_router(router, dependencies=[Depends(get_current_user)])


# The dashboard, when this process is serving it too. Mounted after every router, because
# it ends in a catch-all that has to fall behind them rather than in front. Inert unless
# FRONTEND_DIST_PATH is set — see app/spa.py.
_serving_dashboard = mount_dashboard(app, settings.frontend_dist_path)

if not _serving_dashboard:

    @app.get("/", tags=["system"])
    def root() -> dict[str, str]:
        return {
            "service": "Client Bookkeeping Automation",
            "version": app.version,
            "docs": "/docs",
        }
