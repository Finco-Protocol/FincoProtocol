"""Additive, Run-bound evidence from the completed financing, tax and C3 ledgers."""
from __future__ import annotations

from collections.abc import Mapping
from math import isfinite

KEY = "financing_tax_reserve_v1"
VERSION = "FINCO59_FINANCING_TAX_RESERVE_V1"
VERTICALS = frozenset({"solar", "wind"})


def _annual_interest(year):
    return {
        "tax_year": year.tax_year,
        "operating_period_indices": list(year.period_indices),
        "ebitda_keur": year.ebitda_keur,
        "eligible_aggregate_interest_keur": year.total_interest_keur,
        "deduction_capacity_keur": (
            year.deduction_capacity_keur if isfinite(year.deduction_capacity_keur) else None
        ),
        "allowed_aggregate_interest_keur": year.deductible_interest_keur,
        "disallowed_aggregate_interest_keur": year.disallowed_interest_keur,
        "limitation_result": ("EBITDA_PERCENTAGE" if year.atad_binding_rule == "ebitda_30pct"
                              else year.atad_binding_rule),
        "taxable_income_before_losses_keur": year.taxable_income_before_lcf_keur,
        "taxable_profit_after_losses_keur": year.taxable_income_after_lcf_keur,
        "loss_opening_keur": year.loss_opening_keur,
        "loss_expired_keur": year.loss_expired_keur,
        "loss_used_keur": year.loss_used_keur,
        "loss_generated_keur": year.loss_generated_keur,
        "loss_closing_keur": year.loss_closing_keur,
        "cit_accrued_keur": year.current_tax_liability_keur,
    }


def _interest(pi, model, statements):
    tax = pi.tax
    result = model.tax_and_cfads
    if result is None:
        return {"status": "UNAVAILABLE"}
    interest_by_index = {}
    if model.senior_debt is not None:
        interest_by_index = dict(zip(model.senior_debt.period_indices,
                                     model.senior_debt.senior_interest_keur, strict=True))
    waterfall_income = {
        row.period_index: row for row in (statements.income_statement_periods if statements else ())
    }
    tax_vectors = {
        "gross_shl_interest_in_tax_keur": result.shl_gross_interest_audit_keur,
        "shl_eligible_before_annual_limit_keur": result.shl_deductible_interest_audit_keur,
        "shl_disallowed_before_annual_limit_keur": result.shl_disallowed_interest_audit_keur,
        "cit_accrued_keur": result.tax_keur,
        "cit_paid_keur": result.corporate_tax_cash_keur,
        "cfads_keur": result.cfads_keur,
    }
    available_vectors = {name: values for name, values in tax_vectors.items()
                         if len(values) == len(result.period_indices)}
    axis = {p.period_index: p for p in model.periods if p.is_operation}
    periods = []
    for offset, index in enumerate(result.period_indices):
        period = axis.get(index)
        if period is None:
            continue
        pnl = waterfall_income.get(index)
        periods.append({
            "period_index": index,
            "period_start": period.period_start.isoformat(),
            "period_end": period.period_end.isoformat(),
            "gross_senior_interest_keur": interest_by_index.get(index),
            "shl_interest_expensed_in_pnl_keur": pnl.shl_interest_expense_keur if pnl else None,
            **{name: values[offset] for name, values in available_vectors.items()},
        })
    source_policy = tax.interest_limitation_policy
    return {
        "status": "CALCULATED",
        "shl_deductibility": tax.shl_interest_deductibility.value,
        "shl_deductible_fraction": (tax.shl_interest_deductible_pct
                                    if tax.shl_interest_deductibility.value == "custom_deductible_percentage" else None),
        "atad_enabled": tax.atad_enabled,
        "atad_ebitda_fraction": tax.atad_ebitda_limit if tax.atad_enabled else None,
        "atad_annual_threshold_keur": tax.atad_min_interest_keur if tax.atad_enabled else None,
        "interest_limit_basis": ("TYPED_SOURCE_POLICY" if source_policy and source_policy.enabled else
                                 "ANNUAL_AGGREGATE_V1" if tax.atad_enabled else "DISABLED"),
        "source_policy_convention": source_policy.source_model_convention if source_policy else None,
        "thin_cap_source_flag": tax.thin_cap_enabled,
        "country_tax_policy_id": tax.country_tax_policy_id,
        "tax_periodisation": tax.tax_periodisation_mode.value,
        "loss_utilisation_gate": tax.tax_loss_utilisation_gate.value,
        "loss_carryforward_years": tax.loss_carryforward_years,
        "terminal_unpaid_tax_keur": result.terminal_unpaid_tax_keur,
        "tax_years": [_annual_interest(year) for year in result.annual_results],
        "operating_periods": periods,
    }


