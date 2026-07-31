"""Audit event log.

Spec item 5 requires the dashboard to show what files were received and read, what the
AI extracted and decided, what was uploaded to Karbon, who changed or approved anything,
and what was deleted and why. Every one of those is an `AuditEvent` row.

Two rules this table exists to enforce:

* Deletion leaves a trace. Spec item 12 requires that deleting stored work removes the
  raw files but keeps "a minimal audit record that deletion occurred" — so deletion
  writes an event here and the event is never itself deleted.
* The `detail` blob deliberately excludes client financial data (spec item 9: "do not log
  sensitive client data unnecessarily"). Reference records by id; do not copy their
  contents into the log.
"""

from __future__ import annotations

import enum
from datetime import UTC, datetime

from sqlalchemy import JSON, DateTime, Enum, ForeignKey, Index, String
from sqlalchemy.orm import Mapped, mapped_column, relationship

from app.db import Base
from app.models.user import User


def utcnow() -> datetime:
    return datetime.now(UTC)


class AuditAction(str, enum.Enum):
    """Actions worth recording. Extended as later phases add capability."""

    # Authentication and account management (Phase 1)
    LOGIN_SUCCEEDED = "login.succeeded"
    LOGIN_FAILED = "login.failed"
    LOGIN_THROTTLED = "login.throttled"
    LOGOUT = "logout"
    PASSWORD_CHANGED = "password.changed"
    USER_CREATED = "user.created"
    USER_UPDATED = "user.updated"
    USER_DEACTIVATED = "user.deactivated"

    # System (Phase 1)
    WORKER_HEARTBEAT = "worker.heartbeat"
    KARBON_CAPABILITY_PROBE = "karbon.capability_probe"

    # Karbon sync (Phase 2)
    WORK_ITEM_DISCOVERED = "work_item.discovered"
    WORK_ITEM_SYNCED = "work_item.synced"
    WORK_ITEM_SYNC_FAILED = "work_item.sync_failed"

    # Documents (Phase 2a)
    DOCUMENT_RECEIVED = "document.received"
    DOCUMENT_READ = "document.read"
    DOCUMENT_REJECTED = "document.rejected"
    DOCUMENT_DELETED = "document.deleted"

    # Client contact via staff (Phase 2a).
    # Note there is no "client email sent" action: this system never emails a client.
    # An employee does, and records that they did.
    CLIENT_REQUEST_DRAFTED = "client_request.drafted"
    CLIENT_REQUEST_SENT_TO_STAFF = "client_request.sent_to_staff"
    CLIENT_REQUEST_MARKED_SENT = "client_request.marked_sent_to_client"
    CLIENT_REQUEST_RESOLVED = "client_request.resolved"

    # Clients and prior-year baselines (Phase 3)
    CLIENT_SETTINGS_UPDATED = "client.settings_updated"
    PRIOR_YEAR_DISCOVERED = "prior_year.discovered"
    PRIOR_YEAR_PINNED = "prior_year.pinned"
    PRIOR_YEAR_UNPINNED = "prior_year.unpinned"
    PRIOR_YEAR_DOCUMENT_ADDED = "prior_year.document_added"
    PRIOR_YEAR_DOCUMENT_REMOVED = "prior_year.document_removed"

    # AI bookkeeping engine (Phase 4)
    AI_RUN_STARTED = "ai.run_started"
    AI_RUN_COMPLETED = "ai.run_completed"
    AI_RUN_FAILED = "ai.run_failed"
    AI_DECISION_RECORDED = "ai.decision_recorded"
    JOURNAL_ENTRY_CREATED = "journal_entry.created"
    JOURNAL_ENTRY_REVIEWED = "journal_entry.reviewed"
    FLAG_RAISED = "flag.raised"
    FLAG_RESOLVED = "flag.resolved"
    RUN_APPROVED = "run.approved"
    RUN_REJECTED = "run.rejected"

    # Excel output and return to Karbon (Phase 5). OUTPUT_UPLOADED is the only action
    # in this vocabulary that records something leaving the firm.
    OUTPUT_GENERATED = "output.generated"
    OUTPUT_APPROVED = "output.approved"
    OUTPUT_REJECTED = "output.rejected"
    OUTPUT_UPLOADED = "output.uploaded"
    OUTPUT_UPLOAD_FAILED = "output.upload_failed"

    # Rule learning and operator settings (Phase 6)
    RULE_CREATED = "rule.created"
    RULE_PROPOSED = "rule.proposed"
    RULE_REVISED = "rule.revised"
    RULE_APPROVED = "rule.approved"
    RULE_REJECTED = "rule.rejected"
    RULE_RETIRED = "rule.retired"
    RULE_APPLIED = "rule.applied"
    SETTING_CHANGED = "setting.changed"
    AUTOMATION_PAUSED = "automation.paused"
    AUTOMATION_RESUMED = "automation.resumed"
    RUN_FORCED_TO_REVIEW = "run.forced_to_review"

    # Privacy and deletion (Phase 7). DATA_DELETED is the record that survives the data
    # it describes — spec item 12 requires it to outlive what was removed.
    DATA_DELETED = "data.deleted"
    AUDIT_EXPORTED = "audit.exported"

    # --- The books: periods, chart of accounts, corrections ---------------
    FISCAL_PERIOD_CREATED = "fiscal_period.created"
    FISCAL_PERIOD_UPDATED = "fiscal_period.updated"
    FISCAL_PERIOD_LOCKED = "fiscal_period.locked"
    FISCAL_PERIOD_UNLOCKED = "fiscal_period.unlocked"
    ACCOUNT_CREATED = "account.created"
    ACCOUNT_UPDATED = "account.updated"
    ACCOUNT_DEACTIVATED = "account.deactivated"
    CHART_IMPORTED = "chart_of_accounts.imported"
    TRIAL_BALANCE_IMPORTED = "trial_balance.imported"
    ENTRY_TEMPLATE_CREATED = "entry_template.created"
    ENTRY_TEMPLATE_UPDATED = "entry_template.updated"
    ENTRY_TEMPLATE_APPLIED = "entry_template.applied"
    # Who prepared, reviewed and took responsibility for a file. Distinct from
    # `run.approved`, which records only that somebody said yes.
    FILE_SIGNED = "file.signed"
    FILE_SIGN_OFF_WITHDRAWN = "file.sign_off_withdrawn"

    # --- The T2 layer -----------------------------------------------------
    GIFI_MAPPED = "gifi.mapped"
    CCA_POOL_UPDATED = "cca.pool_updated"
    CCA_ROLLED_FORWARD = "cca.rolled_forward"
    # A person deciding a reconciling item. Distinct from anything the system proposed.
    SCHEDULE_ONE_CONFIRMED = "schedule_one.line_confirmed"
    HST_RETURN_RECORDED = "hst.return_recorded"
    TAX_RATE_UPDATED = "tax_rate.updated"
    # Distinct from `journal_entry.reviewed`: approving the model's work and changing it
    # are different acts, and a file review needs to tell them apart at a glance.
    JOURNAL_ENTRY_EDITED = "journal_entry.edited"


