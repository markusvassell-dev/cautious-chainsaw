"""The bookkeeping run.

Gather documents, pick a baseline, call the model, then **check its work**. That last
part is the reason this file is longer than the model call it wraps.

The engine trusts the model to do bookkeeping and trusts nothing about the shape of what
comes back. Amounts are re-parsed into `Decimal`. Balance is recomputed from the lines
rather than believed. Confidence is clamped to 0–1. An entry the model called balanced
and which does not balance raises a flag; a flag the model forgot to raise for its own
low-confidence entry gets raised here. Spec safeguard 1 says the system must still run
validation checks, and a validation check that only reports what the model already told
it is not a check.

**A run never throws away partial work.** Spec item 10: unknown items must not destroy
the process. If half the entries are fine and one is nonsense, the run finishes with the
good ones recorded and the bad one flagged. Only *upload* is blocked, and that decision
lives on the run as `status`, not in an exception.
"""

from __future__ import annotations

import logging
from dataclasses import dataclass
from datetime import UTC, date, datetime
from decimal import Decimal, InvalidOperation

from sqlalchemy import select
from sqlalchemy.orm import Session

from app.ai.prompts import (
    RESULT_SCHEMA,
    SYSTEM_PROMPT,
    DocumentBrief,
    build_prompt,
    describe_chart,
)
from app.ai.provider import AIError, AINotConfigured, BookkeepingModel, ModelResult, get_model
from app.core.audit import write_audit_event
from app.extraction import extract_document
from app.models.account import Account
from app.models.audit import AuditAction
from app.models.client import Client, ReviewMode
from app.models.document import Document, DocumentKind
from app.models.fiscal import FiscalPeriod
from app.models.prior_year import PriorYearPackage
from app.models.rule import Rule
from app.models.run import (
    AIDecision,
    BookkeepingRun,
    DecisionOrigin,
    FlagKind,
    JournalEntry,
    JournalLine,
    ReviewFlag,
    RunStatus,
)
from app.models.user import User
from app.models.work_item import WorkItem
from app.services.accounts import chart_for
from app.services.accounts import resolve as resolve_account
from app.services.clients import EffectiveSettings, effective_settings, ensure_client
from app.services.fiscal import open_period
from app.services.prior_year import select_baseline
from app.services.rules import (
    allocate as allocate_rule,
)
from app.services.rules import (
    describe_for_prompt,
    live_rules,
)
from app.services.rules import (
    record_application as record_rule_application,
)
from app.services.rules import (
    resolve as resolve_rule,
)
from app.services.settings import automation_paused as firm_automation_paused
from app.services.validation import evaluate_run as evaluate_validation
from app.services.variance import compare as compare_to_prior_year

logger = logging.getLogger(__name__)

# Guard rails on model output. A run that returns ten thousand journal entries is a
# malfunction, not a thorough analysis, and should not be allowed to fill the database.
MAX_ENTRIES = 2_000
MAX_LINES_PER_ENTRY = 200
MAX_DECISIONS = 2_000
MAX_FLAGS = 500

# Money is compared to the cent. Anything finer is an artefact of the model writing
# 1234.5600000000001, not a real half-cent.
CENT = Decimal("0.01")


class RunBlocked(RuntimeError):
    """The run cannot start. Distinct from a run that started and failed."""


@dataclass(slots=True)
class RunOutcome:
    run: BookkeepingRun
    entries: int
    decisions: int
    flags: int
    blocking_flags: int


def _to_decimal(value: object, default: str = "0") -> Decimal:
    """Parse a number from whatever the model produced, without ever raising."""
    if value is None or value == "":
        return Decimal(default)
    try:
        # str() first: Decimal(float) inherits the float's binary error.
        parsed = Decimal(str(value).replace(",", "").replace("$", "").strip())
    except (InvalidOperation, ValueError, TypeError):
        return Decimal(default)
    if not parsed.is_finite():
        return Decimal(default)
    return parsed


def _confidence(value: object) -> Decimal:
    """Clamp to 0-1. A model that reports 1.4 is reporting nothing useful."""
    parsed = _to_decimal(value, "0")
    if parsed < 0:
        return Decimal("0")
    if parsed > 1:
        return Decimal("1")
    return parsed.quantize(Decimal("0.001"))


def _text(payload: dict, key: str, limit: int = 4000) -> str:
    value = payload.get(key)
    if value is None:
        return ""
    return str(value).strip()[:limit]


