"""Rule learning: turning a human correction into something the system applies.

The loop the spec describes: a reviewer corrects a classification, chooses whether the
correction applies to this work item, this client, or every client, and the system uses it
from then on. Firm-wide needs an admin (spec item 11).

`resolve` is the function worth reading. It walks the scopes narrowest-first and returns
the first rule that matches, so a client's own treatment always beats the firm default. The
alternative — collecting every match and picking by some score — would make the applied
rule depend on data the reviewer cannot see, and a rule whose effect you cannot predict is
worse than no rule.

Only ACTIVE rules are ever returned. A firm-wide proposal sitting in a queue has no effect
on anybody's books, which is the entire point of requiring approval.
"""

from __future__ import annotations

import logging
from datetime import UTC, datetime
from decimal import ROUND_HALF_UP, Decimal, InvalidOperation

from sqlalchemy import or_, select
from sqlalchemy.orm import Session

from app.core.audit import write_audit_event
from app.models.audit import AuditAction
from app.models.rule import SCOPE_PRECEDENCE, MatchField, Rule, RuleScope, RuleStatus
from app.models.user import User

logger = logging.getLogger(__name__)

CENT = Decimal("0.01")

# A cap on how many rules go into a prompt. A firm with two thousand rules should not have
# them all pasted into every request — the deterministic pass after the model returns is
# what actually enforces them, and the prompt copy is a hint.
MAX_RULES_IN_PROMPT = 60


class RuleError(ValueError):
    """The rule cannot be created or changed as asked."""


def live_rules(db: Session, *, client_ref: str = "", work_item_ref: str = "") -> list[Rule]:
    """Every active rule that could apply here, narrowest scope first.

    Firm-wide rules are included for every client; client rules only for their own client;
    work-item rules only for their own work item.
    """
    query = select(Rule).where(Rule.status == RuleStatus.ACTIVE)

    conditions = [Rule.scope == RuleScope.FIRM_WIDE]
    if client_ref:
        conditions.append((Rule.scope == RuleScope.CLIENT) & (Rule.client_ref == client_ref))
    if work_item_ref:
        conditions.append(
            (Rule.scope == RuleScope.WORK_ITEM) & (Rule.work_item_ref == work_item_ref)
        )
    query = query.where(or_(*conditions))

    rules = list(db.scalars(query))
    order = {scope: index for index, scope in enumerate(SCOPE_PRECEDENCE)}
    # Within a scope, the newest rule wins: a later correction is a more current view of
    # how the firm wants this booked.
    return sorted(rules, key=lambda rule: (order[rule.scope], -rule.id))


def resolve(
    rules: list[Rule],
    description: str,
    account_name: str,
    amount: Decimal | None = None,
) -> Rule | None:
    """The first rule that matches, given `rules` already in precedence order."""
    for rule in rules:
        if rule.matches(description, account_name, amount):
            return rule
    return None


def allocate(amount: Decimal, splits: list[dict]) -> list[tuple[dict, Decimal]]:
    """Divide an amount across percentage allocations without losing or inventing a cent.

    Percentages that do not sum to 100 are treated as relative weights rather than
    rejected: 2:1 is a perfectly clear instruction, and refusing it would mean an operator
    typing 66.6 and 33.3 gets an error instead of a split.

    Every share but the largest is rounded to the cent; the largest takes whatever is left.
    That makes the total exactly equal to the amount by construction, and puts the
    half-cent of rounding on the line where it is proportionally smallest.
    """
    weights = [
        (split, Decimal(str(split.get("percent") or 0)))
        for split in splits
        if Decimal(str(split.get("percent") or 0)) > 0
    ]
    total = sum((weight for _, weight in weights), Decimal("0"))
    if not weights or total <= 0:
        return []

    largest = max(range(len(weights)), key=lambda index: weights[index][1])
    shares: list[tuple[dict, Decimal]] = []
    running = Decimal("0")

    for index, (split, weight) in enumerate(weights):
        if index == largest:
            shares.append((split, Decimal("0")))  # placeholder, filled below
            continue
        share = (amount * weight / total).quantize(CENT, rounding=ROUND_HALF_UP)
        shares.append((split, share))
        running += share

    shares[largest] = (weights[largest][0], amount - running)
    return shares


