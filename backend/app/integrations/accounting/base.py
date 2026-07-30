"""Accounting-platform adapter interfaces.

Spec item 15 is explicit: do NOT build fake integrations with QuickBooks, Xero, Sage,
Caseware, Taxprep or anything else yet — define the interfaces so they can be added later.

So this module contains interfaces and nothing else. There is no implementation here, and
adding one is a deliberate future decision, not something that should happen by accident.
Anything that imports `LedgerAdapter` and finds only `UnavailableAdapter` registered is
behaving correctly.
"""

from __future__ import annotations

from abc import ABC, abstractmethod
from dataclasses import dataclass
from datetime import date
from decimal import Decimal


@dataclass(frozen=True, slots=True)
class Account:
    """A chart-of-accounts entry as the external platform describes it."""

    code: str
    name: str
    account_type: str = ""
    is_active: bool = True


@dataclass(frozen=True, slots=True)
class JournalLine:
    account_code: str
    account_name: str
    debit: Decimal = Decimal("0")
    credit: Decimal = Decimal("0")
    description: str = ""


@dataclass(frozen=True, slots=True)
class JournalEntry:
    entry_date: date
    lines: tuple[JournalLine, ...]
    memo: str = ""
    source_document: str = ""

    @property
    def balances(self) -> bool:
        return sum(line.debit for line in self.lines) == sum(line.credit for line in self.lines)


class LedgerAdapter(ABC):
    """What any accounting-platform integration must provide.

    Implementations are out of scope until a platform is actually commissioned.
    """

    name: str = "unnamed"

    @abstractmethod
    def is_available(self) -> bool:
        """Whether this adapter is configured and reachable."""

    @abstractmethod
    def fetch_chart_of_accounts(self, client_ref: str) -> list[Account]:
        """Return the client's chart of accounts."""

    @abstractmethod
    def push_journal_entries(self, client_ref: str, entries: list[JournalEntry]) -> str:
        """Post journal entries; return the platform's reference for the batch."""


class UnavailableAdapter(LedgerAdapter):
    """The only adapter that exists today.

    Registered for every platform so calling code can be written against the interface
    now and get an explicit, informative failure rather than a silent no-op.
    """

    def __init__(self, name: str) -> None:
        self.name = name

    def is_available(self) -> bool:
        return False

    def _refuse(self) -> None:
        raise NotImplementedError(
            f"The {self.name} integration is not built. Spec item 15 defers all accounting "
            "platform integrations until one is commissioned; implement LedgerAdapter for "
            f"{self.name} at that point."
        )

    def fetch_chart_of_accounts(self, client_ref: str) -> list[Account]:
        self._refuse()
        raise AssertionError("unreachable")

    def push_journal_entries(self, client_ref: str, entries: list[JournalEntry]) -> str:
        self._refuse()
        raise AssertionError("unreachable")


# Platforms named in the spec. All deliberately unavailable.
REGISTRY: dict[str, LedgerAdapter] = {
    name: UnavailableAdapter(name)
    for name in ("quickbooks", "xero", "sage", "caseware", "taxprep")
}


def get_adapter(name: str) -> LedgerAdapter:
    try:
        return REGISTRY[name.lower()]
    except KeyError:
        raise KeyError(
            f"Unknown accounting platform {name!r}. Known: {', '.join(sorted(REGISTRY))}"
        ) from None