def _gather_documents(db: Session, work_item: WorkItem) -> list[Document]:
    return list(
        db.scalars(
            select(Document)
            .where(
                Document.work_item_ref == work_item.karbon_key,
                Document.is_deleted.is_(False),
                Document.kind != DocumentKind.GENERATED_OUTPUT,
            )
            .order_by(Document.received_at)
        )
    )


def _brief(documents: list[Document]) -> list[DocumentBrief]:
    return [DocumentBrief(document=doc, content=extract_document(doc)) for doc in documents]


def _unique_by_document(briefs: list[DocumentBrief]) -> list[DocumentBrief]:
    """Collapse repeats, keeping order. Two references to one file are still one file."""
    seen: set[int] = set()
    unique: list[DocumentBrief] = []
    for brief in briefs:
        if brief.document.id in seen:
            continue
        seen.add(brief.document.id)
        unique.append(brief)
    return unique


def _match_document(briefs: list[DocumentBrief], name: str) -> Document | None:
    """Resolve a filename the model cited back to a real document row.

    Matching is deliberately forgiving — the model may cite "the March statement" or
    "march.pdf" — but never invents a link: an unmatched citation leaves the id null and
    keeps the text, so the audit trail says what was claimed without asserting a source
    that may not exist.
    """
    if not name:
        return None
    needle = name.strip().lower()
    for brief in briefs:
        if brief.document.filename.lower() == needle:
            return brief.document
    for brief in briefs:
        filename = brief.document.filename.lower()
        if needle in filename or filename in needle:
            return brief.document
    return None


def start_run(
    db: Session,
    work_item: WorkItem,
    *,
    triggered_by: User | None = None,
    model: BookkeepingModel | None = None,
) -> RunOutcome:
    """Run the bookkeeping engine for one work item, end to end."""
    model = model or get_model()

    client = ensure_client(db, work_item.client_ref, work_item.client_name)
    resolved = effective_settings(db, work_item.client_ref, work_item)

    if firm_automation_paused(db):
        raise RunBlocked(
            "Automation is paused firm-wide. Resume it on the Automation settings page."
        )
    if resolved.automation_paused:
        raise RunBlocked(
            f"Automation is paused for this client. {resolved.paused_reason}".strip()
        )
    if not model.configured:
        raise RunBlocked(
            "The AI engine is not configured — set ANTHROPIC_API_KEY on the API and "
            "worker services."
        )

    package, baseline_reason = select_baseline(db, work_item.client_ref)
    # Recorded on the run so the working trial balance and every later date check know
    # which year this work belongs to, even if the open period moves on afterwards.
    period_for_run = open_period(db, work_item.client_ref)

    run = BookkeepingRun(
        work_item_ref=work_item.karbon_key,
        work_item_title=work_item.title,
        client_ref=work_item.client_ref,
        client_name=work_item.client_name,
        status=RunStatus.RUNNING,
        fiscal_period_id=period_for_run.id if period_for_run else None,
        prior_year_package_id=package.id if package else None,
        baseline_reason=baseline_reason,
        model=model.model_name,
        confidence_threshold=resolved.confidence_threshold,
        review_mode=resolved.review_mode.value,
        triggered_by_id=triggered_by.id if triggered_by else None,
    )
    db.add(run)
    db.flush()

    write_audit_event(
        db,
        action=AuditAction.AI_RUN_STARTED,
        actor=triggered_by,
        actor_email="system" if triggered_by is None else "",
        target_type="bookkeeping_run",
        target_id=run.id,
        summary=f"Started bookkeeping run for {work_item.title!r}",
        detail={
            "work_item_ref": work_item.karbon_key,
            "baseline": package.label if package else None,
            "baseline_reason": baseline_reason,
            "review_mode": resolved.review_mode.value,
            "model": model.model_name,
        },
    )
    db.commit()

    try:
        outcome = _execute(db, run, work_item, client, package, resolved, model)
    except AINotConfigured as exc:
        _fail(db, run, str(exc))
        raise RunBlocked(str(exc)) from exc
    except AIError as exc:
        _fail(db, run, str(exc))
        raise
    except Exception as exc:  # noqa: BLE001 - a failed run must be recorded, not lost
        logger.exception("Bookkeeping run %d failed", run.id)
        _fail(db, run, f"{type(exc).__name__}: {exc}")
        raise

    return outcome


