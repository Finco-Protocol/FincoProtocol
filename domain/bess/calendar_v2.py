"""BESS_CALENDAR_V2: every day of operation has battery hours, the last one included.

The earlier method and its sources stay exactly as they are: with it, the last day of operation has no hours. This method
adds no second calculation. It gives the same dispatch and settlement code the limits of the real days: a period that ends
on 31 December covers the hours up to 1 January 00:00 UTC. Cash dates and the days of the financial calendar are given
back unchanged.
"""
from __future__ import annotations

import calendar
import json
from dataclasses import dataclass, replace
from datetime import datetime, time, timedelta, timezone

from domain.bess.contracts import MAX_JSON_BYTES, BessConfiguration, BessInputError, DispatchMode, _unique, parse_configuration as _parse, stamp
from domain.bess.hourly_columns import is_columns, read as read_columns
from domain.bess.settlement import aggregate_to_financial_periods as _aggregate, settle_operating_periods as _settle

SETTLE_BEFORE_PERIOD_END_DAY = "CANONICAL_FINANCIAL_PERIOD_END"
SETTLE_THROUGH_PERIOD_END_DAY = "FINANCIAL_PERIOD_END_DAY_INCLUDED"
BESS_CALENDAR_V2 = "BESS_CALENDAR_V2"
LAST_DAY_PRICES_MISSING = "Add prices for the last day."
_DAY = timedelta(days=1)


@dataclass(frozen=True)
class CalendarConfiguration(BessConfiguration):
    """A plan of this method. ``canonical_json``, and with it the fingerprint of a Run, names the method."""
    settlement_policy: str = SETTLE_THROUGH_PERIOD_END_DAY


def policy_of(configuration) -> str:
    return getattr(configuration, "settlement_policy", SETTLE_BEFORE_PERIOD_END_DAY)


def last_day_included(configuration) -> bool:
    return policy_of(configuration) == SETTLE_THROUGH_PERIOD_END_DAY


def _loads(raw):
    try:
        return json.loads(raw, object_pairs_hook=_unique)
    except (ValueError, TypeError, RecursionError):
        return None                      # the earlier parser says what is wrong


def _dumps(value) -> str:
    return json.dumps(value, sort_keys=True, separators=(",", ":"), allow_nan=False)


