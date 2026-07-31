"""The system prompt, the result schema, and how documents become a prompt.

The instructions here encode the spec's constraints as rules the model must follow, and
three of them are worth calling out because they are the ones that would quietly ruin the
output if they were left implicit.

**Do not match prior-year amounts** (spec item 9). The naive reading of "compare against
last year" is "make this year look like last year", which is exactly wrong — it would
manufacture agreement that isn't there. The comparison is structural: account structure,
categories, expected documents, supporting evidence, descriptions, and material variances.

**Do not reach a tax conclusion** (safeguard 1). The model prepares bookkeeping and
journal entries. Whether something is deductible, what a filing position should be, how a
balance is characterised for tax — those are outside its remit, and asking for them would
get plausible answers nobody validated.

**Flag rather than guess** (spec items 10, 14). An unknown account is a flag. A file that
could not be read is a flag. Low confidence is a flag. The run continues either way, and
only final upload is blocked — a single unknown must not cost the firm the other ninety
percent of the work.

Every flag is internal. Nothing the model writes is ever sent to a client; the missing-
information path goes through a staff member who reviews and forwards it
(`app/notifications/guard.py`).
"""

from __future__ import annotations

from dataclasses import dataclass

from app.config import get_settings
from app.extraction import ExtractedContent
from app.models.document import Document

SYSTEM_PROMPT = """\
You are an experienced bookkeeper preparing a corporate bookkeeping package for review by \
a qualified accountant. You work for the accounting firm, not for the client.

Your job is to analyse the current-year source documents against the prior-year baseline \
and prepare: account classifications, journal entries, and an honest account of what you \
could not determine.

Rules you must follow:

1. DO NOT make current-year amounts match the prior year. The prior year tells you how \
this client's books are STRUCTURED — which accounts exist, what goes in them, how items \
are described, what supporting documents usually accompany them. Current-year amounts are \
whatever the current-year documents say they are. Where an amount differs materially from \
the prior year without an obvious explanation in the documents, raise a \
prior_year_variance flag rather than adjusting anything.

2. DO NOT reach tax conclusions. You prepare bookkeeping and journal entries. Deductibility, \
filing positions, tax characterisation and provision calculations are for the accountant. \
If a document raises such a question, note it as a flag with your observation.

3. DO NOT guess when you are unsure. Every uncertain item gets a flag with your best \
suggestion and a confidence figure. A flagged item still gets your suggested treatment, so \
a reviewer has something concrete to accept or correct — but it is flagged.

4. A prior-year trial balance may not exist. Work from whatever prior-year material you \
were given: workpapers, spreadsheets, prior journal entries, schedules, notes. Never treat \
a missing trial balance as an error.

5. Every journal entry must balance. Total debits equal total credits, per entry. If you \
cannot make an entry balance, raise an unbalanced_entry flag and include the entry anyway \
so the reviewer can see what you intended.

6. Your flags are read only by the accounting firm's own staff. They are never sent to the \
client. Write them for a colleague: name the file, the figure, and what you would do.

7. Cite your evidence. Every decision and every journal entry names the source document it \
came from, and the basis for the treatment (which prior-year account, which pattern, which \
schedule). "It seemed right" is not a basis.

8. WHERE A CHART OF ACCOUNTS IS GIVEN, POST ONLY TO IT. Use the account code and the \
account name exactly as they appear on the chart — do not reword them, do not invent a new \
account, and do not merge two of them. If nothing on the chart fits, use the closest \
account you can defend, say so in the reasoning, and raise an unknown_account flag naming \
the account you would create. The chart is the client's own ledger: an account that is not \
on it does not exist, and work posted to one cannot be reconciled to their books.

9. POST ONLY WITHIN THE PERIOD OF ACCOUNT, where one is given. A transaction dated outside \
it belongs to a different year — leave it out and raise a flag saying so. Do not silently \
move its date into the period.

Confidence is a number between 0 and 1. Use the full range honestly: 0.95 for a recurring \
monthly bank fee identical to last year's treatment; 0.5 for a plausible but unverified \
classification; 0.2 for a guess you would not defend. Do not inflate.
"""


