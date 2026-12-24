"""Run Integrity evidence: full-precision facts recorded when a run is committed.

This module only RECORDS what the run used and produced (inputs such as declared rates,
day fractions and DSCR targets, and outputs such as balances, flows and reported ratios).
It performs no integrity judgement; the checks in ``checks.py`` recompute every identity
independently from this evidence, so the Last Run can be checked later without re-running
the model.
"""
from __future__ import annotations

import hashlib
import json
import math
from typing import Any

from app.run_integrity.contracts import EVIDENCE_SCHEMA, TOL_KEUR
from app.run_integrity.storage_statement_use import STORAGE_EQUITY_AUTHORITY


def _num(value: Any) -> float | None:
    """Full-precision JSON-safe number; non-finite or non-numeric becomes None (never 0)."""
    if value is None or isinstance(value, bool):
        return None
    try:
        number = float(value)
    except (TypeError, ValueError):
        return None
    return number if math.isfinite(number) else None


def canonical_json(payload: Any) -> str:
    return json.dumps(payload, sort_keys=True, separators=(",", ":"), ensure_ascii=True)


def evidence_digest(evidence: dict[str, Any]) -> str:
    """sha256 over the evidence body (everything except the digest field itself)."""
    body = {k: v for k, v in evidence.items() if k != "digest"}
    return hashlib.sha256(canonical_json(body).encode("utf-8")).hexdigest()


def _sources_uses(financing) -> dict[str, Any]:
    from dataclasses import asdict

    from financial_engine.financing.generic_product_policy import build_sources_and_uses

    su = {k: _num(v) for k, v in asdict(build_sources_and_uses(financing)).items()}
    funding = financing.construction_funding
    return {
        "summary": su,
        "construction_periods": [
            {
                "period": int(p.period_index),
                "uses": _num(p.project_cash_uses_keur),
                "sources": _num(p.total_sources_keur),
                "difference": _num(p.sources_uses_difference_keur),
            }
            for p in funding.periods
        ],
        "audit": {
            "uses": _num(funding.total_audit_uses_keur),
            "sources": _num(funding.total_audit_sources_keur),
            "residual": _num(funding.total_audit_residual_keur),
        },
    }


def _day_fraction(start, end, convention_name: str) -> float | None:
    days = (end - start).days
    if convention_name == "ACT_360":
        return days / 360.0
    if convention_name == "ACT_365":
        return days / 365.0
    return None


