"""Read-only bankability presentation. Never reconstruct financing economics."""
from __future__ import annotations

import math
from collections.abc import Mapping
from dataclasses import dataclass
from typing import Any

from app.workbook.runtime_projection import thaw_runtime_payload


UNAVAILABLE = "Not available"


def number(value: Any) -> float | None:
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        return None
    return float(value) if math.isfinite(value) else None


def label(value: Any) -> str:
    raw = getattr(value, "value", value)
    names = {
        "SHARE_CAPITAL_THEN_SHL": "Share capital, then shareholder loan",
        "EQUITY_ONLY": "Equity only (no shareholder loan)",
        "BULLET": "Bullet at maturity",
        "CASH_SWEEP": "Cash sweep",
        "PARTIAL_PAY_SWEEP": "Cash sweep",
        "ACT_365_FIXED": "Actual / 365 fixed",
        "ACT_365": "Actual / 365",
        "ACT_360": "Actual / 360",
        "THIRTY_360": "30 / 360",
        "PERIOD_AXIS_ACTUAL_YEAR": "Actual period days / calendar-year days",
        "NONE": "No reserve support",
        "CASH_DSRA": "Cash-funded debt service reserve",
        "DSRF": "Debt service reserve facility",
        "FORWARD_DEBT_SERVICE_MONTHS": "Forward debt service coverage",
        "PEAK_FORWARD_DEBT_SERVICE_MONTHS": "Peak forward debt service coverage",
        "FIXED_AMOUNT": "Fixed reserve requirement",
    }
    return names.get(str(raw).upper(), str(raw).replace("_", " ").lower().capitalize()) if raw is not None else UNAVAILABLE


@dataclass(frozen=True)
class FinanceMetric:
    label: str
    value: float | None
    display: str
    source: str
    reason: str = ""


def metric(title: str, value: Any, unit: str, source: str, reason: str = "") -> FinanceMetric:
    raw = number(value)
    if raw is None:
        return FinanceMetric(title, None, UNAVAILABLE, source, reason or "Not exposed in the persisted Last Run.")
    display = f"{raw * 100:.2f}%" if unit == "%" else f"{raw:,.2f}{'x' if unit == 'x' else ' ' + unit}"
    return FinanceMetric(title, raw, display, source)


def senior_editor_fields(fields: list[dict], pi: Any) -> list[dict]:
    """Project the typed flat rate into registry percent units, without a magnitude guess."""
    from app.input_adapter import senior_rate_authority, senior_dscr_authority

    rows = [dict(f) for f in fields]
    if pi is None:
        return rows
    rate_mode, rate, _ = senior_rate_authority(pi)
    dscr_mode, dscr, _ = senior_dscr_authority(pi)
    for row in rows:
        if row["field_id"] == "debt.senior.gearing_pct":
            row["label"] = "Requested gearing cap"
        if row["field_id"] == "debt.senior.interest_rate_pct":
            if rate_mode == "FLAT" and number(rate) is not None:
                row["value"] = f"{rate * 100:.2f}"
                row["display_value"] = f"{rate * 100:.2f}%"
            elif rate_mode == "CALIBRATED":
                row["display_value"] = "Period-specific calibrated rates"
            row["help_text"] = "Enter a percentage: 5.50 means 5.50% all-in. Saved through the existing typed rate authority."
        elif row["field_id"] == "debt.senior.target_dscr":
            if dscr_mode != "CALIBRATED" and number(dscr) is not None:
                row["value"] = dscr
                row["display_value"] = f"{dscr:.2f}x"
            elif dscr_mode == "CALIBRATED":
                row["display_value"] = "Period-specific calibrated DSCR targets"
    return rows