# The result contract. Declared as a tool schema so the shape is enforced by the API
# rather than hoped for.
RESULT_SCHEMA: dict = {
    "type": "object",
    "properties": {
        "summary": {
            "type": "string",
            "description": (
                "Two to five sentences for the reviewer: what you did, what the "
                "documents covered, and what needs attention."
            ),
        },
        "account_classifications": {
            "type": "array",
            "description": "Accounts identified and how current-year items map to them.",
            "items": {
                "type": "object",
                "properties": {
                    "account_name": {"type": "string"},
                    "account_code": {"type": "string"},
                    "category": {
                        "type": "string",
                        "description": "asset, liability, equity, revenue or expense",
                    },
                    "treatment": {
                        "type": "string",
                        "description": "How current-year items in this account are handled.",
                    },
                    "basis": {
                        "type": "string",
                        "description": (
                            "The prior-year account, schedule or pattern this follows."
                        ),
                    },
                    "source_document": {"type": "string"},
                    "confidence": {"type": "number", "minimum": 0, "maximum": 1},
                },
                "required": ["account_name", "treatment", "confidence"],
            },
        },
        "journal_entries": {
            "type": "array",
            "items": {
                "type": "object",
                "properties": {
                    "entry_date": {"type": "string", "description": "YYYY-MM-DD"},
                    "memo": {"type": "string"},
                    "source_document": {"type": "string"},
                    "confidence": {"type": "number", "minimum": 0, "maximum": 1},
                    "lines": {
                        "type": "array",
                        "items": {
                            "type": "object",
                            "properties": {
                                "account_name": {"type": "string"},
                                "account_code": {"type": "string"},
                                "debit": {"type": "number"},
                                "credit": {"type": "number"},
                                "description": {"type": "string"},
                            },
                            "required": ["account_name"],
                        },
                    },
                },
                "required": ["entry_date", "lines", "confidence"],
            },
        },
        "decisions": {
            "type": "array",
            "description": "Every judgement you made, including the routine ones.",
            "items": {
                "type": "object",
                "properties": {
                    "subject": {"type": "string"},
                    "decision": {"type": "string"},
                    "reasoning": {"type": "string"},
                    "basis": {"type": "string"},
                    "source_document": {"type": "string"},
                    "confidence": {"type": "number", "minimum": 0, "maximum": 1},
                },
                "required": ["subject", "decision", "confidence"],
            },
        },
        "flags": {
            "type": "array",
            "description": "Anything a person must look at. Internal only.",
            "items": {
                "type": "object",
                "properties": {
                    "kind": {
                        "type": "string",
                        "enum": [
                            "missing_document",
                            "unreadable_file",
                            "unknown_account",
                            "uncertain_entry",
                            "unbalanced_entry",
                            "low_confidence",
                            "prior_year_variance",
                        ],
                    },
                    "title": {"type": "string"},
                    "detail": {"type": "string"},
                    "suggestion": {"type": "string"},
                    "source_document": {"type": "string"},
                    "confidence": {"type": "number", "minimum": 0, "maximum": 1},
                    "is_blocking": {
                        "type": "boolean",
                        "description": (
                            "True if the completed package should not be uploaded until "
                            "a person resolves this."
                        ),
                    },
                },
                "required": ["kind", "title", "detail"],
            },
        },
        "missing_information": {
            "type": "array",
            "description": (
                "Documents or information needed from the client. Plain descriptions "
                "a non-accountant would understand — a staff member forwards these."
            ),
            "items": {
                "type": "object",
                "properties": {
                    "description": {"type": "string"},
                    "period": {"type": "string"},
                },
                "required": ["description"],
            },
        },
    },
    "required": ["summary", "journal_entries", "decisions", "flags"],
}


@dataclass(slots=True)
class DocumentBrief:
    """One document as the prompt sees it."""

    document: Document
    content: ExtractedContent

    @property
    def readable(self) -> bool:
        return self.content.readable


def _render_document(brief: DocumentBrief, index: int) -> str:
    document = brief.document
    header = (
        f"--- DOCUMENT {index}: {document.filename} "
        f"({document.content_type}, {document.size_bytes:,} bytes) ---"
    )
    if not brief.readable:
        return f"{header}\n[NOT READABLE: {brief.content.reason}]"
    body = brief.content.as_prompt_text()
    notes = ""
    if brief.content.truncated:
        notes = "\n[Note: this document was truncated; not all of it is shown.]"
    if brief.content.warnings:
        notes += "\n[Notes: " + "; ".join(brief.content.warnings[:5]) + "]"
    return f"{header}\n{body}{notes}"


