"""FINCO57 — XLSX export & statement projection consume persisted Run revenue evidence only."""
from __future__ import annotations

import io
import math
from types import SimpleNamespace

import pytest
from openpyxl import load_workbook

from app.workbook.revenue_run_evidence import enrich_pnl_revenue_breakdown
from tests.test_finco57_revenue_curves_http import (  # noqa: F401
    USER,
    _find_breakdown,
    _get,
    _history_entry,
    _points,
    _post,
    _project,
    _run,
    env,
)


def _xlsx_cells(content: bytes):
    wb = load_workbook(io.BytesIO(content), read_only=True, data_only=True)
    out = {}
    for ws in wb.worksheets:
        out[ws.title] = [list(r) for r in ws.iter_rows(values_only=True)]
    return out


def _section_rows(rows, title):
    for i, r in enumerate(rows):
        if r and r[0] == title:
            return i
    return None


def test_historical_xlsx_exports_persisted_breakdown_unchanged_after_edits(env):
    rec = _project("wind")
    g = _get(env, rec.project_code)
    rows = g["curves"]["rows"]
    req = [r["year"] for r in rows if r.get("merchant_required")]
    allyrs = [r["year"] for r in rows]
    assert _post(env, rec.project_code, {"target": "merchant", "action": "save",
                                          "points": _points(req, lambda y: 45.0)})[0].status_code == 200
    assert _post(env, rec.project_code, {"target": "co2", "action": "save", "co2_enabled": True,
                                          "co2_mode": "annual_schedule", "points": _points(allyrs, lambda y: 3.0)})[0].status_code == 200
    st, body = _run(env, rec.project_code)
    assert st == 200 and body["outcome"] == "COMMITTED"
    rb = _find_breakdown(_history_entry(rec, body["history_id"]))

    def _inst_export():
        runs_env = env.get("/v2/model-react/runs", params={"project": rec.project_code})
        assert runs_env.status_code == 200, runs_env.text[:300]
        exp_cfg = runs_env.json()["exports"]["last_run"]
        tokens = _get(env, rec.project_code)["save"]
        r = env.post(
            exp_cfg["url"],
            data={
                "project": rec.project_code,
                "content_hash": tokens["content_hash"],
                "workbook_version": tokens["workbook_version"],
                "csrf_token": exp_cfg["csrf_token"],
            },
        )
        assert r.status_code == 200, r.text[:300]
        return r.content

    def _hist_export():
        r = env.get("/v2/workbook/run-history/export", params={"project": rec.project_code, "history_id": body["history_id"]})
        assert r.status_code == 200, r.text[:300]
        return r.content

    inst_first = _inst_export()
    hist_first = _hist_export()
    # Edit the working copy afterwards: historical financials & Revenue sheet must stay immutable.
    assert _post(env, rec.project_code, {"target": "co2", "action": "clear"})[0].status_code == 200
    inst_second = _inst_export()
    hist_second = _hist_export()

    sheets_a, sheets_b = _xlsx_cells(inst_first), _xlsx_cells(inst_second)
    assert set(sheets_a) == set(sheets_b)
    rev_a, rev_b = sheets_a.get("Revenue"), sheets_b.get("Revenue")
    assert rev_a is not None and rev_b is not None
    idx = _section_rows(rev_a, "Persisted Run revenue breakdown by period")
    idx_b = _section_rows(rev_b, "Persisted Run revenue breakdown by period")
    assert idx is not None and idx == idx_b and rev_a[idx:] == rev_b[idx:], (
        "Persisted Revenue breakdown in Last Run XLSX mutated after draft edit"
    )
    sum_a = _section_rows(rev_a, "Persisted Run revenue decomposition summary")
    sum_b = _section_rows(rev_b, "Persisted Run revenue decomposition summary")
    assert sum_a is not None and rev_a[sum_a:idx] == rev_b[sum_b:idx_b]
    header = rev_a[idx + 1]
    col = header.index("CO2 revenue kEUR")
    vals = [r[col] for r in rev_a[idx + 2:] if r and isinstance(r[col], (int, float))]
    assert math.fsum(vals) == pytest.approx(rb["totals"]["co2_certificate_revenue_keur"], abs=1e-6)

    # Historical run export financial statements stay identical after working-copy edit
    # (banner rows 0-1 reflect CURRENT -> STALE transition; numeric tables below stay immutable).
    ha, hb = _xlsx_cells(hist_first), _xlsx_cells(hist_second)
    assert set(ha) == set(hb)
    stmt_sheets = ("Periods_Dates", "Sources_Uses", "Construction_Funding", "Debt_DSCR",
                   "Reserves", "Tax_Bridge", "P&L", "Cash Flow", "Balance Sheet")
    assert all(k in ha and ha[k][3:] == hb[k][3:] for k in stmt_sheets)

    # /v2/model-react/statements reflects the persisted Run decomposition on P&L
    st_resp = env.get("/v2/model-react/statements", params={"project": rec.project_code})
    assert st_resp.status_code == 200, st_resp.text[:300]
    pl = next(s for s in st_resp.json()["snapshot"]["sheets"] if s["id"] == "pl")
    row_ids = {r["id"] for r in pl["rows"]}
    assert {"rev_ppa_keur", "rev_merchant_keur", "rev_co2_keur", "rev_balancing_deduction_keur"} <= row_ids


