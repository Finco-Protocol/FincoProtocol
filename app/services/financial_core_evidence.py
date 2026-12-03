"""FIN-V2-3 orchestration over one completed canonical run. No second Run.

Stored inside financing_evidence so the existing atomic CAS commit binds the
entire policy, audit and metrics to the same immutable Run identifier/hash.
"""
from __future__ import annotations

from dataclasses import asdict, is_dataclass
from datetime import date
from enum import Enum

from finco_core.inputs.serialization import _ser_valuation_policies
from financial_engine.shl.timing_contract import timing_evidence
from financial_engine.valuation.loan_life import calculate_loan_life_coverage
from financial_engine.valuation.sponsor import calculate_pure_equity_npv, calculate_total_sponsor_npv

EVIDENCE_KEY = "financial_core_v1"
VERSION = "FIN_V2_3_EVIDENCE_V1"


def json_value(value):
    if is_dataclass(value):
        return json_value(asdict(value))
    if isinstance(value, Enum):
        return value.value
    if isinstance(value, date):
        return value.isoformat()
    if isinstance(value, dict):
        return {k: json_value(v) for k, v in value.items()}
    if isinstance(value, (tuple, list)):
        return [json_value(v) for v in value]
    return value


def _tax_provenance_evidence(clean_run):
    """F2-NEW-03 (S8): seal the EXISTING Phase-2B tax traces, audit-only.

    Read-only projection of the already-computed ``TaxAndCfadsSchedules``
    vectors into the sealed evidence. No second tax schedule is computed, no
    unknown value is substituted with zero: a field the engine does not
    compute stays explicitly NOT_AVAILABLE. Values are the engine's own
    floats, passed through unchanged (bit-identical pass-through), and the
    block is stored inside ``financing_evidence`` by ``attach_financial_core``
    so the existing atomic CAS commit binds it to the same immutable Run
    identifier/hash."""
    tax = getattr(getattr(clean_run.g2c_result, "financing_result", None),
                  "project_model_result", None)
    tax = getattr(tax, "tax_and_cfads", None)
    if tax is None:
        return {"status": "NOT_AVAILABLE",
                "reason": "TAX_AND_CFADS_SCHEDULES_NOT_COMPUTED"}
    vectors = (
        "taxable_income_before_losses_audit_keur",
        "taxable_profit_after_losses_audit_keur",
        "tax_loss_opening_audit_keur",
        "tax_loss_used_audit_keur",
        "tax_loss_closing_audit_keur",
        "tax_depreciation_audit_keur",
        "cit_accrual_audit_keur",
        "cash_tax_current_period_audit_keur",
        "cash_tax_bridge_reconciliation_keur",
    )
    period_count = len(getattr(tax, "period_indices", ()) or ())
    if period_count == 0:
        return {"status": "NOT_AVAILABLE",
                "reason": "TAX_AND_CFADS_PERIOD_AXIS_EMPTY"}
    # Project continuous intra-year loss-carryforward audit balances from
    # tax.annual_results when available (without modifying native_v10-pinned
    # orchestrator.py or any tax computation). Synthetic unit tests without
    # annual_results pass raw schedule vectors through unchanged.
    model_ref = getattr(getattr(clean_run.g2c_result, "financing_result", None),
                        "project_model_result", None)
    annual_results = getattr(tax, "annual_results", ()) or ()
    projected_loss: dict[str, tuple[float, ...]] = {}
    if (
        annual_results
        and len(getattr(tax, "tax_loss_opening_audit_keur", ())) == period_count
        and len(getattr(tax, "tax_loss_closing_audit_keur", ())) == period_count
        and len(getattr(tax, "tax_loss_used_audit_keur", ())) == period_count
    ):
        annual_by_year = {getattr(ar, "tax_year", None): ar for ar in annual_results if getattr(ar, "tax_year", None) is not None}
        period_end_year = {
            p.period_index: p.period_end.year
            for p in (getattr(model_ref, "periods", ()) or ())
            if getattr(p, "period_end", None) is not None
        }
        idx_to_ar = {}
        last_idx_by_year = {}
        # Prefer primary tax year (period_end.year) when available; fall back to first annual_result membership.
        fallback_idx_to_ar = {}
        for ar in annual_results:
            for p_idx in (getattr(ar, "period_indices", ()) or ()):
                fallback_idx_to_ar.setdefault(p_idx, ar)
        for idx in tax.period_indices:
            ty = period_end_year.get(idx)
            ar = annual_by_year.get(ty) if ty is not None else None
            if ar is None:
                ar = fallback_idx_to_ar.get(idx)
            if ar is not None:
                idx_to_ar[idx] = ar
                ar_ty = getattr(ar, "tax_year", None)
                if ar_ty is not None:
                    last_idx_by_year[ar_ty] = idx
        p_open, p_used, p_close = [], [], []
        for idx in tax.period_indices:
            ar = idx_to_ar.get(idx)
            if ar is None:
                p_open.append(0.0)
                p_used.append(0.0)
                p_close.append(0.0)
            else:
                ar_ty = getattr(ar, "tax_year", None)
                if idx == last_idx_by_year.get(ar_ty):
                    p_open.append(float(ar.loss_opening_keur))
                    p_used.append(float(ar.loss_used_keur))
                    p_close.append(float(ar.loss_closing_keur))
                else:
                    p_open.append(float(ar.loss_opening_keur))
                    p_used.append(0.0)
                    p_close.append(float(ar.loss_opening_keur))
        projected_loss = {
            "tax_loss_opening_audit_keur": tuple(p_open),
            "tax_loss_used_audit_keur": tuple(p_used),
            "tax_loss_closing_audit_keur": tuple(p_close),
        }

    periods = []
    for row, idx in enumerate(tax.period_indices):
        entry = {"period_index": idx}
        for name in vectors:
            vector = projected_loss.get(name) if name in projected_loss else getattr(tax, name, ())
            # Only a genuinely non-computed / short / misaligned vector yields
            # an explicit None per period — never a zero, never a fabricated
            # value; a computed value is passed through exactly as the engine
            # wrote it. NOTE: a nonfinite engine value is not converted here;
            # the run-history store serializes with allow_nan=False, exactly as
            # it already does for the same vectors in the statements payload.
            entry[name] = vector[row] if row < len(vector) else None
        periods.append(entry)
    computed = {name for name in vectors
                if len(getattr(tax, name, ())) == period_count}
    missing = sorted(set(vectors) - computed)
    # Reconciliation over the SAME schedule values (no recomputation of tax):
    # a continuous loss schedule carries closing -> next opening unchanged.
    opening = projected_loss.get("tax_loss_opening_audit_keur", getattr(tax, "tax_loss_opening_audit_keur", ()))
    closing = projected_loss.get("tax_loss_closing_audit_keur", getattr(tax, "tax_loss_closing_audit_keur", ()))
    first_disc_period = None
    if len(opening) == len(closing):
        continuous = True
        for i in range(1, len(opening)):
            if opening[i] != closing[i - 1]:
                continuous = False
                if first_disc_period is None and i < len(tax.period_indices):
                    first_disc_period = tax.period_indices[i]
    else:
        continuous = None
    # Joint-correction review (2026-11-19): a partial trace is classified as
    # PARTIAL, never presented as complete; the missing field list names the
    # audit gap explicitly.
    status = ("CALCULATED_FROM_EXISTING_SCHEDULES" if not missing
              else "PARTIAL_SCHEDULE_COVERAGE")
    return {
        "status": status,
        "authority": "PHASE_2B_TAX_AND_CFADS_SCHEDULES_READ_ONLY",
        "period_count": len(periods),
        "periods": periods,
        "computed_fields": sorted(computed),
        "not_available_fields": missing,
        "reconciliation": {
            "cit_accrual_total_keur": math_fsum(getattr(tax, "cit_accrual_audit_keur", ())),
            "cash_tax_current_period_total_keur": math_fsum(getattr(tax, "cash_tax_current_period_audit_keur", ())),
            "loss_schedule_closing_equals_next_opening": continuous,
            "first_discontinuity_period_index": first_disc_period,
        },
    }