def _fail(db: Session, run: BookkeepingRun, message: str) -> None:
    db.rollback()
    run = db.merge(run)
    run.status = RunStatus.FAILED
    run.error = message[:4000]
    run.finished_at = datetime.now(UTC)
    write_audit_event(
        db,
        action=AuditAction.AI_RUN_FAILED,
        actor_email="system",
        target_type="bookkeeping_run",
        target_id=run.id,
        summary=f"Bookkeeping run {run.id} failed",
        detail={"error": message[:500]},
    )
    db.commit()


def _execute(
    db: Session,
    run: BookkeepingRun,
    work_item: WorkItem,
    client: Client | None,
    package: PriorYearPackage | None,
    resolved,  # noqa: ANN001 - EffectiveSettings, imported for typing would be circular
    model: BookkeepingModel,
) -> RunOutcome:
    current_documents = _gather_documents(db, work_item)
    current = _brief(current_documents)

    prior_documents = (
        [m.document for m in package.documents if m.document and not m.document.is_deleted]
        if package
        else []
    )
    prior = _brief(prior_documents)

    # One document can legitimately be in both sets — a prior-year schedule re-attached to
    # this year's work item, say. Counting and flagging must be per document, not per
    # appearance, or a reviewer gets the same problem listed twice and has to resolve it
    # twice to clear one file.
    all_briefs = _unique_by_document(current + prior)

    run.documents_considered = len(current)
    run.prior_year_documents = len(prior)
    run.documents_unreadable = sum(1 for brief in all_briefs if not brief.readable)

    # Loaded once: the prompt copy and the enforcement pass must use the same set, or
    # the model would be told one thing and corrected against another.
    rules = live_rules(db, client_ref=run.client_ref, work_item_ref=run.work_item_ref)

    # The chart and the period are loaded once for the same reason the rules are: the copy
    # shown to the model and the copy enforced against its answer must be the same one.
    chart = chart_for(db, run.client_ref)
    # Read off the run rather than looked up again: the run recorded which period it
    # belongs to when it started, and that is the year this work is for even if somebody
    # opens the next one while it is running.
    period = db.get(FiscalPeriod, run.fiscal_period_id) if run.fiscal_period_id else None

    prompt, omitted = build_prompt(
        client_name=work_item.client_name,
        client_ref=work_item.client_ref,
        work_item_title=work_item.title,
        country=client.country if client else "",
        tax_type=client.tax_type if client else "",
        bookkeeping_workflow=client.bookkeeping_workflow if client else "",
        baseline_label=package.label if package else "",
        baseline_reason=run.baseline_reason,
        prior_year=prior,
        current_year=current,
        confidence_threshold=float(resolved.confidence_threshold),
        firm_rules=describe_for_prompt(rules),
        chart_of_accounts=describe_chart(chart),
        period_label=_period_label(period),
    )

    result: ModelResult = model.complete(
        system=SYSTEM_PROMPT, prompt=prompt, schema=RESULT_SCHEMA
    )

    flags: list[ReviewFlag] = []

    # Facts we know independently of the model. These flags are raised whether or not it
    # mentioned them, because "the model didn't notice" is not a reason a reviewer should
    # never hear about an unreadable file.
    for brief in all_briefs:
        if not brief.readable:
            flags.append(
                ReviewFlag(
                    run_id=run.id,
                    kind=FlagKind.UNREADABLE_FILE,
                    title=f"Could not read {brief.document.filename}",
                    detail=brief.content.reason,
                    suggestion="Open the file by hand, or ask the client to resend it.",
                    source_document_id=brief.document.id,
                    source_document_name=brief.document.filename,
                    is_blocking=True,
                )
            )

    for name in omitted:
        flags.append(
            ReviewFlag(
                run_id=run.id,
                kind=FlagKind.MISSING_DOCUMENT,
                title=f"{name} was not analysed",
                detail=(
                    "The document did not fit within this run's prompt budget, so the "
                    "analysis did not see it."
                ),
                suggestion="Re-run with a larger AI_MAX_PROMPT_CHARS, or review it by hand.",
                source_document_name=name,
                is_blocking=True,
            )
        )

    if package is None:
        flags.append(
            ReviewFlag(
                run_id=run.id,
                kind=FlagKind.MISSING_DOCUMENT,
                title="No prior-year baseline",
                detail=(
                    "No prior-year package exists for this client, so the analysis had "
                    "nothing to compare against."
                ),
                suggestion=(
                    "Upload a prior-year package on the client's settings page, or run "
                    "prior-year discovery."
                ),
                is_blocking=True,
            )
        )

    for warning in result.warnings:
        flags.append(
            ReviewFlag(
                run_id=run.id,
                kind=FlagKind.UNCERTAIN_ENTRY,
                title="The analysis may be incomplete",
                detail=warning,
                suggestion="Review the output for gaps, then re-run if needed.",
                is_blocking=True,
            )
        )

    payload = result.payload
    threshold = Decimal(str(resolved.confidence_threshold))

    entries = _record_entries(db, run, payload, all_briefs, threshold, flags, rules, chart)
    decisions = _record_decisions(db, run, payload, all_briefs, threshold, flags)
    flags.extend(_model_flags(db, run, payload, all_briefs))
    # Checked here rather than trusted to the prompt. The model is told to stay on the
    # chart and inside the period; whether it did is a fact about its output, and a rule
    # nobody verifies is a suggestion.
    flags.extend(_off_chart_flags(run, entries, chart))
    flags.extend(_out_of_period_flags(run, entries, period))
    flags.extend(_variance_flags(db, run, resolved))

    for flag in flags[:MAX_FLAGS]:
        db.add(flag)
    db.flush()

    _record_missing_information(db, run, payload)

    confidences = [entry.confidence for entry in entries if entry.confidence is not None]
    run.average_confidence = (
        (sum(confidences, Decimal("0")) / len(confidences)).quantize(Decimal("0.001"))
        if confidences
        else None
    )
    run.summary = _text(payload, "summary", 8000)
    run.model = result.model or run.model

    blocking = sum(1 for flag in flags if flag.is_blocking)
    # `evaluate_run` rather than `evaluate`: entries and flags are already flushed, and
    # going through the same function the upload gate uses is what stops the two answers
    # drifting apart. The checks that need the chart and the periods live there.
    run.validation = evaluate_validation(db, run)
    run.status = _final_status(resolved.review_mode, blocking)
    run.finished_at = datetime.now(UTC)

    write_audit_event(
        db,
        action=AuditAction.AI_RUN_COMPLETED,
        actor_email="system",
        target_type="bookkeeping_run",
        target_id=run.id,
        summary=(
            f"Bookkeeping run {run.id} finished: {len(entries)} entries, "
            f"{len(decisions)} decisions, {len(flags)} flags"
        ),
        detail={
            "status": run.status.value,
            "entries": len(entries),
            "decisions": len(decisions),
            "flags": len(flags),
            "blocking_flags": blocking,
            "input_tokens": result.input_tokens,
            "output_tokens": result.output_tokens,
        },
    )
    db.commit()

    return RunOutcome(
        run=run,
        entries=len(entries),
        decisions=len(decisions),
        flags=len(flags),
        blocking_flags=blocking,
    )