def build_financing_evidence(rr: Any) -> dict:
    runtime = thaw_runtime_payload(getattr(rr, "runtime_summary", None) or {})
    debt = thaw_runtime_payload(getattr(rr, "debt_schedule", None) or {})
    summary = debt.get("summary") or {}
    statements = thaw_runtime_payload(getattr(rr, "financial_statements", None) or {})
    cash = (statements.get("pf_cash_waterfall") or {}).get("periods") or []
    # Preserve the source period/date and sign. No invented annual aggregation,
    # alignment to a second schedule, or substitution of Bank CFADS.
    cash_rows = tuple({
        "period": p.get("period_index", p.get("period")), "date": p.get("date"),
        "cfads": metric("CFADS to Senior", p.get("fcf_banks_keur"), "kEUR", "RuntimeResult.financial_statements.pf_cash_waterfall.periods.fcf_banks_keur"),
        "service": metric("Senior debt service cash", p.get("senior_total_ds_keur"), "kEUR", "RuntimeResult.financial_statements.pf_cash_waterfall.periods.senior_total_ds_keur"),
        "funding": metric("DSRA funding cash", p.get("dsra_funding_keur"), "kEUR", "RuntimeResult.financial_statements.pf_cash_waterfall.periods.dsra_funding_keur"),
        "release": metric("DSRA release cash", p.get("dsra_release_keur"), "kEUR", "RuntimeResult.financial_statements.pf_cash_waterfall.periods.dsra_release_keur"),
    } for p in cash if isinstance(p, Mapping) and (
        "fcf_banks_keur" in p or "senior_total_ds_keur" in p))
    return {
        "metrics": (
            metric("Actual sized Senior debt", runtime.get("senior_debt_keur"), "kEUR", "RuntimeResult.runtime_summary.senior_debt_keur"),
            metric("Actual gearing (Last Run)", runtime.get("actual_gearing_pct"), "%", "RuntimeResult.runtime_summary.actual_gearing_pct", "Last Run gearing on Total Project Uses is not persisted; current Working CAPEX is not substituted."),
            metric("Gearing cap (Last Run)", runtime.get("gearing_cap_pct"), "%", "RuntimeResult.runtime_summary.gearing_cap_pct"),
            metric("Target DSCR (Last Run)", summary.get("target_dscr"), "x", "RuntimeResult.debt_schedule.summary.target_dscr"),
            metric("Minimum DSCR", summary.get("actual_min_dscr"), "x", "RuntimeResult.debt_schedule.summary.actual_min_dscr"),
            metric("Average DSCR", summary.get("actual_avg_dscr"), "x", "RuntimeResult.debt_schedule.summary.actual_avg_dscr"),
            metric("Minimum LLCR", summary.get("min_llcr"), "x", "RuntimeResult.debt_schedule.summary.min_llcr", summary.get("llcr_unavailable_reason") or "No LLCR value or typed unavailability reason is exposed in this persisted debt summary."),
        ),
        "cash_rows": cash_rows,
        "sizing_status": UNAVAILABLE,
        "sizing_reason": "Binding constraints and the sizing/sculpting verdict are not persisted in this presentation contract. Review financial integrity separately.",
    }


