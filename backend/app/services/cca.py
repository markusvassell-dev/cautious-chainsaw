"""Capital cost allowance: the classes, the continuity, and the first-year rule.

Schedule 8 is a table of arithmetic, and arithmetic is exactly what a system should do:

    opening UCC + additions − disposals, adjusted for the first year, × rate = the maximum

Two things are deliberately *not* decided here.

**What to claim.** The maximum is computed; the claim is the accountant's. A corporation
with a loss usually claims nil to preserve the UCC for a profitable year, and a system that
always claimed the maximum would make that decision silently, every year, for every client.
`CcaPool.claim_override` is how the accountant says otherwise.

**The first-year factor.** The half-year rule (Reg 1100(2)) allows CCA on half of net
additions in the year of acquisition. The Accelerated Investment Incentive replaced that
with an enhanced first-year allowance for eligible property, and the enhancement is being
phased out over several years. That schedule is legislation, it changes, and an application
that hardcodes it is an application that is silently wrong the year after it was written.
So the factor is a field on the pool with a documented default, and `FIRST_YEAR_NOTE`
below says plainly that it should be checked against the current rules rather than trusted.

The class rates are the same story on a slower clock: they are defaults offered when a pool
is created, and every one of them is editable afterwards.
"""

from __future__ import annotations

from dataclasses import dataclass
from decimal import Decimal

from sqlalchemy import select
from sqlalchemy.orm import Session

from app.models.fiscal import FiscalPeriod
from app.models.tax import CcaPool

ZERO = Decimal("0.00")
HALF_YEAR = Decimal("0.5")

#: Shown wherever a first-year factor is edited. The system does not track the phase-out
#: schedule, and says so rather than implying it does.
FIRST_YEAR_NOTE = (
    "0.5 is the half-year rule. The Accelerated Investment Incentive replaces it with an "
    "enhanced factor for eligible property, and that enhancement is being phased out — "
    "check the factor for this property's available-for-use date against the current rules. "
    "This system does not track the phase-out schedule for you."
)


@dataclass(frozen=True)
class CcaClass:
    code: str
    rate_percent: Decimal
    description: str


#: Common classes, offered as defaults when a pool is created. Every rate is editable on
#: the pool afterwards, and this list is not exhaustive.
COMMON_CLASSES: tuple[CcaClass, ...] = (
    CcaClass("1", Decimal("4"), "Buildings acquired after 1987"),
    CcaClass("3", Decimal("5"), "Buildings acquired before 1988"),
    CcaClass("6", Decimal("10"), "Frame, log, stucco buildings; fences"),
    CcaClass("8", Decimal("20"), "Furniture, fixtures, machinery and equipment"),
    CcaClass("10", Decimal("30"), "Motor vehicles and general-purpose computer hardware"),
    CcaClass("10.1", Decimal("30"), "Passenger vehicles above the prescribed cost limit"),
    CcaClass("12", Decimal("100"), "Tools, software, small assets"),
    CcaClass("13", Decimal("0"), "Leasehold improvements — straight line over the lease"),
    CcaClass("14.1", Decimal("5"), "Goodwill and other intangibles"),
    CcaClass("43", Decimal("30"), "Manufacturing and processing machinery"),
    CcaClass("50", Decimal("55"), "General-purpose computer equipment and systems software"),
    CcaClass("53", Decimal("50"), "Manufacturing machinery acquired 2015–2025"),
)

BY_CLASS: dict[str, CcaClass] = {entry.code: entry for entry in COMMON_CLASSES}


def default_rate(class_code: str) -> Decimal:
    known = BY_CLASS.get((class_code or "").strip())
    return known.rate_percent if known else ZERO


def pools_for(db: Session, client_ref: str, period: FiscalPeriod | None) -> list[CcaPool]:
    query = select(CcaPool).where(CcaPool.client_ref == client_ref)
    query = query.where(
        CcaPool.period_id == (period.id if period else None)
    )
    pools = list(db.scalars(query))
    # Class codes sort as numbers where they are numbers, so 10 follows 8 rather than 1.
    return sorted(pools, key=_class_sort_key)


def _class_sort_key(pool: CcaPool) -> tuple[float, str]:
    try:
        return (float(pool.class_code), pool.class_code)
    except ValueError:
        return (float("inf"), pool.class_code)


def create_pool(
    db: Session,
    client_ref: str,
    *,
    period: FiscalPeriod | None,
    class_code: str,
    opening_ucc: Decimal = ZERO,
    additions: Decimal = ZERO,
    disposals: Decimal = ZERO,
    rate_percent: Decimal | None = None,
    first_year_factor: Decimal = HALF_YEAR,
    description: str = "",
) -> CcaPool:
    known = BY_CLASS.get(class_code.strip())
    pool = CcaPool(
        client_ref=client_ref,
        period_id=period.id if period else None,
        class_code=class_code.strip(),
        description=description or (known.description if known else ""),
        opening_ucc=opening_ucc,
        additions=additions,
        disposals=disposals,
        rate_percent=rate_percent if rate_percent is not None else default_rate(class_code),
        first_year_factor=first_year_factor,
    )
    db.add(pool)
    db.flush()
    return pool


def roll_forward(
    db: Session, client_ref: str, *, from_period: FiscalPeriod, to_period: FiscalPeriod
) -> list[CcaPool]:
    """Carry each pool's closing UCC into the next year as its opening UCC.

    The single most mechanical, most annually-repeated, most error-prone step in a
    Schedule 8. Existing pools in the target year are left alone rather than overwritten,
    so running this twice cannot destroy work somebody has already done.
    """
    existing = {pool.class_code for pool in pools_for(db, client_ref, to_period)}
    created: list[CcaPool] = []

    for pool in pools_for(db, client_ref, from_period):
        if pool.class_code in existing:
            continue
        if pool.closing_ucc <= ZERO and pool.additions == ZERO:
            # An exhausted pool with no activity carries nothing worth a row.
            continue
        created.append(
            create_pool(
                db,
                client_ref,
                period=to_period,
                class_code=pool.class_code,
                opening_ucc=pool.closing_ucc,
                rate_percent=pool.rate_percent,
                description=pool.description,
            )
        )
    return created


@dataclass
class ScheduleEight:
    """The whole schedule: the pools, and the totals that go on the return."""

    pools: list[CcaPool]

    def _total(self, attribute: str) -> Decimal:
        return sum((getattr(pool, attribute) for pool in self.pools), ZERO)

    @property
    def opening_ucc(self) -> Decimal:
        return self._total("opening_ucc")

    @property
    def additions(self) -> Decimal:
        return self._total("additions")

    @property
    def disposals(self) -> Decimal:
        return self._total("disposals")

    @property
    def maximum_cca(self) -> Decimal:
        return self._total("maximum_cca")

    @property
    def cca_claimed(self) -> Decimal:
        return self._total("cca_claimed")

    @property
    def closing_ucc(self) -> Decimal:
        return self._total("closing_ucc")

    @property
    def claimed_less_than_maximum(self) -> bool:
        return self.cca_claimed < self.maximum_cca

    @property
    def negative_pools(self) -> list[CcaPool]:
        """Pools where disposals exceeded the balance — worth a look, not a conclusion."""
        return [pool for pool in self.pools if pool.is_negative]


def schedule_eight(
    db: Session, client_ref: str, period: FiscalPeriod | None
) -> ScheduleEight:
    return ScheduleEight(pools=pools_for(db, client_ref, period))