def _apply_rules_to_entry(
    db: Session, run: BookkeepingRun, entry: JournalEntry, rules: list[Rule]
) -> None:
    """Enforce the firm's own rules over whatever the model produced.

    The rules are also in the prompt, and the model usually follows them — but "usually" is
    not what a firm means when it corrects a classification and says "always book it this
    way". So the rule is applied here as well, deterministically.

    Two shapes of rule:

    * **Re-book** — the line keeps its amount and changes account.
    * **Split** — one line becomes several, allocated by percentage. A phone bill that is
      60% office and 40% shareholder is one transaction and two accounts, and no amount of
      re-booking expresses that. The allocation is exact to the cent by construction, so a
      split can never make an entry stop balancing.

    The correction is never silent. Each one writes an `AIDecision` with origin
    HUMAN_CORRECTED naming the rule and what it replaced, so the decision log shows a
    person's earlier judgement overriding the model rather than an unexplained change.
    """
    if not rules:
        return

    rebuilt: list[JournalLine] = []
    replaced_any = False

    def record(rule: Rule, subject: str, decision: str, previous_code: str = "") -> None:
        record_rule_application(rule)
        db.add(
            AIDecision(
                run_id=run.id,
                subject=subject[:400],
                decision=decision,
                reasoning=(
                    f"A {rule.scope_label} rule set by the firm matches this line: "
                    f"{rule.match_field.value} contains {rule.match_text!r}"
                    + (f", {rule.condition_label}" if rule.condition_label else "")
                    + "."
                    + (f" {rule.note}" if rule.note else "")
                ),
                basis=f"rule #{rule.id} v{rule.version} ({rule.scope_label})",
                source_document_id=entry.source_document_id,
                source_document_name=entry.source_document_name,
                confidence=Decimal("1.000"),
                # The firm decided this, not the model.
                origin=DecisionOrigin.HUMAN_CORRECTED,
            )
        )
        write_audit_event(
            db,
            action=AuditAction.RULE_APPLIED,
            actor_email="system",
            target_type="rule",
            target_id=rule.id,
            summary=f"Applied rule {rule.id} to run {run.id}",
            detail={
                "run_id": run.id,
                "scope": rule.scope.value,
                "replaced_account_code": previous_code,
                "split": rule.is_split,
            },
        )

    for line in entry.lines:
        # The gross value of the line is what an amount condition tests against; a line
        # has one side or the other, never both.
        gross = line.debit if line.debit else line.credit
        rule = resolve_rule(rules, line.description, line.account_name, gross)

        if rule is None:
            rebuilt.append(line)
            continue

        if rule.is_split:
            shares = allocate_rule(gross, rule.splits)
            if not shares:
                rebuilt.append(line)
                continue
            for split, share in shares:
                rebuilt.append(
                    JournalLine(
                        account_code=str(split.get("account_code") or "")[:60],
                        account_name=str(split.get("account_name") or "")[:300],
                        debit=share if line.debit else Decimal("0.00"),
                        credit=share if line.credit else Decimal("0.00"),
                        description=line.description,
                    )
                )
            replaced_any = True
            record(
                rule,
                f"Rule applied: split {line.account_name or 'a line'}",
                f"Split {gross} across "
                + ", ".join(f"{split.get('account_name')} {share}" for split, share in shares)
                + ".",
                previous_code=line.account_code,
            )
            continue

        already_right = line.account_name.strip().lower() == rule.account_name.strip().lower() and (
            not rule.account_code or line.account_code == rule.account_code
        )
        if already_right:
            rebuilt.append(line)
            continue

        previous_name, previous_code = line.account_name, line.account_code
        line.account_name = rule.account_name
        if rule.account_code:
            line.account_code = rule.account_code
        rebuilt.append(line)
        record(
            rule,
            f"Rule applied: {line.account_name}",
            f"Re-booked from {previous_name or 'an unnamed account'} to {rule.account_name}.",
            previous_code=previous_code,
        )

    # Only rewrite the collection when a split actually changed its shape. Re-booking
    # mutates the existing rows in place, and replacing the list for that would churn
    # every line's identity for no reason.
    if replaced_any:
        entry.lines[:] = rebuilt


