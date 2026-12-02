"""FINCO55 Track A — red-before/green-after synthetic tests for Financing & Statements read projections."""
from __future__ import annotations

import math
from types import SimpleNamespace

import pytest

from app.export.clean_statements_adapter import serialize_clean_statements
from app.v2 import debt_metrics_projection as DM
from app.v2.financing_projection import build_reserve_view
from app.v2.output_workspace_projection import build_output_workspace
from app.workbook import dscr_contract_terms as T
from app.workbook.runtime_projection import build_runtime_projection_bundle


# ── 1. Debt metrics sizing display-only tolerance ───────────────────────────

def _sizing_row(bank_dscr, target_dscr):
    rows = [{
        "applicable": True,
        "bank_dscr": bank_dscr,
        "sizing_target_dscr": target_dscr,
        "period_index": 4,
        "date": "2031-12-31",
        "dscr": bank_dscr,
    }]
    terms = T.RunTerms(False, "NOT_RECORDED")
    ev = DM._unavailable_evaluation(terms, "unit")
    return {r["id"]: r for r in DM._covenant_table(ev, rows, {}, {})}["SIZING_TARGET"]


def test_finco55_dscr_sizing_noise_tolerance_reproduces_solver_residual():
    assert DM.RATIO_NOISE_TOL == 1e-10
    row = _sizing_row(1.199999999925647, 1.2)
    assert row["status"] == "AT_OR_ABOVE_TARGET"
    assert row["status_label"] == "AT OR ABOVE TARGET"
    assert row["severity"] == "OK"
    assert row["actual"]["v"] == 1.199999999925647  # raw persisted float untouched
    assert row["actual"]["d"] == "1.20x"
    assert row["headroom"]["absolute"]["d"] == "+0.00x"
    assert row["headroom"]["relative"]["d"] == "+0.00%"
    assert "-0.0" not in row["headroom"]["absolute"]["d"]

    # Boundary +/- 1e-10 (note 1.2 - 1e-10 has binary rounding delta 1.00000008e-10 > 1e-10)
    assert _sizing_row(math.nextafter(1.2 - 1e-10, 1.2), 1.2)["status"] == "AT_OR_ABOVE_TARGET"
    assert _sizing_row(1.2 + 9.9e-11, 1.2)["status"] == "AT_OR_ABOVE_TARGET"
    assert _sizing_row(1.2 - 1.1e-10, 1.2)["status"] == "BELOW_TARGET"
    assert _sizing_row(1.2 - 1e-9, 1.2)["status"] == "BELOW_TARGET"
    assert _sizing_row(1.1999, 1.2)["status"] == "BELOW_TARGET"

    # Contractual verdicts remain strict raw IEEE-754 double comparisons
    term = lambda fid: T.Term(fid, T.CONFIGURED, 1.2, "1.2")
    strict_terms = T.RunTerms(True, "", eod=term(T.EOD_FIELD_ID), contractual=term(T.COVENANT_FIELD_ID))
    strict_rows = [{
        "applicable": True, "dscr": 1.199999999925647, "bank_dscr": 1.199999999925647,
        "sizing_target_dscr": 1.2, "period_index": 4, "date": "2031-12-31",
        "shortfall_keur": 0.0, "base_cfads_keur": 100.0, "debt_service_keur": 83.33,
        "principal_keur": 50.0, "interest_keur": 33.33, "bank_cfads_keur": 100.0,
    }]
    ev = T.evaluate(strict_terms, strict_rows)
    assert ev["eod"]["status"] == T.EOD_TRIGGERED
    assert ev["covenant"]["status"] == T.COV_BREACHED
    assert T.format_ratio(1.199999999925647, (1.2,)) == "1.1999999999x"
    assert T.format_ratio(1.199999999925647, (1.2,)) != "1.20x"


@pytest.mark.parametrize("bad", [None, float("nan"), float("inf"), float("-inf")])
def test_finco55_dscr_noise_tolerance_nonfinite_safe(bad):
    assert DM._noise_equal(bad, 1.2) is False
    assert DM._noise_equal(1.2, bad) is False


