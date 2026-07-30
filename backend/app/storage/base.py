"""Document storage interface.

Client documents live behind this interface for one practical reason: a Railway volume
attaches to exactly one service, but both the API (upload and download) and the worker
(processing) need document access. Writing against an interface means the deployment can
use a shared object store without the application knowing, and can start on a local
directory without committing to anything.

Storage is content-addressed — the key is derived from the SHA-256 of the bytes. That
gives three things for free:

* **Deduplication.** Accounting clients re-send the same bank statement constantly.
  Identical bytes collapse to one stored object.
* **Integrity.** The hash on the `documents` row is checkable against the stored object,
  so the audit trail can assert a file has not been altered since it arrived.
* **Idempotent writes.** Re-processing a work item cannot produce duplicate blobs.
"""

from __future__ import annotations

import hashlib
import re
from abc import ABC, abstractmethod
from dataclasses import dataclass
from typing import BinaryIO

# Read and write in chunks. A 40 MB scanned PDF must not become 40 MB of resident memory
# on a small Railway instance.
CHUNK_SIZE = 1024 * 1024

# Document types the spec expects: Excel workpapers, bookkeeping spreadsheets, PDFs, CSVs,
# prior-year journal entries, supporting schedules, notes, and scanned source documents.
ALLOWED_CONTENT_TYPES = frozenset(
    {
        "application/pdf",
        "application/vnd.ms-excel",
        "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
        "application/vnd.ms-excel.sheet.macroenabled.12",
        "application/msword",
        "application/vnd.openxmlformats-officedocument.wordprocessingml.document",
        "text/csv",
        "text/plain",
        "text/tab-separated-values",
        "image/jpeg",
        "image/png",
        "image/tiff",
        "image/heic",
        "application/zip",
        "application/octet-stream",  # some browsers send this for .xlsx
    }
)

_SAFE_SEGMENT = re.compile(r"[^A-Za-z0-9._-]+")
_DOT_RUN = re.compile(r"\.{2,}")


class StorageError(RuntimeError):
    """A storage operation failed."""


class DocumentTooLarge(StorageError):
    """The upload exceeded the configured per-file limit."""


class UnsupportedContentType(StorageError):
    """The content type is not on the allowlist."""


@dataclass(frozen=True, slots=True)
class StoredObject:
    key: str
    sha256: str
    size_bytes: int
    content_type: str
    deduplicated: bool = False


@dataclass(frozen=True, slots=True)
class StorageUsage:
    backend: str
    object_count: int
    total_bytes: int

    @property
    def total_megabytes(self) -> float:
        return round(self.total_bytes / (1024 * 1024), 2)


def safe_segment(value: str, fallback: str = "unknown") -> str:
    """Make an arbitrary identifier safe to use as a path segment.

    Karbon keys and client references end up in storage paths. Anything that could
    escape the intended prefix — separators, traversal, control characters — is stripped
    rather than escaped, because a mangled-but-safe key is always preferable to a clever
    one that turns out to be exploitable.
    """
    cleaned = _SAFE_SEGMENT.sub("-", (value or "").strip())
    # Collapse dot runs so no segment can read as a traversal component. The local store
    # also resolves and range-checks the final path; this is the cheaper first layer.
    cleaned = _DOT_RUN.sub(".", cleaned).strip("-.")
    return cleaned[:120] or fallback


def build_key(
    sha256: str,
    *,
    client_ref: str = "",
    work_item_ref: str = "",
    filename: str = "",
) -> str:
    """Content-addressed key, grouped by client and work item for human navigability.

    The two-character shard keeps any single directory from accumulating all 10,000
    objects, which matters for the local backend and costs nothing on object storage.
    """
    extension = ""
    if "." in filename:
        candidate = filename.rsplit(".", 1)[-1].lower()
        if candidate.isalnum() and len(candidate) <= 10:
            extension = f".{candidate}"

    parts = ["clients", safe_segment(client_ref, "unassigned")]
    if work_item_ref:
        parts += ["work-items", safe_segment(work_item_ref)]
    parts += [sha256[:2], f"{sha256}{extension}"]
    return "/".join(parts)


def hash_stream(stream: BinaryIO, max_bytes: int) -> tuple[str, int, bytes]:
    """Read a stream fully, returning (sha256, size, contents).

    Enforces the size limit *while* reading, so an oversized upload is rejected without
    first being read into memory in its entirety.
    """
    digest = hashlib.sha256()
    chunks: list[bytes] = []
    size = 0

    while True:
        chunk = stream.read(CHUNK_SIZE)
        if not chunk:
            break
        size += len(chunk)
        if size > max_bytes:
            raise DocumentTooLarge(f"File exceeds the {max_bytes // (1024 * 1024)} MB limit.")
        digest.update(chunk)
        chunks.append(chunk)

    return digest.hexdigest(), size, b"".join(chunks)


def check_content_type(content_type: str) -> str:
    normalised = (content_type or "application/octet-stream").split(";")[0].strip().lower()
    if normalised not in ALLOWED_CONTENT_TYPES:
        raise UnsupportedContentType(
            f"Content type {normalised!r} is not accepted. Allowed types are PDF, Excel, "
            "Word, CSV, plain text and common image formats."
        )
    return normalised


class DocumentStore(ABC):
    """Where client document bytes live."""

    name: str = "unnamed"

    @abstractmethod
    def put(self, data: bytes, key: str, content_type: str) -> None:
        """Write bytes at `key`. Must be idempotent — the key is the content hash."""

    @abstractmethod
    def open(self, key: str) -> BinaryIO:
        """Open the stored object for reading."""

    @abstractmethod
    def delete(self, key: str) -> bool:
        """Remove the object. Returns False if it was already gone."""

    @abstractmethod
    def exists(self, key: str) -> bool:
        """Whether an object exists at `key`."""

    @abstractmethod
    def usage(self) -> StorageUsage:
        """Object count and total bytes, for capacity monitoring."""
