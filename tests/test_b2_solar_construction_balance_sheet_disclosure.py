"""B2 / F-04: construction balance-sheet columns are disclosed as unverified, never hidden or substituted.

Public synthetic evidence only.  A Solar project with a mid-year construction start (financial close
2029-07-01, COD 2030-07-01, 12 months, semi-annual) publishes two staged construction balance-sheet
columns (P0 dated 2030-01-01, P1 dated 2030-07-01) whose equity roll-forward is not posted, so the
Run persists no total assets / liabilities + equity / balance check for them.  The committed Run's
balance-sheet identity (QM-ACC-001 source check) still passes on every complete column.

The presentation must:
* name the periods without a persisted balance check instead of claiming "all persisted periods";
* never compare a missing check with the tolerance or count it as balanced;
* keep an annual stock equal to the year's closing (last) period, never an earlier period's balance.
No posted value, engine formula, tolerance or model check is changed.
"""
from __future__ import annotations

from dataclasses import replace

import pytest


def _table(cells, dates):
    return {"columns": [{"index": i, "date": d} for i, d in enumerate(dates)],
            "rows": [{"key": "balance_check_keur", "cells": [{"v": v} for v in cells]}]}


def test_reconciliation_label_names_periods_without_a_persisted_balance_check():
    from app.v2.output_workspace_projection import _balance_check

    out = _balance_check(_table([None, None, 0.0, 1e-9], ["2030-01-01", "2030-07-01", "2030-12-31", "2031-06-30"]))
    assert out["state"] == "OK"                       # complete columns balance; no verdict is invented
    assert out["periods"] == 2 and out["total_periods"] == 4
    assert out["unavailable_periods"] == ["P0 · 2030-01-01", "P1 · 2030-07-01"]
    assert "in all" not in out["label"]
    assert "P0 · 2030-01-01, P1 · 2030-07-01" in out["label"] and "not verified" in out["label"]


def test_reconciliation_break_names_failing_periods_and_keeps_full_coverage_wording():
    from app.v2.output_workspace_projection import _balance_check

    full = _balance_check(_table([0.0, 0.0], ["2030-12-31", "2031-06-30"]))
    assert full["state"] == "OK" and full["unavailable_periods"] == [] and "in all 2 persisted periods" in full["label"]
    broken = _balance_check(_table([None, 0.0, 5.0], ["2030-07-01", "2030-12-31", "2031-06-30"]))
    assert broken["state"] == "BREAK" and broken["break_periods"] == ["P2 · 2031-06-30"]
    assert "P2 · 2031-06-30" in broken["label"] and "P0 · 2030-07-01" in broken["label"]
    none = _balance_check(_table([None, None], ["2030-01-01", "2030-07-01"]))
    assert none["state"] == "UNAVAILABLE" and none["unavailable_periods"] == ["P0 · 2030-01-01", "P1 · 2030-07-01"]


def test_balance_check_row_title_discloses_unchecked_periods():
    from app.workbook.runtime_projection import annotate_balance_check_row

    row = annotate_balance_check_row([{"key": "balance_check_keur", "values": [None, None, 0.0]}])[0]
    assert row["balance_check_ok"] is True
    assert "1 of 3 periods checked" in row["status_title"] and "2 period(s) have no persisted balance check" in row["status_title"]
    full = annotate_balance_check_row([{"key": "balance_check_keur", "values": [0.0, 0.0]}])[0]
    assert full["status_title"] == "Balanced within ±1 kEUR"


def test_annual_stock_is_the_year_end_period_and_missing_year_end_stays_missing():
    from app.workbook.runtime_projection import aggregate_to_annual

    rows = [{"key": "total_assets_keur", "label": "Total Assets", "is_stock": True, "values": [100.0, None, 90.0, 80.0]}]
    annual, years = aggregate_to_annual(rows, ["2030-06", "2030-12", "2031-06", "2031-12"])
    assert years == ["2030", "2031"]
    # 2030's closing period is missing: the mid-year balance is NOT relabelled as the year-end balance.
    assert annual[0]["values"] == [None, 80.0]