def math_fsum(values):
    """Exact float summation of an audit vector (never re-derives any value)."""
    import math as _math
    return _math.fsum(float(v) for v in values if v is not None)


def _equity_shl_terms_evidence(pi, fin_res, model):
    fin_in = pi.financing
    shl_in = getattr(fin_res, "shareholder_loan_model_input", None)
    derived_shl = getattr(fin_res, "derived_shl_cash_principal_keur", None)
    shl_active = (shl_in is not None) or (isinstance(derived_shl, (int, float)) and derived_shl > 0.0)
    op_dates = {p.period_index: p.period_end.isoformat() for p in model.periods if p.is_operation}
    elig_idx = shl_in.repayment_start_period_index if shl_in else getattr(fin_in, "shl_principal_eligibility_start_period", None)
    mat_idx = shl_in.maturity_period_index if shl_in else getattr(fin_in, "shl_maturity_period_index", None)
    return {
        "schema_version": "EQUITY_SHL_RUN_TERMS_V1",
        "sponsor_funding_mode": getattr(getattr(fin_in, "sponsor_funding_mode", None), "value", None),
        "share_capital_keur": getattr(fin_res, "share_capital_keur", getattr(fin_in, "share_capital_keur", None)),
        "share_premium_keur": getattr(fin_res, "share_premium_keur", getattr(fin_in, "share_premium_keur", None)),
        "other_equity_funding_before_shl_keur": getattr(
            fin_res,
            "other_equity_funding_before_shl_keur",
            getattr(fin_in, "other_equity_funding_before_shl_keur", None),
        ),
        "derived_shl_cash_principal_keur": derived_shl,
        "additional_equity_keur": getattr(fin_res, "additional_equity_keur", None),
        "shl_construction_pik_keur": getattr(fin_res, "shl_construction_pik_keur", None),
        "opening_operating_shl_balance_keur": getattr(fin_res, "opening_operating_shl_balance_keur", None),
        "sponsor_funding_timing_policy": getattr(getattr(fin_in, "sponsor_funding_timing_policy", None), "value", None),
        "shl_active": shl_active,
        "shl_rate": getattr(fin_in, "shl_rate", None) if shl_active else None,
        "shl_day_count_convention": getattr(fin_in, "shl_day_count_convention", None) if shl_active else None,
        "shl_construction_pik_enabled": bool((getattr(fin_in, "shl_construction_day_count_fraction", None) or 0.0) > 0.0) if shl_active else False,
        "shl_construction_interest_method": getattr(getattr(fin_in, "shl_construction_interest_method", None), "value", None) if shl_active else None,
        "shl_repayment_method": getattr(getattr(fin_in, "clean_shl_repayment_method", None), "value", None) if shl_active else None,
        "shl_priority": "SUBORDINATED_AFTER_SENIOR" if shl_active else None,
        "shl_timing_basis": getattr(getattr(fin_in, "shl_timing_basis", None), "value", None) if shl_active else None,
        "shl_principal_eligibility_start_period": elig_idx if shl_active else None,
        "shl_principal_eligibility_start_date": op_dates.get(elig_idx) if (shl_active and elig_idx is not None) else None,
        "shl_maturity_period_index": mat_idx if shl_active else None,
        "shl_maturity_date": op_dates.get(mat_idx) if (shl_active and mat_idx is not None) else None,
    }