def build_sponsor_view(fin: Any, rr: Any, *, historical: bool = False) -> dict:
    runtime = thaw_runtime_payload(getattr(rr, "runtime_summary", None) or {})
    sponsor = thaw_runtime_payload(getattr(rr, "sponsor_schedule", None) or {})
    summary = sponsor.get("summary") or {}

    fe = runtime.get("financing_evidence") if isinstance(runtime, Mapping) else {}
    fc = (fe.get("financial_core_v1") if isinstance(fe, Mapping) else None) or {}
    credit_ext = (fe.get("equity_shl_credit_v1") if isinstance(fe, Mapping) else None) or {}
    terms_ev = credit_ext.get("equity_shl_terms_evidence") if isinstance(credit_ext, Mapping) else None
    if not isinstance(terms_ev, Mapping):
        terms_ev = fc.get("equity_shl_terms_evidence") if isinstance(fc, Mapping) else None
    has_persisted_terms = isinstance(terms_ev, Mapping) and terms_ev.get("schema_version") == "EQUITY_SHL_RUN_TERMS_V1"

    if historical:
        fin = None
        input_source_prefix = "RunHistoryEntry.financing_inputs."
        missing_input_reason = (
            "Historical financing input assumptions are not persisted in Run History; "
            "current working inputs are omitted."
        )
        return_prefix = "RunHistoryEntry."
        missing_return_reason = "Not exposed in this historical Run."
        source_scope = "HISTORICAL_RUN"
    else:
        input_source_prefix = "Working ProjectInputs.financing."
        missing_input_reason = ""
        return_prefix = "RuntimeResult."
        missing_return_reason = ""
        source_scope = "CURRENT_WORKING_AND_LAST_RUN"

    def value(name):
        return getattr(fin, name, None) if fin is not None else None

    def amount(title, name):
        return metric(title, value(name), "kEUR", input_source_prefix + name, missing_input_reason)

    out = {
        "source_scope": source_scope,
        "inputs_available": fin is not None,
        "persisted_terms": dict(terms_ev) if has_persisted_terms else None,
        "mode": label(value("sponsor_funding_mode")),
        "equity": (
            amount("Share capital", "share_capital_keur"),
            amount("Share premium", "share_premium_keur"),
            amount("Other equity before SHL", "other_equity_funding_before_shl_keur"),
        ),
        "other": (amount("Junior / other project funding", "junior_or_other_project_funding_keur"),),
        "shl": (
            metric("SHL interest rate", value("shl_rate"), "%", input_source_prefix + "shl_rate", missing_input_reason),
        ),
        "repayment": label(value("clean_shl_repayment_method")),
        "day_count": label(value("shl_day_count_convention")),
        "eligibility": value("shl_principal_eligibility_start_period"),
        "maturity": value("shl_maturity_period_index"),
        "returns": (
            metric("Pure Equity IRR", runtime.get("equity_irr"), "%", return_prefix + "runtime_summary.equity_irr", missing_return_reason),
            metric("Total Sponsor IRR", summary.get("total_sponsor_xirr"), "%", return_prefix + "sponsor_schedule.summary.total_sponsor_xirr", missing_return_reason),
            metric("Pure Equity MOIC", summary.get("pure_equity_moic"), "x", return_prefix + "sponsor_schedule.summary.pure_equity_moic", missing_return_reason),
            metric("Total Sponsor MOIC", summary.get("total_sponsor_moic"), "x", return_prefix + "sponsor_schedule.summary.total_sponsor_moic", missing_return_reason),
        ),
        "valuation": (
            metric(
                "Pure Equity NPV",
                runtime.get("pure_equity_npv_keur"),
                "kEUR",
                return_prefix + "runtime_summary.pure_equity_npv_keur",
                missing_return_reason or "Not available in this Run; sponsor valuation policy not set.",
            ),
            metric(
                "Total Sponsor NPV",
                runtime.get("sponsor_npv_keur"),
                "kEUR",
                return_prefix + "runtime_summary.sponsor_npv_keur",
                missing_return_reason or "Not available in this Run; sponsor valuation policy not set.",
            ),
        ),
    }
    if historical:
        out["inputs_unavailable_reason"] = missing_input_reason
    return out