# ── 2. DSRA reserve coherence & historical isolation ─────────────────────────

def _rr_with_dsra(initial_dsra_keur: float | None, peak_balance: float | None = None):
    su = {"initial_dsra_funding_keur": initial_dsra_keur} if initial_dsra_keur is not None else {}
    periods = [{"period": 4, "dsra_balance_keur": peak_balance}] if peak_balance is not None else []
    return SimpleNamespace(
        runtime_summary={"financing_evidence": {"sources_uses": su}},
        debt_schedule={"periods": periods},
    )


def test_finco55_dsra_reserve_view_h1_automatic_vs_none_vs_fixed_vs_historical():
    from app.project_factories import create_generic_wind_reference

    pi = create_generic_wind_reference()
    rr = _rr_with_dsra(2205.0, 2205.0)

    # Implicit H-1 automatic CASH_DSRA (raw dsra_support_mode=NONE + dsra_months=6 + dsra_target_policy=None)
    view_h1 = build_reserve_view(pi.financing, capex=pi.capex, rr=rr, freshness="CURRENT")
    assert view_h1["activation"] == "ACTIVE_VIA_GENERIC_POLICY_H1"
    assert "Cash-funded" in view_h1["support"]
    assert view_h1["months"] == pi.financing.dsra_months
    assert view_h1["last_run_initial_funded"].value == pytest.approx(2205.0)
    assert view_h1["last_run_peak_balance"].value == pytest.approx(2205.0)
    assert "UNAVAILABLE" in view_h1["last_run_target_status"]

    # Historical isolation: working inputs must NEVER leak into historical view
    view_hist = build_reserve_view(pi.financing, capex=pi.capex, rr=_rr_with_dsra(1850.0, 1850.0), historical=True, freshness="HISTORICAL")
    assert view_hist["source_scope"] == "HISTORICAL_RUN"
    assert view_hist["months"] is None
    assert "Not persisted" in view_hist["support"] or "Unavailable" in view_hist["support"]
    assert view_hist["last_run_initial_funded"].value == pytest.approx(1850.0)


# ── 3. Balance Sheet totals via complete component set ───────────────────────

