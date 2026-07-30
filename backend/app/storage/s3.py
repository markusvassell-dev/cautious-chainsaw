"""S3-compatible document store.

Works against Cloudflare R2, Backblaze B2, AWS S3, or MinIO. This is the backend that
lets the API and the worker share documents: a Railway volume attaches to exactly one
service, so with a volume one of the two would be unable to read what the other wrote.

At the target scale — roughly 10,000 documents, 15-25 GB — this costs well under a pound
a month on R2 or B2, and neither has a size ceiling worth thinking about.
"""

from __future__ import annotations

import io
import logging
from typing import BinaryIO

from app.storage.base import DocumentStore, StorageError, StorageUsage

logger = logging.getLogger(__name__)


class S3DocumentStore(DocumentStore):
    name = "s3"

    def __init__(
        self,
        *,
        bucket: str,
        endpoint_url: str = "",
        region: str = "auto",
        access_key_id: str = "",
        secret_access_key: str = "",
    ) -> None:
        try:
            import boto3
        except ImportError as exc:  # pragma: no cover - dependency guidance
            raise StorageError(
                "boto3 is required for the S3 document store. Install it with "
                "`pip install -e '.[s3]'`, or set DOCUMENT_STORE_BACKEND=local."
            ) from exc

        if not bucket:
            raise StorageError("S3_BUCKET must be set when DOCUMENT_STORE_BACKEND=s3.")

        self.bucket = bucket
        self._client = boto3.client(
            "s3",
            endpoint_url=endpoint_url or None,
            region_name=region or None,
            aws_access_key_id=access_key_id or None,
            aws_secret_access_key=secret_access_key or None,
        )

    def put(self, data: bytes, key: str, content_type: str) -> None:
        if self.exists(key):
            # Content-addressed, so the same key always holds the same bytes.
            return
        try:
            self._client.put_object(
                Bucket=self.bucket, Key=key, Body=data, ContentType=content_type
            )
        except Exception as exc:  # noqa: BLE001 - surface any boto error uniformly
            raise StorageError(f"Failed to store {key!r}: {exc}") from exc

    def open(self, key: str) -> BinaryIO:
        try:
            response = self._client.get_object(Bucket=self.bucket, Key=key)
        except Exception as exc:  # noqa: BLE001
            raise StorageError(f"No stored object at {key!r}: {exc}") from exc
        return io.BytesIO(response["Body"].read())

    def delete(self, key: str) -> bool:
        if not self.exists(key):
            return False
        try:
            self._client.delete_object(Bucket=self.bucket, Key=key)
        except Exception as exc:  # noqa: BLE001
            raise StorageError(f"Failed to delete {key!r}: {exc}") from exc
        return True

    def exists(self, key: str) -> bool:
        try:
            self._client.head_object(Bucket=self.bucket, Key=key)
        except Exception:  # noqa: BLE001 - 404 and permission errors both mean "no"
            return False
        return True

    def usage(self) -> StorageUsage:
        count = 0
        total = 0
        try:
            paginator = self._client.get_paginator("list_objects_v2")
            for page in paginator.paginate(Bucket=self.bucket):
                for entry in page.get("Contents", []):
                    count += 1
                    total += entry.get("Size", 0)
        except Exception as exc:  # noqa: BLE001
            raise StorageError(f"Failed to read storage usage: {exc}") from exc
        return StorageUsage(backend=self.name, object_count=count, total_bytes=total)