def describe_for_prompt(rules: list[Rule]) -> str:
    """Render the applicable rules as instructions for the model.

    These are a hint, not the enforcement mechanism — `apply_to_entry` corrects the output
    afterwards whatever the model did. Including them anyway means the model usually gets
    it right first time, which produces better reasoning in the decision log than a
    correction applied over the top of a wrong answer.
    """
    if not rules:
        return ""

    lines = [
        "# Firm rules",
        "These treatments were set by the firm's own reviewers and override your judgement.",
        "Where one applies, use its account and say so in your reasoning.",
        "",
    ]
    for rule in rules[:MAX_RULES_IN_PROMPT]:
        field = "description" if rule.match_field is MatchField.DESCRIPTION else "account name"
        code = f" ({rule.account_code})" if rule.account_code else ""
        note = f" — {rule.note}" if rule.note else ""
        lines.append(
            f"- When the {field} contains \"{rule.match_text}\": book to "
            f"{rule.account_name}{code} [{rule.scope_label}]{note}"
        )
    if len(rules) > MAX_RULES_IN_PROMPT:
        lines.append(f"- (…and {len(rules) - MAX_RULES_IN_PROMPT} more, applied automatically)")
    return "\n".join(lines)


def create_rule(
    db: Session,
    *,
    scope: RuleScope,
    match_text: str,
    account_name: str,
    actor: User,
    match_field: MatchField = MatchField.DESCRIPTION,
    account_code: str = "",
    client_ref: str = "",
    work_item_ref: str = "",
    note: str = "",
    source_run_id: int | None = None,
    source_flag_id: int | None = None,
    source_entry_id: int | None = None,
    min_amount: Decimal | None = None,
    max_amount: Decimal | None = None,
    allocations: list[dict] | None = None,
) -> Rule:
    """Create a rule from a correction.

    A firm-wide rule is created PROPOSED whoever asks for it — including an admin. Making
    the approval a separate, recorded act means the trail always shows a decision, rather
    than showing nothing because the proposer happened to have the rights.
    """
    match_text = match_text.strip()
    account_name = account_name.strip()
    if not match_text:
        raise RuleError("A rule needs some text to match on.")
    if not account_name:
        raise RuleError("A rule needs an account to book to.")

    if min_amount is not None and max_amount is not None and min_amount > max_amount:
        raise RuleError(
            f"The amount range is inverted: {min_amount} to {max_amount} matches nothing."
        )
    cleaned_allocations = _clean_allocations(allocations)

    if scope is RuleScope.CLIENT and not client_ref:
        raise RuleError("A client rule needs a client.")
    if scope is RuleScope.WORK_ITEM and not work_item_ref:
        raise RuleError("A work-item rule needs a work item.")
    if scope is RuleScope.FIRM_WIDE:
        # A firm-wide rule that carried a client reference would read as scoped and behave
        # as global. Clear them so the row cannot be misread.
        client_ref = work_item_ref = ""

    rule = Rule(
        scope=scope,
        client_ref=client_ref,
        work_item_ref=work_item_ref,
        match_field=match_field,
        match_text=match_text,
        account_name=account_name,
        account_code=account_code.strip(),
        note=note,
        min_amount=min_amount,
        max_amount=max_amount,
        allocations=cleaned_allocations,
        status=(
            RuleStatus.PROPOSED if scope is RuleScope.FIRM_WIDE else RuleStatus.ACTIVE
        ),
        created_by_id=actor.id,
        source_run_id=source_run_id,
        source_flag_id=source_flag_id,
        source_entry_id=source_entry_id,
    )
    db.add(rule)
    db.flush()

    write_audit_event(
        db,
        action=AuditAction.RULE_PROPOSED if rule.status is RuleStatus.PROPOSED
        else AuditAction.RULE_CREATED,
        actor=actor,
        target_type="rule",
        target_id=rule.id,
        summary=(
            f"{actor.email} {'proposed' if rule.status is RuleStatus.PROPOSED else 'created'} "
            f"a {rule.scope_label} rule: {match_text!r} → {account_name!r}"
        ),
        detail={
            "scope": scope.value,
            "match_field": match_field.value,
            "status": rule.status.value,
            "client_ref": client_ref,
            "work_item_ref": work_item_ref,
            "source_run_id": source_run_id,
        },
    )
    return rule