def test_finco55_balance_sheet_totals_clean_adapter_and_runtime_projection():
    from financial_engine.financial_statements.contracts import BalanceSheetPeriod, PFCashWaterfallPeriod, IncomeStatementPeriod, TaxBridgePeriod

    # Complete operating BS period + incomplete construction BS period + injected residual discrepancy
    bs_con = BalanceSheetPeriod(
        period_index=0, period_end=None,
        senior_debt_balance_keur=100.0, shl_balance_keur=50.0, shl_unpaid_principal_keur=0.0,
        distribution_account_balance_keur=None, dsra_balance_keur=None, unrestricted_cash_keur=None,
        gross_fixed_assets_keur=None, accumulated_book_depreciation_keur=0.0,
        share_capital_keur=20.0, share_premium_keur=0.0, additional_equity_keur=0.0,
        net_cit_payable_keur=None, legal_reserve_keur=None, retained_earnings_keur=None,
        balance_check_keur=None,
    )
    # Asset side: NFA(100-10=90) + UC(12) + DSRA(5) + DA(3) = 110; net_cit_payable=-2 => CIT receivable asset +2 => Total Assets = 112
    # L+E side: Senior(60) + SHL(20) + SC(10) + SP(5) + AddEq(1) + LR(2) + RE(14.5) = 112.5 => balance_check = 112 - 112.5 = -0.5
    bs_op = BalanceSheetPeriod(
        period_index=1, period_end=None,
        senior_debt_balance_keur=60.0, shl_balance_keur=20.0, shl_unpaid_principal_keur=0.0,
        distribution_account_balance_keur=3.0, dsra_balance_keur=5.0, unrestricted_cash_keur=12.0,
        gross_fixed_assets_keur=100.0, accumulated_book_depreciation_keur=10.0,
        share_capital_keur=10.0, share_premium_keur=5.0, additional_equity_keur=1.0,
        net_cit_payable_keur=-2.0, legal_reserve_keur=2.0, retained_earnings_keur=14.5,
        balance_check_keur=-0.5,
    )
    fake_fs = SimpleNamespace(
        tax_bridge_periods=(),
        income_statement_periods=(),
        pf_cash_waterfall_periods=(),
        balance_sheet_periods=(bs_con, bs_op),
        status="OK",
    )
    adapted = serialize_clean_statements(fake_fs, run_id="r1", run_identity_hash="h1")
    p0, p1 = adapted.balance_sheet.periods
    assert p0.total_assets_keur is None and p0.total_liabilities_equity_keur is None
    assert p1.net_fixed_assets_keur is None  # preserved untouched contract
    assert p1.total_assets_keur == pytest.approx(112.0)
    assert p1.total_liabilities_equity_keur == pytest.approx(112.5)
    assert (p1.total_assets_keur - p1.total_liabilities_equity_keur) == pytest.approx(p1.balance_check_keur)

    # Runtime projection must NOT sum partial rows missing material components (distribution_account_keur / net_cit_payable_keur)
    rr_partial = SimpleNamespace(
        snapshot_id="s1", ran_at="2031-12-31T00:00:00", origin="SYNTHETIC",
        debt_schedule=None, tax_schedule=None, runtime_summary={},
        financial_statements={
            "balance_sheet": {"periods": [{
                "period_index": 4, "date": "2031-12-31",
                "net_fixed_assets_keur": 100.0, "dsra_balance_keur": 5.0, "cash_keur": 10.0,
                "share_capital_keur": 10.0, "retained_earnings_keur": 20.0,
                "shl_balance_keur": 25.0, "senior_balance_keur": 60.0,
                "total_assets_keur": None, "total_liabilities_equity_keur": None,
                "balance_check_keur": 0.0,
            }]},
            "pnl": {"periods": []}, "pf_cash_waterfall": {"periods": []},
        },
    )
    proj = build_runtime_projection_bundle(rr_partial, False).fs
    ta_row = next(r for r in proj.bs_rows if r["key"] == "total_assets_keur")
    assert ta_row["values"] == [None]

    # Real Wind clean production BS periods resolve non-null operating totals reconciling to balance_check_keur
    from app.services.production_financial_authority import run_clean_production
    from app.services.reference_seed_service import create_reference_seeded_project
    from app.workbook.service import WorkbookService
    from app.persistence.workspace_repository import get_workspace_state
    wind_rec = create_reference_seeded_project(user_id="bs-test-u", template_source="generic_wind_reference", requested_name="BSTest", capacity_mw=20)
    wind_ws = get_workspace_state("bs-test-u", wind_rec.project_id)
    wind_pi = WorkbookService.build_draft_input_set_from_workspace(wind_ws).to_projectinputs()
    wind_res = run_clean_production(wind_pi, "Base", project_type="Wind")
    wind_adapted = serialize_clean_statements(wind_res.financial_statements_result, run_id="w1", run_identity_hash="hw")
    op_periods = [p for p in wind_adapted.balance_sheet.periods if p.balance_check_keur is not None]
    assert len(op_periods) >= 10
    assert op_periods[0].total_assets_keur is not None and op_periods[0].total_liabilities_equity_keur is not None
    assert (op_periods[0].total_assets_keur - op_periods[0].total_liabilities_equity_keur) == pytest.approx(op_periods[0].balance_check_keur, abs=1e-9)


# ── 4. Cash Flow PF waterfall, Senior Opening, & Equity/SHL roll-forward ────

