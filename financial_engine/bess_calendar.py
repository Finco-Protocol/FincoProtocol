"""Battery evidence of a Run by the plan's own method of battery hours. The calculation is the one in ``financial_engine/bess.py``.

``financial_engine/orchestrator.py`` asks this module for every battery Run. A plan of the earlier method goes to the earlier function
as it is, so its figures and evidence do not change. A plan of the new method is refused before the engine while BESS_CALENDAR_V2 is closed.
"""
import hashlib
import json
from datetime import timedelta
from decimal import getcontext

from domain.bess.calendar_v2 import BESS_CALENDAR_V2, last_day_included, real_days_axis
from domain.bess.hourly_columns import FORMAT, HourlyPoints
from domain.bess.settlement import settle_operating_periods
from financial_engine.bess import operating_evidence as _evidence_of_rows
from financial_engine.run_scope import scoped_memo
from finco_core.inputs.bess_calendar import parse_native_contract, with_earlier_limits

_STAMP = "%Y-%m-%dT%H:%M:%SZ"


@scoped_memo(maxsize=2)
def _evidence_of_columns(raw: str, periods: tuple):
    """The same evidence for a plan that writes its hours by column. The function above reads the plan with the parser of rows, so
    the figures of the one settlement are written down here; a test holds both to the same figures."""
    contract = parse_native_contract(raw)
    config = contract.configuration
    if config.events:
        raise ValueError("BESS_POST_COD_ACCOUNTING_RELEASE_CLOSED: no augmentation financial posting")
    if config.battery.initial_energy_mwh or config.battery.terminal_energy_mwh:
        raise ValueError("BESS_INVENTORY_FINANCIAL_BASIS_UNRESOLVED")
    settled, out = settle_operating_periods(config, periods), []
    for period in settled.periods:
        row, throughput = period.proposal, period.dc_throughput_mwh_in(getcontext())
        variable = throughput * contract.variable_om_eur_per_dc_mwh / 1000
        figures = {
            "gross_sale_revenue_keur": row.gross_sale_revenue_keur, "charging_purchase_cost_keur": row.charging_purchase_cost_keur,
            "auxiliary_purchase_cost_keur": row.auxiliary_purchase_cost_keur, "grid_import_charge_keur": row.import_charges_keur,
            "grid_export_charge_keur": row.export_charges_keur, "net_merchant_contribution_keur": row.net_merchant_contribution_keur,
            "variable_om_keur": variable, "lifecycle_capex_keur": row.lifecycle_capex_keur,
            "net_after_variable_om_keur": row.net_merchant_contribution_keur - variable, "dc_throughput_mwh": throughput,
            "grid_import_mwh": row.grid_import_mwh, "grid_export_mwh": row.grid_export_mwh, "opening_energy_mwh": period.opening_energy_mwh,
            "closing_energy_mwh": period.closing_energy_mwh, "closing_soh": period.closing_soh, "cumulative_efc": period.cumulative_efc,
            "max_energy_residual_mwh": row.maximum_energy_residual_mwh}
        out.append(json.dumps({"authority": "bess_native_hourly_v1", "input_fingerprint": settled.input_fingerprint, "hourly_plan": FORMAT,
                               "period_index": row.period_index, "cash_date": row.cash_date, "hours": row.hours,
                               "canonical_accrual_days": row.canonical_accrual_days, **{k: str(v) for k, v in figures.items()}}, sort_keys=True))
    return tuple(out)


def _evidence(raw: str, periods: tuple):
    by_column = f'"{FORMAT}"' in raw and isinstance(parse_native_contract(raw).configuration.points, HourlyPoints)      # a source may bear the name
    return (_evidence_of_columns if by_column else _evidence_of_rows)(raw, periods)


def operating_evidence(raw: str, periods: tuple):
    # The earlier method, and every text the parser refuses, goes to the unchanged function as it is.
    if '"FINANCIAL_PERIOD_END_DAY_INCLUDED"' not in raw or not last_day_included(parse_native_contract(raw).configuration):
        return _evidence(raw, periods)
    contract, periods = parse_native_contract(raw), tuple(periods)
    config, by_index = contract.configuration, {p.index: p for p in periods}
    fingerprint, first, out = hashlib.sha256(config.canonical_json.encode()).hexdigest(), config.start, []
    for text in _evidence(with_earlier_limits(contract.canonical_json), real_days_axis(periods)):
        row = json.loads(text)
        period, last = by_index[row["period_index"]], first + timedelta(hours=row["hours"] - 1)
        row.update(input_fingerprint=fingerprint, cash_date=period.end_date.isoformat(), canonical_accrual_days=period.days_in_period,
                   battery_hours_method=BESS_CALENDAR_V2, first_hour_utc=first.strftime(_STAMP), last_hour_utc=last.strftime(_STAMP))
        out.append(json.dumps(row, sort_keys=True))
        first = last + timedelta(hours=1)
    return tuple(out)
