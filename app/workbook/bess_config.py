"""M7 native serialized contract and capability admission; no finance calculator."""
from dataclasses import fields, replace
from datetime import date
import json

from finco_core.inputs.bess_native import NativeBessTechnicalParams, parse_native_contract
from finco_core.inputs._models import TechnicalParams

FIELD_ID = "project_setup.bess.configuration"
SNAPSHOT_KEY = "bess_native_config_json"
ACTIVATION_ENABLED = False

# FINCO53C candidate: explicit Storage financing structure (closed with the switch above).
FINANCING_MODE_FIELD_ID = "project_setup.bess.financing_mode"
FINANCING_MODE_KEY = "bess_financing_mode"
SENIOR_DEBT = "SENIOR_DEBT"
ALL_EQUITY = "ALL_EQUITY"
NO_SENIOR_DEBT_STATUS = "NOT_APPLICABLE_NO_SENIOR_DEBT"
RUN_CONFIRMATION_FIELD_ID = "project_setup.bess.run_confirmation"
RUN_CONFIRMATION_KEY = "bess_run_confirmation"
TAX_TEMPLATE_DISCLOSURE = ("Generic tax template (GENERIC_MVP_POLICY): the corporate income tax rate is the explicit project input; "
                           "tax losses carry forward up to the template limit and cap. Not a statutory country tax regime.")


def financing_mode(snapshot) -> str:
    """The explicit Storage financing structure. Empty means the existing Senior + equity structure; anything else is refused."""
    raw = str((snapshot or {}).get(FINANCING_MODE_KEY) or "").strip()
    if raw in ("", SENIOR_DEBT):
        return SENIOR_DEBT
    if raw != ALL_EQUITY:
        raise ValueError("BESS_FINANCING_MODE_INVALID")
    return ALL_EQUITY


def validate_proposed_storage_financing(snapshot) -> None:
    """Save All path: an ALL_EQUITY selection must carry an explicit 0 % gearing (other gearing rules are unchanged here)."""
    from app.workbook.update_service import FieldValidationError, FieldErrorClass
    if not validate_proposed_financing_mode(snapshot):
        return
    raw = str((snapshot or {}).get("gearing_pct") or "").strip()
    try:
        explicit_zero = raw != "" and float(raw) == 0.0
    except ValueError:
        explicit_zero = False
    if not explicit_zero:
        raise FieldValidationError("BESS_ALL_EQUITY_REQUIRES_ZERO_GEARING: an all-equity Storage structure needs an explicit 0% gearing.",
                                   FieldErrorClass.INVALID)


def validate_proposed_financing_mode(snapshot) -> bool:
    """Save-time gate. True only for an explicit ALL_EQUITY selection on a Storage project while the release switch is open."""
    from app.workbook.update_service import FieldValidationError, FieldErrorClass
    try:
        mode = financing_mode(snapshot)
    except ValueError as exc:
        raise FieldValidationError(str(exc), FieldErrorClass.INVALID) from exc
    if mode != ALL_EQUITY:
        return False
    if str((snapshot or {}).get("project_type") or "").strip().lower() != "storage":
        raise FieldValidationError("BESS_FINANCING_MODE_STORAGE_ONLY: the all-equity structure exists only for standalone Storage.",
                                   FieldErrorClass.INVALID)
    if not ACTIVATION_ENABLED:
        raise FieldValidationError("BESS_FINANCIAL_ACTIVATION_RELEASE_CLOSED", FieldErrorClass.INVALID)
    return True


def canonical_json(raw):
    return parse_native_contract(raw).canonical_json


def admitted(snapshot):
    if not ACTIVATION_ENABLED or not (snapshot or {}).get(SNAPSHOT_KEY):
        return False
    try:
        contract = parse_native_contract(snapshot[SNAPSHOT_KEY])
        return not contract.configuration.events and not contract.configuration.battery.initial_energy_mwh and not contract.configuration.battery.terminal_energy_mwh
    except ValueError:
        return False