def _period_label(period: FiscalPeriod | None) -> str:
    """How the period should read in the prompt, or "" when none is configured."""
    if period is None:
        return ""
    label = f"{period.start_date.isoformat()} to {period.end_date.isoformat()}"
    if period.label:
        label = f"{period.label} ({label})"
    return f"{label} — short year" if period.is_short_year else label


def _record_entries(
    db: Session,
    run: BookkeepingRun,
    payload: dict,
    briefs: list[DocumentBrief],
    threshold: Decimal,
    flags: list[ReviewFlag],
    rules: list[Rule],
    chart: list[Account] | None = None,
) -> list[JournalEntry]:
    chart = chart or []
    raw_entries = payload.get("journal_entries")
    if not isinstance(raw_entries, list):
        return []

    entries: list[JournalEntry] = []
    for raw in raw_entries[:MAX_ENTRIES]:
        if not isinstance(raw, dict):
            continue

        source_name = _text(raw, "source_document", 400)
        source = _match_document(briefs, source_name)
        confidence = _confidence(raw.get("confidence"))

        entry = JournalEntry(
            run_id=run.id,
            entry_date=_text(raw, "entry_date", 20),
            memo=_text(raw, "memo"),
            source_document_id=source.id if source else None,
            source_document_name=source_name,
            confidence=confidence,
        )

        raw_lines = raw.get("lines") if isinstance(raw.get("lines"), list) else []
        for raw_line in raw_lines[:MAX_LINES_PER_ENTRY]:
            if not isinstance(raw_line, dict):
                continue
            line_name = _text(raw_line, "account_name", 300)
            line_code = _text(raw_line, "account_code", 60)
            # Where the model named a real account, its code and name come from the chart
            # rather than from what the model typed. "Bank Charges" and "Bank charges" are
            # one account, and only the chart's spelling reconciles to the client's ledger.
            on_chart = resolve_account(chart, line_code, line_name) if chart else None
            entry.lines.append(
                JournalLine(
                    account_name=on_chart.name if on_chart else line_name,
                    account_code=on_chart.code if on_chart else line_code,
                    debit=_to_decimal(raw_line.get("debit")).quantize(CENT),
                    credit=_to_decimal(raw_line.get("credit")).quantize(CENT),
                    description=_text(raw_line, "description"),
                )
            )

        if not entry.lines:
            continue

        db.add(entry)
        entries.append(entry)
        _apply_rules_to_entry(db, run, entry, rules)

        # Balance is recomputed here rather than taken on trust.
        if not entry.balances:
            flags.append(
                ReviewFlag(
                    run_id=run.id,
                    kind=FlagKind.UNBALANCED_ENTRY,
                    title=f"Entry does not balance: {entry.memo[:120] or entry.entry_date}",
                    detail=(
                        f"Debits total {entry.total_debit}, credits total "
                        f"{entry.total_credit}. The entry is recorded as prepared so it "
                        f"can be corrected rather than lost."
                    ),
                    suggestion="Correct the entry, or reject it and re-run.",
                    confidence=confidence,
                    source_document_id=entry.source_document_id,
                    source_document_name=entry.source_document_name,
                    is_blocking=True,
                )
            )
        elif confidence < threshold:
            flags.append(
                ReviewFlag(
                    run_id=run.id,
                    kind=FlagKind.LOW_CONFIDENCE,
                    title=f"Low confidence entry: {entry.memo[:120] or entry.entry_date}",
                    detail=(
                        f"Confidence {confidence} is below the configured threshold "
                        f"{threshold}."
                    ),
                    suggestion="Confirm the treatment against the source document.",
                    confidence=confidence,
                    source_document_id=entry.source_document_id,
                    source_document_name=entry.source_document_name,
                    is_blocking=True,
                )
            )

    db.flush()
    for entry in entries:
        write_audit_event(
            db,
            action=AuditAction.JOURNAL_ENTRY_CREATED,
            actor_email="system",
            target_type="journal_entry",
            target_id=entry.id,
            summary=f"Prepared journal entry {entry.entry_date} for run {run.id}",
            detail={
                "run_id": run.id,
                "lines": len(entry.lines),
                "balances": entry.balances,
                "confidence": str(entry.confidence),
            },
        )
    return entries