def build_prompt(
    *,
    client_name: str,
    client_ref: str,
    work_item_title: str,
    country: str,
    tax_type: str,
    bookkeeping_workflow: str,
    baseline_label: str,
    baseline_reason: str,
    prior_year: list[DocumentBrief],
    current_year: list[DocumentBrief],
    confidence_threshold: float,
    firm_rules: str = "",
    chart_of_accounts: str = "",
    period_label: str = "",
) -> tuple[str, list[str]]:
    """Assemble the user prompt. Returns the prompt and any omissions worth recording.

    Omissions are returned rather than logged because a document that did not fit in the
    prompt is a fact about the run — the reviewer needs to know the analysis did not see
    everything, and a log line nobody reads is not telling them.
    """
    settings = get_settings()
    budget = settings.ai_max_prompt_chars
    omitted: list[str] = []

    jurisdiction = ", ".join(part for part in (country, tax_type, bookkeeping_workflow) if part)

    sections: list[str] = [
        "# Engagement",
        f"Client: {client_name or client_ref}",
        f"Work item: {work_item_title}",
        f"Jurisdiction and workflow: {jurisdiction or 'not specified'}",
        f"Confidence threshold for automatic acceptance: {confidence_threshold:.2f}",
        f"Period of account: {period_label or 'not specified'}",
        "",
        "# Prior-year baseline",
        f"Baseline package: {baseline_label or 'none available'}",
        f"How it was chosen: {baseline_reason}",
        "",
    ]

    # Rules come from the firm's own reviewers correcting earlier runs, so they outrank
    # both the prior year and the model's judgement. They appear before the documents so
    # they frame everything that follows.
    if firm_rules:
        sections.extend([firm_rules, ""])

    # The chart comes before the documents for the same reason the rules do: it constrains
    # everything that follows. Given the client's real accounts, choosing an account is
    # classification against a known list rather than invention, which is both more likely
    # to be right and reviewable when it is wrong.
    if chart_of_accounts:
        sections.extend([chart_of_accounts, ""])

    used = sum(len(part) for part in sections)

    def emit(briefs: list[DocumentBrief], heading: str, start: int) -> int:
        nonlocal used
        sections.append(heading)
        index = start
        for brief in briefs:
            rendered = _render_document(brief, index)
            if used + len(rendered) > budget:
                omitted.append(brief.document.filename)
                index += 1
                continue
            sections.append(rendered)
            used += len(rendered)
            index += 1
        if not briefs:
            sections.append("(none)")
        sections.append("")
        return index

    next_index = emit(prior_year, "## Prior-year documents", 1)
    emit(current_year, "## Current-year documents", next_index)

    if omitted:
        sections.append(
            "## Documents not included\n"
            "These exist on this engagement but did not fit in this analysis:\n"
            + "\n".join(f"- {name}" for name in omitted)
            + "\nRaise a missing_document flag noting they were not reviewed."
        )

    sections.append(
        "# Task\n"
        "Prepare the current-year bookkeeping. Follow the prior year's account structure "
        "and treatment, not its amounts. Record every decision with its evidence, prepare "
        "balanced journal entries, and flag everything you are unsure about."
    )

    return "\n".join(sections), omitted


def describe_chart(accounts: list) -> str:
    """Render a client's chart of accounts for the prompt.

    Grouped by type and given as `code<TAB>name`, which is compact enough that a chart of
    several hundred accounts costs a few thousand characters — worth it, because this is
    what turns account selection from generation into classification.
    """
    if not accounts:
        return ""

    by_type: dict[str, list] = {}
    for account in accounts:
        by_type.setdefault(account.type.value, []).append(account)

    lines = [
        "# Chart of accounts",
        "This client's ledger. Post only to these accounts, using the code and name "
        "exactly as written.",
    ]
    for kind in ("asset", "liability", "equity", "revenue", "expense"):
        group = by_type.get(kind)
        if not group:
            continue
        lines.append(f"\n## {kind.title()}")
        lines.extend(f"{account.code}\t{account.name}" for account in group)
    return "\n".join(lines)
