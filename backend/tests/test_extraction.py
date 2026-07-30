"""Reading documents.

The cases that matter are the failures. Anyone can extract a clean CSV; what determines
whether this system is trustworthy is that a scanned PDF, an encrypted file and a .exe
all produce an explicit, actionable "cannot read" rather than an empty string that looks
like a document with no content in it.
"""

from __future__ import annotations

import csv
import io

import pytest

from app.extraction import extract_bytes
from app.extraction.base import ExtractionStatus


def make_xlsx(rows: list[list[object]], sheet_name: str = "Trial Balance") -> bytes:
    import openpyxl

    workbook = openpyxl.Workbook()
    sheet = workbook.active
    sheet.title = sheet_name
    for row in rows:
        sheet.append(row)
    buffer = io.BytesIO()
    workbook.save(buffer)
    return buffer.getvalue()


def make_csv(rows: list[list[str]], delimiter: str = ",") -> bytes:
    buffer = io.StringIO()
    csv.writer(buffer, delimiter=delimiter).writerows(rows)
    return buffer.getvalue().encode()


# --- Spreadsheets ---------------------------------------------------------


def test_excel_extracts_cells_with_sheet_names() -> None:
    data = make_xlsx([["Account", "Balance"], ["Bank charges", 1240.5]])
    result = extract_bytes(data, filename="workpapers.xlsx")

    assert result.readable
    assert result.tables[0].name == "Trial Balance"
    text = result.as_prompt_text()
    assert "Bank charges" in text and "1240.5" in text


def test_excel_dates_are_formatted_not_repred() -> None:
    """`datetime(2025, 3, 31, 0, 0)` in a prompt is noise; `2025-03-31` is a date."""
    import datetime as dt

    data = make_xlsx([["Date", "Amount"], [dt.datetime(2025, 3, 31), 100]])
    text = extract_bytes(data, filename="ledger.xlsx").as_prompt_text()

    assert "2025-03-31" in text
    assert "00:00:00" not in text


def test_excel_with_only_blank_sheets_is_empty_not_unreadable() -> None:
    """A blank worksheet is a fact about the client's file, not a failure of ours."""
    result = extract_bytes(make_xlsx([]), filename="blank.xlsx")
    assert result.status is ExtractionStatus.EMPTY
    assert not result.readable


def test_a_corrupt_workbook_is_unreadable_with_a_reason() -> None:
    result = extract_bytes(b"PK\x03\x04 not really a workbook", filename="broken.xlsx")
    assert result.status is ExtractionStatus.UNREADABLE
    assert result.reason


def test_excel_is_detected_from_bytes_when_the_content_type_is_generic() -> None:
    """Browsers and Karbon both send application/octet-stream for .xlsx often enough."""
    data = make_xlsx([["Account", "Balance"], ["Rent", 2400]])
    result = extract_bytes(data, content_type="application/octet-stream", filename="x")
    assert result.readable
    assert "Rent" in result.as_prompt_text()


# --- CSV ------------------------------------------------------------------


def test_csv_round_trips() -> None:
    data = make_csv([["Date", "Description", "Amount"], ["2025-01-04", "Stripe fee", "-12.40"]])
    result = extract_bytes(data, content_type="text/csv", filename="bank.csv")

    assert result.readable
    assert "Stripe fee" in result.as_prompt_text()


def test_semicolon_delimited_csv_is_sniffed() -> None:
    """European exports use semicolons; assuming a comma would produce one wide column."""
    data = make_csv([["Date", "Amount"], ["2025-01-04", "1.234,50"]], delimiter=";")
    result = extract_bytes(data, content_type="text/csv", filename="euro.csv")

    assert result.readable
    assert result.tables[0].rows[0] == ["Date", "Amount"]


def test_cp1252_csv_decodes() -> None:
    """Accounting exports are frequently cp1252, not UTF-8."""
    data = "Description,Amount\r\nCaf\xe9 supplies,12.00\r\n".encode("cp1252")
    result = extract_bytes(data, content_type="text/csv", filename="legacy.csv")

    assert result.readable
    assert "Caf" in result.as_prompt_text()


def test_empty_csv_is_empty() -> None:
    assert extract_bytes(b"", content_type="text/csv", filename="a.csv").status is (
        ExtractionStatus.EMPTY
    )


# --- PDF ------------------------------------------------------------------