def native_base_inputs():
    """Original synthetic baseline; existing accounting/financing policy, explicit defaults."""
    from app.project_factories import create_default_bess_project, _GENERIC_CLEAN_ACCOUNTING_POLICY, _generic_clean_senior_interest_config
    from finco_core.inputs._models import SponsorFundingMode, GearingBasisMode, DebtSizingMode, DebtSizingCaseConfig, YieldScenario, DebtServiceReserveSupportMode, SHLRepaymentMethod
    project = create_default_bess_project()
    return replace(project, accounting_policy_config=_GENERIC_CLEAN_ACCOUNTING_POLICY,
        financing=replace(project.financing, sponsor_funding_mode=SponsorFundingMode.EQUITY_ONLY,
            gearing_basis_mode=GearingBasisMode.TOTAL_PROJECT_USES, debt_sizing_mode=DebtSizingMode.FLAT_DSCR_SCULPTED,
            debt_sizing_case=DebtSizingCaseConfig(production_yield_scenario=YieldScenario.P50),
            clean_shl_principal_keur=0.0, shl_amount_keur=0.0, dsra_months=0,
            clean_shl_repayment_method=SHLRepaymentMethod.CASH_SWEEP, shl_day_count_convention="PERIOD_AXIS_ACTUAL_YEAR",
            shl_principal_eligibility_start_period=2, shl_maturity_period_index=51,
            dsra_support_mode=DebtServiceReserveSupportMode.NONE,
            senior_debt_interest_config=_generic_clean_senior_interest_config(annual_all_in_rate=.055, tenor_years=15)),
        tax=replace(project.tax, clean_cash_tax_timing_enabled=True))


def apply_config(project, raw, mode=SENIOR_DEBT):
    if not ACTIVATION_ENABLED:
        raise ValueError("BESS_FINANCIAL_ACTIVATION_RELEASE_CLOSED")
    if mode not in (SENIOR_DEBT, ALL_EQUITY):
        raise ValueError("BESS_FINANCING_MODE_INVALID")
    contract = parse_native_contract(raw)
    config = contract.configuration
    if not project.technical.bess_enabled or project.technical.operating_hours_p50 or project.technical.operating_hours_p90_10y:
        raise ValueError("BESS_STANDALONE_SCOPE_REQUIRED")
    if config.events:
        raise ValueError("BESS_POST_COD_ACCOUNTING_RELEASE_CLOSED")
    if config.battery.initial_energy_mwh or config.battery.terminal_energy_mwh:
        raise ValueError("BESS_INVENTORY_FINANCIAL_BASIS_UNRESOLVED")
    tech = NativeBessTechnicalParams(**{f.name: getattr(project.technical, f.name) for f in fields(TechnicalParams)},
                                    bess_native_config_json=contract.canonical_json)
    tech = replace(tech, capacity_mw=float(config.battery.discharge_power_mw), bess=None)
    # No legacy annual spread/ancillary/certificate authority may coexist.
    if getattr(project.revenue, "multistream_config_json", "") or project.revenue.co2_enabled:
        raise ValueError("BESS_DUPLICATE_REVENUE_AUTHORITY")
    project = replace(project, technical=tech,
        revenue=replace(project.revenue, ppa_base_tariff=0, ppa_term_years=0, ppa_production_share=0))
    if mode == ALL_EQUITY:
        # Explicit all-equity structure: exactly zero gearing and no fixed debt, never a reinterpretation of either.
        from finco_core.inputs._models import DebtSizingMode
        if project.financing.gearing_ratio != 0.0 or (project.financing.fixed_debt_keur or 0.0) != 0.0:
            raise ValueError("BESS_ALL_EQUITY_REQUIRES_ZERO_GEARING")
        if project.financing.shl_amount_keur or project.financing.clean_shl_principal_keur or project.financing.dsra_months:
            raise ValueError("BESS_ALL_EQUITY_SHL_OR_DSRA_NOT_SUPPORTED")
        project = replace(project, financing=replace(project.financing, debt_sizing_mode=DebtSizingMode.NO_SENIOR_FACILITY))
    if project.financing.senior_debt_interest_config is None:
        from app.project_factories import _generic_clean_senior_interest_config
        project = replace(project, financing=replace(project.financing,
            senior_debt_interest_config=_generic_clean_senior_interest_config(
                annual_all_in_rate=project.financing.base_rate + project.financing.margin_bps / 10000,
                tenor_years=project.financing.senior_tenor_years)))
    from financial_engine.adapters.project_inputs import from_project_inputs
    from financial_engine.orchestrator import _build_period_engine
    periods = tuple(p for p in _build_period_engine(from_project_inputs(project)).periods() if p.is_operation)
    if config.start.date() != periods[0].start_date or config.end.date() != periods[-1].end_date:
        raise ValueError("BESS_FINANCE_AXIS: configuration must cover complete canonical horizon")
    return project


