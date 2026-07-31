"""The rule manager (Phase 6).

Spec item 10 requires rules to be searchable, editable through versioning, and auditable;
item 11 requires admin approval before a rule applies firm-wide. Both are enforced here:
`decide` is admin-only, and there is no endpoint that mutates a rule in place.
"""

from __future__ import annotations

import logging

from fastapi import APIRouter, Body, Depends, HTTPException, Request, status
from sqlalchemy import or_, select
from sqlalchemy.orm import Session

from app.core.deps import require_admin, require_reviewer, require_staff
from app.db import get_db
from app.models.rule import Rule, RuleScope, RuleStatus
from app.models.user import User
from app.schemas import (
    RuleCreateRequest,
    RuleDecisionRequest,
    RuleRead,
    RuleRetireRequest,
    RuleReviseRequest,
)
from app.services.rules import (
    RuleError,
    create_rule,
    decide_rule,
    live_rules,
    retire_rule,
    revise_rule,
    version_history,
)

logger = logging.getLogger(__name__)

router = APIRouter(prefix="/api/rules", tags=["rules"])


def _rule_or_404(db: Session, rule_id: int) -> Rule:
    rule = db.get(Rule, rule_id)
    if rule is None:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Rule not found")
    return rule


@router.get("", response_model=list[RuleRead])
def list_rules(
    search: str = "",
    scope: RuleScope | None = None,
    rule_status: str = "",
    client_ref: str = "",
    include_superseded: bool = False,
    limit: int = 200,
    db: Session = Depends(get_db),
    _: User = Depends(require_staff),
) -> list[RuleRead]:
    """Search the rule book.

    Superseded versions are hidden by default — the current rule is what governs, and a
    list where every edit appears alongside its replacement is unreadable. The history of
    any rule is one request away.
    """
    query = select(Rule).order_by(Rule.created_at.desc())

    if search:
        needle = f"%{search.strip().lower()}%"
        query = query.where(
            or_(
                Rule.match_text.ilike(needle),
                Rule.account_name.ilike(needle),
                Rule.account_code.ilike(needle),
                Rule.note.ilike(needle),
            )
        )
    if scope is not None:
        query = query.where(Rule.scope == scope)
    if client_ref:
        query = query.where(Rule.client_ref == client_ref)
    if rule_status:
        try:
            query = query.where(Rule.status == RuleStatus(rule_status))
        except ValueError as exc:
            raise HTTPException(
                status_code=status.HTTP_400_BAD_REQUEST,
                detail=f"Unknown rule status {rule_status!r}",
            ) from exc
    elif not include_superseded:
        query = query.where(Rule.status != RuleStatus.SUPERSEDED)

    return [RuleRead.from_model(rule) for rule in db.scalars(query.limit(min(limit, 1000)))]


@router.get("/applicable", response_model=list[RuleRead])
def applicable(
    client_ref: str = "",
    work_item_ref: str = "",
    db: Session = Depends(get_db),
    _: User = Depends(require_staff),
) -> list[RuleRead]:
    """What a run for this client would actually apply, in precedence order."""
    return [
        RuleRead.from_model(rule)
        for rule in live_rules(db, client_ref=client_ref, work_item_ref=work_item_ref)
    ]


@router.get("/{rule_id}", response_model=RuleRead)
def get_rule(
    rule_id: int,
    db: Session = Depends(get_db),
    _: User = Depends(require_staff),
) -> RuleRead:
    return RuleRead.from_model(_rule_or_404(db, rule_id))


@router.get("/{rule_id}/history", response_model=list[RuleRead])
def history(
    rule_id: int,
    db: Session = Depends(get_db),
    _: User = Depends(require_staff),
) -> list[RuleRead]:
    """This version and every one behind it — the answer to "what did it say in March?"."""
    return [RuleRead.from_model(rule) for rule in version_history(db, _rule_or_404(db, rule_id))]


@router.post("", response_model=RuleRead, status_code=status.HTTP_201_CREATED)
def create(
    payload: RuleCreateRequest,
    request: Request,
    db: Session = Depends(get_db),
    reviewer: User = Depends(require_reviewer),
) -> RuleRead:
    """Save a correction as a rule.

    A firm-wide rule is created as a proposal whoever asks — including an admin — so the
    approval is always a separate, recorded decision rather than an accident of who
    happened to be logged in.
    """
    try:
        rule = create_rule(
            db,
            scope=payload.scope,
            match_text=payload.match_text,
            account_name=payload.account_name,
            account_code=payload.account_code,
            match_field=payload.match_field,
            client_ref=payload.client_ref,
            work_item_ref=payload.work_item_ref,
            note=payload.note,
            min_amount=payload.min_amount,
            max_amount=payload.max_amount,
            allocations=[a.model_dump() for a in payload.allocations],
            actor=reviewer,
            source_run_id=payload.source_run_id,
            source_flag_id=payload.source_flag_id,
            source_entry_id=payload.source_entry_id,
        )
    except RuleError as exc:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST, detail=str(exc)
        ) from exc

    db.commit()
    return RuleRead.from_model(rule)


@router.post("/{rule_id}/revise", response_model=RuleRead)
def revise(
    rule_id: int,
    payload: RuleReviseRequest,
    db: Session = Depends(get_db),
    reviewer: User = Depends(require_reviewer),
) -> RuleRead:
    """Edit by superseding. The previous version stays exactly as it was."""
    try:
        replacement = revise_rule(
            db,
            _rule_or_404(db, rule_id),
            actor=reviewer,
            match_text=payload.match_text,
            account_name=payload.account_name,
            account_code=payload.account_code,
            match_field=payload.match_field,
            note=payload.note,
        )
    except RuleError as exc:
        db.rollback()
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT, detail=str(exc)
        ) from exc

    db.commit()
    return RuleRead.from_model(replacement)


@router.post("/{rule_id}/decision", response_model=RuleRead)
def decide(
    rule_id: int,
    payload: RuleDecisionRequest,
    db: Session = Depends(get_db),
    admin: User = Depends(require_admin),
) -> RuleRead:
    """Approve or reject a proposed firm-wide rule. Admin only — spec item 11."""
    try:
        rule = decide_rule(
            db, _rule_or_404(db, rule_id), approve=payload.approve, actor=admin,
            note=payload.note,
        )
    except RuleError as exc:
        db.rollback()
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT, detail=str(exc)
        ) from exc

    db.commit()
    return RuleRead.from_model(rule)


@router.post("/{rule_id}/retire", response_model=RuleRead)
def retire(
    rule_id: int,
    db: Session = Depends(get_db),
    reviewer: User = Depends(require_reviewer),
    payload: RuleRetireRequest = Body(default_factory=RuleRetireRequest),
) -> RuleRead:
    """Stop a rule applying without deleting the explanation for what it already did."""
    try:
        rule = retire_rule(db, _rule_or_404(db, rule_id), actor=reviewer, note=payload.note)
    except RuleError as exc:
        db.rollback()
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT, detail=str(exc)
        ) from exc

    db.commit()
    return RuleRead.from_model(rule)