def _senior_debt(clean_run, model) -> dict[str, Any]:
    from finco_core.inputs.senior_rate_schedule import SeniorRateMode

    fin = clean_run.project_inputs.financing
    senior = model.senior_debt
    rate_cfg = fin.senior_debt_interest_config
    schedule = rate_cfg.rate_schedule
    convention = getattr(rate_cfg.day_count, "name", str(rate_cfg.day_count))
    explicit = schedule.explicit_all_in_rates if schedule.mode == SeniorRateMode.EXPLICIT_ALL_IN_SCHEDULE else ()
    sculpting = fin.senior_sculpting_config
    # The same cover until the last date is repaid with a higher cover than the lender asks for; the target is what the lender asks for.
    asked = fin
    if (getattr(clean_run, "authority_metadata", None) or {}).get("loan_repayment"):
        asked = clean_run.base_project_inputs.financing
    asked_by_period = asked.senior_sculpting_config.target_dscr_schedule
    if by_income := (getattr(clean_run, "authority_metadata", None) or {}).get("cover_by_income"):
        asked_by_period = [p["cover"] for p in by_income["periods"]]
    dates = {p.period_index: (p.period_start, p.period_end) for p in model.periods}
    bank_cfads = dict(zip(model.debt_sizing.period_indices, model.debt_sizing.bank_cfads_keur))
    base_cfads = dict(zip(model.post_senior_cash.period_indices, model.post_senior_cash.base_cfads_keur))
    from financial_engine.financing.multisenior import MultiSeniorFinancingResult
    financing = clean_run.g2c_result.financing_result
    facility_rates = ({r.period_index: r.annual_rate for r in financing.aggregate_period_rates}
                      if isinstance(financing, MultiSeniorFinancingResult) else None)
    from financial_engine.financing.junior_debt import JuniorFinancingResult
    if isinstance(financing, JuniorFinancingResult):
        instrument = next(i for i in clean_run.project_inputs.financing_collection.instruments if i.seniority_rank == 1)
        facility_rates = {i: instrument.interest.fixed_rate for i in financing.senior_facility.period_indices}

    periods = []
    for position, index in enumerate(senior.period_indices):
        start, end = dates[index]
        if facility_rates is not None:
            rate = facility_rates.get(index)
        elif explicit:
            rate = explicit[position] if position < len(explicit) else None
        elif schedule.mode == SeniorRateMode.FLAT_ALL_IN:
            rate = schedule.flat_all_in_rate
        else:
            rate = None
        target = (asked_by_period[position]
                  if asked_by_period and position < len(asked_by_period)
                  else asked.target_dscr)
        availability = (sculpting.debt_service_availability_schedule[position]
                        if sculpting.debt_service_availability_schedule
                        and position < len(sculpting.debt_service_availability_schedule) else 1.0)
        periods.append({
            "period_index": int(index),
            "opening": _num(senior.senior_debt_opening_keur[position]),
            "interest": _num(senior.senior_interest_keur[position]),
            "principal": _num(senior.senior_principal_keur[position]),
            "debt_service": _num(senior.senior_debt_service_keur[position]),
            "closing": _num(senior.senior_debt_closing_keur[position]),
            "annual_rate": _num(rate),
            "day_fraction": _num(_day_fraction(start, end, convention)),
            "target_dscr": _num(target),
            "availability": _num(availability),
            "bank_cfads": _num(bank_cfads.get(index)),
            "base_cfads": _num(base_cfads.get(index)),
            "reported_dscr": _num(senior.base_dscr[position]),
        })
    diagnostics = senior.diagnostics
    sizing_mode = fin.resolved_debt_sizing_mode()
    if sizing_mode.value == "gearing_cap":
        repayment_method = getattr(fin.gearing_cap_repayment_method, "value", str(fin.gearing_cap_repayment_method))
    elif sizing_mode.value in ("flat_dscr_sculpted", "minimum_dscr_sculpted"):
        repayment_method = "dscr_sculpted"
    else:
        repayment_method = "frozen_schedule"
    return {
        "diagnostics": {
            "termination_reason": diagnostics.get("termination_reason"),
            "is_authoritative": bool(diagnostics.get("is_authoritative")),
            "converged": bool(diagnostics.get("converged")),
            "binding_constraint": diagnostics.get("binding_constraint"),
            "final_debt_size_keur": _num(diagnostics.get("final_debt_size_keur")),
        },
        "debt_sizing_mode": sizing_mode.value,
        "repayment_method": repayment_method,
        "day_count": convention,
        "permit_terminal_balloon": True,  # the generic product contract permits a terminal balloon
        "periods": periods,
    }


def _cash(model, *, storage_waterfall=(), kept_waterfall=()) -> list[dict[str, Any]]:
    post = model.post_senior_cash
    reserve = getattr(model, "cash_dsra", None)
    reserve_by_period = {row.period_index: row for row in getattr(reserve, "period_results", ())}
    storage_by_period = {row.period_index: row for row in storage_waterfall if not row.is_construction}
    kept_by_period = {row.period_index: row for row in kept_waterfall if not row.is_construction}
    rows = []
    for i, v in zip(post.period_indices, post.cash_after_senior_before_reserves_keur):
        row = {"period_index": int(i), "cash_after_senior_before_reserves": _num(v)}
        movement = reserve_by_period.get(i)
        if movement is not None and not movement.is_construction and v < -TOL_KEUR:
            # Additive evidence only for a material shortfall. No requirement or closing balance
            # alone proves that previously funded reserve cash actually came back as cash.
            row["reserve_funding"] = {
                "mode": reserve.mode,
                "opening": _num(movement.opening_balance_keur),
                "cash_before": _num(movement.cash_before_dsra_keur),
                "draw": _num(movement.draw_to_cover_shortfall_keur),
                "release": _num(movement.release_keur),
                "top_up": _num(movement.top_up_keur),
                "closing": _num(movement.closing_balance_keur),
                "cash_after": _num(movement.cash_after_dsra_keur),
            }
        waterfall = storage_by_period.get(i)
        if waterfall is not None:
            # Signed ledger handoff, before and after the availability floor.
            # These are observed values, not a modeled contribution or an overdraft.
            row["storage_cash_handoff"] = {
                "signed_distribution_release_keur": _num(waterfall.distribution_account_release_keur),
                "cash_entering_shareholder_waterfall_keur": _num(waterfall.shl_cash_input_keur),
                "opening_unrestricted_cash_keur": _num(waterfall.unrestricted_cash_opening_keur),
            }
        kept = kept_by_period.get(i)
        if kept is not None and v < -TOL_KEUR:
            row["kept_cash"] = {
                "opening": _num(kept.distribution_account_opening_keur),
                "net_cash": _num(kept.distribution_account_inflow_keur),
                "released": _num(kept.distribution_account_release_keur),
                "closing": _num(kept.distribution_account_closing_keur),
            }
        rows.append(row)
    return rows