_SENIOR_METRICS = ("min_dscr", "avg_dscr", "min_llcr", "llcr_contractual_maturity", "llcr_actual_repayment",
                   "llcr_at_first_senior_opening", "min_rolling_llcr", "plcr", "target_dscr", "periods_in_lockup")


def run_financing_structure(project_inputs, kpis) -> dict:
    """Run-bound record of the Storage financing structure (read from the SAME inputs the Run used; no calculation).

    For ALL_EQUITY every Senior coverage metric is NOT_APPLICABLE_NO_SENIOR_DEBT with a null value: never zero,
    infinity or "compliant". The committed Senior result must be exactly zero, otherwise the Run is refused.
    """
    from finco_core.inputs._models import DebtSizingMode
    all_equity = project_inputs.financing.debt_sizing_mode == DebtSizingMode.NO_SENIOR_FACILITY
    if not all_equity:
        return {"bess_financing_structure": {"mode": SENIOR_DEBT}}
    for key in ("senior_debt_keur", "total_senior_ds_keur"):
        if float(kpis.get(key) or 0.0) != 0.0:
            raise ValueError("NO_SENIOR_FACILITY_NONZERO_SENIOR_RESULT")
    statuses = {key: NO_SENIOR_DEBT_STATUS for key in _SENIOR_METRICS}
    return {**{key: None for key in _SENIOR_METRICS},
            "bess_financing_structure": {
                "mode": ALL_EQUITY, "senior_facility": "NONE", "metric_status": statuses,
                "sources": "100% ordinary equity (share capital + additional equity); no shareholder loan, no DSRA, no lender fees",
                "project_irr_basis": "unlevered dated project cash flows",
                "equity_irr_basis": "dated equity injections and distributions"}}


