"""Document storage.

`get_document_store()` returns the configured backend. Everything else in the
application depends on the `DocumentStore` interface, never on a concrete backend, so
the local-versus-object-storage decision stays a deployment concern.
"""

from __future__ import annotations

import logging
from functools import lru_cache

from app.config import get_settings
from app.storage.base import (
    ALLOWED_CONTENT_TYPES,
    DocumentStore,
    DocumentTooLarge,
    RejectedContent,
    StorageError,
    StorageUsage,
    StoredObject,
    UnsupportedContentType,
    build_key,
    check_content,
    check_content_type,
    hash_stream,
    safe_segment,
)
from app.storage.local import LocalDocumentStore

logger = logging.getLogger(__name__)

__all__ = [
    "ALLOWED_CONTENT_TYPES",
    "DocumentStore",
    "DocumentTooLarge",
    "RejectedContent",
    "LocalDocumentStore",
    "StorageError",
    "StorageUsage",
    "StoredObject",
    "UnsupportedContentType",
    "build_key",
    "check_content",
    "check_content_type",
    "get_document_store",
    "hash_stream",
    "reset_document_store",
    "safe_segment",
]


@lru_cache
def get_document_store() -> DocumentStore:
    settings = get_settings()
    backend = (settings.document_store_backend or "local").strip().lower()

    if backend == "s3":
        # Imported lazily so a local-backend deployment never needs boto3 installed.
        from app.storage.s3 import S3DocumentStore

        logger.info("Using S3 document store (bucket=%s)", settings.s3_bucket)
        return S3DocumentStore(
            bucket=settings.s3_bucket,
            endpoint_url=settings.s3_endpoint_url,
            region=settings.s3_region,
            access_key_id=settings.s3_access_key_id,
            secret_access_key=settings.s3_secret_access_key,
        )

    if backend != "local":
        raise StorageError(f"Unknown DOCUMENT_STORE_BACKEND {backend!r}. Use 'local' or 's3'.")

    logger.info("Using local document store at %s", settings.document_storage_path)
    return LocalDocumentStore(settings.document_storage_path)


def reset_document_store() -> None:
    """Drop the cached store. Used by tests and after a configuration change."""
    get_document_store.cache_clear()
