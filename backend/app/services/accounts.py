"""The chart of accounts: importing it, and matching against it.

**Importing** accepts whatever a practice-management or bookkeeping package exports.
Nobody is going to reformat a CSV by hand before uploading it, so the parser finds its own
columns by header name across the aliases those packages actually use, and reports what it
could not understand rather than guessing.

**Matching** is the part the engine depends on. The model is given the chart and asked to
choose from it, but it returns text, and text needs resolving to a row. The resolution is
deliberately strict-then-forgiving: an exact code match wins, then an exact name, then a
normalised name, and nothing else. Fuzzy matching is not used — booking to "Repairs" when
the chart says "Repairs and maintenance" is a judgement an accountant should make, and a
near-miss silently resolved is worse than an unmatched account flagged for review.
"""

from __future__ import annotations

import re
from dataclasses import dataclass, field

from sqlalchemy import select
from sqlalchemy.orm import Session

from app.extraction import extract_bytes
from app.models.account import Account, AccountType

#: Header aliases seen in exports from QuickBooks, Sage, Xero and CaseWare.
_CODE_HEADERS = ("code", "account code", "account no", "account number", "acct", "number", "no")
_NAME_HEADERS = ("name", "account name", "account", "description", "title")
_TYPE_HEADERS = ("type", "account type", "category", "classification")
_GIFI_HEADERS = ("gifi", "gifi code", "gifi_code")

#: Words those same exports use for each of the five categories. Matched as a prefix of
#: the cell, so "Other current asset" and "Fixed asset" both land on ASSET.
_TYPE_WORDS: tuple[tuple[str, AccountType], ...] = (
    ("asset", AccountType.ASSET),
    ("bank", AccountType.ASSET),
    ("cash", AccountType.ASSET),
    ("receivable", AccountType.ASSET),
    ("inventory", AccountType.ASSET),
    ("liabilit", AccountType.LIABILITY),
    ("payable", AccountType.LIABILITY),
    ("credit card", AccountType.LIABILITY),
    ("loan", AccountType.LIABILITY),
    ("equity", AccountType.EQUITY),
    ("capital", AccountType.EQUITY),
    ("retained", AccountType.EQUITY),
    ("share", AccountType.EQUITY),
    ("revenue", AccountType.REVENUE),
    ("income", AccountType.REVENUE),
    ("sales", AccountType.REVENUE),
    ("expense", AccountType.EXPENSE),
    ("cost of", AccountType.EXPENSE),
    ("cogs", AccountType.EXPENSE),
)

_SPACES = re.compile(r"\s+")
_PUNCTUATION = re.compile(r"[^a-z0-9 ]+")


def normalise(value: str) -> str:
    """Casefold, strip punctuation, collapse spaces.

    So "Bank Charges", "bank charges" and "Bank charges." resolve to one account, which is
    the whole reason a chart exists.
    """
    lowered = _PUNCTUATION.sub(" ", (value or "").strip().lower())
    return _SPACES.sub(" ", lowered).strip()


def account_type_from(text: str) -> AccountType | None:
    """Best reading of a type cell, or None when it says nothing recognisable."""
    lowered = normalise(text)
    if not lowered:
        return None
    for word, kind in _TYPE_WORDS:
        if lowered.startswith(word) or word in lowered:
            return kind
    return None


@dataclass
class ImportResult:
    """What an import did, in the terms the person who ran it cares about."""

    created: int = 0
    updated: int = 0
    unchanged: int = 0
    skipped: list[str] = field(default_factory=list)
    warnings: list[str] = field(default_factory=list)

    @property
    def total(self) -> int:
        return self.created + self.updated + self.unchanged


def _header_index(headers: list[str], aliases: tuple[str, ...]) -> int | None:
    """Find the column whose header matches an alias, preferring an exact match."""
    cleaned = [normalise(header) for header in headers]
    for alias in aliases:
        if alias in cleaned:
            return cleaned.index(alias)
    # Fall back to a header that merely contains the alias ("g/l account code").
    for alias in aliases:
        for index, header in enumerate(cleaned):
            if alias in header:
                return index
    return None


