"""What "reading a document" means in this system.

The AI engine cannot look at a PDF or an .xlsx file. Something has to turn stored bytes
into text, and that step is where most of the honesty in this pipeline lives — because
the interesting cases are the ones that *don't* extract cleanly.

Three outcomes, and the difference between them matters:

* **Extracted.** Text came out. It may still be partial (a huge workbook is truncated),
  and `truncated` says so rather than pretending otherwise.
* **Unreadable.** The file is a type we cannot read as text — a scanned image, an
  encrypted PDF, a corrupt workbook. Spec item 3 of the safeguards list requires the
  system to stop and flag when "a file cannot be read", so this is a first-class result
  that produces a flag, not an exception someone might swallow.
* **Empty.** It read fine and contained nothing. Different from unreadable: a blank
  worksheet is a fact about the client's file, not a failure of ours.

There is deliberately no OCR. Adding it would silently turn "we could not read this
scanned receipt" into "we guessed at this scanned receipt", and a bookkeeping system
should not guess at source documents without saying so. A scanned image is flagged for a
human, which is the correct answer until OCR is a decision someone has made on purpose.
"""

from __future__ import annotations

import enum
from dataclasses import dataclass, field

# Extraction output is fed to a language model, so it is bounded. These limits exist to
# keep one 200-sheet workbook from crowding out every other document in the prompt, not
# because the model cannot technically accept more.
MAX_CHARS_PER_DOCUMENT = 60_000
MAX_ROWS_PER_SHEET = 500
MAX_COLS_PER_ROW = 60
MAX_PDF_PAGES = 80


class ExtractionStatus(str, enum.Enum):
    EXTRACTED = "extracted"
    EMPTY = "empty"
    UNREADABLE = "unreadable"


@dataclass(slots=True)
class ExtractedTable:
    """A sheet, or a CSV, as a grid of stringified cells."""

    name: str
    rows: list[list[str]] = field(default_factory=list)
    truncated: bool = False

    def to_text(self) -> str:
        header = f"### {self.name}"
        body = "\n".join(" | ".join(cell for cell in row) for row in self.rows)
        suffix = "\n[… further rows omitted]" if self.truncated else ""
        return f"{header}\n{body}{suffix}"


@dataclass(slots=True)
class ExtractedContent:
    """The result of reading one document."""

    status: ExtractionStatus
    text: str = ""
    tables: list[ExtractedTable] = field(default_factory=list)
    page_count: int = 0
    truncated: bool = False
    # Why it could not be read, in words a reviewer can act on. Empty when it was read.
    reason: str = ""
    # Non-fatal observations worth surfacing (a sheet that failed, a page that was blank).
    warnings: list[str] = field(default_factory=list)

    @property
    def readable(self) -> bool:
        return self.status is ExtractionStatus.EXTRACTED

    def as_prompt_text(self) -> str:
        """Everything extracted, as one block for the model."""
        parts = [table.to_text() for table in self.tables]
        if self.text.strip():
            parts.append(self.text.strip())
        combined = "\n\n".join(part for part in parts if part.strip())
        if len(combined) > MAX_CHARS_PER_DOCUMENT:
            combined = combined[:MAX_CHARS_PER_DOCUMENT] + "\n[… truncated]"
        return combined


def unreadable(reason: str) -> ExtractedContent:
    return ExtractedContent(status=ExtractionStatus.UNREADABLE, reason=reason)


def empty(note: str = "") -> ExtractedContent:
    return ExtractedContent(
        status=ExtractionStatus.EMPTY,
        reason=note,
        warnings=[note] if note else [],
    )


def clip_row(values: list[str]) -> list[str]:
    """Trim trailing blanks and cap width, so a sparse sheet does not become mostly commas."""
    row = [value.strip() for value in values[:MAX_COLS_PER_ROW]]
    while row and not row[-1]:
        row.pop()
    return row