@pytest.fixture
def committed_mid_year_solar(tmp_path, monkeypatch):
    from app.input_adapter import build_projectinputs_from_snapshot
    from app.persistence.workspace_repository import get_workspace_state
    from app.services import on08_shl_index_authority as on08
    from tests import rc7_helpers as h

    h.init_db(tmp_path, monkeypatch, "b2_solar.db")
    pr, uid, snap, _, sc = h.create_project("solar")
    snap = dict(snap, cod_date="2030-07-01", construction_months="12")
    pi = build_projectinputs_from_snapshot(snap)
    # Same geometry-derived SHL indices the ON-08 authority applies on the production Run path.
    maturity, eligibility = on08.geometry_indices(
        construction_months=pi.info.construction_months, horizon_years=pi.info.horizon_years,
        senior_tenor_years=pi.financing.senior_tenor_years, period_frequency=pi.info.period_frequency.value)
    pi = replace(pi, financing=replace(pi.financing, shl_maturity_period_index=maturity,
                                       shl_principal_eligibility_start_period=eligibility))
    assert str(pi.info.financial_close) == "2029-07-01" and str(pi.info.cod_date) == "2030-07-01"
    h.commit_run(pr, uid, pi, sc, "solar")
    return get_workspace_state(uid, pr.project_id)


def test_mid_year_solar_run_balances_including_posted_construction_columns(committed_mid_year_solar):
    from app.run_integrity import run_integrity_checks
    from app.v2.output_workspace_projection import _balance_check
    from app.v2.statement_presentation import statements_from_run
    from app.workbook.runtime_projection import build_runtime_projection_bundle
    from app.workbook.service import WorkbookService

    ws = committed_mid_year_solar
    report = run_integrity_checks(ws.last_integrity_evidence)
    balance = next(c for c in report.checks if c.check_id == "BALANCE_SHEET_BALANCES")
    assert balance.status.value == "PASS", (balance.reason_code, balance.max_abs_deviation)

    bs = ws.last_financial_statements["balance_sheet"]["periods"]
    head = [(p["period_index"], p["date"], p["is_construction"]) for p in bs[:3]]
    assert head == [(0, "2030-01-01", True), (1, "2030-07-01", True), (2, "2030-12-31", False)]
    for p in bs[:2]:   # D-6: staged construction columns post RE from recognised construction P&L and balance
        assert p["retained_earnings_keur"] is not None and p["balance_check_keur"] is not None
        assert abs(p["balance_check_keur"]) <= 1e-6
        assert p["total_assets_keur"] is not None and p["total_liabilities_equity_keur"] is not None
        assert abs(p["total_assets_keur"] - p["total_liabilities_equity_keur"]) <= 1e-6
        assert p["senior_balance_keur"] is not None and p["shl_balance_keur"] is not None
    assert all(p["balance_check_keur"] is not None for p in bs[2:])
    # COD continuity: the first operating column opens from the last construction column's retained earnings.
    pnl = {p["period"]: p for p in ws.last_financial_statements["pnl"]["periods"]}
    assert abs(sum(pnl[i]["net_income_keur"] for i in (0, 1)) - bs[1]["retained_earnings_keur"]) <= 0.02

    rr = WorkbookService.get_runtime_result(ws)
    fs = build_runtime_projection_bundle(rr, False).fs
    annual = {r["key"]: r["values"] for r in fs.bs_annual_rows}
    assert fs.bs_annual_labels[0] == "2030"
    # 2030 annual stock = closing balance of the 2030-12-31 column (never a sum of stocks).
    assert annual["total_assets_keur"][0] == bs[2]["total_assets_keur"]
    assert annual["balance_check_keur"][0] == bs[2]["balance_check_keur"]

    check = _balance_check(statements_from_run(rr, False)[1])
    assert check["state"] == "OK"
    assert check["unavailable_periods"] == []
    assert check["total_periods"] == len(bs) and check["periods"] == len(bs)
