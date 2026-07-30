"""Prior-year baseline discovery, selection and pinning (Phase 3).

Two rules from the spec drive most of these tests:

* **A pin beats recency, always** (item 5). If an admin says "use the 2023 package", a
  newly discovered 2024 one must not quietly take over.
* **A trial balance is never required** (item 1). A package of PDFs and a spreadsheet with
  no TB in sight is a valid baseline.
"""

from __future__ import annotations

from datetime import UTC, datetime, timedelta
from typing import Any

from fastapi.testclient import TestClient
from sqlalchemy import select
from sqlalchemy.orm import Session

from app.models.document import Document, DocumentKind, DocumentSource
from app.models.prior_year import PackageSource, PriorYearPackage
from app.models.user import User
from app.services.prior_year import (
    add_document,
    discover_packages,
    guess_tax_year,
    list_packages,
    looks_completed,
    looks_like_prior_year_work,
    package_readiness,
    pin_package,
    select_baseline,
)
from tests.test_extraction import make_pdf, make_xlsx
from tests.test_karbon_sync import StubKarbon, work_item_payload

CLIENT = "ACME"


def make_document(
    db: Session,
    filename: str,
    data: bytes,
    content_type: str,
    *,
    client_ref: str = CLIENT,
) -> Document:
    """Store real bytes so readability checks exercise the actual extractor."""
    import hashlib

    from app.storage import build_key, get_document_store

    sha256 = hashlib.sha256(data).hexdigest()
    key = build_key(sha256, client_ref=client_ref, work_item_ref="PRIOR", filename=filename)
    get_document_store().put(data, key, content_type)

    document = Document(
        sha256=sha256,
        storage_key=key,
        filename=filename,
        content_type=content_type,
        size_bytes=len(data),
        source=DocumentSource.MANUAL_UPLOAD,
        kind=DocumentKind.CURRENT_YEAR_SOURCE,
        client_ref=client_ref,
    )
    db.add(document)
    db.commit()
    db.refresh(document)
    return document


def make_package(db: Session, **kwargs: Any) -> PriorYearPackage:
    package = PriorYearPackage(
        client_ref=kwargs.pop("client_ref", CLIENT),
        label=kwargs.pop("label", "2024 Bookkeeping"),
        tax_year=kwargs.pop("tax_year", "2024"),
        source=kwargs.pop("source", PackageSource.MANUAL_UPLOAD),
        **kwargs,
    )
    db.add(package)
    db.commit()
    db.refresh(package)
    return package


# --- Matching helpers -----------------------------------------------------


def test_tax_year_is_guessed_from_a_title() -> None:
    assert guess_tax_year("2024 Client Bookkeeping") == "2024"
    assert guess_tax_year("FY2023 T2") == "2023"
    assert guess_tax_year("Bookkeeping 2023-24") == "2023-24"
    assert guess_tax_year("Bookkeeping", fallback="unknown") == "unknown"


def test_completed_statuses_are_matched_case_insensitively() -> None:
    assert looks_completed("Completed")
    assert looks_completed("CLOSED - filed")
    assert not looks_completed("In Progress")
    assert not looks_completed("")


def test_prior_year_patterns_include_tax_work_but_not_unrelated_work() -> None:
    """A finished tax engagement is a good baseline; a payroll run is not."""
    assert looks_like_prior_year_work("2024 T2 Corporate Tax")
    assert looks_like_prior_year_work("Year End 2024")
    assert not looks_like_prior_year_work("Payroll — January")


# --- Discovery ------------------------------------------------------------


def test_discovery_mirrors_completed_prior_year_work_only(db: Session) -> None:
    karbon = StubKarbon(
        [
            work_item_payload("WI-OLD", "2024 Client Bookkeeping", WorkStatus="Completed"),
            work_item_payload("WI-LIVE", "2025 Client Bookkeeping", WorkStatus="In Progress"),
            work_item_payload("WI-PAY", "Payroll run", WorkStatus="Completed"),
        ]
    )
    packages = discover_packages(db, CLIENT, karbon=karbon)

    assert [p.source_work_item_ref for p in packages] == ["WI-OLD"]
    assert packages[0].source is PackageSource.DISCOVERED
    assert packages[0].tax_year == "2024"


def test_discovery_never_uses_the_current_work_item_as_its_own_baseline(db: Session) -> None:
    karbon = StubKarbon(
        [work_item_payload("WI-NOW", "2025 Client Bookkeeping", WorkStatus="Completed")]
    )
    packages = discover_packages(db, CLIENT, karbon=karbon, exclude_work_item_ref="WI-NOW")
    assert packages == []


