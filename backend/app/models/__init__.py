"""ORM models.

Importing this package registers every model against `Base.metadata`, which Alembic's
autogenerate and the test fixtures both rely on.
"""

from app.models.audit import AuditAction, AuditEvent, scrub_detail
from app.models.client_request import ClientRequest, ClientRequestStatus
from app.models.document import Document, DocumentKind, DocumentSource
from app.models.user import Role, User, UserSession
from app.models.work_item import SyncState, WorkItem

__all__ = [
    "AuditAction",
    "AuditEvent",
    "ClientRequest",
    "ClientRequestStatus",
    "Document",
    "DocumentKind",
    "DocumentSource",
    "Role",
    "SyncState",
    "User",
    "UserSession",
    "WorkItem",
    "scrub_detail",
]
