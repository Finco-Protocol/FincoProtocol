"""Native merchant receipts/expenses into the ONE existing financial engine."""
from dataclasses import dataclass
import json
from datetime import timedelta
from decimal import getcontext

from financial_engine.inputs import TechnicalInput
from financial_engine.run_scope import scoped_memo
from finco_core.inputs.bess_native import parse_native_contract
from domain.bess.contracts import BESS_CALENDAR_V2
from domain.bess.settlement import settle_operating_periods


@dataclass(frozen=True)
class NativeBessTechnicalInput(TechnicalInput):
    bess_native_config_json: str = ""


@dataclass(frozen=True)
class LegacyBessTechnicalInput(TechnicalInput):
    """Legacy ``bess_enabled`` flag WITHOUT a native contract.

    Adaptation (metadata, depreciation classes, reference listings) keeps working exactly as before, but this
    marker can never be executed: ``run_operating_model`` rejects it with BESS_NATIVE_CONTRACT_REQUIRED, so no
    legacy spread economics are ever calculated and no financial authority is added.
    """
    bess_legacy_unsupported: bool = True


def _working_hours(config, first, hours) -> dict:
    """Method and first and last working hour of a period; empty with the method that leaves out the last day."""
    if not config.last_day_included:
        return {}
    stamp = lambda at: at.strftime("%Y-%m-%dT%H:%M:%SZ")  # noqa: E731
    return {"battery_hours_method": BESS_CALENDAR_V2, "first_hour_utc": stamp(first),
            "last_hour_utc": stamp(first + timedelta(hours=hours - 1))}


@scoped_memo(maxsize=2)
def operating_evidence(raw: str, periods: tuple):
    """Bounded period evidence is the finance handoff; the hourly proof streams through and is never kept.

    ``settle_operating_periods`` runs the one hourly kernel to completion (terminal inventory included) and folds
    it into the canonical periods with bounded memory, identical to ``evaluate`` + ``aggregate_to_financial_periods``
    + per-period hour slices. Variable O&M and the net are computed here, in the caller's Decimal context, as before.
    """
    contract = parse_native_contract(raw)
    config = contract.configuration
    if config.events:
        raise ValueError("BESS_POST_COD_ACCOUNTING_RELEASE_CLOSED: no augmentation financial posting")
    if config.battery.initial_energy_mwh or config.battery.terminal_energy_mwh:
        raise ValueError("BESS_INVENTORY_FINANCIAL_BASIS_UNRESOLVED")
    settled = settle_operating_periods(config, periods)
    evidence, first = [], config.start
    for period in settled.periods:
        row = period.proposal
        throughput = period.dc_throughput_mwh_in(getcontext())
        variable = throughput * contract.variable_om_eur_per_dc_mwh / 1000
        evidence.append(json.dumps({
            "authority": "bess_native_hourly_v1", "input_fingerprint": settled.input_fingerprint,
            "period_index": row.period_index, "cash_date": row.cash_date, "hours": row.hours,
            "canonical_accrual_days": row.canonical_accrual_days,
            "gross_sale_revenue_keur": str(row.gross_sale_revenue_keur),
            "charging_purchase_cost_keur": str(row.charging_purchase_cost_keur),
            "auxiliary_purchase_cost_keur": str(row.auxiliary_purchase_cost_keur),
            "grid_import_charge_keur": str(row.import_charges_keur),
            "grid_export_charge_keur": str(row.export_charges_keur),
            "net_merchant_contribution_keur": str(row.net_merchant_contribution_keur),
            "variable_om_keur": str(variable), "lifecycle_capex_keur": str(row.lifecycle_capex_keur),
            "net_after_variable_om_keur": str(row.net_merchant_contribution_keur - variable),
            "dc_throughput_mwh": str(throughput), "grid_import_mwh": str(row.grid_import_mwh),
            "grid_export_mwh": str(row.grid_export_mwh),
            "opening_energy_mwh": str(period.opening_energy_mwh),
            "closing_energy_mwh": str(period.closing_energy_mwh),
            "closing_soh": str(period.closing_soh),
            "cumulative_efc": str(period.cumulative_efc),
            "max_energy_residual_mwh": str(row.maximum_energy_residual_mwh),
            **_working_hours(config, first, row.hours),
        }, sort_keys=True))
        first += timedelta(hours=row.hours)
    return tuple(evidence)


def require_native_separation(inputs):
    tech, rev = inputs.technical, inputs.revenue
    if tech.operating_hours_p50 or tech.operating_hours_p90_10y:
        raise ValueError("BESS_HYBRID_NOT_SUPPORTED")
    if (rev.ppa_base_tariff_eur_mwh or rev.ppa_term_years or rev.ppa_production_share or rev.co2_enabled
            or getattr(rev, "multistream_config_json", "")):
        raise ValueError("BESS_DUPLICATE_REVENUE_AUTHORITY")