def _balance_sheet(clean_run) -> list[dict[str, Any]]:
    statements = clean_run.financial_statements_result
    rows = []
    for p in statements.balance_sheet_periods:
        rows.append({
            "period_index": int(p.period_index),
            "gross_fixed_assets": _num(p.gross_fixed_assets_keur),
            "accumulated_depreciation": _num(p.accumulated_book_depreciation_keur),
            "unrestricted_cash": _num(p.unrestricted_cash_keur),
            "dsra_balance": _num(p.dsra_balance_keur),
            "distribution_account": _num(p.distribution_account_balance_keur),
            "construction_prefunding_cash": _num(getattr(p, "construction_prefunding_cash_keur", None)),
            "senior_debt": _num(p.senior_debt_balance_keur),
            "shl": _num(p.shl_balance_keur),
            "share_capital": _num(p.share_capital_keur),
            "share_premium": _num(p.share_premium_keur),
            "legal_reserve": _num(p.legal_reserve_keur),
            "retained_earnings": _num(p.retained_earnings_keur),
            "net_cit_payable": _num(p.net_cit_payable_keur),
            "reported_balance_check": _num(p.balance_check_keur),
            # The balance sheet publishes additional equity (e.g. other committed equity before SHL) on every
            # financing path; evidence carries it so the identity is not falsely broken.
            "additional_equity": _num(getattr(p, "additional_equity_keur", None)),
        })
        if hasattr(p, "receivables_keur"):
            rows[-1].update(receivables=_num(p.receivables_keur), payables=_num(p.payables_keur))
        from financial_engine.financing.multisenior import MultiSeniorFinancingResult
        if isinstance(clean_run.g2c_result.financing_result, MultiSeniorFinancingResult):
            rows[-1]["additional_equity"] = _num(p.additional_equity_keur)
        from financial_engine.financing.junior_debt import JuniorFinancingResult
        if isinstance(clean_run.g2c_result.financing_result, JuniorFinancingResult):
            rows[-1]["additional_equity"] = _num(p.additional_equity_keur)
            rows[-1]["junior_debt"] = _num(p.junior_debt_balance_keur)
        if getattr(getattr(getattr(clean_run, "project_inputs", None), "technical", None), "bess_native_config_json", ""):
            rows[-1]["additional_equity"] = _num(p.additional_equity_keur)
    return rows


def _sponsor(g2c) -> dict[str, Any]:
    periods = []
    for wp in g2c.waterfall_periods:
        periods.append({
            "period": int(wp.period_index),
            "date": wp.cashflow_date.isoformat() if wp.cashflow_date else None,
            "is_construction": bool(wp.is_construction),
            "share_capital": _num(wp.share_capital_contribution_keur),
            "share_premium": _num(wp.share_premium_contribution_keur),
            "other_committed_equity": _num(wp.other_committed_equity_contribution_keur),
            "additional_equity": _num(wp.additional_equity_contribution_keur),
            "shl_contribution": _num(wp.shl_cash_contribution_keur),
            "shl_cash_interest": _num(wp.shl_cash_interest_receipt_keur),
            "shl_principal": _num(wp.actual_shl_principal_paid_keur),
            "legal_equity_distribution": _num(wp.legal_equity_distribution_keur),
            "pure_equity_net": _num(wp.pure_equity_net_cashflow_keur),
            "total_sponsor_net": _num(wp.total_sponsor_net_cashflow_keur),
        })

    def status(value):
        return getattr(value, "value", None) or (str(value) if value is not None else None)

    return {
        "periods": periods,
        "reported": {
            "pure_equity_xirr": _num(g2c.pure_equity_xirr),
            "pure_equity_xirr_status": status(g2c.pure_equity_xirr_status),
            "total_sponsor_xirr": _num(g2c.total_sponsor_xirr),
            "total_sponsor_xirr_status": status(g2c.total_sponsor_xirr_status),
        },
    }