class AuditEvent(Base):
    __tablename__ = "audit_events"

    id: Mapped[int] = mapped_column(primary_key=True)
    occurred_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), default=utcnow, index=True, nullable=False
    )
    action: Mapped[AuditAction] = mapped_column(
        Enum(AuditAction, native_enum=False, length=50), index=True, nullable=False
    )

    # Nullable: system actions (worker heartbeat) and failed logins have no valid actor.
    actor_id: Mapped[int | None] = mapped_column(
        ForeignKey("users.id", ondelete="SET NULL"), index=True, nullable=True
    )
    # Denormalised so the trail survives the user record being removed.
    actor_email: Mapped[str] = mapped_column(String(320), default="", nullable=False)

    target_type: Mapped[str] = mapped_column(String(60), default="", nullable=False)
    target_id: Mapped[str] = mapped_column(String(120), default="", nullable=False)

    summary: Mapped[str] = mapped_column(String(500), default="", nullable=False)
    # Structured context. Must not contain client financial data or secrets.
    detail: Mapped[dict] = mapped_column(JSON, default=dict, nullable=False)

    ip_address: Mapped[str] = mapped_column(String(64), default="", nullable=False)

    actor: Mapped[User | None] = relationship()

    def __repr__(self) -> str:  # pragma: no cover - debugging aid
        return f"<AuditEvent {self.action.value} by {self.actor_email or 'system'}>"


Index("ix_audit_events_target", AuditEvent.target_type, AuditEvent.target_id)
Index("ix_audit_events_action_time", AuditEvent.action, AuditEvent.occurred_at)


# Kept for the reviewer's benefit: fields that must never appear in `detail`.
FORBIDDEN_DETAIL_KEYS = frozenset(
    {
        "password",
        "password_hash",
        "token",
        "access_key",
        "bearer_token",
        "api_key",
        "secret",
        "authorization",
    }
)


def scrub_detail(detail: dict | None) -> dict:
    """Drop anything that looks like a credential before it reaches the audit log."""
    if not detail:
        return {}
    return {
        key: value
        for key, value in detail.items()
        if key.lower() not in FORBIDDEN_DETAIL_KEYS
    }