def parse_chart(data: bytes, filename: str = "") -> tuple[list[dict], list[str]]:
    """Read a chart of accounts out of a spreadsheet. Returns (rows, warnings).

    Only the shape is validated here; whether an account already exists is the caller's
    business, because that decision needs a database and this does not.
    """
    content = extract_bytes(data, filename=filename)
    warnings: list[str] = []

    tables = [table for table in content.tables if table.rows]
    if not tables:
        return [], ["Could not read any table out of that file."]

    table = max(tables, key=lambda candidate: len(candidate.rows))
    rows = [row for row in table.rows if any(cell.strip() for cell in row)]
    if len(rows) < 2:
        return [], ["The file has no data rows under its headings."]

    headers = rows[0]
    code_at = _header_index(headers, _CODE_HEADERS)
    name_at = _header_index(headers, _NAME_HEADERS)
    type_at = _header_index(headers, _TYPE_HEADERS)
    gifi_at = _header_index(headers, _GIFI_HEADERS)

    if name_at is None and code_at is None:
        return [], [
            "Could not find an account code or name column. Expected a heading row "
            "containing something like 'Code' and 'Name'; found: "
            + ", ".join(header for header in headers if header.strip())
        ]
    if type_at is None:
        warnings.append(
            "No account type column found. Every account was imported as an expense — "
            "correct the types before running, or the trial balance will not group "
            "correctly."
        )

    def cell(row: list[str], index: int | None) -> str:
        if index is None or index >= len(row):
            return ""
        return row[index].strip()

    parsed: list[dict] = []
    for number, row in enumerate(rows[1:], start=2):
        code = cell(row, code_at)
        name = cell(row, name_at)
        if not code and not name:
            continue
        # A total or section row: has a name but no code and no type.
        if not code:
            code = normalise(name).replace(" ", "-")[:60]

        kind = account_type_from(cell(row, type_at)) if type_at is not None else None
        parsed.append(
            {
                "row": number,
                "code": code[:60],
                "name": (name or code)[:300],
                "type": kind or AccountType.EXPENSE,
                "type_was_guessed": kind is None,
                "gifi_code": cell(row, gifi_at)[:10],
            }
        )

    return parsed, warnings


def import_chart(
    db: Session,
    client_ref: str,
    data: bytes,
    filename: str = "",
    *,
    deactivate_missing: bool = False,
) -> ImportResult:
    """Import or refresh a client's chart of accounts.

    Re-importing is safe and is the expected way to pick up new accounts: rows are matched
    on code and updated in place, so the accounts that existing entries point at keep their
    identity. Accounts absent from the file are left alone unless `deactivate_missing` is
    set, because a partial export is far more common than a genuine deletion, and silently
    retiring half a chart because somebody uploaded a filtered report would be its own
    disaster.
    """
    parsed, warnings = parse_chart(data, filename)
    result = ImportResult(warnings=list(warnings))
    if not parsed:
        return result

    existing = {
        account.code: account
        for account in db.scalars(select(Account).where(Account.client_ref == client_ref))
    }
    seen: set[str] = set()
    guessed = 0

    for row in parsed:
        code = row["code"]
        if code in seen:
            result.skipped.append(f"Row {row['row']}: duplicate code {code!r} — kept the first.")
            continue
        seen.add(code)
        if row["type_was_guessed"]:
            guessed += 1

        account = existing.get(code)
        if account is None:
            db.add(
                Account(
                    client_ref=client_ref,
                    code=code,
                    name=row["name"],
                    type=row["type"],
                    gifi_code=row["gifi_code"],
                )
            )
            result.created += 1
            continue

        changed = False
        if account.name != row["name"]:
            account.name, changed = row["name"], True
        # A guessed type must not overwrite one somebody set by hand.
        if not row["type_was_guessed"] and account.type is not row["type"]:
            account.type, changed = row["type"], True
        if row["gifi_code"] and account.gifi_code != row["gifi_code"]:
            account.gifi_code, changed = row["gifi_code"], True
        if not account.is_active:
            account.is_active, changed = True, True

        result.updated += changed
        result.unchanged += not changed

    if deactivate_missing:
        for code, account in existing.items():
            if code not in seen and account.is_active:
                account.is_active = False

    if guessed:
        result.warnings.append(
            f"{guessed} account(s) had no recognisable type and were imported as expenses."
        )

    db.flush()
    return result


def chart_for(db: Session, client_ref: str, *, active_only: bool = True) -> list[Account]:
    query = select(Account).where(Account.client_ref == client_ref)
    if active_only:
        query = query.where(Account.is_active.is_(True))
    return list(db.scalars(query.order_by(Account.code)))


def resolve(accounts: list[Account], code: str, name: str) -> Account | None:
    """Find the account a model's `account_code` / `account_name` refers to.

    Exact code, then exact name, then normalised name. No fuzzy matching — see the module
    docstring for why a near-miss is worse than an honest failure to match.
    """
    code = (code or "").strip()
    name = (name or "").strip()

    if code:
        for account in accounts:
            if account.code == code:
                return account

    if name:
        for account in accounts:
            if account.name == name:
                return account
        wanted = normalise(name)
        if wanted:
            for account in accounts:
                if normalise(account.name) == wanted:
                    return account
            # "6100 Bank charges" as a single string is a common model response.
            for account in accounts:
                if normalise(account.label) == wanted:
                    return account

    return None