def revise_rule(
    db: Session,
    rule: Rule,
    *,
    actor: User,
    match_text: str | None = None,
    account_name: str | None = None,
    account_code: str | None = None,
    match_field: MatchField | None = None,
    note: str | None = None,
) -> Rule:
    """Edit by creating the next version and superseding this one.

    Nothing is overwritten. "Why was this booked there in March?" has to stay answerable,
    and the answer is the rule as it stood in March — which only exists if the edit left it
    alone.
    """
    if rule.status in {RuleStatus.SUPERSEDED, RuleStatus.REJECTED}:
        raise RuleError(f"A {rule.status.value} rule cannot be edited. Create a new one.")

    replacement = Rule(
        scope=rule.scope,
        client_ref=rule.client_ref,
        work_item_ref=rule.work_item_ref,
        match_field=match_field or rule.match_field,
        match_text=(match_text if match_text is not None else rule.match_text).strip(),
        account_name=(account_name if account_name is not None else rule.account_name).strip(),
        account_code=(account_code if account_code is not None else rule.account_code).strip(),
        note=note if note is not None else rule.note,
        # A revised firm-wide rule goes back to the queue: an approved rule edited into
        # something else has not been approved.
        status=(
            RuleStatus.PROPOSED if rule.scope is RuleScope.FIRM_WIDE else RuleStatus.ACTIVE
        ),
        version=rule.version + 1,
        supersedes_id=rule.id,
        created_by_id=actor.id,
        source_run_id=rule.source_run_id,
        source_flag_id=rule.source_flag_id,
        source_entry_id=rule.source_entry_id,
    )
    if not replacement.match_text:
        raise RuleError("A rule needs some text to match on.")
    if not replacement.account_name:
        raise RuleError("A rule needs an account to book to.")

    rule.status = RuleStatus.SUPERSEDED
    db.add(replacement)
    db.flush()

    write_audit_event(
        db,
        action=AuditAction.RULE_REVISED,
        actor=actor,
        target_type="rule",
        target_id=replacement.id,
        summary=(
            f"{actor.email} revised rule {rule.id} as version {replacement.version}"
        ),
        detail={
            "supersedes": rule.id,
            "version": replacement.version,
            "status": replacement.status.value,
            "scope": rule.scope.value,
        },
    )
    return replacement


def decide_rule(
    db: Session, rule: Rule, *, approve: bool, actor: User, note: str = ""
) -> Rule:
    """Approve or reject a proposed firm-wide rule. Admin only, enforced at the API."""
    if rule.status is not RuleStatus.PROPOSED:
        raise RuleError(f"This rule is {rule.status.value}, not awaiting a decision.")

    rule.status = RuleStatus.ACTIVE if approve else RuleStatus.REJECTED
    rule.decided_at = datetime.now(UTC)
    rule.decided_by_id = actor.id
    rule.decision_note = note[:2000]

    write_audit_event(
        db,
        action=AuditAction.RULE_APPROVED if approve else AuditAction.RULE_REJECTED,
        actor=actor,
        target_type="rule",
        target_id=rule.id,
        summary=(
            f"{actor.email} {'approved' if approve else 'rejected'} the firm-wide rule "
            f"{rule.match_text!r} → {rule.account_name!r}"
        ),
        detail={"scope": rule.scope.value, "note": note[:500]},
    )
    db.flush()
    return rule


def retire_rule(db: Session, rule: Rule, *, actor: User, note: str = "") -> Rule:
    """Switch a rule off without deleting it.

    Deleting would remove the explanation for every entry it ever produced. Retiring stops
    it applying and leaves the record intact.
    """
    if rule.status is RuleStatus.SUPERSEDED:
        raise RuleError("This rule has already been superseded by a later version.")

    rule.status = RuleStatus.RETIRED
    rule.decided_at = datetime.now(UTC)
    rule.decided_by_id = actor.id
    rule.decision_note = note[:2000]

    write_audit_event(
        db,
        action=AuditAction.RULE_RETIRED,
        actor=actor,
        target_type="rule",
        target_id=rule.id,
        summary=f"{actor.email} retired the rule {rule.match_text!r}",
        detail={"scope": rule.scope.value, "note": note[:500]},
    )
    db.flush()
    return rule


def record_application(rule: Rule) -> None:
    """Note that a rule actually changed something. A rule that never fires is a question."""
    rule.times_applied += 1
    rule.last_applied_at = datetime.now(UTC)


def version_history(db: Session, rule: Rule) -> list[Rule]:
    """This rule and every version behind it, newest first."""
    history = [rule]
    seen = {rule.id}
    current = rule
    while current.supersedes_id and current.supersedes_id not in seen:
        previous = db.get(Rule, current.supersedes_id)
        if previous is None:
            break
        history.append(previous)
        seen.add(previous.id)
        current = previous
    return history


def _clean_allocations(allocations: list[dict] | None) -> list[dict] | None:
    """Validate a split, or return None when the rule books to a single account.

    A one-line split is not a split — it is the ordinary case written the long way — so it
    is collapsed rather than stored, and the rule behaves exactly as it always did.
    """
    if not allocations:
        return None

    cleaned: list[dict] = []
    for index, allocation in enumerate(allocations, start=1):
        name = str(allocation.get("account_name") or "").strip()
        if not name:
            raise RuleError(f"Split {index} has no account.")
        try:
            percent = Decimal(str(allocation.get("percent") or 0))
        except (InvalidOperation, ValueError) as exc:
            raise RuleError(f"Split {index} has an unreadable percentage.") from exc
        if percent <= 0:
            raise RuleError(
                f"Split {index} has a percentage of {percent}. Remove the line instead."
            )
        cleaned.append(
            {
                "account_code": str(allocation.get("account_code") or "").strip()[:60],
                "account_name": name[:300],
                "percent": float(percent),
            }
        )

    if len(cleaned) < 2:
        return None
    return cleaned
