"""Signing a file, and what a signature is allowed to mean.

Two rules, both structural rather than advisory:

* **One person cannot hold two capacities on one file.** A review you performed on your
  own work is not a review. Allowing one login to satisfy both would make the file record
  something that did not happen, which is worse than having no record at all.
* **A sign-off is withdrawn, never overwritten by somebody else.** If a reviewer needs to
  come off a file, that is a deliberate act with its own audit event, not a side effect of
  a second person clicking the same button.

Signing does not gate anything. The upload gate is about the *work* — does it balance, are
the flags resolved, do the opening balances tie — and a partner signature does not make
unbalanced entries balance. Sign-off is the record of responsibility, kept alongside.
"""

from __future__ import annotations

from sqlalchemy import select
from sqlalchemy.orm import Session

from app.models.run import BookkeepingRun
from app.models.sign_off import SIGN_OFF_ORDER, RunSignOff, SignOffRole
from app.models.user import User


class SignOffError(ValueError):
    """The file cannot be signed as asked."""


def for_run(db: Session, run: BookkeepingRun) -> list[RunSignOff]:
    """Sign-offs on a run, in the order a file lists them."""
    held = {
        sign_off.role: sign_off
        for sign_off in db.scalars(
            select(RunSignOff).where(RunSignOff.run_id == run.id)
        )
    }
    return [held[role] for role in SIGN_OFF_ORDER if role in held]


def sign(
    db: Session,
    run: BookkeepingRun,
    *,
    role: SignOffRole,
    actor: User,
    note: str = "",
) -> RunSignOff:
    """Record that `actor` holds `role` on this file."""
    existing = {
        sign_off.role: sign_off
        for sign_off in db.scalars(select(RunSignOff).where(RunSignOff.run_id == run.id))
    }

    clash = next(
        (
            sign_off
            for held_role, sign_off in existing.items()
            if held_role is not role and sign_off.signed_by_id == actor.id
        ),
        None,
    )
    if clash is not None:
        raise SignOffError(
            f"You have already signed this file as {clash.role.value}. One person cannot "
            "hold two capacities on the same file — a review of your own work is not a "
            "review. Withdraw the other sign-off first if it was a mistake."
        )

    held = existing.get(role)
    if held is not None and held.signed_by_id != actor.id:
        raise SignOffError(
            f"{held.signed_by_email or 'Someone else'} is already the {role.value} on this "
            "file. They need to withdraw before you can sign in their place."
        )

    if held is not None:
        held.note = note
        db.flush()
        return held

    sign_off = RunSignOff(
        run_id=run.id,
        role=role,
        signed_by_id=actor.id,
        signed_by_email=actor.email,
        note=note,
    )
    db.add(sign_off)
    db.flush()
    return sign_off


def withdraw(db: Session, run: BookkeepingRun, *, role: SignOffRole, actor: User) -> bool:
    """Remove a sign-off. Returns False when there was nothing to remove.

    Only the person who signed, or an administrator, may withdraw — otherwise anyone could
    quietly remove a partner's name from a file that has already gone out.
    """
    held = db.scalar(
        select(RunSignOff).where(RunSignOff.run_id == run.id, RunSignOff.role == role)
    )
    if held is None:
        return False

    if held.signed_by_id != actor.id and actor.role.value != "admin":
        raise SignOffError(
            f"Only {held.signed_by_email or 'the person who signed'} or an administrator "
            f"can withdraw the {role.value} sign-off."
        )

    db.delete(held)
    db.flush()
    return True


def summary(db: Session, run: BookkeepingRun) -> str:
    """One line for the workbook and the dashboard."""
    held = for_run(db, run)
    if not held:
        return "Not signed."
    return "; ".join(
        f"{sign_off.role.value.title()}: {sign_off.signed_by_email} "
        f"({sign_off.signed_at.date().isoformat()})"
        for sign_off in held
    )
