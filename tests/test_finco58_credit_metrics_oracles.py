"""FINCO58 Step 3B — Canonical LLCR/PLCR & Pure Equity vs Total Sponsor NPV oracles."""
from __future__ import annotations

from dataclasses import replace
from datetime import date
from decimal import Decimal
import json
from types import SimpleNamespace

import pytest

from app.project_factories import create_generic_solar_reference, create_generic_wind_reference
from app.services.financial_core_evidence import build_financial_core_evidence
from app.services.production_financial_authority import run_clean_production
from app.v2.debt_metrics_projection import build_debt_metrics
from app.workbook.equity_shl_config import apply_config
from app.workbook.financial_core_config import apply_config as apply_val_config
from finco_core.inputs.valuation import (
    CoverageCalculationDatePolicy,
    CoverageCashflowBasis,
    CoverageCfadsCase,
    CoverageDenominatorBasis,
    DebtCoverageValuationPolicy,
    DiscountConvention,
    LoanLifeConvention,
    PeriodicFirstCashflowTiming,
    PeriodicRateConversion,
)
from financial_engine.valuation.loan_life import LoanLifeStatus, calculate_loan_life_coverage
from financial_engine.valuation.sponsor import calculate_pure_equity_npv, calculate_total_sponsor_npv
from tests.fin_v2_3_oracle import npv as oracle_npv
from tests.fin_v2_3_support import config_json, isolated_debt_contract


def _synthetic_model(cfads_vals: list[float], *, dates: list[tuple[date, date]], senior_open: list[float], senior_close: list[float], maturity_idx: int, payoff_idx: int):
    periods = tuple(
        SimpleNamespace(period_index=i + 1, period_start=s, period_end=e, is_operation=True)
        for i, (s, e) in enumerate(dates)
    )
    idxs = tuple(range(1, len(dates) + 1))
    model = SimpleNamespace(
        periods=periods,
        senior_debt=SimpleNamespace(
            debt_size_keur=senior_open[0],
            period_indices=idxs,
            senior_debt_opening_keur=tuple(senior_open),
            senior_debt_closing_keur=tuple(senior_close),
        ),
        tax_and_cfads=SimpleNamespace(period_indices=idxs, cfads_keur=tuple(cfads_vals)),
        debt_sizing=SimpleNamespace(period_indices=idxs, bank_cfads_keur=tuple(x * 0.9 for x in cfads_vals)),
    )
    debt_ev = {
        "schema_version": "SENIOR_DEBT_EVIDENCE_V1",
        "authority": "CANONICAL_SENIOR_DEBT_RESULT_READ_ONLY_PROJECTION",
        "status": "RECORDED",
        "llcr_inputs": {
            "loan_life_end_candidates": {
                "contractual_maturity_period_index": maturity_idx,
                "contractual_maturity_date": dates[maturity_idx - 1][1].isoformat(),
                "actual_payoff_period_index": payoff_idx,
                "actual_payoff_date": dates[payoff_idx - 1][1].isoformat(),
            }
        },
    }
    term = SimpleNamespace(contractual_maturity_period_index=maturity_idx)
    return model, debt_ev, term


