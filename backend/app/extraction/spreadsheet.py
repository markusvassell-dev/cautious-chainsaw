"""Excel and CSV extraction.

Prior-year workpapers arrive as spreadsheets more often than anything else, so this is
the reader that matters most for Phase 3.

Two decisions worth stating:

**Formulas are read as their cached values, not their text.** `openpyxl` in `data_only`
mode returns the value Excel last computed. A cell reading `=SUM(B2:B40)` is only useful
to the AI as `48,210.55`. The cost is that a workbook saved by a tool which never
computed the formulas yields blanks — which shows up as an empty or thin extraction and
gets flagged, rather than being passed off as real numbers.

**Dates are formatted, not repr'd.** `datetime(2025, 3, 31, 0, 0)` in a prompt is noise;
`2025-03-31` is a date. Bookkeeping is full of dates and the model should see them as
such.
"""

from __future__ import annotations

import csv
import datetime as dt
import io
import logging
from decimal import Decimal

from app.extraction.base import (
    MAX_ROWS_PER_SHEET,
    ExtractedContent,
    ExtractedTable,
    ExtractionStatus,
    clip_row,
    empty,
    unreadable,
)

logger = logging.getLogger(__name__)


def _cell_to_text(value: object) -> str:
    if value is None:
        return ""
    if isinstance(value, dt.datetime):
        # Midnight almost always means "a date", not "a timestamp at midnight".
        if value.time() == dt.time(0, 0):
            return value.date().isoformat()
        return value.isoformat(sep=" ", timespec="minutes")
    if isinstance(value, dt.date):
        return value.isoformat()
    if isinstance(value, bool):
        return "TRUE" if value else "FALSE"
    if isinstance(value, float):
        # Trim float noise: 1234.5600000000001 helps nobody.
        return f"{value:.10g}"
    if isinstance(value, Decimal):
        return str(value)
    return str(value).strip()


def extract_excel(data: bytes, filename: str = "") -> ExtractedContent:
    try:
        import openpyxl
    except ImportError:  # pragma: no cover - dependency is declared
        return unreadable("Excel support is not installed on this deployment.")

    try:
        workbook = openpyxl.load_workbook(
            io.BytesIO(data), data_only=True, read_only=True, keep_links=False
        )
    except Exception as exc:  # noqa: BLE001 - openpyxl raises a wide variety
        logger.info("Could not open workbook %s: %s", filename, exc)
        return unreadable(f"The workbook could not be opened ({type(exc).__name__}).")

    tables: list[ExtractedTable] = []
    warnings: list[str] = []
    truncated = False

    try:
        for sheet in workbook.worksheets:
            try:
                rows: list[list[str]] = []
                sheet_truncated = False
                for index, raw in enumerate(sheet.iter_rows(values_only=True)):
                    if index >= MAX_ROWS_PER_SHEET:
                        sheet_truncated = truncated = True
                        break
                    row = clip_row([_cell_to_text(value) for value in raw])
                    if row:
                        rows.append(row)
                if rows:
                    tables.append(
                        ExtractedTable(name=sheet.title, rows=rows, truncated=sheet_truncated)
                    )
            except Exception as exc:  # noqa: BLE001 - one bad sheet must not lose the rest
                warnings.append(f"Sheet {sheet.title!r} could not be read: {type(exc).__name__}")
    finally:
        workbook.close()

    if not tables:
        return empty("The workbook opened but every sheet was blank.")

    return ExtractedContent(
        status=ExtractionStatus.EXTRACTED,
        tables=tables,
        page_count=len(tables),
        truncated=truncated,
        warnings=warnings,
    )


def extract_csv(data: bytes, filename: str = "") -> ExtractedContent:
    text = _decode(data)
    if text is None:
        return unreadable("The file is not valid text in any encoding we tried.")
    if not text.strip():
        return empty("The file is empty.")

    # Sniff the delimiter rather than assuming a comma — European exports use semicolons
    # and bank downloads are frequently tab-separated.
    sample = text[:8192]
    try:
        dialect = csv.Sniffer().sniff(sample, delimiters=",;\t|")
    except csv.Error:
        dialect = csv.excel

    rows: list[list[str]] = []
    truncated = False
    for index, raw in enumerate(csv.reader(io.StringIO(text), dialect)):
        if index >= MAX_ROWS_PER_SHEET:
            truncated = True
            break
        row = clip_row(list(raw))
        if row:
            rows.append(row)

    if not rows:
        return empty("The file contained no data rows.")

    name = filename or "data"
    return ExtractedContent(
        status=ExtractionStatus.EXTRACTED,
        tables=[ExtractedTable(name=name, rows=rows, truncated=truncated)],
        page_count=1,
        truncated=truncated,
    )


def _decode(data: bytes) -> str | None:
    """Best-effort decode. Accounting exports are rarely UTF-8 and often cp1252."""
    for encoding in ("utf-8-sig", "utf-8", "cp1252", "latin-1"):
        try:
            return data.decode(encoding)
        except UnicodeDecodeError:
            continue
    return None


def extract_text_file(data: bytes, filename: str = "") -> ExtractedContent:
    text = _decode(data)
    if text is None:
        return unreadable("The file is not valid text in any encoding we tried.")
    if not text.strip():
        return empty("The file is empty.")
    return ExtractedContent(status=ExtractionStatus.EXTRACTED, text=text, page_count=1)