def make_pdf(text: str) -> bytes:
    """A minimal single-page PDF with real text content."""
    content = f"BT /F1 12 Tf 72 720 Td ({text}) Tj ET".encode()
    objects = [
        b"<< /Type /Catalog /Pages 2 0 R >>",
        b"<< /Type /Pages /Kids [3 0 R] /Count 1 >>",
        b"<< /Type /Page /Parent 2 0 R /MediaBox [0 0 612 792] "
        b"/Resources << /Font << /F1 5 0 R >> >> /Contents 4 0 R >>",
        b"<< /Length " + str(len(content)).encode() + b" >>\nstream\n" + content + b"\nendstream",
        b"<< /Type /Font /Subtype /Type1 /BaseFont /Helvetica >>",
    ]

    out = bytearray(b"%PDF-1.4\n")
    offsets = []
    for index, body in enumerate(objects, start=1):
        offsets.append(len(out))
        out += f"{index} 0 obj\n".encode() + body + b"\nendobj\n"

    xref_at = len(out)
    out += f"xref\n0 {len(objects) + 1}\n".encode()
    out += b"0000000000 65535 f \n"
    for offset in offsets:
        out += f"{offset:010d} 00000 n \n".encode()
    out += (
        f"trailer\n<< /Size {len(objects) + 1} /Root 1 0 R >>\nstartxref\n{xref_at}\n".encode()
        + b"%%EOF\n"
    )
    return bytes(out)


def test_pdf_text_is_extracted() -> None:
    result = extract_bytes(make_pdf("Bank statement March 2025"), filename="statement.pdf")
    assert result.readable
    assert "Bank statement" in result.as_prompt_text()


def test_a_pdf_with_no_text_reads_as_unreadable_and_says_why() -> None:
    """A scan must reach a human as a flag, not pass as a document with no content."""
    # A structurally valid PDF whose single page carries no text objects.
    blank = make_pdf("").replace(b"(", b"").replace(b") Tj", b"")
    result = extract_bytes(blank, filename="scan.pdf")

    assert result.status is ExtractionStatus.UNREADABLE
    assert "scanned" in result.reason.lower()
    assert "ocr" in result.reason.lower()


def test_pdf_is_detected_from_magic_bytes() -> None:
    result = extract_bytes(make_pdf("Hello"), content_type="", filename="no-extension")
    assert result.readable


# --- Types we cannot read -------------------------------------------------


@pytest.mark.parametrize(
    "content_type,filename",
    [
        ("image/jpeg", "receipt.jpg"),
        ("image/png", "cheque.png"),
        ("", "scan.tiff"),
    ],
)
def test_images_are_unreadable_and_name_ocr_as_the_reason(
    content_type: str, filename: str
) -> None:
    result = extract_bytes(b"\xff\xd8\xff\xe0 jpeg bytes", content_type=content_type,
                           filename=filename)
    assert result.status is ExtractionStatus.UNREADABLE
    assert "ocr" in result.reason.lower()


def test_word_documents_are_unreadable_with_a_workaround() -> None:
    result = extract_bytes(
        b"\xd0\xcf\x11\xe0",
        content_type="application/msword",
        filename="notes.doc",
    )
    assert result.status is ExtractionStatus.UNREADABLE
    assert "pdf" in result.reason.lower()


def test_an_unknown_binary_is_unreadable_rather_than_silently_empty() -> None:
    result = extract_bytes(b"\x00\x01\x02\x03", content_type="", filename="tool.bin")
    assert result.status is ExtractionStatus.UNREADABLE
    assert not result.readable


# --- Bounds ---------------------------------------------------------------


def test_a_huge_sheet_is_truncated_and_says_so() -> None:
    """A 200-sheet workbook must not crowd every other document out of the prompt."""
    rows = [["Row", str(index)] for index in range(2000)]
    result = extract_bytes(make_xlsx(rows), filename="huge.xlsx")

    assert result.readable
    assert result.truncated
    assert "omitted" in result.as_prompt_text()


def test_prompt_text_is_capped() -> None:
    from app.extraction.base import MAX_CHARS_PER_DOCUMENT

    rows = [[f"Account {index}", "x" * 200] for index in range(400)]
    text = extract_bytes(make_xlsx(rows), filename="wide.xlsx").as_prompt_text()
    assert len(text) <= MAX_CHARS_PER_DOCUMENT + 40