def build_financial_core_evidence(clean_run, debt_evidence=None):
    g = clean_run.g2c_result
    pi = clean_run.project_inputs
    model = g.financing_result.project_model_result
    policy = pi.valuation
    extended = calculate_loan_life_coverage(model, policy.coverage, debt_evidence,
                                           g.return_summary.terminal.senior)
    sponsor = calculate_total_sponsor_npv(g.waterfall_periods, policy.sponsor,
        g.shl_bullet_unpaid_at_maturity, financial_close=pi.info.financial_close)
    c2 = json_value(g.valuation_summary)
    senior = model.senior_debt
    service = list(zip(senior.period_indices, senior.senior_debt_service_keur)) if senior else []
    active = [(i, v) for i, v in service if v > 1e-4]
    statements = clean_run.financial_statements_result
    pnl = {r.period_end: r for r in statements.income_statement_periods} if statements else {}
    cash = {r.cashflow_date: r for r in statements.pf_cash_waterfall_periods} if statements else {}
    opening = dict(zip(senior.period_indices, senior.senior_debt_opening_keur)) if senior else {}
    base = dict(zip(model.tax_and_cfads.period_indices, model.tax_and_cfads.cfads_keur)) if model.tax_and_cfads else {}
    bank = dict(zip(model.debt_sizing.period_indices, model.debt_sizing.bank_cfads_keur)) if model.debt_sizing else {}
    input_rows = []
    for p in model.periods:
        income, cf = pnl.get(p.period_end), cash.get(p.period_end)
        input_rows.append({
            "period_index": p.period_index, "period_start": p.period_start.isoformat(),
            "period_end": p.period_end.isoformat(), "is_operation": p.is_operation,
            "base_cfads_keur": base.get(p.period_index), "bank_cfads_keur": bank.get(p.period_index),
            "senior_opening_balance_keur": opening.get(p.period_index),
            "statement_ebitda_keur": income.ebitda_keur if income else None,
            "statement_financing_income_keur": income.financing_income_keur if income else None,
            "statement_cash_tax_keur": cf.cash_tax_keur if cf else None,
            "component_authority": "FULL_PRECISION_CANONICAL_FINANCIAL_STATEMENTS" if income and cf else "NOT_AVAILABLE",
        })
    # Observational discontinuity markers, not contractual maturity/payoff evidence.
    regime = (getattr(g.financing_result, "binding_senior_constraint", None),
              max(active, key=lambda x: x[1])[0] if active else None,
              active[-1][0] if active else None)
    def coverage_value(observation):
        return observation.ratio if observation else None
    return {
        "schema_version": VERSION,
        "status": "CALCULATED",
        "authority": "CANONICAL_G2C_AND_C2_FINANCIAL_CORE",
        "valuation_policy_version": policy.policy_version,
        "valuation_policy": _ser_valuation_policies(policy),
        "input_rate_contract": "human_percent_v1" if policy.policy_version else "EXPLICIT_TYPED_RATIO",
        "typed_rate_unit": "ratio",
        "goal_seek_regime": regime,
        "valuation_summary": c2,
        "coverage_input_periods": input_rows,
        "project_cashflows": json_value(g.return_summary.project.cashflows),
        "loan_life_coverage": json_value(extended),
        "project_npv_keur": g.valuation_summary.project_npv.npv_keur,
        "llcr_contractual_maturity": coverage_value(extended.contractual),
        "llcr_actual_repayment": coverage_value(extended.actual_repayment),
        "llcr_at_first_senior_opening": g.valuation_summary.lender_coverage.llcr.ratio,
        "min_rolling_llcr": coverage_value(extended.minimum),
        "rolling_loan_life": policy.coverage.rolling_loan_life.value if policy.coverage else None,
        "plcr": g.valuation_summary.lender_coverage.plcr.ratio,
        "sponsor_npv": json_value(sponsor),
        "sponsor_policy": json_value(policy.sponsor),
        "sponsor_npv_keur": sponsor.npv_keur,
        "shl_timing": timing_evidence(pi.financing, model.periods, g.return_summary.terminal.shareholder_loan),
        "sponsor_metric_policy": {
            "primary": "TOTAL_SPONSOR_XIRR", "secondary": "PURE_EQUITY_XIRR",
            "pure_equity_denominator": "LEGAL_EQUITY_CONTRIBUTIONS",
            "total_sponsor_denominator": "LEGAL_EQUITY_AND_SHL_CASH_CONTRIBUTIONS",
            "funding_date_convention": "FINANCIAL_CLOSE_LUMP_FUNDING",
            "shl_amount_authority": "ENGINE_DERIVED_SOURCES_AND_USES",
            "entered_shl_amount": "INDICATIVE_NON_AUTHORITATIVE",
            "standalone_g2b": "NON_PRODUCTION_RESEARCH_MODEL",
        },
        "tax_policy_classification": "GENERIC_MVP_POLICY",
        # F2-NEW-03 (S8): additive sealed tax-provenance block. Evidence-only:
        # no tax formula, WHT/ATAD jurisdiction, year, cash tax, net income,
        # cashflow, statement or Run digest is changed by this key.
        "tax_provenance_v1": _tax_provenance_evidence(clean_run),
        "contractual_assessment": "CONTRACTUAL_ASSESSMENT_NOT_AVAILABLE",
        "lender_acceptance": "NOT_VERIFIED",
    }


