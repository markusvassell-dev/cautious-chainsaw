"""Runtime settings: the database over the environment.

`runtime(db)` returns the effective value of every operator-editable setting, together with
where it came from. The source matters as much as the value — a settings page showing
`0.75` with no indication of whether that is the firm's choice or an untouched default
leaves an operator unsure whether changing the environment variable would do anything.

Only the keys in `EDITABLE` can be set. An allowlist rather than free-form keys, because
an endpoint that writes arbitrary rows into a settings table is an endpoint that will
eventually be used to write something nobody validated.
"""

from __future__ import annotations

import logging
from dataclasses import dataclass
from typing import Any

from sqlalchemy import select
from sqlalchemy.orm import Session

from app.config import get_settings
from app.core.audit import write_audit_event
from app.models.audit import AuditAction
from app.models.client import ReviewMode
from app.models.setting import Setting
from app.models.user import User

logger = logging.getLogger(__name__)


class SettingError(ValueError):
    """The key is unknown, or the value is not acceptable for it."""


@dataclass(frozen=True, slots=True)
class EditableSetting:
    key: str
    label: str
    kind: str  # review_mode | fraction | minutes | patterns | flag | money | percent
    description: str
    env_var: str


EDITABLE: dict[str, EditableSetting] = {
    setting.key: setting
    for setting in (
        EditableSetting(
            key="default_review_mode",
            label="Firm-wide review mode",
            kind="review_mode",
            description=(
                "What happens to a finished run by default. Clients and individual work "
                "items can override this."
            ),
            env_var="DEFAULT_REVIEW_MODE",
        ),
        EditableSetting(
            key="ai_confidence_threshold",
            label="Confidence threshold",
            kind="fraction",
            description=(
                "Below this, an entry is flagged for a person to look at. Clients can "
                "override it."
            ),
            env_var="AI_CONFIDENCE_THRESHOLD",
        ),
        EditableSetting(
            key="variance_threshold_amount",
            label="Prior-year variance: amount",
            kind="money",
            description=(
                "How many dollars an account must move against last year before it is "
                "flagged. Zero switches the amount test off."
            ),
            env_var="VARIANCE_THRESHOLD_AMOUNT",
        ),
        EditableSetting(
            key="variance_threshold_percent",
            label="Prior-year variance: percent",
            kind="percent",
            description=(
                "And how far it must move in percentage terms. Both tests must be "
                "exceeded, so a large account drifting 1% and a tiny account doubling "
                "are both left alone. Zero switches the percentage test off."
            ),
            env_var="VARIANCE_THRESHOLD_PERCENT",
        ),
        EditableSetting(
            key="karbon_work_item_patterns",
            label="Work item name patterns",
            kind="patterns",
            description=(
                "Karbon work items whose titles contain any of these are processed "
                "(spec item 4)."
            ),
            env_var="KARBON_WORK_ITEM_PATTERNS",
        ),
        EditableSetting(
            key="prior_year_work_item_patterns",
            label="Prior-year work item patterns",
            kind="patterns",
            description="Completed work items worth mining for a prior-year baseline.",
            env_var="PRIOR_YEAR_WORK_ITEM_PATTERNS",
        ),
        EditableSetting(
            key="missing_info_quiet_period_minutes",
            label="Missing-information quiet period",
            kind="minutes",
            description=(
                "How long to accumulate missing items before a request goes to staff, so "
                "one upload does not produce one message (spec item 8)."
            ),
            env_var="MISSING_INFO_QUIET_PERIOD_MINUTES",
        ),
        EditableSetting(
            key="automation_paused",
            label="Pause all automation",
            kind="flag",
            description=(
                "Stops every bookkeeping run and every upload, firm-wide. Per-client "
                "pauses are set on the client."
            ),
            env_var="",
        ),
    )
}


def _env_default(key: str) -> Any:
    settings = get_settings()
    return {
        "default_review_mode": settings.default_review_mode,
        "ai_confidence_threshold": settings.ai_confidence_threshold,
        "karbon_work_item_patterns": list(settings.karbon_work_item_patterns),
        "prior_year_work_item_patterns": list(settings.prior_year_work_item_patterns),
        "missing_info_quiet_period_minutes": settings.missing_info_quiet_period_minutes,
        "variance_threshold_amount": settings.variance_threshold_amount,
        "variance_threshold_percent": settings.variance_threshold_percent,
        # There is no environment variable for the global pause: pausing the firm is an
        # operational act someone takes deliberately, not a deployment setting.
        "automation_paused": False,
    }[key]