def _synthetic_workspace_run():
    rr = SimpleNamespace(
        snapshot_id="snap-finco55-1", ran_at="2031-01-01T00:00:00Z", origin="SYNTHETIC",
        financial_statements={
            "pnl": {"periods": [
                {"period": 0, "date": "2030-07-01", "revenues_keur": 0.0, "net_income_keur": 0.0},
                {"period": 1, "date": "2031-12-31", "revenues_keur": 1000.0, "net_income_keur": 200.0},
                {"period": 2, "date": "2032-06-30", "revenues_keur": 1100.0, "net_income_keur": 250.0},
            ]},
            "balance_sheet": {"periods": [
                {"period_index": 0, "date": "2030-07-01", "cash_keur": 0.0, "dsra_balance_keur": 0.0,
                 "net_fixed_assets_keur": 5000.0, "share_capital_keur": 500.0, "shl_balance_keur": 1500.0,
                 "senior_balance_keur": 3000.0, "retained_earnings_keur": None,
                 "total_assets_keur": None, "total_liabilities_equity_keur": None, "balance_check_keur": None},
                {"period_index": 1, "date": "2031-12-31", "cash_keur": 50.0, "dsra_balance_keur": 400.0,
                 "net_fixed_assets_keur": 4800.0, "share_capital_keur": 500.0, "shl_balance_keur": 1525.0,
                 "senior_balance_keur": 2700.0, "retained_earnings_keur": 525.0,
                 "total_assets_keur": None, "total_liabilities_equity_keur": None, "balance_check_keur": 0.0},
                {"period_index": 2, "date": "2032-06-30", "cash_keur": 75.0, "dsra_balance_keur": 400.0,
                 "net_fixed_assets_keur": 4600.0, "share_capital_keur": 500.0, "shl_balance_keur": 1425.0,
                 "senior_balance_keur": 2350.0, "retained_earnings_keur": 800.0,
                 "total_assets_keur": None, "total_liabilities_equity_keur": None, "balance_check_keur": 0.0},
            ]},
            "pf_cash_waterfall": {"periods": [
                {"period_index": 0, "date": "2030-07-01", "revenue_cash_keur": 0.0, "opex_cash_keur": 0.0,
                 "ebitda_cash_keur": 0.0, "cash_tax_keur": 0.0, "fcf_banks_keur": 0.0, "senior_total_ds_keur": 0.0,
                 "dsra_funding_keur": 0.0, "dsra_release_keur": 0.0, "fcf_junior_keur": 0.0,
                 "fcf_for_distribution_keur": 0.0, "net_dividends_keur": 0.0},
                {"period_index": 1, "date": "2031-12-31", "revenue_cash_keur": 1000.0, "opex_cash_keur": 100.0,
                 "ebitda_cash_keur": 900.0, "cash_tax_keur": 50.0, "fcf_banks_keur": 850.0, "senior_total_ds_keur": 420.0,
                 "dsra_funding_keur": 0.0, "dsra_release_keur": 0.0, "fcf_junior_keur": 430.0,
                 "fcf_for_distribution_keur": 430.0, "net_dividends_keur": 300.0},
                {"period_index": 2, "date": "2032-06-30", "revenue_cash_keur": 1100.0, "opex_cash_keur": 110.0,
                 "ebitda_cash_keur": 990.0, "cash_tax_keur": 60.0, "fcf_banks_keur": 930.0, "senior_total_ds_keur": 455.0,
                 "dsra_funding_keur": 0.0, "dsra_release_keur": 0.0, "fcf_junior_keur": 475.0,
                 "fcf_for_distribution_keur": 475.0, "net_dividends_keur": 225.0},
            ]},
        },
        debt_schedule={"periods": [
            {"period": 0, "date": "2030-07-01", "is_operation": False, "senior_balance_keur": None,
             "senior_principal_keur": None, "senior_interest_keur": None, "senior_ds_keur": None, "dscr": None, "dsra_balance_keur": 0.0},
            {"period": 1, "date": "2031-12-31", "is_operation": True, "senior_balance_keur": 2700.0,
             "senior_principal_keur": 300.0, "senior_interest_keur": 120.0, "senior_ds_keur": 420.0, "dscr": 2.02, "dsra_balance_keur": 400.0},
            {"period": 2, "date": "2032-06-30", "is_operation": True, "senior_balance_keur": 2350.0,
             "senior_principal_keur": 350.0, "senior_interest_keur": 105.0, "senior_ds_keur": 455.0, "dscr": 2.04, "dsra_balance_keur": 400.0},
        ]},
        distribution_schedule={"periods": [
            {"period": 0, "date": "2030-07-01", "is_operation": False, "cf_after_reserves_keur": 0.0, "distribution_keur": 0.0, "dsra_balance_keur": 0.0},
            {"period": 1, "date": "2031-12-31", "is_operation": True, "cf_after_reserves_keur": 430.0, "distribution_keur": 300.0, "dsra_balance_keur": 400.0},
            {"period": 2, "date": "2032-06-30", "is_operation": True, "cf_after_reserves_keur": 475.0, "distribution_keur": 225.0, "dsra_balance_keur": 400.0},
        ]},
        sponsor_schedule={
            "periods": [
                {"period": 1, "date": "2030-01-01", "axis_kind": "CONSTRUCTION",
                 "share_capital_contribution_keur": 500.0, "share_premium_contribution_keur": 0.0,
                 "additional_equity_contribution_keur": 0.0, "shl_cash_contribution_keur": 1500.0,
                 "shl_cash_interest_receipt_keur": 0.0, "shl_pik_keur": 0.0, "shl_principal_receipt_keur": 0.0,
                 "legal_equity_distribution_keur": 0.0, "pure_equity_net_cashflow_keur": -500.0,
                 "total_sponsor_net_cashflow_keur": -2000.0},
                {"period": 1, "date": "2031-12-31", "axis_kind": "OPERATING",
                 "share_capital_contribution_keur": 0.0, "share_premium_contribution_keur": 0.0,
                 "additional_equity_contribution_keur": 0.0, "shl_cash_contribution_keur": 0.0,
                 "shl_cash_interest_receipt_keur": 130.0, "shl_pik_keur": 25.0, "shl_principal_receipt_keur": 0.0,
                 "legal_equity_distribution_keur": 300.0, "pure_equity_net_cashflow_keur": 300.0,
                 "total_sponsor_net_cashflow_keur": 430.0},
                {"period": 2, "date": "2032-06-30", "axis_kind": "OPERATING",
                 "share_capital_contribution_keur": 0.0, "share_premium_contribution_keur": 0.0,
                 "additional_equity_contribution_keur": 0.0, "shl_cash_contribution_keur": 0.0,
                 "shl_cash_interest_receipt_keur": 150.0, "shl_pik_keur": 0.0, "shl_principal_receipt_keur": 100.0,
                 "legal_equity_distribution_keur": 225.0, "pure_equity_net_cashflow_keur": 225.0,
                 "total_sponsor_net_cashflow_keur": 475.0},
            ],
            "loan_balance_periods": [
                {"date": "2030-07-01", "axis_kind": "CONSTRUCTION", "shl_opening_keur": 0.0, "shl_draw_keur": 1500.0, "shl_pik_keur": 0.0, "shl_principal_keur": 0.0, "shl_closing_keur": 1500.0},
                {"date": "2031-12-31", "axis_kind": "OPERATING", "shl_opening_keur": 1500.0, "shl_draw_keur": 0.0, "shl_pik_keur": 25.0, "shl_principal_keur": 0.0, "shl_closing_keur": 1525.0},
                {"date": "2032-06-30", "axis_kind": "OPERATING", "shl_opening_keur": 1525.0, "shl_draw_keur": 0.0, "shl_pik_keur": 0.0, "shl_principal_keur": 100.0, "shl_closing_keur": 1425.0},
            ],
            "summary": {"total_sponsor_xirr": 0.14, "total_sponsor_moic": 2.1},
        },
        runtime_summary={"project_irr": 0.08, "equity_irr": 0.12},
    )
    ws = SimpleNamespace(
        last_runtime_composite_hash="hash-1",
        last_runtime_identity={"engine_version": "clean", "scenario_name": "Base"},
        last_runtime_scenario_id=None,
        last_integrity_evidence={
            "senior_debt": {"periods": [
                {"period_index": 1, "opening": 3000.0, "closing": 2700.0, "principal_keur": 300.0, "interest_keur": 120.0},
                {"period_index": 2, "opening": 2700.0, "closing": 2350.0, "principal_keur": 350.0, "interest_keur": 105.0},
            ]}
        },
        dirty=False,
    )
    fresh = SimpleNamespace(state=SimpleNamespace(value="CURRENT"))
    return rr, ws, fresh