def build_run_integrity_evidence(clean_run) -> dict[str, Any]:
    """Record the integrity evidence of one clean production run (commit time only)."""
    g2c = clean_run.g2c_result
    financing = g2c.financing_result
    model = financing.project_model_result
    native_storage = bool(getattr(getattr(clean_run.project_inputs, "technical", None), "bess_native_config_json", ""))
    kept = getattr(g2c, "terminal_cash", None)
    evidence = {
        "schema": EVIDENCE_SCHEMA,
        "sources_uses": _sources_uses(financing),
        "senior_debt": _senior_debt(clean_run, model),
        "cash": _cash(model, storage_waterfall=g2c.waterfall_periods if native_storage else (),
                      kept_waterfall=g2c.waterfall_periods if kept is not None else ()),
        "balance_sheet": _balance_sheet(clean_run),
        "sponsor": _sponsor(g2c),
    }
    if native_storage:
        evidence["accounting_equity_authority"] = STORAGE_EQUITY_AUTHORITY
        evidence["return_calculation_authority"] = "CANONICAL_G2B_ROBUST_XIRR_V1"
    from financial_engine.financing.multisenior import MultiSeniorFinancingResult
    if isinstance(financing, MultiSeniorFinancingResult):
        evidence["financing_authority"] = "F3_TWO_SENIOR_EXPLICIT_COMMITMENTS_V1"
    from financial_engine.financing.junior_debt import JuniorFinancingResult
    if isinstance(financing, JuniorFinancingResult):
        from dataclasses import asdict
        f = financing.junior_facility
        instrument = next(i for i in clean_run.project_inputs.financing_collection.instruments if i.seniority_rank == 2)
        model_periods = {p.period_index: p for p in model.periods}
        cash = dict(zip(model.post_senior_cash.period_indices, model.post_senior_cash.cash_after_senior_before_reserves_keur))
        operating_cash = {p.period_index: p.signed_post_junior_keur for p in g2c.waterfall_periods if not p.is_construction}
        evidence["financing_authority"] = financing.financing_authority
        evidence["junior_debt"] = {
            "commitment": f.commitment_keur,
            "maturity_period_index": f.maturity_period_index,
            "collection_digest": financing.financing_collection_digest,
            "capitalized_cash_idc": asdict(financing.construction_financing.junior_cash_idc),
            "periods": [{"period_index": i, "opening": _num(o), "interest": _num(it), "principal": _num(pr),
                "debt_service": _num(ds), "closing": _num(cl), "annual_rate": instrument.interest.fixed_rate,
                "day_fraction": _day_fraction(model_periods[i].period_start, model_periods[i].period_end,
                    clean_run.project_inputs.junior_debt_policy.day_count.upper()),
                "post_senior_cash": _num(cash[i]), "post_junior_cash": _num(operating_cash.get(i))}
                for i, o, it, pr, ds, cl in zip(f.period_indices, f.opening_keur, f.interest_keur,
                    f.principal_keur, f.debt_service_keur, f.closing_keur)],
        }
    if (days := getattr(g2c, "payment_days", None)) is not None:
        evidence["payment_days"] = {
            "method": days.method_id, "collect_days": days.collect, "pay_days": days.pay,
            "settlement": {"date": days.settlement_date.isoformat() if days.settlement_date else None, "amount": _num(days.settlement_keur)},
            "periods": [{"period_index": r.period_index, "to_collect": _num(r.to_collect_keur), "to_pay": _num(r.to_pay_keur),
                         "movement": _num(r.movement_keur)} for r in days.rows]}
    if (by_year := getattr(g2c, "tax_rules", None)) is not None:
        evidence["tax_rules"] = {
            "method": by_year.method_id, "not_written_off": _num(by_year.not_written_off_keur), "at_the_end": by_year.at_the_end,
            "years": [{"year": y.year, "rules_from": y.rules_from, "taxable_profit": _num(y.taxable_profit_keur), "tax": _num(y.tax_keur)}
                      for y in by_year.years]}
    if kept is not None:
        evidence["cash_for_coming_payments_method"] = kept.method_id      # says the section below must be there
        evidence["terminal_cash"] = {
            "method": kept.method_id,
            "after_operation": [{"date": r.cash_date.isoformat(), "opening": _num(r.opening_keur),
                                 "payment": _num(r.payment_keur), "closing": _num(r.closing_keur)}
                                for r in kept.rows_after_operation],
        }
    evidence["digest"] = evidence_digest(evidence)
    return evidence