def test_exact_prompt_synthetic_llcr_plcr_oracle():
    """Verify exact numerical identity: debt=100, CFADS=[60,60,40], rate=10% periodic -> LLCR & PLCR to 1e-12."""
    dates = [
        (date(2030, 1, 1), date(2030, 12, 31)),
        (date(2031, 1, 1), date(2031, 12, 31)),
        (date(2032, 1, 1), date(2032, 12, 31)),
    ]
    model, debt_ev, term = _synthetic_model(
        [60.0, 60.0, 40.0],
        dates=dates,
        senior_open=[100.0, 50.0, 0.0],
        senior_close=[50.0, 0.0, 0.0],
        maturity_idx=2,
        payoff_idx=2,
    )
    policy = DebtCoverageValuationPolicy(
        authority_label="FINANCIAL_OWNER:OracleCheck",
        discount_convention=DiscountConvention.PERIODIC_COMPOUNDING,
        annual_discount_rate=0.10,
        cfads_case=CoverageCfadsCase.BASE,
        calculation_date_policy=CoverageCalculationDatePolicy.FIRST_SENIOR_PERIOD_OPENING,
        llcr_cashflow_basis=CoverageCashflowBasis.RAW_SELECTED_CFADS,
        plcr_cashflow_basis=CoverageCashflowBasis.RAW_SELECTED_CFADS,
        denominator_basis=CoverageDenominatorBasis.SENIOR_OPENING_BALANCE,
        rolling_loan_life=LoanLifeConvention.CONTRACTUAL_MATURITY,
        periodic_rate_conversion=PeriodicRateConversion.AS_QUOTED_PER_MODEL_PERIOD,
        periods_per_year=1,
        first_cashflow_timing=PeriodicFirstCashflowTiming.END_OF_FIRST_PERIOD,
    )
    res = calculate_loan_life_coverage(model, policy, debt_ev, term)
    assert res.status is LoanLifeStatus.OK
    # (60/1.1 + 60/1.21) / 100 = 104.13223140495868 / 100 = 1.0413223140495868
    expected_llcr = float(oracle_npv([d[1] for d in dates[:2]], [60, 60], 0.10, dates[0][0], periodic=True) / Decimal("100"))
    # (60/1.1 + 60/1.21 + 40/1.331) / 100 = 1.3418482344102179
    expected_plcr = float(oracle_npv([d[1] for d in dates], [60, 60, 40], 0.10, dates[0][0], periodic=True) / Decimal("100"))
    assert expected_llcr == pytest.approx(1.0413223140495868, abs=1e-12)
    assert expected_plcr == pytest.approx(1.3418482344102179, abs=1e-12)
    assert res.contractual.ratio == pytest.approx(1.0413223140495868, abs=1e-12)
    assert res.plcr.ratio == pytest.approx(1.3418482344102179, abs=1e-12)
    assert res.valid_llcr_observation_count == 2
    assert res.valid_plcr_observation_count == 2
    assert len(res.rolling) == 2 and len(res.rolling_plcr) == 2
    # Period 2: open=50, CFADS=[60], rate=10% -> LLCR = (60/1.1)/50 = 1.0909090909...
    assert res.rolling[1].ratio == pytest.approx((60.0 / 1.1) / 50.0, abs=1e-12)
    # Period 2 PLCR: (60/1.1 + 40/1.21)/50
    assert res.rolling_plcr[1].ratio == pytest.approx((60.0 / 1.1 + 40.0 / 1.21) / 50.0, abs=1e-12)
    # Period 3 has senior_open=0 (post-maturity) -> NOT observed (N/A)
    assert all(obs.period_index != 3 for obs in res.rolling)
    assert all(obs.period_index != 3 for obs in res.rolling_plcr)