def _last_day_has_no_prices(obj) -> bool:
    rows = obj.get("dispatch")
    count = rows.get("hours") if is_columns(rows) else len(rows) if isinstance(rows, list) else None
    if obj.get("dispatch_mode") != DispatchMode.EXPLICIT_HOURLY.value or type(count) is not int:
        return False
    try:
        hours = int((stamp(obj.get("end")) - stamp(obj.get("start"))).total_seconds() // 3600)
    except ValueError:
        return False
    return hours - 24 <= count < hours


#: Hours without any power or price. They stand in for the hours written by column while the earlier parser checks all the rest.
_REST = [{"utc_hour": hour, "charge_mw": 0, "discharge_mw": 0, "auxiliary_grid_mw": 0, "available": True, "buy_price_eur_mwh": 0,
          "sell_price_eur_mwh": 0, "import_charge_eur_mwh": 0, "export_charge_eur_mwh": 0, "source_ref": "stand-in"} for hour in range(24)]


def by_column(obj) -> bool:
    """Whether a plan writes its hours by column (``domain/bess/hourly_columns.py``)."""
    return isinstance(obj, dict) and obj.get("dispatch_mode") == DispatchMode.EXPLICIT_HOURLY.value and is_columns(obj.get("dispatch"))


def for_earlier_parser(obj) -> dict:
    """The plan as the one existing parser can check it: its own limits, and stand-in hours where the hours are written by column."""
    return {**obj, "settlement_policy": SETTLE_BEFORE_PERIOD_END_DAY if obj.get("settlement_policy") == SETTLE_THROUGH_PERIOD_END_DAY else obj.get("settlement_policy"),
            **({"dispatch_mode": DispatchMode.FIXED_DAILY_PLAN.value, "dispatch": _REST} if by_column(obj) else {})}


def _by_column(obj) -> BessConfiguration:
    plan = _parse(json.dumps(for_earlier_parser(obj), separators=(",", ":")))
    hours = int((plan.end - plan.start).total_seconds() // 3600)
    return replace(plan, mode=DispatchMode.EXPLICIT_HOURLY, points=read_columns(obj["dispatch"], plan.start, hours), canonical_json=_dumps(obj))


def parse_configuration(raw: str) -> BessConfiguration:
    """A plan of either method. All other rules are those of the one existing parser."""
    obj = _loads(raw) if isinstance(raw, str) and len(raw.encode()) <= MAX_JSON_BYTES else None
    if not isinstance(obj, dict) or obj.get("settlement_policy") != SETTLE_THROUGH_PERIOD_END_DAY:
        return _by_column(obj) if by_column(obj) else _parse(raw)
    if _last_day_has_no_prices(obj):
        raise BessInputError(f"BESS_LAST_DAY_PRICES_MISSING: {LAST_DAY_PRICES_MISSING}")
    plan = _by_column(obj) if by_column(obj) else _parse(json.dumps(for_earlier_parser(obj), separators=(",", ":")))
    document = {**json.loads(plan.canonical_json), "settlement_policy": SETTLE_THROUGH_PERIOD_END_DAY}
    return CalendarConfiguration(**{**{name: getattr(plan, name) for name in BessConfiguration.__dataclass_fields__},
                                    "canonical_json": _dumps(document)})


def operating_end(last_day, policy: str) -> datetime:
    """End (exclusive, UTC) of the hours of operation whose last financial period ends on ``last_day``."""
    return datetime.combine(last_day, time(), timezone.utc) + (_DAY if policy == SETTLE_THROUGH_PERIOD_END_DAY else timedelta(0))


def real_days_axis(periods) -> tuple:
    """The same periods with each operating period up to the end of its last day. The financial calendar gives a period the
    end day of the one before as its start, so here the next period starts on the day after."""
    out, first = [], True
    for period in periods:
        if not period.is_operation:
            out.append(period)
            continue
        start, end = period.start_date + (timedelta(0) if first else _DAY), period.end_date + _DAY
        leap, days = calendar.isleap(end.year), (end - start).days
        out.append(replace(period, start_date=start, end_date=end, days_in_period=days, is_leap_year=leap,
                           day_fraction=days / (366.0 if leap else 365.0)))
        first = False
    return tuple(out)


def operating_windows(operating, policy: str) -> tuple:
    """[first hour, end) of every operating period, in order, UTC."""
    rows = real_days_axis(operating) if policy == SETTLE_THROUGH_PERIOD_END_DAY else operating
    at = lambda day: datetime.combine(day, time(), timezone.utc)  # noqa: E731
    return tuple((at(p.start_date), at(p.end_date)) for p in rows)


def _financial_dates(proposal, period):
    return replace(proposal, cash_date=period.end_date.isoformat(), canonical_accrual_days=period.days_in_period)


def aggregate_to_financial_periods(result, periods, *, settlement_policy: str = SETTLE_BEFORE_PERIOD_END_DAY) -> tuple:
    if settlement_policy != SETTLE_THROUGH_PERIOD_END_DAY:
        return _aggregate(result, periods)
    periods = tuple(periods)
    by_index = {p.index: p for p in periods}
    return tuple(_financial_dates(p, by_index[p.period_index]) for p in _aggregate(result, real_days_axis(periods)))


def settle_operating_periods(config, periods):
    if not last_day_included(config):
        return _settle(config, periods)
    periods = tuple(periods)
    by_index = {p.index: p for p in periods}
    settled = _settle(config, real_days_axis(periods))
    return replace(settled, periods=tuple(replace(row, proposal=_financial_dates(row.proposal, by_index[row.proposal.period_index]))
                                          for row in settled.periods))