def _record_decisions(
    db: Session,
    run: BookkeepingRun,
    payload: dict,
    briefs: list[DocumentBrief],
    threshold: Decimal,
    flags: list[ReviewFlag],
) -> list[AIDecision]:
    decisions: list[AIDecision] = []

    raw_decisions = payload.get("decisions")
    raw_list = list(raw_decisions) if isinstance(raw_decisions, list) else []

    # Classifications are decisions too — recording them separately would mean half the
    # reasoning lived somewhere the audit page does not look.
    raw_classifications = payload.get("account_classifications")
    if isinstance(raw_classifications, list):
        for raw in raw_classifications:
            if not isinstance(raw, dict):
                continue
            raw_list.append(
                {
                    "subject": f"Account: {raw.get('account_name', '')}",
                    "decision": raw.get("treatment", ""),
                    "reasoning": raw.get("category", ""),
                    "basis": raw.get("basis", ""),
                    "source_document": raw.get("source_document", ""),
                    "confidence": raw.get("confidence"),
                }
            )

    for raw in raw_list[:MAX_DECISIONS]:
        if not isinstance(raw, dict):
            continue
        source_name = _text(raw, "source_document", 400)
        source = _match_document(briefs, source_name)
        confidence = _confidence(raw.get("confidence"))

        decision = AIDecision(
            run_id=run.id,
            subject=_text(raw, "subject", 400),
            decision=_text(raw, "decision"),
            reasoning=_text(raw, "reasoning"),
            basis=_text(raw, "basis", 400),
            source_document_id=source.id if source else None,
            source_document_name=source_name,
            confidence=confidence,
        )
        db.add(decision)
        decisions.append(decision)

        if confidence < threshold and decision.subject:
            flags.append(
                ReviewFlag(
                    run_id=run.id,
                    kind=FlagKind.LOW_CONFIDENCE,
                    title=f"Low confidence: {decision.subject[:180]}",
                    detail=(
                        f"{decision.decision[:400]}\n\nConfidence {confidence} is below "
                        f"the threshold {threshold}."
                    ),
                    suggestion="Confirm or correct this classification.",
                    confidence=confidence,
                    source_document_id=decision.source_document_id,
                    source_document_name=source_name,
                    # Advisory: a low-confidence classification is worth a look but does
                    # not by itself mean the package is wrong. Entries are the blocking case.
                    is_blocking=False,
                )
            )

    db.flush()
    if decisions:
        write_audit_event(
            db,
            action=AuditAction.AI_DECISION_RECORDED,
            actor_email="system",
            target_type="bookkeeping_run",
            target_id=run.id,
            summary=f"Recorded {len(decisions)} AI decision(s) for run {run.id}",
            detail={"count": len(decisions)},
        )
    return decisions