def test_finco55_cashflow_senior_opening_and_equity_shl_rollforward():
    rr, ws, fresh = _synthetic_workspace_run()
    out = build_output_workspace(runtime_result=rr, workspace=ws, freshness=fresh, last_run_scenario="Base", integrity_report=None)

    # 1. Cash Flow PF waterfall expanded with Senior Int/Prin, SHL cash service, Closing Cash, Non-Cash PIK memo & Sponsor Net CF memo
    cf = next(s for s in out["statements"] if s["id"] == "cash_flow")
    cf_by_key = {r["key"]: [c["v"] for c in r["cells"]] for r in cf["rows"]}
    for orig_key in ("revenue_cash_keur", "opex_cash_keur", "ebitda_cash_keur", "cash_tax_keur",
                     "fcf_banks_keur", "senior_total_ds_keur", "dsra_funding_keur", "dsra_release_keur",
                     "fcf_junior_keur", "fcf_for_distribution_keur", "net_dividends_keur"):
        assert orig_key in cf_by_key
    assert cf_by_key["senior_interest_keur"] == [None, 120.0, 105.0]
    assert cf_by_key["senior_principal_keur"] == [None, 300.0, 350.0]
    assert cf_by_key["shl_cash_interest_keur"] == [None, 130.0, 150.0]
    assert cf_by_key["shl_principal_keur"] == [None, 0.0, 100.0]
    assert cf_by_key["shl_total_cash_service_keur"] == [None, 130.0, 250.0]
    assert cf_by_key["closing_cash_keur"] == [0.0, 50.0, 75.0]
    # Non-cash PIK is memo only and FC 2030-01-01 must NOT be shifted onto 2030-07-01
    assert cf_by_key["shl_pik_memo_keur"] == [None, 25.0, 0.0]
    assert cf_by_key["sponsor_net_cashflow_memo_keur"] == [None, 430.0, 475.0]

    # 2. Senior opening balance resolved cleanly from sealed evidence / contiguous closing
    op_debt = out["debt"]["facilities"][0]["operating"]
    d_rows = {r["key"]: [c["v"] for c in r["cells"]] for r in op_debt["rows"]}
    assert d_rows["opening"] == [None, 3000.0, 2700.0]
    assert d_rows["closing"] == [None, 2700.0, 2350.0]

    # 3. Upgraded Equity & SHL schedule preserves distribution rows + adds full SHL roll-forward & cash interest separation
    eq_shl = out["returns"]["equity_shl"]
    dates = [c["date"] for c in eq_shl["columns"]]
    assert dates[0] == "2030-01-01" and "2031-12-31" in dates and "2032-06-30" in dates
    e_rows = {r["key"]: [c["v"] for c in r["cells"]] for r in eq_shl["rows"]}
    # SHL roll-forward: opening + draw + pik - principal == closing (cash interest NEVER deducted from principal)
    i_2031 = dates.index("2031-12-31")
    i_2032 = dates.index("2032-06-30")
    assert e_rows["shl_opening_keur"][i_2031] == pytest.approx(1500.0)
    assert e_rows["shl_pik_keur"][i_2031] == pytest.approx(25.0)
    assert e_rows["shl_closing_keur"][i_2031] == pytest.approx(1525.0)
    assert e_rows["shl_opening_keur"][i_2032] == pytest.approx(1525.0)
    assert e_rows["shl_principal_keur"][i_2032] == pytest.approx(100.0)
    assert e_rows["shl_cash_interest_receipt_keur"][i_2032] == pytest.approx(150.0)
    assert e_rows["shl_closing_keur"][i_2032] == pytest.approx(1425.0)
    # SHL draw + roll-forward algebra holds across all operating & construction rows with zero cash-interest deduction
    for idx_col in range(len(dates)):
        op = e_rows["shl_opening_keur"][idx_col]
        dr = e_rows["shl_draw_keur"][idx_col]
        pk = e_rows["shl_pik_keur"][idx_col]
        pr = e_rows["shl_principal_keur"][idx_col]
        cl = e_rows["shl_closing_keur"][idx_col]
        if None not in (op, dr, pk, pr, cl):
            assert (op + dr + pk - pr) == pytest.approx(cl, abs=1e-6)


