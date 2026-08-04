"""Request and response models.

Note what is absent: no schema exposes `password_hash`, and no schema echoes a password
back. The only place a password appears is as write-only input.
"""

from __future__ import annotations

from datetime import date, datetime
from decimal import Decimal

from pydantic import BaseModel, ConfigDict, EmailStr, Field

from app.models.account import AccountType
from app.models.client import ReviewMode
from app.models.deletion import DeletionScope
from app.models.document import DocumentKind, DocumentSource
from app.models.entry_template import TemplateScope
from app.models.rule import MatchField, RuleScope
from app.models.sign_off import SignOffRole
from app.models.tax import TaxRole
from app.models.user import Role
from app.models.work_item import SyncState

# --- Auth -----------------------------------------------------------------


class LoginRequest(BaseModel):
    email: EmailStr
    password: str = Field(min_length=1)


class PasswordChangeRequest(BaseModel):
    current_password: str = Field(min_length=1)
    new_password: str = Field(min_length=1)


# --- Users ----------------------------------------------------------------


class UserRead(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: int
    email: EmailStr
    full_name: str
    role: Role
    is_active: bool
    must_change_password: bool
    created_at: datetime
    last_login_at: datetime | None


class UserCreateRequest(BaseModel):
    email: EmailStr
    full_name: str = ""
    password: str = Field(min_length=1)
    role: Role = Role.STAFF


class UserUpdateRequest(BaseModel):
    full_name: str | None = None
    role: Role | None = None
    is_active: bool | None = None


class AdminPasswordResetRequest(BaseModel):
    new_password: str = Field(min_length=1)


# --- Audit ----------------------------------------------------------------


class AuditEventRead(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: int
    occurred_at: datetime
    action: str
    actor_email: str
    target_type: str
    target_id: str
    summary: str
    detail: dict

    @classmethod
    def from_event(cls, event) -> AuditEventRead:
        return cls(
            id=event.id,
            occurred_at=event.occurred_at,
            action=event.action.value,
            actor_email=event.actor_email,
            target_type=event.target_type,
            target_id=event.target_id,
            summary=event.summary,
            detail=event.detail or {},
        )


# --- Karbon capabilities --------------------------------------------------


class CapabilityRead(BaseModel):
    key: str
    question: str
    status: str
    detail: str
    consequence: str


class CapabilityReport(BaseModel):
    configured: bool
    checked_at: datetime | None
    capabilities: list[CapabilityRead]
    blocking: list[str] = Field(
        default_factory=list,
        description="Capability keys that are unsupported or unresolved.",
    )


# --- Documents ------------------------------------------------------------


class DocumentRead(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: int
    filename: str
    content_type: str
    size_bytes: int
    sha256: str
    source: DocumentSource
    kind: DocumentKind
    client_ref: str
    work_item_ref: str
    tax_year: str
    received_at: datetime
    is_deleted: bool
    deleted_at: datetime | None
    deletion_reason: str


class DocumentDeleteRequest(BaseModel):
    reason: str = Field(
        min_length=3,
        max_length=500,
        description="Why this is being deleted. Recorded permanently in the audit trail.",
    )


class StorageUsageRead(BaseModel):
    backend: str
    object_count: int
    total_bytes: int
    total_megabytes: float
    live_documents: int
    deleted_documents: int
    capacity_target: int
    percent_of_target: float
    detail: str = ""


# --- Work items -----------------------------------------------------------


class WorkItemRead(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: int
    karbon_key: str
    title: str
    client_ref: str
    client_name: str
    assignee_email: str
    karbon_status: str
    in_scope: bool
    scope_is_pinned: bool
    matched_pattern: str
    # The most specific level of the review-mode hierarchy. Null means inherit from the
    # client, then the firm (spec item 3).
    review_mode: ReviewMode | None
    sync_state: SyncState
    last_synced_at: datetime | None
    last_sync_error: str
    documents_ingested: int
    first_seen_at: datetime


class WorkItemScopeUpdate(BaseModel):
    in_scope: bool
    # Pinning stops the next discovery run from undoing a deliberate decision.
    pin: bool = True


class WorkItemReviewModeUpdate(BaseModel):
    """Null clears the override so the client's setting applies again."""

    review_mode: ReviewMode | None = None


class SyncResult(BaseModel):
    skipped: int = 0
    synced: int = 0
    failed: int = 0
    documents: int = 0
    error: str = ""


# --- Client requests (missing information, routed via staff) --------------


class MissingItem(BaseModel):
    """One thing the client needs to provide.

    Written in plain language: this text is rendered into the message the client reads,
    so it must not carry internal technical detail.
    """

    description: str = Field(min_length=1, max_length=500)
    period: str = Field(default="", max_length=100)


class ClientRequestCreate(BaseModel):
    client_ref: str = Field(min_length=1, max_length=120)
    client_name: str = Field(default="", max_length=300)
    work_item_ref: str = Field(default="", max_length=120)
    work_item_title: str = Field(default="", max_length=400)
    missing_items: list[MissingItem]
    assignee_email: str = Field(default="", max_length=320)


class MarkSentRequest(BaseModel):
    note: str = Field(default="", max_length=500)


class ClientRequestRead(BaseModel):
    id: int
    client_ref: str
    client_name: str
    work_item_ref: str
    work_item_title: str
    status: str
    missing_items: list[dict]
    draft_subject: str
    draft_body: str
    assigned_to_email: str | None
    assignment_reason: str
    delivered_via: list[str]
    created_at: datetime
    quiet_period_ends_at: datetime | None
    sent_to_staff_at: datetime | None
    marked_sent_at: datetime | None

    @classmethod
    def from_model(cls, model) -> ClientRequestRead:
        return cls(
            id=model.id,
            client_ref=model.client_ref,
            client_name=model.client_name,
            work_item_ref=model.work_item_ref,
            work_item_title=model.work_item_title,
            status=model.status.value,
            missing_items=list(model.missing_items or []),
            draft_subject=model.draft_subject,
            draft_body=model.draft_body,
            assigned_to_email=model.assigned_to.email if model.assigned_to else None,
            assignment_reason=model.assignment_reason,
            delivered_via=list(model.delivered_via or []),
            created_at=model.created_at,
            quiet_period_ends_at=model.quiet_period_ends_at,
            sent_to_staff_at=model.sent_to_staff_at,
            marked_sent_at=model.marked_sent_at,
        )


# --- Clients (Phase 3) ----------------------------------------------------


class ClientRead(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: int
    client_ref: str
    name: str
    country: str
    tax_type: str
    client_type: str
    bookkeeping_workflow: str
    fiscal_year_end: str
    review_mode: ReviewMode | None
    confidence_threshold: float | None
    automation_paused: bool
    pause_reason: str
    notes: str
    created_at: datetime
    updated_at: datetime


class ClientUpdate(BaseModel):
    """Every field optional, and null means "inherit".

    `exclude_unset` at the call site distinguishes "not supplied" from "explicitly cleared",
    which is the whole point of an override that can be removed.
    """

    name: str | None = Field(default=None, max_length=300)
    country: str | None = Field(default=None, max_length=2)
    tax_type: str | None = Field(default=None, max_length=60)
    client_type: str | None = Field(default=None, max_length=60)
    bookkeeping_workflow: str | None = Field(default=None, max_length=80)
    fiscal_year_end: str | None = Field(default=None, max_length=5)
    review_mode: ReviewMode | None = None
    confidence_threshold: float | None = Field(default=None, ge=0, le=1)
    automation_paused: bool | None = None
    pause_reason: str | None = Field(default=None, max_length=1000)
    notes: str | None = Field(default=None, max_length=5000)


class EffectiveSettingsRead(BaseModel):
    """Resolved settings, with the source of each value.

    The source strings exist so the UI can explain *why* a value is what it is, rather
    than showing a number nobody can trace.
    """

    review_mode: ReviewMode
    review_mode_source: str
    confidence_threshold: float
    confidence_threshold_source: str
    automation_paused: bool
    paused_reason: str


class PriorYearDocumentRead(BaseModel):
    document_id: int
    filename: str
    content_type: str
    size_bytes: int
    role: str
    readable: bool
    reason: str


class PriorYearPackageRead(BaseModel):
    id: int
    client_ref: str
    label: str
    tax_year: str
    source: str
    source_work_item_ref: str
    source_work_item_title: str
    is_pinned: bool
    pinned_by_email: str | None
    pinned_at: datetime | None
    period_end: datetime | None
    notes: str
    created_at: datetime
    document_count: int

    @classmethod
    def from_model(cls, model) -> PriorYearPackageRead:
        return cls(
            id=model.id,
            client_ref=model.client_ref,
            label=model.label,
            tax_year=model.tax_year,
            source=model.source.value,
            source_work_item_ref=model.source_work_item_ref,
            source_work_item_title=model.source_work_item_title,
            is_pinned=model.is_pinned,
            pinned_by_email=model.pinned_by.email if model.pinned_by else None,
            pinned_at=model.pinned_at,
            period_end=model.period_end,
            notes=model.notes,
            created_at=model.created_at,
            document_count=len(model.documents),
        )


class PriorYearPackageCreate(BaseModel):
    client_ref: str = Field(min_length=1, max_length=120)
    label: str = Field(default="", max_length=300)
    tax_year: str = Field(default="", max_length=20)
    notes: str = Field(default="", max_length=5000)
    document_ids: list[int] = Field(default_factory=list)


class PriorYearPinRequest(BaseModel):
    pinned: bool = True


class PriorYearDocumentsRequest(BaseModel):
    document_ids: list[int] = Field(min_length=1)
    role: str = Field(default="", max_length=60)


class BaselineSelection(BaseModel):
    package: PriorYearPackageRead | None
    reason: str
    readiness: dict


# --- AI bookkeeping runs (Phase 4) ----------------------------------------


class JournalLineRead(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: int
    account_name: str
    account_code: str
    debit: Decimal
    credit: Decimal
    description: str


class JournalEntryRead(BaseModel):
    id: int
    run_id: int
    entry_date: str
    memo: str
    source_document_id: int | None
    source_document_name: str
    confidence: Decimal
    review_status: str
    review_note: str
    reviewed_at: datetime | None
    lines: list[JournalLineRead]
    total_debit: Decimal
    total_credit: Decimal
    balances: bool
    # Whether a person has changed this entry, and what the model originally proposed.
    # Both are shown in the dashboard so a reviewer can always see the machine's answer
    # next to the one that replaced it.
    was_edited: bool
    edited_at: datetime | None
    edited_by_email: str | None
    edit_note: str
    original_proposal: dict | None

    @classmethod
    def from_model(cls, model) -> JournalEntryRead:
        return cls(
            id=model.id,
            run_id=model.run_id,
            entry_date=model.entry_date,
            memo=model.memo,
            source_document_id=model.source_document_id,
            source_document_name=model.source_document_name,
            confidence=model.confidence,
            review_status=model.review_status.value,
            review_note=model.review_note,
            reviewed_at=model.reviewed_at,
            lines=[JournalLineRead.model_validate(line) for line in model.lines],
            total_debit=model.total_debit,
            total_credit=model.total_credit,
            balances=model.balances,
            was_edited=model.was_edited,
            edited_at=model.edited_at,
            edited_by_email=model.edited_by.email if model.edited_by else None,
            edit_note=model.edit_note,
            original_proposal=model.original_proposal,
        )


class AIDecisionRead(BaseModel):
    id: int
    run_id: int
    subject: str
    decision: str
    reasoning: str
    basis: str
    source_document_id: int | None
    source_document_name: str
    confidence: Decimal
    origin: str
    reviewed_at: datetime | None

    @classmethod
    def from_model(cls, model) -> AIDecisionRead:
        return cls(
            id=model.id,
            run_id=model.run_id,
            subject=model.subject,
            decision=model.decision,
            reasoning=model.reasoning,
            basis=model.basis,
            source_document_id=model.source_document_id,
            source_document_name=model.source_document_name,
            confidence=model.confidence,
            origin=model.origin.value,
            reviewed_at=model.reviewed_at,
        )


class ReviewFlagRead(BaseModel):
    id: int
    run_id: int
    kind: str
    status: str
    is_blocking: bool
    title: str
    detail: str
    suggestion: str
    confidence: Decimal | None
    source_document_id: int | None
    source_document_name: str
    resolution: str
    resolved_by_email: str | None
    resolved_at: datetime | None
    created_at: datetime

    @classmethod
    def from_model(cls, model) -> ReviewFlagRead:
        return cls(
            id=model.id,
            run_id=model.run_id,
            kind=model.kind.value,
            status=model.status.value,
            is_blocking=model.is_blocking,
            title=model.title,
            detail=model.detail,
            suggestion=model.suggestion,
            confidence=model.confidence,
            source_document_id=model.source_document_id,
            source_document_name=model.source_document_name,
            resolution=model.resolution,
            resolved_by_email=model.resolved_by.email if model.resolved_by else None,
            resolved_at=model.resolved_at,
            created_at=model.created_at,
        )


class RunRead(BaseModel):
    id: int
    work_item_ref: str
    work_item_title: str
    client_ref: str
    client_name: str
    status: str
    prior_year_package_id: int | None
    baseline_reason: str
    documents_considered: int
    documents_unreadable: int
    prior_year_documents: int
    model: str
    confidence_threshold: Decimal | None
    average_confidence: Decimal | None
    review_mode: str
    validation: dict
    summary: str
    error: str
    started_at: datetime
    finished_at: datetime | None
    duration_seconds: float | None
    triggered_by_email: str | None
    approved_by_email: str | None
    approved_at: datetime | None
    entry_count: int
    decision_count: int
    open_flag_count: int
    blocking_flag_count: int

    @classmethod
    def from_model(cls, model) -> RunRead:
        open_flags = [flag for flag in model.flags if flag.status.value == "open"]
        return cls(
            id=model.id,
            work_item_ref=model.work_item_ref,
            work_item_title=model.work_item_title,
            client_ref=model.client_ref,
            client_name=model.client_name,
            status=model.status.value,
            prior_year_package_id=model.prior_year_package_id,
            baseline_reason=model.baseline_reason,
            documents_considered=model.documents_considered,
            documents_unreadable=model.documents_unreadable,
            prior_year_documents=model.prior_year_documents,
            model=model.model,
            confidence_threshold=model.confidence_threshold,
            average_confidence=model.average_confidence,
            review_mode=model.review_mode,
            validation=dict(model.validation or {}),
            summary=model.summary,
            error=model.error,
            started_at=model.started_at,
            finished_at=model.finished_at,
            duration_seconds=model.duration_seconds,
            triggered_by_email=model.triggered_by.email if model.triggered_by else None,
            approved_by_email=model.approved_by.email if model.approved_by else None,
            approved_at=model.approved_at,
            entry_count=len(model.journal_entries),
            decision_count=len(model.decisions),
            open_flag_count=len(open_flags),
            blocking_flag_count=len([flag for flag in open_flags if flag.is_blocking]),
        )


class RunCreate(BaseModel):
    work_item_id: int


class RuleFromCorrection(BaseModel):
    """Save this correction as a rule, so the system does it itself next time.

    Optional on every correction endpoint: a reviewer fixing a one-off should not have to
    decline a rule, and a reviewer fixing something recurring should not have to navigate
    to another page to record it.
    """

    scope: RuleScope
    match_text: str = Field(min_length=1, max_length=300)
    account_name: str = Field(min_length=1, max_length=300)
    account_code: str = Field(default="", max_length=60)
    match_field: MatchField = MatchField.DESCRIPTION
    note: str = Field(default="", max_length=2000)
    # Optional refinements. A rule with neither an amount condition nor allocations
    # behaves exactly as it did before these existed.
    min_amount: Decimal | None = None
    max_amount: Decimal | None = None
    allocations: list[RuleAllocationInput] = []


class FlagResolveRequest(BaseModel):
    resolution: str = Field(min_length=1, max_length=2000)
    dismiss: bool = False
    learn: RuleFromCorrection | None = None


class EntryReviewRequest(BaseModel):
    approve: bool
    note: str = Field(default="", max_length=2000)
    learn: RuleFromCorrection | None = None


class RunDecisionRequest(BaseModel):
    approve: bool
    note: str = Field(default="", max_length=2000)


# --- Generated output packages (Phase 5) ----------------------------------


class OutputPackageRead(BaseModel):
    id: int
    run_id: int
    work_item_ref: str
    client_ref: str
    client_name: str
    document_id: int | None
    filename: str
    size_bytes: int
    sha256: str
    state: str
    validation: dict
    validation_passed: bool
    upload_state: str
    karbon_document_id: str
    upload_error: str
    uploaded_at: datetime | None
    uploaded_by_email: str | None
    generated_at: datetime
    generated_by_email: str | None
    decided_at: datetime | None
    decided_by_email: str | None
    decision_note: str
    # Why this package cannot go to Karbon right now, empty when nothing stops it. Computed
    # per request rather than stored, because the answer changes as flags are resolved.
    blocked_reasons: list[str] = Field(default_factory=list)

    @classmethod
    def from_model(cls, model, blocked_reasons: list[str] | None = None) -> OutputPackageRead:
        return cls(
            id=model.id,
            run_id=model.run_id,
            work_item_ref=model.work_item_ref,
            client_ref=model.client_ref,
            client_name=model.client_name,
            document_id=model.document_id,
            filename=model.filename,
            size_bytes=model.size_bytes,
            sha256=model.sha256,
            state=model.state.value,
            validation=dict(model.validation or {}),
            validation_passed=model.validation_passed,
            upload_state=model.upload_state.value,
            karbon_document_id=model.karbon_document_id,
            upload_error=model.upload_error,
            uploaded_at=model.uploaded_at,
            uploaded_by_email=model.uploaded_by.email if model.uploaded_by else None,
            generated_at=model.generated_at,
            generated_by_email=model.generated_by.email if model.generated_by else None,
            decided_at=model.decided_at,
            decided_by_email=model.decided_by.email if model.decided_by else None,
            decision_note=model.decision_note,
            blocked_reasons=blocked_reasons or [],
        )


class OutputGenerateRequest(BaseModel):
    run_id: int


class OutputDecisionRequest(BaseModel):
    approve: bool
    note: str = Field(default="", max_length=2000)


# --- Rules and settings (Phase 6) -----------------------------------------


class RuleAllocationInput(BaseModel):
    """One slice of a split rule. Percentages are weights: 2 and 1 means two thirds."""

    account_code: str = Field(default="", max_length=60)
    account_name: str = Field(min_length=1, max_length=300)
    percent: Decimal = Field(gt=0)


class RuleRead(BaseModel):
    id: int
    scope: str
    scope_label: str
    client_ref: str
    work_item_ref: str
    match_field: str
    match_text: str
    account_name: str
    account_code: str
    note: str
    min_amount: Decimal | None
    max_amount: Decimal | None
    condition_label: str
    allocations: list[RuleAllocationInput]
    is_split: bool
    status: str
    version: int
    supersedes_id: int | None
    source_run_id: int | None
    source_flag_id: int | None
    source_entry_id: int | None
    created_at: datetime
    created_by_email: str | None
    decided_at: datetime | None
    decided_by_email: str | None
    decision_note: str
    times_applied: int
    last_applied_at: datetime | None

    @classmethod
    def from_model(cls, model) -> RuleRead:
        return cls(
            id=model.id,
            scope=model.scope.value,
            scope_label=model.scope_label,
            client_ref=model.client_ref,
            work_item_ref=model.work_item_ref,
            match_field=model.match_field.value,
            match_text=model.match_text,
            account_name=model.account_name,
            account_code=model.account_code,
            note=model.note,
            min_amount=model.min_amount,
            max_amount=model.max_amount,
            condition_label=model.condition_label,
            allocations=[
                RuleAllocationInput(**allocation) for allocation in model.splits
            ],
            is_split=model.is_split,
            status=model.status.value,
            version=model.version,
            supersedes_id=model.supersedes_id,
            source_run_id=model.source_run_id,
            source_flag_id=model.source_flag_id,
            source_entry_id=model.source_entry_id,
            created_at=model.created_at,
            created_by_email=model.created_by.email if model.created_by else None,
            decided_at=model.decided_at,
            decided_by_email=model.decided_by.email if model.decided_by else None,
            decision_note=model.decision_note,
            times_applied=model.times_applied,
            last_applied_at=model.last_applied_at,
        )


class RuleCreateRequest(BaseModel):
    scope: RuleScope
    match_text: str = Field(min_length=1, max_length=300)
    account_name: str = Field(min_length=1, max_length=300)
    account_code: str = Field(default="", max_length=60)
    match_field: MatchField = MatchField.DESCRIPTION
    client_ref: str = Field(default="", max_length=120)
    work_item_ref: str = Field(default="", max_length=120)
    note: str = Field(default="", max_length=2000)
    source_run_id: int | None = None
    source_flag_id: int | None = None
    source_entry_id: int | None = None
    # Optional refinements. A rule with neither an amount condition nor allocations
    # behaves exactly as it did before these existed.
    min_amount: Decimal | None = None
    max_amount: Decimal | None = None
    allocations: list[RuleAllocationInput] = []


class RuleReviseRequest(BaseModel):
    """Every field optional: an edit changes what it names and keeps the rest."""

    match_text: str | None = Field(default=None, max_length=300)
    account_name: str | None = Field(default=None, max_length=300)
    account_code: str | None = Field(default=None, max_length=60)
    match_field: MatchField | None = None
    note: str | None = Field(default=None, max_length=2000)
    # Optional refinements. A rule with neither an amount condition nor allocations
    # behaves exactly as it did before these existed.
    min_amount: Decimal | None = None
    max_amount: Decimal | None = None
    allocations: list[RuleAllocationInput] = []


class RuleDecisionRequest(BaseModel):
    approve: bool
    note: str = Field(default="", max_length=2000)


class RuleRetireRequest(BaseModel):
    note: str = Field(default="", max_length=2000)


class SettingRead(BaseModel):
    key: str
    label: str
    kind: str
    description: str
    value: object
    default: object
    source: str
    env_var: str
    updated_at: datetime | None
    updated_by_email: str | None
    note: str


class SettingWriteRequest(BaseModel):
    value: object
    note: str = Field(default="", max_length=500)


class PauseRequest(BaseModel):
    paused: bool
    reason: str = Field(default="", max_length=500)


# --- Deletion and privacy (Phase 7) ---------------------------------------


class DeletionPlanRequest(BaseModel):
    scope: DeletionScope
    target: str = Field(min_length=1, max_length=200)


class DeletionExecuteRequest(BaseModel):
    scope: DeletionScope
    target: str = Field(min_length=1, max_length=200)
    reason: str = Field(
        min_length=3,
        max_length=4000,
        description="Recorded permanently. This is the one action nobody can undo.",
    )
    # Firm-wide rules learned from this client are firm policy now; removing them changes
    # how other clients are booked, so it has to be asked for explicitly.
    include_firm_wide_rules: bool = False
    # The caller echoes back the counts it was shown. If the data changed in between, the
    # deletion is refused rather than silently removing more than the operator agreed to.
    confirm_documents: int | None = None
    confirm_runs: int | None = None


class DeletionRecordRead(BaseModel):
    id: int
    scope: str
    target: str
    target_label: str
    reason: str
    documents_purged: int
    bytes_purged: int
    runs_deleted: int
    journal_entries_deleted: int
    decisions_deleted: int
    flags_deleted: int
    outputs_deleted: int
    client_requests_deleted: int
    rules_deleted: int
    rules_retained: int
    warnings: list[str]
    requested_at: datetime
    requested_by_email: str

    @classmethod
    def from_model(cls, model) -> DeletionRecordRead:
        return cls(
            id=model.id,
            scope=model.scope.value,
            target=model.target,
            target_label=model.target_label,
            reason=model.reason,
            documents_purged=model.documents_purged,
            bytes_purged=model.bytes_purged,
            runs_deleted=model.runs_deleted,
            journal_entries_deleted=model.journal_entries_deleted,
            decisions_deleted=model.decisions_deleted,
            flags_deleted=model.flags_deleted,
            outputs_deleted=model.outputs_deleted,
            client_requests_deleted=model.client_requests_deleted,
            rules_deleted=model.rules_deleted,
            rules_retained=model.rules_retained,
            warnings=list(model.warnings or []),
            requested_at=model.requested_at,
            requested_by_email=model.requested_by_email,
        )


# --- Fiscal periods -------------------------------------------------------


class FiscalPeriodRead(BaseModel):
    id: int
    client_ref: str
    label: str
    start_date: date
    end_date: date
    status: str
    days: int
    is_short_year: bool
    locked_at: datetime | None
    locked_by_email: str | None
    lock_note: str
    notes: str

    @classmethod
    def from_model(cls, model) -> FiscalPeriodRead:
        return cls(
            id=model.id,
            client_ref=model.client_ref,
            label=model.label,
            start_date=model.start_date,
            end_date=model.end_date,
            status=model.status.value,
            days=model.days,
            is_short_year=model.is_short_year,
            locked_at=model.locked_at,
            locked_by_email=model.locked_by.email if model.locked_by else None,
            lock_note=model.lock_note,
            notes=model.notes,
        )


class FiscalPeriodCreate(BaseModel):
    start_date: date
    end_date: date
    label: str = Field(default="", max_length=120)
    notes: str = ""


class FiscalPeriodUpdate(BaseModel):
    start_date: date | None = None
    end_date: date | None = None
    label: str | None = Field(default=None, max_length=120)
    notes: str | None = None


class FiscalPeriodLockRequest(BaseModel):
    note: str = ""


class ProposedPeriod(BaseModel):
    """What the next period probably is. A suggestion, never applied on its own."""

    start_date: date | None
    end_date: date | None
    label: str
    reason: str


# --- Chart of accounts ----------------------------------------------------


class AccountRead(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: int
    client_ref: str
    code: str
    name: str
    type: AccountType
    gifi_code: str
    tax_role: TaxRole
    is_active: bool
    notes: str


class AccountCreate(BaseModel):
    code: str = Field(min_length=1, max_length=60)
    name: str = Field(min_length=1, max_length=300)
    type: AccountType
    gifi_code: str = Field(default="", max_length=10)
    tax_role: TaxRole = TaxRole.NONE
    notes: str = ""


class AccountUpdate(BaseModel):
    code: str | None = Field(default=None, min_length=1, max_length=60)
    name: str | None = Field(default=None, min_length=1, max_length=300)
    type: AccountType | None = None
    gifi_code: str | None = Field(default=None, max_length=10)
    tax_role: TaxRole | None = None
    is_active: bool | None = None
    notes: str | None = None


class ChartImportRead(BaseModel):
    created: int
    updated: int
    unchanged: int
    total: int
    skipped: list[str]
    warnings: list[str]


# --- Editing a journal entry ----------------------------------------------


class JournalLineInput(BaseModel):
    """One line as a person wants it to be.

    Both `debit` and `credit` are accepted rather than one signed amount, because that is
    how an accountant reads and writes an entry, and converting to a sign at the boundary
    is where a mistake would be invisible.
    """

    account_code: str = Field(default="", max_length=60)
    account_name: str = Field(default="", max_length=300)
    debit: Decimal = Decimal("0")
    credit: Decimal = Decimal("0")
    description: str = ""


class JournalEntryUpdate(BaseModel):
    """A correction. Any field left unset is unchanged; `lines` replaces all lines."""

    entry_date: str | None = Field(default=None, max_length=20)
    memo: str | None = None
    lines: list[JournalLineInput] | None = None
    note: str = Field(default="", description="Why the entry was changed.")
    save_as_rule: RuleFromCorrection | None = None


class JournalEntryEditRead(BaseModel):
    """The corrected entry, plus anything the accountant should know about it.

    Warnings are carried alongside rather than raised, because "this does not balance yet"
    and "that account is not on the chart" are things to say during a correction, not
    reasons to refuse one.
    """

    entry: JournalEntryRead
    warnings: list[str] = []
    rule_id: int | None = None


# --- Trial balance --------------------------------------------------------


class TrialBalanceLineRead(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    account_code: str
    account_name: str
    debit: Decimal
    credit: Decimal


class TrialBalanceRead(BaseModel):
    id: int
    client_ref: str
    period_id: int | None
    kind: str
    label: str
    source_filename: str
    imported_at: datetime
    imported_by_email: str | None
    line_count: int
    total_debit: Decimal
    total_credit: Decimal
    balances: bool
    out_by: Decimal
    lines: list[TrialBalanceLineRead]

    @classmethod
    def from_model(cls, model) -> TrialBalanceRead:
        return cls(
            id=model.id,
            client_ref=model.client_ref,
            period_id=model.period_id,
            kind=model.kind.value,
            label=model.label,
            source_filename=model.source_filename,
            imported_at=model.imported_at,
            imported_by_email=model.imported_by.email if model.imported_by else None,
            line_count=len(model.lines),
            total_debit=model.total_debit,
            total_credit=model.total_credit,
            balances=model.balances,
            out_by=model.out_by,
            lines=[TrialBalanceLineRead.model_validate(line) for line in model.lines],
        )


class TrialBalanceImportRead(BaseModel):
    trial_balance: TrialBalanceRead
    warnings: list[str] = []


class WorkingLineRead(BaseModel):
    account_code: str
    account_name: str
    account_type: str | None
    unadjusted_debit: Decimal
    unadjusted_credit: Decimal
    adjustment_debit: Decimal
    adjustment_credit: Decimal
    adjusted_debit: Decimal
    adjusted_credit: Decimal
    was_adjusted: bool


class WorkingTrialBalanceRead(BaseModel):
    """The year-end working paper: unadjusted, adjustments, adjusted."""

    lines: list[WorkingLineRead]
    has_unadjusted: bool
    notes: list[str]
    unadjusted_debit: Decimal
    unadjusted_credit: Decimal
    adjustment_debit: Decimal
    adjustment_credit: Decimal
    adjusted_debit: Decimal
    adjusted_credit: Decimal
    balances: bool
    out_by: Decimal

    @classmethod
    def from_model(cls, model) -> WorkingTrialBalanceRead:
        return cls(
            lines=[
                WorkingLineRead(
                    account_code=line.account_code,
                    account_name=line.account_name,
                    account_type=line.account_type.value if line.account_type else None,
                    unadjusted_debit=line.unadjusted_debit,
                    unadjusted_credit=line.unadjusted_credit,
                    adjustment_debit=line.adjustment_debit,
                    adjustment_credit=line.adjustment_credit,
                    adjusted_debit=line.adjusted_debit,
                    adjusted_credit=line.adjusted_credit,
                    was_adjusted=line.was_adjusted,
                )
                for line in model.lines
            ],
            has_unadjusted=model.has_unadjusted,
            notes=model.notes,
            unadjusted_debit=model.unadjusted_debit,
            unadjusted_credit=model.unadjusted_credit,
            adjustment_debit=model.adjustment_debit,
            adjustment_credit=model.adjustment_credit,
            adjusted_debit=model.adjusted_debit,
            adjusted_credit=model.adjusted_credit,
            balances=model.balances,
            out_by=model.out_by,
        )


class TieOutLineRead(BaseModel):
    account_code: str
    account_name: str
    opening: Decimal
    prior_closing: Decimal
    difference: Decimal


class TieOutRead(BaseModel):
    """Whether this period's opening balances agree with last year's close."""

    checked: bool
    agrees: bool
    summary: str
    reason: str
    prior_label: str
    total_difference: Decimal
    differences: list[TieOutLineRead]

    @classmethod
    def from_model(cls, model) -> TieOutRead:
        return cls(
            checked=model.checked,
            agrees=model.agrees,
            summary=model.summary,
            reason=model.reason,
            prior_label=model.prior_label,
            total_difference=model.total_difference,
            differences=[
                TieOutLineRead(
                    account_code=line.account_code,
                    account_name=line.account_name,
                    opening=line.opening,
                    prior_closing=line.prior_closing,
                    difference=line.difference,
                )
                for line in model.differences
            ],
        )


# --- Prior-year variance --------------------------------------------------


class VarianceLineRead(BaseModel):
    account_code: str
    account_name: str
    current: Decimal
    prior: Decimal
    change: Decimal
    percent: Decimal | None
    is_new_account: bool
    disappeared: bool


class VarianceReportRead(BaseModel):
    checked: bool
    reason: str
    summary: str
    prior_label: str
    threshold_amount: Decimal
    threshold_percent: Decimal
    compared: int
    flagged: list[VarianceLineRead]

    @classmethod
    def from_model(cls, model) -> VarianceReportRead:
        return cls(
            checked=model.checked,
            reason=model.reason,
            summary=model.summary,
            prior_label=model.prior_label,
            threshold_amount=model.threshold_amount,
            threshold_percent=model.threshold_percent,
            compared=model.compared,
            flagged=[
                VarianceLineRead(
                    account_code=line.account_code,
                    account_name=line.account_name,
                    current=line.current,
                    prior=line.prior,
                    change=line.change,
                    percent=line.percent,
                    is_new_account=line.is_new_account,
                    disappeared=line.disappeared,
                )
                for line in model.flagged
            ],
        )


# --- Standard year-end entries --------------------------------------------


class TemplateLineRead(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    account_code: str
    account_name: str
    debit: Decimal | None
    credit: Decimal | None
    description: str


class TemplateLineInput(BaseModel):
    account_code: str = Field(default="", max_length=60)
    account_name: str = Field(default="", max_length=300)
    #: Null means "the accountant fills this in when the template is applied".
    debit: Decimal | None = None
    credit: Decimal | None = None
    description: str = ""


class EntryTemplateRead(BaseModel):
    id: int
    scope: TemplateScope
    client_ref: str
    name: str
    description: str
    memo: str
    is_active: bool
    is_complete: bool
    balances: bool
    times_applied: int
    last_applied_at: datetime | None
    created_by_email: str | None
    lines: list[TemplateLineRead]

    @classmethod
    def from_model(cls, model) -> EntryTemplateRead:
        return cls(
            id=model.id,
            scope=model.scope,
            client_ref=model.client_ref,
            name=model.name,
            description=model.description,
            memo=model.memo,
            is_active=model.is_active,
            is_complete=model.is_complete,
            balances=model.balances,
            times_applied=model.times_applied,
            last_applied_at=model.last_applied_at,
            created_by_email=model.created_by.email if model.created_by else None,
            lines=[TemplateLineRead.model_validate(line) for line in model.lines],
        )


class EntryTemplateCreate(BaseModel):
    name: str = Field(min_length=1, max_length=200)
    scope: TemplateScope = TemplateScope.CLIENT
    client_ref: str = ""
    description: str = ""
    memo: str = Field(default="", max_length=400)
    lines: list[TemplateLineInput]


class EntryTemplateUpdate(BaseModel):
    name: str | None = Field(default=None, min_length=1, max_length=200)
    description: str | None = None
    memo: str | None = Field(default=None, max_length=400)
    is_active: bool | None = None
    lines: list[TemplateLineInput] | None = None


class TemplateApplyRequest(BaseModel):
    run_id: int
    entry_date: str = Field(default="", max_length=20)


class TemplateApplyRead(BaseModel):
    entry: JournalEntryRead
    warnings: list[str] = []


# --- File sign-off --------------------------------------------------------


class SignOffRead(BaseModel):
    role: SignOffRole
    signed_by_email: str
    signed_at: datetime
    note: str

    @classmethod
    def from_model(cls, model) -> SignOffRead:
        return cls(
            role=model.role,
            signed_by_email=model.signed_by_email,
            signed_at=model.signed_at,
            note=model.note,
        )


class SignOffRequest(BaseModel):
    role: SignOffRole
    note: str = ""


# --- The T2 layer ---------------------------------------------------------


class GifiCodeRead(BaseModel):
    code: str
    label: str
    schedule: str


class GifiGroupRead(BaseModel):
    code: str
    label: str
    schedule: str
    debit: Decimal
    credit: Decimal
    accounts: list[str]


class GifiTrialBalanceRead(BaseModel):
    groups: list[GifiGroupRead]
    unmapped: list[str]
    total_debit: Decimal
    total_credit: Decimal
    balances: bool
    is_complete: bool

    @classmethod
    def from_model(cls, model) -> GifiTrialBalanceRead:
        return cls(
            groups=[
                GifiGroupRead(
                    code=group.code,
                    label=group.label,
                    schedule=group.schedule,
                    debit=group.debit,
                    credit=group.credit,
                    accounts=group.accounts,
                )
                for group in model.groups
            ],
            unmapped=model.unmapped,
            total_debit=model.total_debit,
            total_credit=model.total_credit,
            balances=model.balances,
            is_complete=model.is_complete,
        )


class GifiSuggestionRead(BaseModel):
    account_id: int
    account_code: str
    account_name: str
    current_code: str
    suggested_code: str
    suggested_label: str


class CcaPoolRead(BaseModel):
    id: int
    class_code: str
    description: str
    opening_ucc: Decimal
    additions: Decimal
    disposals: Decimal
    rate_percent: Decimal
    first_year_factor: Decimal
    claim_override: Decimal | None
    net_additions: Decimal
    first_year_adjustment: Decimal
    ucc_before_cca: Decimal
    maximum_cca: Decimal
    cca_claimed: Decimal
    closing_ucc: Decimal
    is_negative: bool
    notes: str

    @classmethod
    def from_model(cls, model) -> CcaPoolRead:
        return cls(
            id=model.id,
            class_code=model.class_code,
            description=model.description,
            opening_ucc=model.opening_ucc,
            additions=model.additions,
            disposals=model.disposals,
            rate_percent=model.rate_percent,
            first_year_factor=model.first_year_factor,
            claim_override=model.claim_override,
            net_additions=model.net_additions,
            first_year_adjustment=model.first_year_adjustment,
            ucc_before_cca=model.ucc_before_cca,
            maximum_cca=model.maximum_cca,
            cca_claimed=model.cca_claimed,
            closing_ucc=model.closing_ucc,
            is_negative=model.is_negative,
            notes=model.notes,
        )


class ScheduleEightRead(BaseModel):
    pools: list[CcaPoolRead]
    opening_ucc: Decimal
    additions: Decimal
    disposals: Decimal
    maximum_cca: Decimal
    cca_claimed: Decimal
    closing_ucc: Decimal
    claimed_less_than_maximum: bool
    negative_pool_classes: list[str]
    first_year_note: str

    @classmethod
    def from_model(cls, model, note: str) -> ScheduleEightRead:
        return cls(
            pools=[CcaPoolRead.from_model(pool) for pool in model.pools],
            opening_ucc=model.opening_ucc,
            additions=model.additions,
            disposals=model.disposals,
            maximum_cca=model.maximum_cca,
            cca_claimed=model.cca_claimed,
            closing_ucc=model.closing_ucc,
            claimed_less_than_maximum=model.claimed_less_than_maximum,
            negative_pool_classes=[pool.class_code for pool in model.negative_pools],
            first_year_note=note,
        )


class CcaPoolCreate(BaseModel):
    class_code: str = Field(min_length=1, max_length=10)
    period_id: int | None = None
    description: str = ""
    opening_ucc: Decimal = Decimal("0")
    additions: Decimal = Decimal("0")
    disposals: Decimal = Decimal("0")
    rate_percent: Decimal | None = None
    first_year_factor: Decimal = Decimal("0.5")


class CcaPoolUpdate(BaseModel):
    description: str | None = None
    opening_ucc: Decimal | None = None
    additions: Decimal | None = None
    disposals: Decimal | None = None
    rate_percent: Decimal | None = None
    first_year_factor: Decimal | None = None
    #: Null clears the override and claims the maximum again.
    claim_override: Decimal | None = None
    clear_override: bool = False
    notes: str | None = None


class ScheduleOneItemRead(BaseModel):
    id: int
    line_key: str
    label: str
    is_addition: bool
    amount: Decimal
    basis: str
    proposed_amount: Decimal | None
    is_overridden: bool
    is_confirmed: bool
    confirmed_by_email: str | None
    confirmed_at: datetime | None
    note: str
    guidance: str

    @classmethod
    def from_model(cls, model, guidance: str = "") -> ScheduleOneItemRead:
        return cls(
            id=model.id,
            line_key=model.line_key,
            label=model.label,
            is_addition=model.is_addition,
            amount=model.amount,
            basis=model.basis,
            proposed_amount=model.proposed_amount,
            is_overridden=model.is_overridden,
            is_confirmed=model.is_confirmed,
            confirmed_by_email=model.confirmed_by.email if model.confirmed_by else None,
            confirmed_at=model.confirmed_at,
            note=model.note,
            guidance=guidance,
        )


class ScheduleOneRead(BaseModel):
    """The reconciliation. Confirmed and unconfirmed are reported apart on purpose."""

    accounting_income: Decimal
    additions: Decimal
    deductions: Decimal
    income_for_tax: Decimal
    is_complete: bool
    status: str
    unconfirmed_count: int
    items: list[ScheduleOneItemRead]


class ScheduleOneConfirm(BaseModel):
    amount: Decimal | None = None
    note: str = ""


class ShareholderLoanRead(BaseModel):
    checked: bool
    reason: str
    summary: str
    has_debit_balance: bool
    accounts: list[tuple[str, Decimal]]


class HstReconciliationRead(BaseModel):
    checked: bool
    reason: str
    summary: str
    agrees: bool
    collected_filed: Decimal
    itc_filed: Decimal
    net_filed: Decimal
    collected_books: Decimal
    itc_books: Decimal
    net_books: Decimal
    difference: Decimal
    returns: int


class HstReturnCreate(BaseModel):
    period_id: int | None = None
    label: str = Field(default="", max_length=120)
    period_start: date | None = None
    period_end: date | None = None
    collected_filed: Decimal = Decimal("0")
    itc_filed: Decimal = Decimal("0")
    notes: str = ""


class HstReturnRead(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: int
    label: str
    period_start: date | None
    period_end: date | None
    collected_filed: Decimal
    itc_filed: Decimal
    net_filed: Decimal
    notes: str


class TaxRateRead(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: int
    jurisdiction: str
    tax_year: int
    kind: str
    rate_percent: Decimal
    notes: str
    updated_at: datetime


class TaxRateUpsert(BaseModel):
    jurisdiction: str = Field(min_length=2, max_length=20)
    tax_year: int = Field(ge=2000, le=2100)
    kind: str = Field(pattern="^(general|small_business)$")
    rate_percent: Decimal = Field(ge=0, le=100)
    notes: str = ""