def _model_flags(
    db: Session, run: BookkeepingRun, payload: dict, briefs: list[DocumentBrief]
) -> list[ReviewFlag]:
    raw_flags = payload.get("flags")
    if not isinstance(raw_flags, list):
        return []

    flags: list[ReviewFlag] = []
    for raw in raw_flags[:MAX_FLAGS]:
        if not isinstance(raw, dict):
            continue
        try:
            kind = FlagKind(str(raw.get("kind", "")).strip().lower())
        except ValueError:
            kind = FlagKind.UNCERTAIN_ENTRY

        source_name = _text(raw, "source_document", 400)
        source = _match_document(briefs, source_name)
        flags.append(
            ReviewFlag(
                run_id=run.id,
                kind=kind,
                title=_text(raw, "title", 400) or kind.value.replace("_", " ").capitalize(),
                detail=_text(raw, "detail"),
                suggestion=_text(raw, "suggestion"),
                confidence=_confidence(raw.get("confidence")) if "confidence" in raw else None,
                source_document_id=source.id if source else None,
                source_document_name=source_name,
                is_blocking=bool(raw.get("is_blocking", True)),
            )
        )
    return flags


def _record_missing_information(db: Session, run: BookkeepingRun, payload: dict) -> None:
    """Queue a staff-mediated client request for anything the client still owes.

    Note what this does *not* do: it does not email anyone. It opens a request in the
    missing-information queue, which a staff member reviews and forwards. The quiet-period
    batching in `app/services/client_requests.py` collapses several runs' worth of
    requests into one message (spec item 8).
    """
    raw_items = payload.get("missing_information")
    if not isinstance(raw_items, list) or not raw_items:
        return

    items = [
        {
            "description": str(raw.get("description", "")).strip()[:500],
            "period": str(raw.get("period", "")).strip()[:60],
        }
        for raw in raw_items
        if isinstance(raw, dict) and str(raw.get("description", "")).strip()
    ]
    if not items:
        return

    from app.services.client_requests import open_or_extend_request

    open_or_extend_request(
        db,
        client_ref=run.client_ref,
        client_name=run.client_name,
        work_item_ref=run.work_item_ref,
        work_item_title=run.work_item_title,
        missing_items=items,
    )


def _final_status(review_mode: ReviewMode, blocking_flags: int) -> RunStatus:
    """Spec item 3 and item 10, together.

    A blocking flag always means human review, whatever the review mode says. Auto-upload
    is a statement about clean runs, not permission to upload work the system itself
    identified as unresolved.
    """
    if blocking_flags:
        return RunStatus.NEEDS_REVIEW
    if review_mode is ReviewMode.HUMAN_REVIEW_REQUIRED:
        return RunStatus.NEEDS_REVIEW
    return RunStatus.READY