def build_reserve_view(
    fin: Any,
    *,
    capex: Any = None,
    rr: Any = None,
    historical: bool = False,
    freshness: str | None = None,
) -> dict:
    """Project reserve policy cleanly from reserve_authority + committed Run evidence.

    Never mutates inputs and never conflates working policy inputs, initial cash DSRA funded,
    and the per-period target reserve requirement. Historical runs never read working inputs.
    """
    runtime = thaw_runtime_payload(getattr(rr, "runtime_summary", None) or {})
    debt = thaw_runtime_payload(getattr(rr, "debt_schedule", None) or {})
    su = (runtime.get("financing_evidence") or {}).get("sources_uses") if isinstance(runtime, Mapping) else None
    initial_funded_raw = su.get("initial_dsra_funding_keur") if isinstance(su, Mapping) else None
    debt_periods = debt.get("periods") if isinstance(debt, Mapping) else None
    dsra_balances = [
        number(p.get("dsra_balance_keur"))
        for p in (debt_periods or ())
        if isinstance(p, Mapping) and number(p.get("dsra_balance_keur")) is not None
    ]
    peak_balance_raw = max(dsra_balances) if dsra_balances else None

    run_label = "Historical Run" if historical else "Last Run"
    last_run_initial = metric(
        f"Initial cash DSRA funded ({run_label})",
        initial_funded_raw,
        "kEUR",
        f"{'RunHistoryEntry' if historical else 'RuntimeResult'}.runtime_summary.financing_evidence.sources_uses.initial_dsra_funding_keur",
        "Initial cash DSRA funded at Financial Close/COD was not persisted in this Run's financing evidence.",
    )
    last_run_peak = metric(
        f"Peak DSRA balance ({run_label})",
        peak_balance_raw,
        "kEUR",
        f"{'RunHistoryEntry' if historical else 'RuntimeResult'}.debt_schedule.periods.dsra_balance_keur",
        "Per-period DSRA balance series was not persisted in this Run.",
    )
    last_run_target_status = "UNAVAILABLE — per-period target reserve requirement is not persisted with this Run."

    if historical:
        source_scope = "HISTORICAL_RUN"
        missing_hist = "Not persisted in Run History; current Working Copy inputs are omitted."
        return {
            "source_scope": source_scope,
            "freshness": freshness or "HISTORICAL",
            "activation": "HISTORICAL_RUN",
            "draft_support": UNAVAILABLE,
            "support": "Not persisted in Run History",
            "target": "Not persisted in Run History",
            "months": None,
            "requirement": metric("Configured reserve requirement", None, "kEUR", "RunHistoryEntry.financing_inputs.debt_service_reserve_requirement_keur", missing_hist),
            "facility": metric("Reserve facility commitment", None, "kEUR", "RunHistoryEntry.financing_inputs.dsrf_commitment_keur", missing_hist),
            "effective_detail": missing_hist,
            "last_run_initial_funded": last_run_initial,
            "last_run_peak_balance": last_run_peak,
            "last_run_target_status": last_run_target_status,
        }

    if fin is None:
        return {
            "source_scope": "WORKING_UNAVAILABLE",
            "freshness": freshness or "NOT_RUN",
            "activation": "UNAVAILABLE",
            "draft_support": UNAVAILABLE,
            "support": UNAVAILABLE,
            "target": UNAVAILABLE,
            "months": None,
            "requirement": metric("Configured reserve requirement", None, "kEUR", "Working ProjectInputs.financing.debt_service_reserve_requirement_keur"),
            "facility": metric("Reserve facility commitment", None, "kEUR", "Working ProjectInputs.financing.dsrf_commitment_keur"),
            "effective_detail": "Working financing inputs are unavailable.",
            "last_run_initial_funded": last_run_initial,
            "last_run_peak_balance": last_run_peak,
            "last_run_target_status": last_run_target_status,
        }

    from app.workbook.bankability_config import classify_working_reserve

    raw_mode = getattr(fin, "dsra_support_mode", None)
    draft_support = label(raw_mode)
    facility_metric = metric(
        "Reserve facility commitment",
        getattr(fin, "dsrf_commitment_keur", None),
        "kEUR",
        "Working ProjectInputs.financing.dsrf_commitment_keur",
    )

    selection = classify_working_reserve(fin, capex)
    if not selection.get("ok"):
        error_code = str(selection.get("error_code") or "UNRESOLVED")
        error_detail = str(selection.get("detail") or "Working DSRA policy is unresolved.")
        return {
            "source_scope": "WORKING_UNRESOLVED",
            "freshness": freshness or "NOT_RUN",
            "activation": "UNRESOLVED",
            "error_code": error_code,
            "draft_support": draft_support,
            "support": f"Unresolved reserve policy ({error_code})",
            "target": UNAVAILABLE,
            "months": getattr(fin, "dsra_months", None),
            "requirement": metric(
                "Configured reserve requirement",
                getattr(fin, "debt_service_reserve_requirement_keur", None),
                "kEUR",
                "Working ProjectInputs.financing.debt_service_reserve_requirement_keur",
                error_detail,
            ),
            "facility": facility_metric,
            "effective_detail": error_detail,
            "last_run_initial_funded": last_run_initial,
            "last_run_peak_balance": last_run_peak,
            "last_run_target_status": last_run_target_status,
        }

    activation = str(selection.get("activation") or "")
    instrument = selection.get("instrument")
    coverage_months = selection.get("coverage_months")
    if activation == "ACTIVE_VIA_GENERIC_POLICY_H1":
        support_text = "Cash-funded debt service reserve (automatic H-1 policy)"
        # Working policy disclosure only. Do not recalculate a reserve or read working inputs into a historical run.
        target_text = (
            "Automatic cash DSRA estimate: next semiannual senior debt service × coverage months ÷ 6. "
            "The peak eligible target sets initial funding. This is not a sum of payments on contractual "
            "due dates; stub periods and uneven instalments can produce a different reserve."
        )
        months = coverage_months
        req_metric = FinanceMetric(
            "Configured reserve requirement",
            None,
            "Derived by H-1 policy (not a fixed input)",
            "Working ProjectInputs.financing.dsra_months",
            "Automatic H-1 cash DSRA sizes initial funding during the Run; no static fixed kEUR input is configured.",
        )
    elif instrument == "DSRF":
        support_text = label(raw_mode)
        target_text = label(getattr(fin, "dsra_target_policy", None) or "FIXED_AMOUNT")
        months = getattr(fin, "dsra_months", None)
        req_metric = metric(
            "Configured reserve requirement",
            getattr(fin, "debt_service_reserve_requirement_keur", None),
            "kEUR",
            "Working ProjectInputs.financing.debt_service_reserve_requirement_keur",
        )
    elif activation in ("ACTIVE_STATIC", "ACTIVE_EXPLICIT_POLICY"):
        support_text = label(instrument)
        target_text = label(getattr(fin, "dsra_target_policy", None) or "FIXED_AMOUNT")
        months = coverage_months if coverage_months is not None else getattr(fin, "dsra_months", None)
        req_metric = metric(
            "Configured reserve requirement",
            selection.get("initial_funding_keur"),
            "kEUR",
            "Working ProjectInputs.financing.debt_service_reserve_requirement_keur",
        )
    else:
        support_text = draft_support
        target_text = label(getattr(fin, "dsra_target_policy", None) or "FIXED_AMOUNT")
        months = getattr(fin, "dsra_months", None)
        req_metric = metric(
            "Configured reserve requirement",
            getattr(fin, "debt_service_reserve_requirement_keur", None),
            "kEUR",
            "Working ProjectInputs.financing.debt_service_reserve_requirement_keur",
        )

    return {
        "source_scope": "CURRENT_WORKING_AND_LAST_RUN",
        "freshness": freshness or ("NOT_RUN" if rr is None else "CURRENT"),
        "activation": activation,
        "draft_support": draft_support,
        "support": support_text,
        "target": target_text,
        "months": months,
        "requirement": req_metric,
        "facility": facility_metric,
        "effective_detail": selection.get("detail") or "",
        "last_run_initial_funded": last_run_initial,
        "last_run_peak_balance": last_run_peak,
        "last_run_target_status": last_run_target_status,
    }


def integrity_view(evidence: Mapping, input_state: str) -> dict:
    """Format the existing institutional integrity report; never invent a verdict."""
    checks = tuple(evidence.get("checks") or ())
    overall = evidence.get("overall")
    status = {"PASS": "PASS", "FAIL": "FAIL", "INCOMPLETE": "WARN"}.get(overall, "UNAVAILABLE")
    if not checks:
        status = "UNAVAILABLE"
    failures = tuple(c for c in checks if c.get("status") == "FAIL")
    missing = tuple(c for c in checks if c.get("status") == "UNAVAILABLE")
    return {"inputs": input_state, "status": status, "counts": evidence.get("counts") or {},
            "checks": checks, "reasons": failures or missing,
            "prior": input_state == "STALE"}