def coerce(key: str, value: Any) -> Any:
    """Validate and normalise a value for one setting.

    Raises `SettingError` rather than storing something the rest of the application will
    trip over later. A settings table is read by everything; a bad value in it is a bad
    value everywhere.
    """
    definition = EDITABLE.get(key)
    if definition is None:
        raise SettingError(f"{key!r} is not an editable setting.")

    if definition.kind == "review_mode":
        try:
            return ReviewMode(str(value).strip().lower()).value
        except ValueError as exc:
            allowed = ", ".join(mode.value for mode in ReviewMode)
            raise SettingError(f"Review mode must be one of: {allowed}.") from exc

    if definition.kind == "fraction":
        try:
            number = float(value)
        except (TypeError, ValueError) as exc:
            raise SettingError("The confidence threshold must be a number.") from exc
        if not 0 <= number <= 1:
            raise SettingError("The confidence threshold must be between 0 and 1.")
        return number

    if definition.kind == "minutes":
        try:
            number = int(value)
        except (TypeError, ValueError) as exc:
            raise SettingError("The quiet period must be a whole number of minutes.") from exc
        if number < 0:
            raise SettingError("The quiet period cannot be negative.")
        if number > 7 * 24 * 60:
            raise SettingError("A quiet period longer than a week is almost certainly a typo.")
        return number

    if definition.kind in ("money", "percent"):
        try:
            number = float(value)
        except (TypeError, ValueError) as exc:
            raise SettingError(f"{definition.label} must be a number.") from exc
        if number < 0:
            raise SettingError(f"{definition.label} cannot be negative.")
        if definition.kind == "percent" and number > 1000:
            raise SettingError(
                "A variance percentage over 1000% would flag almost nothing. "
                "Set it to 0 to switch the percentage test off instead."
            )
        return number

    if definition.kind == "patterns":
        if isinstance(value, str):
            items = [part.strip() for part in value.split(",")]
        elif isinstance(value, list):
            items = [str(part).strip() for part in value]
        else:
            raise SettingError("Patterns must be a list, or a comma-separated string.")
        items = [item for item in items if item]
        if not items:
            raise SettingError(
                "At least one pattern is required — an empty list would silently stop the "
                "system finding any work."
            )
        return items

    if definition.kind == "flag":
        if isinstance(value, bool):
            return value
        if isinstance(value, str):
            return value.strip().lower() in {"true", "yes", "1", "on"}
        return bool(value)

    raise SettingError(f"No validation defined for {key!r}.")  # pragma: no cover


def _stored(db: Session) -> dict[str, Setting]:
    return {row.key: row for row in db.scalars(select(Setting))}


def get_value(db: Session, key: str) -> Any:
    """The effective value: the stored override if there is one, else the environment."""
    if key not in EDITABLE:
        raise SettingError(f"{key!r} is not an editable setting.")
    row = db.get(Setting, key)
    return row.value if row is not None else _env_default(key)


def runtime(db: Session) -> list[dict[str, Any]]:
    """Every editable setting, with its value, its default, and where it came from."""
    stored = _stored(db)
    out: list[dict[str, Any]] = []
    for key, definition in EDITABLE.items():
        row = stored.get(key)
        default = _env_default(key)
        out.append(
            {
                "key": key,
                "label": definition.label,
                "kind": definition.kind,
                "description": definition.description,
                "value": row.value if row is not None else default,
                "default": default,
                "source": "dashboard" if row is not None else "environment",
                "env_var": definition.env_var,
                "updated_at": row.updated_at if row is not None else None,
                "updated_by_email": (
                    row.updated_by.email if row is not None and row.updated_by else None
                ),
                "note": row.note if row is not None else "",
            }
        )
    return out


def set_value(
    db: Session, key: str, value: Any, *, actor: User, note: str = ""
) -> Setting:
    """Store an override. Validates first; audits always."""
    normalised = coerce(key, value)

    row = db.get(Setting, key)
    previous = row.value if row is not None else _env_default(key)

    if row is None:
        row = Setting(key=key, value=normalised, note=note, updated_by_id=actor.id)
        db.add(row)
    else:
        row.value = normalised
        row.note = note
        row.updated_by_id = actor.id

    write_audit_event(
        db,
        action=AuditAction.SETTING_CHANGED,
        actor=actor,
        target_type="setting",
        target_id=key,
        summary=f"{actor.email} changed {EDITABLE[key].label.lower()}",
        # The values are configuration, not client data, so recording them is what makes
        # "who turned auto-upload on?" answerable.
        detail={"key": key, "from": previous, "to": normalised, "note": note[:200]},
    )
    db.flush()
    return row


def clear_value(db: Session, key: str, *, actor: User) -> None:
    """Drop the override so the environment applies again."""
    if key not in EDITABLE:
        raise SettingError(f"{key!r} is not an editable setting.")
    row = db.get(Setting, key)
    if row is None:
        return

    previous = row.value
    db.delete(row)
    write_audit_event(
        db,
        action=AuditAction.SETTING_CHANGED,
        actor=actor,
        target_type="setting",
        target_id=key,
        summary=f"{actor.email} reset {EDITABLE[key].label.lower()} to the deployed default",
        detail={"key": key, "from": previous, "to": _env_default(key), "reset": True},
    )
    db.flush()


def automation_paused(db: Session) -> bool:
    """Whether the firm-wide pause is on (spec safeguard 4)."""
    return bool(get_value(db, "automation_paused"))
