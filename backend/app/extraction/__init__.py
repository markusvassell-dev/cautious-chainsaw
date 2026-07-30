"""Reading stored documents.

`extract_document(document)` fetches the bytes from the document store and dispatches on
type. Dispatch uses the content type first and the filename extension as a fallback,
because browsers and Karbon both send `application/octet-stream` for .xlsx often enough
that trusting the declared type alone loses real files.

Results are cached per content hash. A prior-year package is read once per run and
usually several times across runs; re-parsing a 40-page PDF each time is pure waste, and
the hash makes the cache trivially correct — identical bytes always extract identically.
"""

from __future__ import annotations

import logging
from pathlib import PurePosixPath

from app.extraction.base import (
    ExtractedContent,
    ExtractedTable,
    ExtractionStatus,
    empty,
    unreadable,
)
from app.extraction.pdf import extract_pdf
from app.extraction.spreadsheet import extract_csv, extract_excel, extract_text_file
from app.models.document import Document
from app.storage import get_document_store

logger = logging.getLogger(__name__)

__all__ = [
    "ExtractedContent",
    "ExtractedTable",
    "ExtractionStatus",
    "extract_bytes",
    "extract_document",
    "reset_extraction_cache",
]

_EXCEL_TYPES = {
    "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
    "application/vnd.ms-excel",
    "application/vnd.ms-excel.sheet.macroenabled.12",
}
_EXCEL_SUFFIXES = {".xlsx", ".xlsm", ".xltx", ".xls"}
_CSV_SUFFIXES = {".csv", ".tsv", ".tab"}
_TEXT_SUFFIXES = {".txt", ".md", ".log", ".json"}

# Types we can store but cannot read as text. Naming them explicitly means an image
# produces an actionable reason rather than a generic "unsupported".
_IMAGE_TYPES = {"image/jpeg", "image/png", "image/tiff", "image/heic", "image/gif"}
_IMAGE_SUFFIXES = {".jpg", ".jpeg", ".png", ".tif", ".tiff", ".heic", ".gif"}

# Keyed by sha256 — identical bytes always extract identically, so this can never be stale.
_CACHE: dict[str, ExtractedContent] = {}
_CACHE_LIMIT = 64


def reset_extraction_cache() -> None:
    """Used by tests, and after a deployment changes the extraction rules."""
    _CACHE.clear()


def extract_bytes(data: bytes, *, content_type: str = "", filename: str = "") -> ExtractedContent:
    """Read raw bytes without touching the database or the document store."""
    suffix = PurePosixPath(filename or "").suffix.lower()
    declared = (content_type or "").split(";")[0].strip().lower()

    if declared in _IMAGE_TYPES or suffix in _IMAGE_SUFFIXES:
        return unreadable(
            "This is an image. Reading it requires OCR, which this system does not run — "
            "a person needs to review it."
        )

    if declared in _EXCEL_TYPES or suffix in _EXCEL_SUFFIXES:
        return extract_excel(data, filename)

    if declared == "application/pdf" or suffix == ".pdf":
        return extract_pdf(data, filename)

    if declared in {"text/csv", "text/tab-separated-values"} or suffix in _CSV_SUFFIXES:
        return extract_csv(data, filename)

    if declared.startswith("text/") or suffix in _TEXT_SUFFIXES:
        return extract_text_file(data, filename)

    if declared in {"application/msword",
                    "application/vnd.openxmlformats-officedocument.wordprocessingml.document"}:
        return unreadable(
            "Word documents are not read by this system. Save the content as PDF, Excel "
            "or CSV, or have a person summarise it."
        )

    if declared == "application/zip" or suffix == ".zip":
        return unreadable("Archives are not unpacked. Upload the files inside it individually.")

    # Unknown type, but the bytes may still be a spreadsheet or a PDF that arrived with a
    # generic content type. Sniff the magic bytes before giving up.
    if data[:4] == b"%PDF":
        return extract_pdf(data, filename)
    if data[:2] == b"PK":  # .xlsx is a zip container
        return extract_excel(data, filename)
    if not data:
        return empty("The file is empty.")

    return unreadable(
        f"No reader for content type {declared or 'unknown'!r} "
        f"(file {filename or 'unnamed'!r})."
    )


def extract_document(document: Document) -> ExtractedContent:
    """Read a stored document, by way of the cache."""
    if document.is_deleted:
        return unreadable("The stored file has been deleted; only its audit record remains.")

    cached = _CACHE.get(document.sha256)
    if cached is not None:
        return cached

    store = get_document_store()
    try:
        with store.open(document.storage_key) as handle:
            data = handle.read()
    except Exception as exc:  # noqa: BLE001 - any storage failure is "cannot read"
        logger.warning("Could not fetch %s from storage: %s", document.storage_key, exc)
        return unreadable(f"The stored file could not be retrieved ({type(exc).__name__}).")

    result = extract_bytes(data, content_type=document.content_type, filename=document.filename)

    if len(_CACHE) >= _CACHE_LIMIT:
        # Plain FIFO. The access pattern is a run reading its own documents repeatedly,
        # so anything cleverer would buy nothing measurable.
        _CACHE.pop(next(iter(_CACHE)))
    _CACHE[document.sha256] = result
    return result