def test_discovery_ignores_other_clients(db: Session) -> None:
    karbon = StubKarbon(
        [
            work_item_payload(
                "WI-OTHER", "2024 Bookkeeping", WorkStatus="Completed", ClientKey="OTHER"
            )
        ]
    )
    assert discover_packages(db, CLIENT, karbon=karbon) == []


def test_discovery_is_idempotent(db: Session) -> None:
    karbon = StubKarbon(
        [work_item_payload("WI-OLD", "2024 Bookkeeping", WorkStatus="Completed")]
    )
    discover_packages(db, CLIENT, karbon=karbon)
    discover_packages(db, CLIENT, karbon=karbon)

    assert len(db.scalars(select(PriorYearPackage)).all()) == 1


def test_discovery_ingests_the_prior_work_items_documents(db: Session) -> None:
    karbon = StubKarbon(
        [work_item_payload("WI-OLD", "2024 Bookkeeping", WorkStatus="Completed")],
        {
            "WI-OLD": [
                {
                    "DocumentKey": "D-PY",
                    "FileName": "2024-workpapers.pdf",
                    "ContentType": "application/pdf",
                    "DownloadUrl": "Documents/D-PY/content",
                }
            ]
        },
    )
    packages = discover_packages(db, CLIENT, karbon=karbon)

    assert len(packages[0].documents) == 1
    document = packages[0].documents[0].document
    assert document.filename == "2024-workpapers.pdf"
    # Membership of a baseline package makes a document baseline material by definition.
    assert document.kind is DocumentKind.PRIOR_YEAR_BASELINE


def test_discovery_without_karbon_configured_returns_what_exists(db: Session) -> None:
    make_package(db)
    packages = discover_packages(db, CLIENT, karbon=StubKarbon(configured=False))
    assert len(packages) == 1


# --- Selection ------------------------------------------------------------


def test_no_package_gives_a_reason_not_an_exception(db: Session) -> None:
    package, reason = select_baseline(db, CLIENT)
    assert package is None
    assert "No prior-year package" in reason


def test_the_most_recent_package_wins_by_default(db: Session) -> None:
    now = datetime.now(UTC)
    make_package(db, label="2023", tax_year="2023", period_end=now - timedelta(days=730))
    newer = make_package(db, label="2024", tax_year="2024", period_end=now - timedelta(days=365))

    chosen, reason = select_baseline(db, CLIENT)
    assert chosen.id == newer.id
    assert "Most recent" in reason


def test_a_pin_beats_recency(db: Session, admin_user: User) -> None:
    """An admin's deliberate choice must not be overridden by a newer discovery."""
    now = datetime.now(UTC)
    older = make_package(db, label="2023", tax_year="2023", period_end=now - timedelta(days=730))
    make_package(db, label="2024", tax_year="2024", period_end=now - timedelta(days=365))

    pin_package(db, older, admin_user)
    db.commit()

    chosen, reason = select_baseline(db, CLIENT)
    assert chosen.id == older.id
    assert "Pinned" in reason


def test_pinning_clears_any_other_pin_for_the_same_client(db: Session, admin_user: User) -> None:
    """Two pinned packages would make selection depend on row order."""
    first = make_package(db, label="2023")
    second = make_package(db, label="2024")

    pin_package(db, first, admin_user)
    db.commit()
    pin_package(db, second, admin_user)
    db.commit()

    db.expire_all()
    pinned = [p for p in list_packages(db, CLIENT) if p.is_pinned]
    assert [p.id for p in pinned] == [second.id]


def test_unpinning_falls_back_to_recency(db: Session, admin_user: User) -> None:
    now = datetime.now(UTC)
    older = make_package(db, label="2023", period_end=now - timedelta(days=730))
    newer = make_package(db, label="2024", period_end=now - timedelta(days=365))

    pin_package(db, older, admin_user)
    db.commit()
    pin_package(db, older, admin_user, pinned=False)
    db.commit()

    chosen, _ = select_baseline(db, CLIENT)
    assert chosen.id == newer.id


def test_a_package_with_no_period_end_sorts_below_one_with_a_period_end(db: Session) -> None:
    dated = make_package(db, label="dated", period_end=datetime(2020, 12, 31, tzinfo=UTC))
    make_package(db, label="undated", period_end=None)

    assert list_packages(db, CLIENT)[0].id == dated.id


# --- Readiness ------------------------------------------------------------


