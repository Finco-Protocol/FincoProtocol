"""OD-TIME-02 in the application: which projects may use exact operating dates, and what the choice changes.

A project uses them only when its own saved calendar says so. While ``EXACT_DATES_ACTIVATION_ENABLED`` is ``False`` the
choice is neither offered nor accepted, and a snapshot that carries it is refused. This module calculates no money.
"""
from __future__ import annotations

from datetime import timedelta
from typing import Any, Mapping

from finco_core.engine.date_authority import DATE_AUTHORITY_VERSION, EXACT_DATES_VERSION

FIELD_ID = "project_setup.calendar.dates"
SNAPSHOT_KEY = "date_authority_version"
CLOSED = "EXACT_DATES_RELEASE_CLOSED"
CLOSED_MESSAGE = f"{CLOSED}: exact operating dates are not available yet."
CHOICE_INVALID = "EXACT_DATES_CHOICE_INVALID"
HOURS_REQUIRED = "EXACT_DATES_LAST_DAY_REQUIRED"
_TYPES = frozenset({"solar", "wind", "data center", "ev charging", "storage"})


def released() -> bool:
    from app.workbook import calculation_methods
    return calculation_methods.EXACT_DATES_ACTIVATION_ENABLED is True


def for_new_projects() -> bool:
    from app.workbook import calculation_methods
    return released() and calculation_methods.EXACT_DATES_FOR_NEW_PROJECTS is True


def covers(project_type: Any) -> bool:
    kind = str(project_type or "").strip().lower().replace("_", " ")
    if kind == "storage":      # a battery on exact dates also needs the hours of its last day, which are released on their own
        from app.workbook import calculation_methods
        return calculation_methods.BESS_CALENDAR_V2_ACTIVATION_ENABLED is True
    return kind in _TYPES


def uses(snapshot: Mapping[str, Any] | None) -> bool:
    return str((snapshot or {}).get(SNAPSHOT_KEY) or "").strip() == EXACT_DATES_VERSION


def require_available(project_type: Any) -> None:
    if not released():
        raise ValueError(CLOSED_MESSAGE)
    if not covers(project_type):
        raise ValueError(f"EXACT_DATES_TECHNOLOGY_UNSUPPORTED: {project_type!r}")


def _axis(cod, months: int, horizon: int, *, dated: bool) -> tuple:
    from dateutil.relativedelta import relativedelta
    from finco_core.engine.date_authority import dated_life_end_exclusive
    from finco_core.engine.period_engine import PeriodEngine
    end = dated_life_end_exclusive(cod, horizon, date_authority_version=EXACT_DATES_VERSION) if dated else None
    engine = PeriodEngine(cod - relativedelta(months=months), months, horizon, 0, cod_date=cod, dated_life_end_exclusive=end)
    return tuple(p for p in engine.periods() if p.is_operation)


def operating_periods(cod, months: int, horizon: int, snapshot: Mapping[str, Any] | None) -> tuple:
    """The operating periods of these dates in the calendar the snapshot names."""
    version = str((snapshot or {}).get(SNAPSHOT_KEY) or "").strip()
    if version not in (DATE_AUTHORITY_VERSION, EXACT_DATES_VERSION):      # contracts with amounts by calendar year are dated on every calendar
        from finco_core.engine.date_authority import date_authority_active_for_config
        return _axis(cod, months, horizon, dated=date_authority_active_for_config((snapshot or {}).get("rev_multistream_config_json")))
    return _axis(cod, months, horizon, dated=True)


def choice(snapshot: Mapping[str, Any], *, project_type: Any, cod, months: int | None, horizon: int | None) -> dict[str, Any] | None:
    """What the construction plan shows about exact dates; ``None`` while they are closed or do not apply. Reads only."""
    if not released() or not covers(project_type) or cod is None or not months or not horizon:
        return None
    from app.workbook.quarterly_frequency_config import SNAPSHOT_KEY as QUARTERLY
    if str(snapshot.get(QUARTERLY) or "").strip():
        return None
    now, exact = operating_periods(cod, months, horizon, snapshot), _axis(cod, months, horizon, dated=True)
    earlier = str(snapshot.get(SNAPSHOT_KEY) or "").strip()
    span = lambda rows: {"first_day": rows[0].start_date.isoformat(), "last_day": rows[-1].end_date.isoformat()}  # noqa: E731
    # The construction columns of both earlier calendars end on this day; a start in the last week of a half-year is moved to its end.
    building_to = _axis(cod, months, horizon, dated=False)[0].start_date - timedelta(days=1)
    return {"used": earlier == EXACT_DATES_VERSION, "present": span(now), "exact": span(exact),
            "present_last_construction_day": building_to.isoformat() if earlier != EXACT_DATES_VERSION else (cod - timedelta(days=1)).isoformat(),
            "exact_last_construction_day": (cod - timedelta(days=1)).isoformat(),
            "cell": {"field_id": FIELD_ID, "value": EXACT_DATES_VERSION}}


__all__ = ["CHOICE_INVALID", "CLOSED", "CLOSED_MESSAGE", "EXACT_DATES_VERSION", "FIELD_ID", "HOURS_REQUIRED", "SNAPSHOT_KEY",
           "choice", "covers", "for_new_projects", "operating_periods", "released", "require_available", "uses"]