def test_llcr_plcr_stub_negative_cfads_bank_case_and_act365():
    """Dated stub periods, unfloored negative CFADS, BANK case, and ACTUAL_REPAYMENT vs CONTRACTUAL_MATURITY."""
    dates = [
        (date(2030, 4, 1), date(2030, 6, 30)),   # 90-day stub
        (date(2030, 7, 1), date(2030, 12, 31)),  # 183 days
        (date(2031, 1, 1), date(2031, 6, 30)),
    ]
    model, debt_ev, term = _synthetic_model(
        [-20.0, 10.0, 50.0],
        dates=dates,
        senior_open=[100.0, 80.0, 0.0],
        senior_close=[80.0, 0.0, 0.0],
        maturity_idx=3,  # contractual maturity later than actual payoff at P2
        payoff_idx=2,
    )
    base_pol = DebtCoverageValuationPolicy(
        authority_label="FINANCIAL_OWNER:StubOracle",
        discount_convention=DiscountConvention.ACT_365_FIXED,
        annual_discount_rate=0.05,
        cfads_case=CoverageCfadsCase.BASE,
        calculation_date_policy=CoverageCalculationDatePolicy.FIRST_SENIOR_PERIOD_OPENING,
        llcr_cashflow_basis=CoverageCashflowBasis.RAW_SELECTED_CFADS,
        plcr_cashflow_basis=CoverageCashflowBasis.RAW_SELECTED_CFADS,
        denominator_basis=CoverageDenominatorBasis.SENIOR_OPENING_BALANCE,
        rolling_loan_life=LoanLifeConvention.CONTRACTUAL_MATURITY,
    )
    res_base = calculate_loan_life_coverage(model, base_pol, debt_ev, term)
    assert res_base.status is LoanLifeStatus.OK
    # With negative first CFADS and small second CFADS, LLCR must be negative (unfloored)
    expected_p1 = float(oracle_npv([d[1] for d in dates[:3]], [-20.0, 10.0, 50.0], 0.05, dates[0][0]) / Decimal("100"))
    assert res_base.rolling[0].ratio == pytest.approx(expected_p1, abs=1e-11)
    assert res_base.rolling[0].ratio > 0  # +50 makes cumulative positive
    # If CFADS=[ -80, 10, 50 ], ratio stays negative (never floored to 0)
    m_neg, de_neg, t_neg = _synthetic_model(
        [-80.0, 10.0, 50.0], dates=dates, senior_open=[100.0, 80.0, 0.0], senior_close=[80.0, 0.0, 0.0], maturity_idx=2, payoff_idx=2
    )
    res_neg = calculate_loan_life_coverage(m_neg, base_pol, de_neg, t_neg)
    assert res_neg.status is LoanLifeStatus.OK and res_neg.minimum.ratio < 0.0

    # ACTUAL_REPAYMENT stops rolling horizon at payoff_idx (2), while CONTRACTUAL_MATURITY goes to maturity_idx (3)
    res_act = calculate_loan_life_coverage(
        model,
        replace(base_pol, rolling_loan_life=LoanLifeConvention.ACTUAL_REPAYMENT),
        debt_ev,
        term,
    )
    assert res_act.rolling[0].horizon_end_period_index == 2
    assert res_base.rolling[0].horizon_end_period_index == 3

    # BANK case uses debt_sizing.bank_cfads_keur (0.9x here)
    res_bank = calculate_loan_life_coverage(model, replace(base_pol, cfads_case=CoverageCfadsCase.BANK), debt_ev, term)
    assert res_bank.rolling[0].ratio == pytest.approx(res_base.rolling[0].ratio * 0.9, abs=1e-11)


def test_pure_equity_npv_vs_total_sponsor_npv_decimal_oracle_and_shl_coupling():
    """Verify Pure Equity NPV excludes all SHL cash flows while Total Sponsor NPV includes them."""
    base_pi = apply_val_config(create_generic_solar_reference(), config_json(rate=5.5))
    shl_cfg = {
        "schema_version": "EQUITY_SHL_CONFIG_V1",
        "amount_unit": "kEUR",
        "rate_unit": "human_percent_v1",
        "sponsor_funding_mode": "SHARE_CAPITAL_THEN_SHL",
        "share_capital_keur": 1500.0,
        "share_premium_keur": 500.0,
        "other_equity_before_shl_keur": 0.0,
        "sponsor_funding_timing_policy": "PRO_RATA_CONSTRUCTION",
        "shl": {
            "annual_coupon_pct": 8.0,
            "day_count_convention": "PERIOD_AXIS_ACTUAL_YEAR",
            "construction_pik_enabled": True,
            "construction_interest_method": "SIMPLE",
            "repayment_method": "CASH_SWEEP",
            "priority": "SUBORDINATED_AFTER_SENIOR",
            "timing_basis": "COD_RELATIVE",
            "principal_eligibility_start_period": None,
            "maturity_period_index": None,
        },
    }
    pi_8 = apply_config(base_pi, json.dumps(shl_cfg))
    run_8 = run_clean_production(pi_8)
    g8 = run_8.g2c_result
    wf8 = g8.waterfall_periods
    fc = pi_8.info.financial_close
    sponsor_pol = pi_8.valuation.sponsor

    pure_res = calculate_pure_equity_npv(wf8, sponsor_pol, financial_close=fc)
    tot_res = calculate_total_sponsor_npv(wf8, sponsor_pol, financial_close=fc)
    assert pure_res.status.value == "OK" and tot_res.status.value == "OK"

    expected_pure = float(
        oracle_npv(
            [r.cashflow_date for r in wf8],
            [r.pure_equity_net_cashflow_keur for r in wf8],
            sponsor_pol.annual_discount_rate,
            fc,
        )
    )
    expected_total = float(
        oracle_npv(
            [r.cashflow_date for r in wf8],
            [r.total_sponsor_net_cashflow_keur for r in wf8],
            sponsor_pol.annual_discount_rate,
            fc,
        )
    )
    assert pure_res.npv_keur == pytest.approx(expected_pure, abs=1e-9)
    assert tot_res.npv_keur == pytest.approx(expected_total, abs=1e-9)
    # With positive 8% SHL coupon vs 12% sponsor discount rate, Pure Equity NPV != Total Sponsor NPV
    assert abs(pure_res.npv_keur - tot_res.npv_keur) > 10.0

    # Verify build_financial_core_evidence publishes all FINCO58 coverage & NPV fields
    from app.services.financial_core_evidence import build_equity_shl_credit_extension, build_financial_core_evidence
    core = build_financial_core_evidence(run_8, debt_evidence=isolated_debt_contract(run_8))
    ext = build_equity_shl_credit_extension(run_8, debt_evidence=isolated_debt_contract(run_8))
    assert ext["pure_equity_npv"]["npv_keur"] == pytest.approx(pure_res.npv_keur)
    assert core["sponsor_npv"]["npv_keur"] == pytest.approx(tot_res.npv_keur)
    llc = core["loan_life_coverage"]
    assert llc["status"] == "OK"
    assert llc["valid_llcr_observation_count"] == len(llc["rolling"]) > 0
    assert llc["valid_plcr_observation_count"] == len(llc["rolling_plcr"]) > 0
    assert ext["min_rolling_plcr"] == pytest.approx(min(p["ratio"] for p in llc["rolling_plcr"]))
    assert ext["coverage_measurement_basis"]["cfads_case"] == "BASE"

    # Also verify senior debt sizing itself did not depend on SHL coupon change (0% vs 8%):
    shl_cfg_0 = json.loads(json.dumps(shl_cfg))
    shl_cfg_0["shl"]["annual_coupon_pct"] = 0.0
    run_0 = run_clean_production(apply_config(base_pi, json.dumps(shl_cfg_0)))
    assert run_0.g2c_result.financing_result.final_senior_commitment_keur == pytest.approx(
        g8.financing_result.final_senior_commitment_keur, abs=1e-6
    )