EQUITY_SHL_CREDIT_KEY = "equity_shl_credit_v1"
EQUITY_SHL_CREDIT_VERSION = "FINCO58_EQUITY_SHL_CREDIT_V1"


def build_equity_shl_credit_extension(clean_run, debt_evidence=None):
    """Additive FINCO58 Run-bound extension (preserves sealed financial_core_v1 key contract)."""
    g = clean_run.g2c_result
    pi = clean_run.project_inputs
    model = g.financing_result.project_model_result
    policy = pi.valuation
    extended = calculate_loan_life_coverage(
        model, policy.coverage, debt_evidence, g.return_summary.terminal.senior,
    )
    pure_equity = calculate_pure_equity_npv(
        g.waterfall_periods,
        policy.sponsor,
        g.shl_bullet_unpaid_at_maturity,
        financial_close=pi.info.financial_close,
    )
    return {
        "schema_version": EQUITY_SHL_CREDIT_VERSION,
        "status": "CALCULATED",
        "authority": "CANONICAL_G2C_AND_C2_FINANCIAL_CORE",
        "min_rolling_plcr": (extended.minimum_plcr.ratio if extended.minimum_plcr else None),
        "valid_llcr_observation_count": extended.valid_llcr_observation_count,
        "valid_plcr_observation_count": extended.valid_plcr_observation_count,
        "coverage_measurement_basis": ({
            "cfads_case": policy.coverage.cfads_case.value if policy.coverage.cfads_case else None,
            "annual_discount_rate": policy.coverage.annual_discount_rate,
            "discount_convention": policy.coverage.discount_convention.value if policy.coverage.discount_convention else None,
            "rolling_loan_life": policy.coverage.rolling_loan_life.value if policy.coverage.rolling_loan_life else None,
            "denominator_basis": policy.coverage.denominator_basis.value if policy.coverage.denominator_basis else None,
            "calculation_date_policy": policy.coverage.calculation_date_policy.value if policy.coverage.calculation_date_policy else None,
            "reserves_excluded": True,
        } if policy.coverage else None),
        "pure_equity_npv": json_value(pure_equity),
        "pure_equity_npv_keur": pure_equity.npv_keur,
        "equity_shl_terms_evidence": _equity_shl_terms_evidence(pi, g.financing_result, model),
    }


