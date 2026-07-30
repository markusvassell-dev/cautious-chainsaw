"""Health, Karbon capability reporting, and the audit trail view."""

from __future__ import annotations

from fastapi import APIRouter, Depends, Query
from sqlalchemy import select
from sqlalchemy.orm import Session

from app.config import get_settings
from app.core.deps import require_reviewer
from app.db import get_db
from app.integrations.karbon import capabilities as karbon_capabilities
from app.models.audit import AuditAction, AuditEvent
from app.models.user import User
from app.schemas import AuditEventRead, CapabilityRead, CapabilityReport

public_router = APIRouter(tags=["system"])
router = APIRouter(prefix="/api", tags=["system"])


@public_router.get("/health")
def health() -> dict[str, str]:
    """Liveness probe. Public by design — Railway needs it without credentials.

    Deliberately returns nothing about configuration or internal state.
    """
    return {"status": "ok"}


@public_router.get("/health/ready")
def readiness(db: Session = Depends(get_db)) -> dict[str, str]:
    """Readiness probe: confirms the database is actually reachable."""
    db.execute(select(1))
    return {"status": "ready", "database": "connected"}


@router.get("/karbon/capabilities", response_model=CapabilityReport)
def karbon_capability_report(
    refresh: bool = Query(default=False, description="Bypass the 15-minute cache"),
    _: User = Depends(require_reviewer),
) -> CapabilityReport:
    """The runtime capability test required by spec item 6.

    Confirms which Karbon actions are actually available before the app relies on them.
    Reviewer role or above: the report reveals integration configuration, which is not
    something a viewer needs.
    """
    snapshot = karbon_capabilities.get_capabilities(force_refresh=refresh)
    return CapabilityReport(
        configured=snapshot.configured,
        checked_at=snapshot.checked_at,
        capabilities=[CapabilityRead(**c.as_dict()) for c in snapshot.capabilities],
        blocking=snapshot.blocking,
    )


@router.get("/settings/runtime")
def runtime_settings(_: User = Depends(require_reviewer)) -> dict[str, object]:
    """Non-secret configuration, for the Settings page.

    Only names and non-sensitive values. No tokens, no keys — a settings screen is not
    a reason to hand credentials to the browser.
    """
    settings = get_settings()
    return {
        "environment": settings.environment,
        "karbon_base_url": settings.karbon_base_url,
        "karbon_configured": settings.karbon_configured,
        "karbon_work_item_patterns": settings.karbon_work_item_patterns,
        "ai_model": settings.ai_model,
        "ai_configured": bool(settings.anthropic_api_key),
        "session_lifetime_minutes": settings.session_lifetime_minutes,
    }


@router.get("/audit", response_model=list[AuditEventRead])
def list_audit_events(
    limit: int = Query(default=100, le=500),
    offset: int = Query(default=0, ge=0),
    action: str | None = Query(default=None),
    db: Session = Depends(get_db),
    _: User = Depends(require_reviewer),
) -> list[AuditEventRead]:
    """The audit trail from spec item 5. Read-only — there is no endpoint to alter it."""
    query = select(AuditEvent).order_by(AuditEvent.occurred_at.desc())
    if action:
        try:
            query = query.where(AuditEvent.action == AuditAction(action))
        except ValueError:
            return []
    events = db.scalars(query.limit(limit).offset(offset))
    return [AuditEventRead.from_event(event) for event in events]