def test_finco55_senior_opening_post_maturity_gap_and_older_run_compatibility():
    from app.v2.output_workspace_projection import _debt_section
    # Post-maturity period with missing closing balance must NEVER force post-maturity 0 opening
    debt_sched = {"periods": [
        {"period": 1, "date": "2031-12-31", "is_operation": True, "senior_balance_keur": 500.0, "senior_principal_keur": 200.0, "senior_interest_keur": 20.0, "senior_ds_keur": 220.0},
        {"period": 2, "date": "2032-06-30", "is_operation": True, "senior_balance_keur": None, "senior_principal_keur": None, "senior_interest_keur": None, "senior_ds_keur": None},
        {"period": 3, "date": "2032-12-31", "is_operation": True, "senior_balance_keur": None, "senior_principal_keur": None, "senior_interest_keur": None, "senior_ds_keur": None},
    ]}
    sect = _debt_section({}, debt_sched, None, None, None, integrity_evidence=None)
    assert sect["mode"] == "AGGREGATE_SENIOR"
    op_rows = {r["key"]: [c["v"] for c in r["cells"]] for r in sect["facilities"][0]["operating"]["rows"]}
    assert op_rows["opening"] == [None, 500.0, None]  # period 3 has missing period-2 closing -> remains None (not 0.0!)

    # Non-contiguous period jump (e.g. missing period 2 -> period 3) must NOT chain period 1 closing onto period 3
    non_contig = {"periods": [
        {"period": 1, "date": "2031-12-31", "is_operation": True, "senior_balance_keur": 500.0},
        {"period": 3, "date": "2032-12-31", "is_operation": True, "senior_balance_keur": 300.0},
    ]}
    sect2 = _debt_section({}, non_contig, None, None, None, integrity_evidence=None)
    op2 = {r["key"]: [c["v"] for c in r["cells"]] for r in sect2["facilities"][0]["operating"]["rows"]}
    assert op2["opening"] == [None, None]


def test_finco55_engine_outputs_unchanged_and_activation_flags_intact():
    from app.api.project_runner import run_project
    from app.workbook.runtime_projection import thaw_runtime_payload

    for ptype, exp_min, exp_avg, exp_shl in (
        ("Solar", 1.11, 1.29, 8424.507761057394),
        ("Wind", 1.26, 1.34, 11476.693595679637),
    ):
        rr = run_project(ptype, "Base")
        ds = thaw_runtime_payload(rr.get("debt_schedule") or {})
        ss = thaw_runtime_payload(rr.get("sponsor_schedule") or {})
        assert ds.get("summary", {}).get("actual_min_dscr") == pytest.approx(exp_min)
        assert ds.get("summary", {}).get("actual_avg_dscr") == pytest.approx(exp_avg)
        assert ss.get("summary", {}).get("total_shl_cash_contributed_keur") == pytest.approx(exp_shl)