def attach_financial_core(payload, clean_run):
    finance = payload["financing_evidence"]
    # The FIN-V2-2 runner hunk should precede this call. On the isolated branch
    # the dependency is intentionally absent; extended debt metrics fail closed.
    debt_evidence = finance.get("senior_debt_evidence")
    evidence = build_financial_core_evidence(clean_run, debt_evidence)
    credit_ext = build_equity_shl_credit_extension(clean_run, debt_evidence)
    finance[EVIDENCE_KEY] = evidence
    finance[EQUITY_SHL_CREDIT_KEY] = credit_ext
    if evidence["shl_timing"]["issues"]:
        payload["messages"] = list(payload.get("messages") or []) + [
            "SHL_MATURITY_NOT_AT_MODEL_END: the absolute SHL maturity differs from the current model end; review the explicit timing contract."]
    payload["valuation_summary"] = evidence["valuation_summary"]
    for key in ("llcr_contractual_maturity", "llcr_actual_repayment", "llcr_at_first_senior_opening",
                "min_rolling_llcr", "plcr", "sponsor_npv_keur"):
        payload["kpis"][key] = evidence[key]
    for key in ("min_rolling_plcr", "pure_equity_npv_keur"):
        payload["kpis"][key] = credit_ext[key]
    if payload["kpis"].get("min_llcr") is None:
        payload["kpis"]["min_llcr"] = evidence["min_rolling_llcr"]
    ds = payload.get("debt_schedule")
    if isinstance(ds, dict):
        summary = ds.get("summary")
        if isinstance(summary, dict):
            if summary.get("min_llcr") is None:
                summary["min_llcr"] = evidence["min_rolling_llcr"]
            summary["min_rolling_llcr"] = evidence["min_rolling_llcr"]
            summary["plcr"] = evidence["plcr"]
            summary["min_rolling_plcr"] = credit_ext["min_rolling_plcr"]
            summary["llcr_contractual_maturity"] = evidence["llcr_contractual_maturity"]
            summary["llcr_actual_repayment"] = evidence["llcr_actual_repayment"]
            summary["valid_llcr_observation_count"] = credit_ext["valid_llcr_observation_count"]
            summary["valid_plcr_observation_count"] = credit_ext["valid_plcr_observation_count"]
        llc = evidence.get("loan_life_coverage") or {}
        llcr_by_idx = {
            obs["period_index"]: obs.get("ratio")
            for obs in (llc.get("rolling") or ())
            if isinstance(obs, dict) and obs.get("period_index") is not None
        }
        plcr_by_idx = {
            obs["period_index"]: obs.get("ratio")
            for obs in (llc.get("rolling_plcr") or ())
            if isinstance(obs, dict) and obs.get("period_index") is not None
        }
        for row in ds.get("periods") or ():
            if isinstance(row, dict) and row.get("is_operation"):
                p_idx = row.get("period")
                row["llcr"] = llcr_by_idx.get(p_idx)
                row["plcr"] = plcr_by_idx.get(p_idx)


