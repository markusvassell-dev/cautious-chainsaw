"""ORM models.

Importing this package registers every model against `Base.metadata`, which Alembic's
autogenerate and the test fixtures both rely on.
"""

from app.models.account import (
    CLOSES_TO_RETAINED_EARNINGS,
    DEBIT_NORMAL,
    Account,
    AccountType,
)
from app.models.audit import AuditAction, AuditEvent, scrub_detail
from app.models.client import Client, ReviewMode
from app.models.client_request import ClientRequest, ClientRequestStatus
from app.models.deletion import DeletionRecord, DeletionScope
from app.models.document import Document, DocumentKind, DocumentSource
from app.models.entry_template import EntryTemplate, EntryTemplateLine, TemplateScope
from app.models.fiscal import FiscalPeriod, PeriodStatus
from app.models.output import OutputPackage, OutputState, UploadState
from app.models.prior_year import PackageSource, PriorYearDocument, PriorYearPackage
from app.models.rule import MatchField, Rule, RuleScope, RuleStatus
from app.models.run import (
    AIDecision,
    BookkeepingRun,
    DecisionOrigin,
    FlagKind,
    FlagStatus,
    JournalEntry,
    JournalLine,
    ReviewFlag,
    ReviewStatus,
    RunStatus,
)
from app.models.setting import Setting
from app.models.sign_off import SIGN_OFF_ORDER, RunSignOff, SignOffRole
from app.models.tax import CcaPool, HstReturn, ScheduleOneItem, TaxRate, TaxRole
from app.models.trial_balance import TrialBalance, TrialBalanceKind, TrialBalanceLine
from app.models.user import Role, User, UserSession
from app.models.work_item import SyncState, WorkItem

__all__ = [
    "AIDecision",
    "Account",
    "AccountType",
    "CLOSES_TO_RETAINED_EARNINGS",
    "DEBIT_NORMAL",
    "AuditAction",
    "AuditEvent",
    "BookkeepingRun",
    "Client",
    "ClientRequest",
    "ClientRequestStatus",
    "DecisionOrigin",
    "DeletionRecord",
    "DeletionScope",
    "Document",
    "DocumentKind",
    "DocumentSource",
    "EntryTemplate",
    "EntryTemplateLine",
    "FiscalPeriod",
    "FlagKind",
    "FlagStatus",
    "JournalEntry",
    "JournalLine",
    "OutputPackage",
    "OutputState",
    "PackageSource",
    "PeriodStatus",
    "PriorYearDocument",
    "PriorYearPackage",
    "ReviewFlag",
    "ReviewMode",
    "ReviewStatus",
    "MatchField",
    "Role",
    "Rule",
    "RuleScope",
    "RuleStatus",
    "RunStatus",
    "Setting",
    "RunSignOff",
    "SIGN_OFF_ORDER",
    "SignOffRole",
    "CcaPool",
    "HstReturn",
    "ScheduleOneItem",
    "SyncState",
    "TaxRate",
    "TaxRole",
    "TemplateScope",
    "TrialBalance",
    "TrialBalanceKind",
    "TrialBalanceLine",
    "UploadState",
    "User",
    "UserSession",
    "WorkItem",
    "scrub_detail",
]