def run_confirmation_values(project_inputs) -> dict:
    """The exact effective cost and tax inputs a Storage Run will use (read only; the SAME object handed to the engine)."""
    import dataclasses
    tax = project_inputs.tax
    capex = [{"name": i.name, "amount_keur": i.amount_keur, "asset_class": getattr(i.asset_class, "value", str(i.asset_class)),
              "useful_life_override": i.useful_life_override, "is_depreciable": i.is_depreciable,
              "y0_share": i.y0_share, "spending_profile": list(i.spending_profile)}
             for i in project_inputs.capex.capex_items()]
    opex = [dataclasses.asdict(i) for i in (project_inputs.opex or ())]
    try:
        contract = json.loads(getattr(project_inputs.technical, "bess_native_config_json", "") or "{}")
    except ValueError:
        contract = {}
    variable_om = contract.get("variable_om_eur_per_dc_mwh") if isinstance(contract, dict) else None
    override_rate = getattr(tax, "corporate_rate_override", None)
    effective_rate = float(tax.corporate_rate if override_rate is None else override_rate)
    return {
        "cit_rate_pct": round(float(tax.corporate_rate) * 100.0, 12),
        "effective_cit_rate_pct": round(effective_rate * 100.0, 12),
        "variable_om_eur_per_dc_mwh": float(variable_om) if variable_om is not None else 0.0,
        "cit_rate_override_pct": (None if getattr(tax, "corporate_rate_override", None) is None
                                  else round(float(tax.corporate_rate_override) * 100.0, 12)),
        "country_tax_policy_id": getattr(tax, "country_tax_policy_id", None),
        "loss_carryforward_years": tax.loss_carryforward_years,
        "loss_carryforward_cap": tax.loss_carryforward_cap,
        "hard_capex_total_keur": round(sum(i["amount_keur"] for i in capex), 9),
        "fixed_opex_y1_total_keur": round(sum(float(i.get("y1_amount_keur") or 0.0) for i in opex), 9),
        "capex_items": capex,
        "fixed_opex_items": opex,
        "tax_params": {f.name: getattr(tax, f.name) for f in dataclasses.fields(tax)
                       if isinstance(getattr(tax, f.name), (bool, int, float, str, type(None)))},
        "tax_template": TAX_TEMPLATE_DISCLOSURE,
    }


def run_confirmation_digest(values: dict) -> str:
    import hashlib
    text = json.dumps(values, sort_keys=True, separators=(",", ":"), allow_nan=False, default=str)
    return hashlib.sha256(b"finco53c-storage-run-confirmation-v1\0" + text.encode("utf-8")).hexdigest()


class StorageRunConfirmationRequired(ValueError):
    def __init__(self, code: str, values: dict, digest: str):
        super().__init__(code)
        self.code, self.values, self.digest = code, values, digest


def require_run_confirmation(project_inputs, confirmation_raw) -> dict:
    """Run gate (Storage candidate): the user must have confirmed exactly these effective hard CAPEX, fixed OPEX and CIT inputs.

    The seeded/reference costs and the template tax rate are never treated as reviewed: without a confirmation whose digest
    equals the digest of the inputs this Run would use, the Run is refused (typed, nothing written). Any later change to a
    cost line, amount, timing, asset class, life, OPEX item or the tax rate changes the digest and invalidates it.
    """
    values = run_confirmation_values(project_inputs)
    digest = run_confirmation_digest(values)
    raw = str(confirmation_raw or "").strip()
    if not raw:
        raise StorageRunConfirmationRequired("BESS_RUN_CONFIRMATION_REQUIRED", values, digest)
    try:
        confirmed = json.loads(raw)
    except ValueError:
        raise StorageRunConfirmationRequired("BESS_RUN_CONFIRMATION_INVALID", values, digest) from None
    if not isinstance(confirmed, dict) or confirmed.get("digest") != digest:
        raise StorageRunConfirmationRequired("BESS_RUN_CONFIRMATION_STALE", values, digest)
    return {"digest": digest, **{k: values[k] for k in ("cit_rate_pct", "effective_cit_rate_pct", "variable_om_eur_per_dc_mwh", "hard_capex_total_keur", "fixed_opex_y1_total_keur",
                                                        "loss_carryforward_years", "loss_carryforward_cap", "tax_template")}}


def parse_run_confirmation(raw: str) -> str:
    """Save-time shape check for the confirmation field (the digest itself is verified against the Run's inputs at Run)."""
    import re
    try:
        obj = json.loads(raw) if raw else {}
    except ValueError:
        raise ValueError("BESS_RUN_CONFIRMATION_SCHEMA") from None
    if raw and (not isinstance(obj, dict) or set(obj) != {"version", "digest"} or obj.get("version") != 1
                or not isinstance(obj.get("digest"), str) or not re.fullmatch(r"[0-9a-f]{64}", obj["digest"])):
        raise ValueError("BESS_RUN_CONFIRMATION_SCHEMA")
    return raw