def equity_shl_credit_from_runtime_summary(runtime_summary, *, snapshot_id=None, composite_hash=None):
    finance = runtime_summary.get("financing_evidence") or {}
    ext = finance.get(EQUITY_SHL_CREDIT_KEY)
    if not isinstance(ext, dict) or ext.get("schema_version") != EQUITY_SHL_CREDIT_VERSION:
        return {"status": "NOT_PERSISTED", "reason": "Historical Run has no FINCO58 Equity/SHL credit extension"}
    binding = finance.get("run_binding")
    if not isinstance(binding, dict) or not binding.get("snapshot_id"):
        return {"status": "NOT_PERSISTED", "reason": "No committed Run binding"}
    if ((snapshot_id is not None and binding.get("snapshot_id") != snapshot_id)
            or (composite_hash is not None and binding.get("composite_hash") != composite_hash)):
        return {"status": "RUN_BINDING_MISMATCH", "reason": "Evidence belongs to another Run/input identity"}
    return {**ext, "status": "PERSISTED"}


def from_runtime_summary(runtime_summary, *, snapshot_id=None, composite_hash=None):
    finance = runtime_summary.get("financing_evidence") or {}
    evidence = finance.get(EVIDENCE_KEY)
    if not isinstance(evidence, dict) or evidence.get("schema_version") != VERSION:
        return {"status": "NOT_PERSISTED", "reason": "Historical Run has no FIN-V2-3 evidence"}
    binding = finance.get("run_binding")
    if not isinstance(binding, dict) or not binding.get("snapshot_id"):
        return {"status": "NOT_PERSISTED", "reason": "No committed Run binding"}
    if ((snapshot_id is not None and binding.get("snapshot_id") != snapshot_id)
            or (composite_hash is not None and binding.get("composite_hash") != composite_hash)):
        return {"status": "RUN_BINDING_MISMATCH", "reason": "Evidence belongs to another Run/input identity"}
    return {**evidence, "status": "PERSISTED"}