def _vat(pi, financing):
    construction = financing.construction_financing
    configured_construction = pi.financing.construction_financing
    terms = configured_construction.vat_facility if configured_construction else None
    data = {
        "recovery_status": "UNAVAILABLE",
        "total_capitalized_vat_financing_cost_keur": pi.capex.vat_costs_keur,
    }
    if construction is None:
        return {**data, "status": "NO_TYPED_SCHEDULE"}
    data.update(
        status="MODELED_FINANCING" if terms and terms.enabled else "DISABLED",
        vat_idc_keur=construction.vat_idc_keur,
        vat_commitment_fee_keur=construction.vat_commitment_fee_keur,
        total_capitalized_vat_financing_cost_keur=construction.vat_idc_keur + construction.vat_commitment_fee_keur,
    )
    if terms is None or not terms.enabled:
        return data
    data.update(
        commitment_mode=construction.vat_commitment_mode,
        configured_commitment_keur=terms.fixed_commitment_keur,
        effective_commitment_keur=construction.vat_effective_commitment_keur,
        peak_modeled_requirement_keur=construction.vat_peak_requirement_keur,
        interest_fraction_annual=terms.interest_rate,
        undrawn_fee_fraction_annual=terms.commitment_fee_rate,
        undrawn_fee_period_count=terms.commitment_fee_active_periods,
        day_count=terms.day_count.value,
        modeled_reimbursement_lag_periods=terms.reimbursement_lag_periods,
        periods=[
            {
                "period_start": spec.start_date.isoformat(),
                "period_end": spec.end_date.isoformat(),
                "modeled_vat_payable_keur": payable,
                "modeled_requirement_keur": requirement,
                "modeled_undrawn_keur": undrawn,
            }
            for spec, payable, requirement, undrawn in zip(
                terms.periods, construction.vat_payable_keur, construction.vat_requirement_keur,
                construction.vat_undrawn_keur, strict=True,
            )
        ],
    )
    return data


def _reserve(pi, g2c, statements):
    policy = pi.distribution_accounting_policy
    enabled = policy is not None and policy.enabled
    if statements is None:
        return {"status": "UNAVAILABLE"}
    reserve_proven = enabled and statements.legal_reserve_status.value == "OK"
    re_by_idx = {row.period_index: row for row in statements.retained_earnings_periods}
    bs_by_idx = {row.period_index: row for row in statements.balance_sheet_periods}
    rows = []
    for period in g2c.waterfall_periods:
        if period.is_construction:
            continue
        re = re_by_idx.get(period.period_index)
        bs = bs_by_idx.get(period.period_index)
        if re is None or bs is None:
            continue
        rows.append({
            "period_index": period.period_index,
            "period_end": re.period_end.isoformat() if re.period_end else None,
            "after_tax_profit_keur": re.net_income_keur,
            "opening_reserve_keur": period.opening_legal_reserve_keur if reserve_proven else None,
            "appropriation_keur": re.legal_reserve_allocation_keur,
            "closing_reserve_keur": bs.legal_reserve_keur,
            "opening_retained_earnings_keur": re.opening_retained_earnings_keur,
            "closing_retained_earnings_keur": re.closing_retained_earnings_keur,
            "accounting_dividend_capacity_keur": period.accounting_dividend_capacity_keur if reserve_proven else None,
            "distributable_keur": period.distributable_keur,
            "gross_dividends_paid_keur": period.gross_dividend_paid_keur,
        })
    return {
        "status": ("CALCULATED" if reserve_proven else
                   "STATEMENT_RESERVE_UNAVAILABLE" if enabled else "NO_STATEMENT_RESERVE_POLICY"),
        "statement_status": statements.legal_reserve_status.value,
        "policy_authority": policy.authority.value if enabled else None,
        "share_capital_cap_fraction": policy.legal_reserve_cap_fraction if enabled else None,
        "share_capital_keur": g2c.financing_result.share_capital_keur if enabled else None,
        "operating_periods": rows,
    }


def attach_evidence(payload, clean_run, *, project_type):
    if project_type.strip().lower() not in VERTICALS:
        return
    pi = clean_run.project_inputs
    g2c = clean_run.g2c_result
    financing = g2c.financing_result
    statements = clean_run.financial_statements_result
    payload["financing_evidence"][KEY] = {
        "schema_version": VERSION,
        "interest": _interest(pi, financing.project_model_result, statements),
        "vat": _vat(pi, financing),
        "legal_reserve": _reserve(pi, g2c, statements),
    }


def read_evidence(summary, *, snapshot_id, composite_hash, scenario_id):
    """Read only the extension bound to the selected committed Run."""
    finance = summary.get("financing_evidence")
    if not isinstance(finance, Mapping):
        return None
    binding = finance.get("run_binding")
    if not snapshot_id or not composite_hash or not isinstance(binding, Mapping):
        return None
    if (binding.get("snapshot_id"), binding.get("composite_hash"), binding.get("scenario_id")) != (
        snapshot_id, composite_hash, scenario_id,
    ):
        return None
    extension = finance.get(KEY)
    if isinstance(extension, Mapping) and extension.get("schema_version") == VERSION:
        return extension
    return None