def _off_chart_flags(
    run: BookkeepingRun, entries: list[JournalEntry], chart: list[Account]
) -> list[ReviewFlag]:
    """One flag per account the model used that is not on the client's chart.

    Blocking, because an entry posted to an account the client's ledger does not contain
    cannot be imported and cannot be reconciled — it has to be resolved by adding the
    account or by re-pointing the entry, and both are decisions for a person.

    Silent when the client has no chart loaded: that is a configuration gap, not a defect
    in this run's work, and flagging every account of every run would bury the real ones.
    """
    if not chart:
        return []

    unknown: dict[str, str] = {}
    for entry in entries:
        for line in entry.lines:
            if resolve_account(chart, line.account_code, line.account_name) is not None:
                continue
            label = " ".join(part for part in (line.account_code, line.account_name) if part)
            if label:
                unknown.setdefault(label, entry.memo or "")

    return [
        ReviewFlag(
            run_id=run.id,
            kind=FlagKind.UNKNOWN_ACCOUNT,
            title=f"{label!r} is not on the chart of accounts",
            detail=(
                "An entry posts to this account, but the client's chart does not contain "
                f"it.{f' Entry: {memo}' if memo else ''}"
            ),
            suggestion=(
                "Add the account to the chart if it is real, or correct the entry to post "
                "to an existing account."
            ),
            is_blocking=True,
        )
        for label, memo in sorted(unknown.items())
    ]


def _out_of_period_flags(
    run: BookkeepingRun, entries: list[JournalEntry], period: FiscalPeriod | None
) -> list[ReviewFlag]:
    """Flag entries dated outside the period of account.

    A transaction dated after the year end belongs to next year; one dated before it
    belongs to a year that may already have been filed. Either way the entry is in the
    wrong set of books, and posting it here overstates or understates the year by exactly
    its amount.
    """
    if period is None:
        return []

    flags: list[ReviewFlag] = []
    for entry in entries:
        try:
            when = date.fromisoformat((entry.entry_date or "").strip()[:10])
        except ValueError:
            # An unreadable date is a different problem, and the model is already asked
            # for YYYY-MM-DD; flagging it as out-of-period would misdescribe it.
            continue
        if period.contains(when):
            continue
        flags.append(
            ReviewFlag(
                run_id=run.id,
                kind=FlagKind.UNCERTAIN_ENTRY,
                title=f"Entry dated {when.isoformat()} falls outside the period",
                detail=(
                    f"The period of account is {period.start_date} to {period.end_date}"
                    f"{f' ({period.label})' if period.label else ''}. "
                    f"This entry is dated {when.isoformat()}: {entry.memo or 'no memo'}."
                ),
                suggestion=(
                    "Correct the date if it is wrong, or move the entry to the year it "
                    "belongs to."
                ),
                is_blocking=True,
            )
        )
    return flags


def _variance_flags(
    db: Session, run: BookkeepingRun, resolved: EffectiveSettings
) -> list[ReviewFlag]:
    """Flag accounts that moved materially against last year.

    Spec item 9 asks for a structural comparison against the prior year, and the model is
    told to raise `prior_year_variance` itself. This does it arithmetically as well,
    because the model only sees the documents it was given: an account that moved $95,000
    because a whole quarter's invoices never arrived is invisible in the documents and
    obvious in the balances.

    Not blocking. A large movement is usually a real thing that happened to the business,
    and stopping the package for every one of them would make the flag worthless. It is
    raised so a person looks and either explains it or does not.
    """
    report = compare_to_prior_year(
        db,
        run,
        threshold_amount=resolved.variance_threshold_amount,
        threshold_percent=resolved.variance_threshold_percent,
    )
    if not report.checked or not report.flagged:
        return []

    flags: list[ReviewFlag] = []
    for line in report.flagged[:50]:
        if line.is_new_account:
            title = f"{line.account_name} is new this year ({line.current})"
            previous = report.prior_label or "the prior year"
            detail = (
                f"There was no balance on this account in {previous}, and there is "
                f"{line.current} now."
            )
        elif line.disappeared:
            title = f"{line.account_name} has no balance this year (was {line.prior})"
            detail = (
                f"This account carried {line.prior} in "
                f"{report.prior_label or 'the prior year'} and is nil now."
            )
        else:
            percent = f" ({line.percent}%)" if line.percent is not None else ""
            title = f"{line.account_name} moved {line.change}{percent}"
            detail = (
                f"{report.prior_label or 'Prior year'}: {line.prior}. "
                f"This year: {line.current}. Change: {line.change}{percent}."
            )

        flags.append(
            ReviewFlag(
                run_id=run.id,
                kind=FlagKind.PRIOR_YEAR_VARIANCE,
                title=title[:400],
                detail=detail,
                suggestion=(
                    "Check this is a real change in the business rather than a "
                    "misposting or a missing document, and note the explanation."
                ),
                # Deliberately not blocking: see the docstring.
                is_blocking=False,
            )
        )
    return flags
