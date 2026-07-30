"""Document storage: content addressing, guards, deletion, capacity."""

from __future__ import annotations

import io
from pathlib import Path

import pytest

from app.storage.base import (
    DocumentTooLarge,
    StorageError,
    UnsupportedContentType,
    build_key,
    check_content_type,
    hash_stream,
    safe_segment,
)
from app.storage.local import LocalDocumentStore

PDF = "application/pdf"


@pytest.fixture
def store(tmp_path: Path) -> LocalDocumentStore:
    return LocalDocumentStore(tmp_path / "documents")


# --- Key construction -----------------------------------------------------


def test_safe_segment_strips_path_traversal() -> None:
    assert "/" not in safe_segment("../../etc/passwd")
    assert ".." not in safe_segment("../../etc/passwd")
    assert safe_segment("") == "unknown"
    assert safe_segment("ACME Ltd.") == "ACME-Ltd"


def test_build_key_is_content_addressed_and_scoped() -> None:
    digest = "a" * 64
    key = build_key(digest, client_ref="ACME", work_item_ref="WI-1", filename="bank.PDF")
    assert key == f"clients/ACME/work-items/WI-1/aa/{digest}.pdf"


def test_build_key_survives_a_hostile_client_reference() -> None:
    key = build_key("b" * 64, client_ref="../../../root", filename="x.pdf")
    assert ".." not in key
    assert key.startswith("clients/")


# --- Reading and guards ---------------------------------------------------


def test_hash_stream_returns_digest_size_and_contents() -> None:
    payload = b"bank statement contents"
    digest, size, data = hash_stream(io.BytesIO(payload), max_bytes=1024)
    assert size == len(payload)
    assert data == payload
    assert len(digest) == 64


def test_hash_stream_rejects_oversized_input() -> None:
    with pytest.raises(DocumentTooLarge):
        hash_stream(io.BytesIO(b"x" * 5000), max_bytes=1000)


def test_content_type_allowlist() -> None:
    assert check_content_type("application/pdf; charset=binary") == PDF
    assert check_content_type("") == "application/octet-stream"
    with pytest.raises(UnsupportedContentType):
        check_content_type("application/x-msdownload")


# --- Round trip -----------------------------------------------------------


def test_put_open_delete_round_trip(store: LocalDocumentStore) -> None:
    payload = b"a scanned invoice"
    digest, _, data = hash_stream(io.BytesIO(payload), max_bytes=10_000)
    key = build_key(digest, client_ref="ACME", filename="invoice.pdf")

    store.put(data, key, PDF)
    assert store.exists(key)
    with store.open(key) as handle:
        assert handle.read() == payload

    assert store.delete(key) is True
    assert store.exists(key) is False
    # A second delete is not an error; it just reports nothing was there.
    assert store.delete(key) is False


def test_identical_bytes_produce_one_object(store: LocalDocumentStore) -> None:
    """Clients re-send the same statement constantly; it must not be stored twice."""
    payload = b"the same bank statement"
    digest, _, data = hash_stream(io.BytesIO(payload), max_bytes=10_000)
    key = build_key(digest, client_ref="ACME", filename="statement.pdf")

    store.put(data, key, PDF)
    store.put(data, key, PDF)

    usage = store.usage()
    assert usage.object_count == 1
    assert usage.total_bytes == len(payload)


def test_different_bytes_produce_different_keys(store: LocalDocumentStore) -> None:
    first, _, first_data = hash_stream(io.BytesIO(b"statement A"), max_bytes=10_000)
    second, _, second_data = hash_stream(io.BytesIO(b"statement B"), max_bytes=10_000)
    assert first != second

    store.put(first_data, build_key(first, client_ref="ACME"), PDF)
    store.put(second_data, build_key(second, client_ref="ACME"), PDF)
    assert store.usage().object_count == 2


def test_open_missing_object_raises(store: LocalDocumentStore) -> None:
    with pytest.raises(StorageError):
        store.open("clients/ACME/aa/" + "c" * 64)


def test_store_refuses_a_key_escaping_the_root(store: LocalDocumentStore) -> None:
    with pytest.raises(StorageError):
        store.open("../../../etc/passwd")


def test_usage_scales_to_the_target_document_count(store: LocalDocumentStore) -> None:
    """A sanity check that many small objects are counted correctly.

    The real target is 10,000 documents; 250 keeps the test fast while still exercising
    sharding across directories.
    """
    for index in range(250):
        payload = f"document {index}".encode()
        digest, _, data = hash_stream(io.BytesIO(payload), max_bytes=10_000)
        store.put(data, build_key(digest, client_ref=f"client-{index % 20}"), PDF)

    usage = store.usage()
    assert usage.object_count == 250
    assert usage.backend == "local"
    assert usage.total_megabytes >= 0