def test_a_package_of_spreadsheets_and_pdfs_is_usable_without_a_trial_balance(
    db: Session,
) -> None:
    """Spec item 1: a trial balance is used if present, never required."""
    package = make_package(db)
    add_document(
        db,
        package,
        make_document(
            db,
            "workpapers.xlsx",
            make_xlsx([["Account", "Balance"], ["Rent", 24000]]),
            "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
        ),
    )
    add_document(
        db, package, make_document(db, "notes.pdf", make_pdf("Prior year notes"), "application/pdf")
    )
    db.commit()

    readiness = package_readiness(db, package)
    assert readiness["usable"] is True
    assert readiness["readable"] == 2
    assert readiness["unreadable"] == 0


def test_a_package_of_scans_is_reported_as_not_usable(db: Session) -> None:
    """A baseline of four scanned PDFs is a baseline in name only — say so before the run."""
    package = make_package(db)
    add_document(
        db,
        package,
        make_document(db, "scan.jpg", b"\xff\xd8\xff\xe0 jpeg", "image/jpeg"),
    )
    db.commit()

    readiness = package_readiness(db, package)
    assert readiness["usable"] is False
    assert readiness["unreadable"] == 1
    assert any("scan.jpg" in problem for problem in readiness["problems"])


def test_adding_the_same_document_twice_is_a_no_op(db: Session) -> None:
    package = make_package(db)
    document = make_document(db, "a.csv", b"Account,Amount\nRent,100\n", "text/csv")

    assert add_document(db, package, document) is True
    assert add_document(db, package, document) is False
    db.commit()
    assert len(package.documents) == 1


# --- API ------------------------------------------------------------------


def test_client_settings_round_trip(admin_client: TestClient, db: Session) -> None:
    from app.services.clients import ensure_client

    ensure_client(db, CLIENT, "Acme Holdings")
    db.commit()

    response = admin_client.patch(
        f"/api/clients/{CLIENT}",
        json={"country": "GB", "tax_type": "CT600", "confidence_threshold": 0.9},
    )
    assert response.status_code == 200, response.text
    body = response.json()
    assert body["country"] == "GB"
    assert body["tax_type"] == "CT600"
    assert body["confidence_threshold"] == 0.9


def test_clearing_an_override_restores_the_firm_default(
    admin_client: TestClient, db: Session
) -> None:
    """Sending null must mean "inherit", not "leave it alone"."""
    from app.services.clients import ensure_client

    ensure_client(db, CLIENT, "Acme Holdings")
    db.commit()

    admin_client.patch(f"/api/clients/{CLIENT}", json={"confidence_threshold": 0.9})
    resolved = admin_client.get(f"/api/clients/{CLIENT}/effective-settings").json()
    assert resolved["confidence_threshold"] == 0.9
    assert "client" in resolved["confidence_threshold_source"]

    admin_client.patch(f"/api/clients/{CLIENT}", json={"confidence_threshold": None})
    resolved = admin_client.get(f"/api/clients/{CLIENT}/effective-settings").json()
    assert resolved["confidence_threshold_source"] == "firm default"


def test_staff_cannot_edit_client_settings(staff_client: TestClient, db: Session) -> None:
    from app.services.clients import ensure_client

    ensure_client(db, CLIENT, "Acme Holdings")
    db.commit()

    response = staff_client.patch(f"/api/clients/{CLIENT}", json={"country": "US"})
    assert response.status_code == 403


def test_baseline_endpoint_explains_its_choice(admin_client: TestClient, db: Session) -> None:
    make_package(db, label="2024 Bookkeeping", period_end=datetime(2024, 12, 31, tzinfo=UTC))

    body = admin_client.get(f"/api/clients/{CLIENT}/baseline").json()
    assert body["package"]["label"] == "2024 Bookkeeping"
    assert body["reason"]


def test_pin_through_the_api(admin_client: TestClient, db: Session) -> None:
    package = make_package(db)

    response = admin_client.post(f"/api/prior-year/{package.id}/pin", json={"pinned": True})
    assert response.status_code == 200
    assert response.json()["is_pinned"] is True
    assert response.json()["pinned_by_email"] == "admin@example.com"


def test_package_documents_endpoint_reports_readability(
    admin_client: TestClient, db: Session
) -> None:
    package = make_package(db)
    add_document(
        db, package, make_document(db, "scan.png", b"\x89PNG\r\n", "image/png")
    )
    db.commit()

    body = admin_client.get(f"/api/prior-year/{package.id}/documents").json()
    assert body[0]["readable"] is False
    assert "OCR" in body[0]["reason"] or "ocr" in body[0]["reason"]


def test_prior_year_endpoints_require_a_session(client: TestClient) -> None:
    assert client.get(f"/api/clients/{CLIENT}/prior-year").status_code == 401
    assert client.get("/api/prior-year/1").status_code == 401
