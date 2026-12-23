"""Battery evidence of a Run by the plan's own method of battery hours. The calculation is the one in ``financial_engine/bess.py``."""
import hashlib
import json
from datetime import timedelta

from domain.bess.calendar_v2 import BESS_CALENDAR_V2, last_day_included, real_days_axis
from financial_engine import bess
from finco_core.inputs.bess_calendar import parse_native_contract, with_earlier_limits

_STAMP = "%Y-%m-%dT%H:%M:%SZ"


def operating_evidence(raw: str, periods: tuple):
    # The earlier method, and every text the parser refuses, goes to the unchanged function as it is.
    if '"FINANCIAL_PERIOD_END_DAY_INCLUDED"' not in raw or not last_day_included(parse_native_contract(raw).configuration):
        return bess.operating_evidence(raw, periods)
    contract, periods = parse_native_contract(raw), tuple(periods)
    config, by_index = contract.configuration, {p.index: p for p in periods}
    fingerprint, first, out = hashlib.sha256(config.canonical_json.encode()).hexdigest(), config.start, []
    for text in bess.operating_evidence(with_earlier_limits(contract.canonical_json), real_days_axis(periods)):
        row = json.loads(text)
        period, last = by_index[row["period_index"]], first + timedelta(hours=row["hours"] - 1)
        row.update(input_fingerprint=fingerprint, cash_date=period.end_date.isoformat(), canonical_accrual_days=period.days_in_period,
                   battery_hours_method=BESS_CALENDAR_V2, first_hour_utc=first.strftime(_STAMP), last_hour_utc=last.strftime(_STAMP))
        out.append(json.dumps(row, sort_keys=True))
        first = last + timedelta(hours=1)
    return tuple(out)
