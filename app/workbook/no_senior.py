"""A solar or wind project without a senior loan: owners' capital alone, or capital and a shareholder loan.

The choice is one explicit key of the owners' document (``senior_facility: "NONE"``); it is never inferred from a zero loan
share or from a loan that came out as zero. The owners state the most they will pay beyond the fixed capital. A Run that needs
more is refused; nothing is added for them. The senior loan's stored terms stay in the project and are not used.

This module calculates nothing: it states the structure to the engine and records it with the Run. Ratios of a loan that
does not exist are not applicable, never zero and never a pass.
"""
from __future__ import annotations

import math
from dataclasses import replace
from typing import Any, Mapping

METHOD_ID = "NO_SENIOR_LOAN/v1"
NONE = "NONE"
RECORD_KEY = "financing_structure"
MODE = "NO_SENIOR_LOAN"
NOT_RELEASED = "NO_SENIOR_LOAN_NOT_RELEASED"
_LENDER_COSTS = ("idc_keur", "commitment_fees_keur", "bank_fees_keur", "vat_facility_idc_keur", "vat_facility_commitment_fee_keur")


def available(project_type: Any) -> bool:
    from app.workbook import calculation_methods as methods
    return bool(methods.NO_SENIOR_LOAN_ACTIVATION_ENABLED) and str(project_type or "").strip().lower() in ("solar", "wind")


def require_released() -> None:
    from app.workbook import calculation_methods as methods
    if not methods.NO_SENIOR_LOAN_ACTIVATION_ENABLED:
        raise ValueError(f"{NOT_RELEASED}: a project without a senior loan is not available yet. Choose a senior loan on Funding.")


def chosen(document: Mapping[str, Any] | None) -> bool:
    return bool(document) and document.get("senior_facility") == NONE


def chosen_in(snapshot: Mapping[str, Any]) -> bool:
    """The saved funding terms say that there is no senior loan, whether or not that may be used now."""
    import json
    try:
        document = json.loads(snapshot.get("equity_shl_config_json") or "null")
    except (TypeError, ValueError):
        return False
    return isinstance(document, Mapping) and chosen(document)


def apply(inputs: Any) -> Any:
    """The same project with no senior facility: no loan, no lender fees or interest, no reserve. Costs typed by hand are refused."""
    from finco_core.inputs._models import DebtServiceReserveSupportMode, DebtSizingMode, GearingBasisMode, GearingCapRepaymentMethod

    require_released()
    fin, capex = inputs.financing, inputs.capex
    typed = [name for name in _LENDER_COSTS if float(getattr(capex, name, 0.0) or 0.0) != 0.0]
    if typed or getattr(fin, "construction_financing", None) is not None:
        raise ValueError("NO_SENIOR_LOAN_LENDER_COSTS: the building costs contain interest or fees of a senior loan ("
                         + (", ".join(typed) or "a building loan") + "). Remove them, or choose a senior loan.")
    if float(getattr(fin, "junior_or_other_project_funding_keur", 0.0) or 0.0) != 0.0:
        raise ValueError("NO_SENIOR_LOAN_OTHER_DEBT: another loan pays part of this project. Remove it, or choose a senior loan.")
    if float(getattr(capex, "reserve_accounts_keur", 0.0) or 0.0) != 0.0:
        raise ValueError("NO_SENIOR_LOAN_RESERVE: the building costs contain a reserve for a senior loan. Remove it, or choose a senior loan.")
    return replace(inputs, financing=replace(
        fin, debt_sizing_mode=DebtSizingMode.NO_SENIOR_FACILITY, gearing_basis_mode=GearingBasisMode.TOTAL_PROJECT_USES,
        gearing_cap_repayment_method=GearingCapRepaymentMethod.LEVEL_PRINCIPAL, gearing_ratio=0.0, fixed_debt_keur=None, senior_debt_amount_keur=0.0, dsra_months=0, dsra_target_policy=None,
        dsra_support_mode=DebtServiceReserveSupportMode.NONE, debt_service_reserve_requirement_keur=0.0,
        dsrf_commitment_keur=0.0, dsrf_commitment_fee_rate_pa=0.0,
        senior_sculpting_config=replace(fin.senior_sculpting_config, cover_by_income=None)))


def used(inputs: Any) -> bool:
    from finco_core.inputs._models import DebtSizingMode
    return getattr(getattr(inputs, "financing", None), "debt_sizing_mode", None) is DebtSizingMode.NO_SENIOR_FACILITY


def owner_loan_used(inputs: Any) -> bool:
    from finco_core.inputs._models import SponsorFundingMode
    return inputs.financing.sponsor_funding_mode is SponsorFundingMode.SHARE_CAPITAL_THEN_SHL


def missing_keur(document: Mapping[str, Any], terms: Mapping[str, Any]) -> float | None:
    """What the project needs beyond the stated limit, from the finished calculation; ``None`` when it does not say."""
    paid = [terms.get("additional_equity_keur"), terms.get("derived_shl_cash_principal_keur")]
    if any(isinstance(v, bool) or not isinstance(v, (int, float)) or not math.isfinite(v) for v in paid):
        return None
    return max(0.0, float(paid[0]) + float(paid[1]) - float(document["owner_limit_keur"]))


def record(inputs: Any, kpis: Mapping[str, Any]) -> dict[str, Any]:
    """What a finished Run states about its funding. A loan result that is not exactly zero contradicts the choice and is refused."""
    from app.workbook.bess_config import NO_SENIOR_DEBT_STATUS, _SENIOR_METRICS
    for key in ("senior_debt_keur", "total_senior_ds_keur"):
        value = kpis.get(key)
        if isinstance(value, bool) or not isinstance(value, (int, float)) or value != 0.0:
            raise ValueError(f"NO_SENIOR_LOAN_RESULT_NOT_ZERO:{key}")
    loan = owner_loan_used(inputs)
    return {**{key: None for key in _SENIOR_METRICS}, RECORD_KEY: {
        "mode": MODE, "method": METHOD_ID, "senior_facility": NONE, "shareholder_loan": loan,
        "metric_status": {key: NO_SENIOR_DEBT_STATUS for key in _SENIOR_METRICS},
        "sources": "Share capital and a shareholder loan; no senior loan, reserve or lender fees" if loan
        else "Share capital only; no senior loan, shareholder loan, reserve or lender fees",
        "project_irr_basis": "project cash flows before any funding", "equity_irr_basis": "dated payments by and to the owners"}}


def recorded(summary: Any) -> dict[str, Any] | None:
    """The record of a stored Run made without a senior loan, for every technology; ``None`` for all other Runs."""
    summary = summary if isinstance(summary, Mapping) else {}
    for key, mode in ((RECORD_KEY, MODE), ("bess_financing_structure", "ALL_EQUITY")):
        found = summary.get(key)
        if isinstance(found, Mapping) and found.get("mode") == mode:
            return dict(found)
    return None