def test_senior_residual_dust_display_preserves_raw_balance():
    """Closing senior balance <= 1e-6 kEUR (e.g. 4.37e-7) discloses dust diagnostics without reclassifying status to REPAID."""
    from app.api.project_runner import run_project
    from app.v2.output_workspace_projection import _repayment
    from app.workbook.runtime_projection import thaw_runtime_payload

    rr = run_project("Solar", "Base")
    ds = json.loads(json.dumps(thaw_runtime_payload(rr["debt_schedule"])))
    ss = json.loads(json.dumps(thaw_runtime_payload(rr["sponsor_schedule"])))
    # Simulate 4.37e-7 kEUR solver residual dust in terminal state & last active debt period
    senior_term = ss["summary"]["terminal_financial_state"]["senior"]
    senior_term["balance_at_contractual_maturity_keur"] = 4.37e-7
    senior_term["status"] = "OUTSTANDING_AT_MATURITY"
    mat_idx = senior_term["contractual_maturity_period_index"]
    for p in ds["periods"]:
        if p.get("period") == mat_idx:
            p["senior_balance_keur"] = 4.37e-7

    entry = SimpleNamespace(
        last_runtime_identity=None,
        runtime_summary=rr.get("runtime_summary") or {},
        debt_schedule=ds,
        distribution_schedule=thaw_runtime_payload(rr.get("distribution_schedule") or {}),
        sponsor_schedule=ss,
        financial_statements=thaw_runtime_payload(rr.get("financial_statements") or {}),
        integrity_evidence=rr.get("integrity_evidence") or {},
    )
    view = build_debt_metrics(entry)
    dm_mat = view["kpis"]["debt_maturity"]
    assert dm_mat["available"] is True
    assert dm_mat["status"] == "OUTSTANDING_AT_MATURITY"
    assert dm_mat["dust_within_tolerance"] is True
    assert dm_mat["residual_keur"] == pytest.approx(4.37e-7, abs=1e-12)
    rep_dust = _repayment(4.37e-7, "persisted closing")
    assert rep_dust["status"] == "OUTSTANDING_BELOW_DISPLAY"
    assert rep_dust["balance"]["v"] == pytest.approx(4.37e-7, abs=1e-12)
    assert _repayment(0.0, "persisted closing")["status"] == "REPAID"