def _cell(v, unit):
    return {"v": v, "unit": unit}


def _pnl(cols):
    return {"available": True, "columns": cols, "rows": [{"key": "revenue", "label": "Revenue", "unit": "keur",
                                                         "total": False, "cells": [_cell(1.0, "keur") for _ in cols]}],
            "sections": [], "annual": {"available": True, "columns": [{"label": "2031"}, {"label": "2032"}],
                                       "rows": [], "sections": []}}


def test_enrichment_without_persisted_breakdown_adds_nothing():
    cols = [{"index": 0, "date": "2031-06-30"}]
    rr = SimpleNamespace(runtime_summary={})
    assert enrich_pnl_revenue_breakdown(_pnl(cols), runtime_result=rr) == _pnl(cols)


def test_enrichment_sums_complete_years_only_and_keeps_stub_unavailable():
    cols = [{"index": i, "date": d} for i, d in enumerate(["2031-06-30", "2031-12-31", "2032-06-30", "2032-12-31"])]
    periods = [
        {"period_index": i, "is_operation": True, "ppa_revenue_keur": 10.0 + i, "gross_merchant_revenue_keur": 1.0,
         "co2_certificate_revenue_keur": 0.5, "balancing_cost_keur": 0.25, "generation_mwh": 100.0,
         "ppa_generation_mwh": 100.0, "merchant_generation_mwh": 0.0, "ppa_tariff_eur_mwh": 50.0,
         "market_price_eur_mwh": 40.0, "co2_eur_mwh": 5.0}
        for i in range(4)
    ]
    rb = {"schema": "finco-revenue-breakdown-v1", "periods": periods, "complete_calendar_years": [2032]}
    rr = SimpleNamespace(runtime_summary={"revenue_breakdown": rb})
    out = enrich_pnl_revenue_breakdown(_pnl(cols), runtime_result=rr)
    units = {r["unit"] for r in out["rows"]}
    assert units <= {"keur", "x"}  # statement unit contract preserved
    ann = {r["key"]: [c["v"] for c in r["cells"]] for r in out["annual"]["rows"]}
    assert ann["rev_ppa_keur"] == [None, pytest.approx(12.0 + 13.0)]  # 2031 stub never summed
    assert ann["rev_co2_keur"] == [None, pytest.approx(1.0)]
    assert ann["rev_balancing_deduction_keur"] == [None, pytest.approx(-0.5)]


def test_unit_repeat_regex_rejects_duplicate_units_but_allows_identical_negatives():
    from tests.model_react_rcux_product_acceptance import UNIT_REPEAT_RE

    # Positive controls: identical parenthesized negative financial cells are valid accounting output.
    for valid_text in (
        "Balancing deduction\t(376)\t(376)\t(376)",
        "Cash tax\t(1,250.5)\t(1,250.5)",
        "Period row\t(0)\t(0)",
    ):
        assert UNIT_REPEAT_RE.findall(valid_text) == [], valid_text

    # Negative controls: real duplicate unit labels must still fail.
    for bad_text in (
        "Installed capacity (MW) (MW)",
        "Revenue (kEUR) (kEUR)",
        "Merchant price (EUR/MWh) (EUR/MWh)",
        "Equity IRR (%) (%)",
        "Generation MWh MWh",
    ):
        assert UNIT_REPEAT_RE.findall(bad_text), bad_text
