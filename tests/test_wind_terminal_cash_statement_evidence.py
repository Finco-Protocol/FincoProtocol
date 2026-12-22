"""Public-workflow controls for the synthetic Wind terminal-cash qualification.

No expectation here approves a tax calendar, sponsor injection or lender use.
If an approved policy changes this fixture's outcome, replace its diagnostic
expectations with the verified policy and keep an independently unfunded case.
"""
import json
from datetime import date, timedelta
from io import BytesIO

import pytest
from openpyxl import load_workbook

from tests.model_mutation_csrf import post_valid_mutation
from tests.model_react_test_helpers import react_inputs_save_contract
from tests.test_model_financing_f2 import run
from tests.test_sc34_statements_drilldown import env, history  # noqa: F401


APP = "/v2/model-react/"
JSON_HEADERS = {"Accept": "application/json"}


def _get(client, project, section):
    r = client.get(APP + section, params={"project": project}, headers=JSON_HEADERS)
    assert r.status_code == 200, r.text[:300]
    return r.json()


def _prepare(env, *, cod, tax_rate, shl):
    client = env.client
    opts = client.get(APP + "new-project/options").json()
    new = client.post(APP + "new-project/create", json={
        "request_id": opts["request_id"], "csrf_token": opts["csrf_token"],
        "name": "Wind terminal cash control", "technology": "wind", "country": "XC",
        "capacity_mw": 60,
    })
    assert new.status_code == 200, new.text[:300]
    code = new.json()["project"]["code"]
    from app.persistence.projects_repository import get_project_by_code
    rec = get_project_by_code("decision-user", code)
    assert history(rec) == []

    fields = {
        "project_setup.technical.cod_date": cod,
        "project_setup.technical.construction_months": 17,
        "project_setup.technical.horizon_years": 20,
        "project_setup.technical.p50_hours": 3100,
        "project_setup.technical.p90_10y_hours": 2650,
        "debt.senior.gearing_pct": 60, "debt.senior.interest_rate_pct": 5.5,
        "debt.senior.target_dscr": 1.3, "debt.senior.tenor_years": 15,
        "tax.assumptions.cit_rate_pct": tax_rate,
    }
    save = react_inputs_save_contract(client, code)
    r = client.post("/v2/workbook/grid/save", headers=JSON_HEADERS, json={
        "project": code,
        **{k: save[k] for k in ("csrf_token", "workbook_version", "content_hash", "scenario_id")},
        "cells": [{"field_id": k, "value": str(v)} for k, v in fields.items()],
    })
    assert r.status_code == 200, r.text[:300]

    equity = _get(client, code, "financing/equity-shl")
    save = equity["save"]
    config = {
        "schema_version": "EQUITY_SHL_CONFIG_V1",
        "amount_unit": "kEUR", "rate_unit": "human_percent_v1",
        "sponsor_funding_mode": "SHARE_CAPITAL_THEN_SHL" if shl else "EQUITY_ONLY",
        "share_capital_keur": 1000, "share_premium_keur": 500,
        "other_equity_before_shl_keur": 0, "sponsor_funding_timing_policy": "PRO_RATA_CONSTRUCTION",
        "shl": {
            "annual_coupon_pct": 6, "day_count_convention": "PERIOD_AXIS_ACTUAL_YEAR",
            "construction_pik_enabled": True, "construction_interest_method": "SIMPLE",
            "repayment_method": "CASH_SWEEP", "priority": "SUBORDINATED_AFTER_SENIOR",
            "timing_basis": "COD_RELATIVE", "principal_eligibility_start_period": None,
            "maturity_period_index": None,
        } if shl else None,
    }
    r = client.post(save["url"], json={
        **{k: save[k] for k in ("csrf_token", "workbook_version", "content_hash", "base_token")},
        "project": code, "action": "save", "config": config,
        "scenario_id": equity["equity_shl"]["scope"]["scenario_id"],
    })
    assert r.status_code == 200, r.text[:300]
    revenue = _get(client, code, "revenue")
    contracts = revenue["contracts"]
    window = contracts["operating_window"]
    start = date.fromisoformat(window["start"])
    stop = date.fromisoformat(window["end"]) + timedelta(days=1)
    y5, y10 = (start.replace(year=start.year + n) for n in (5, 10))

    def leg(key, kind, share, price, first, last, **kwargs):
        return {"id": key, "type": kind, "volume_share": share, "price_eur_mwh": price,
                "start_date": first.isoformat(), "end_date": last.isoformat(), "indexation_rate": 0,
                "settlement": "SAME_PERIOD", "source_ref": "synthetic fixture", **kwargs}

    book = {"version": 2, "technology": "wind", "indexation_basis": "OPERATING_YEAR", "streams": [
        leg("ppa-a", "ppa", .7, 70, start, y5),
        leg("ppa-b", "ppa", .5, 78, y5, y10),
        leg("merchant", "merchant", None, 57, start, stop, capture_rate=1.0),
        leg("cfd", "cfd", .25, 65, y10, stop, reference_stream_id="merchant"),
    ]}
    save = revenue["save"]
    r = client.post(save["url"], data={
        **{k: save[k] for k in ("csrf_token", "workbook_version", "content_hash")},
        "project": code, "contracts_base_token": contracts["base_token"], "contracts": json.dumps(book),
    }, follow_redirects=False)
    assert r.status_code == 303, r.text[:300]
    assert history(rec) == []  # Save is not Run
    return rec


@pytest.mark.parametrize("cod,tax,shl,fails", [
    pytest.param("2032-07-14", 25, True, True, id="taxable-stub-with-shl"),
    pytest.param("2032-07-14", 25, False, True, id="taxable-stub-equity-only-sponsor"),
    pytest.param("2032-07-14", 0, True, False, id="zero-cit-stub-control"),
    pytest.param("2033-01-01", 25, True, False, id="january-cod-control"),
])
def test_wind_terminal_cash_is_not_hidden_by_nonnegative_balance(env, monkeypatch, cod, tax, shl, fails):
    from app.v2.grid_router import router as grid
    monkeypatch.setenv("FINCO_MODEL_REACT_V1", "1")
    env.client.app.include_router(grid, prefix="/v2")
    rec = _prepare(env, cod=cod, tax_rate=tax, shl=shl)
    ws, _ = run(env, rec)
    code = rec.project_code
    assert len(history(rec)) == 1
    entry = history(rec)[0]
    sheet = ws.last_financial_statements
    assert entry.financial_statements == sheet
    bs = sheet["balance_sheet"]["periods"]
    cash = sheet["pf_cash_waterfall"]["periods"]
    pnl = sheet["pnl"]["periods"]
    assert abs(bs[-2]["balance_check_keur"]) <= .01
    assert bs[-1]["date"] == cash[-1]["date"] == pnl[-1]["date"]
    assert (bs[-2]["net_cit_payable_keur"] + pnl[-1]["cit_accrual_keur"]
            - cash[-1]["cash_tax_keur"]) == pytest.approx(bs[-1]["net_cit_payable_keur"], abs=.03)
    assert bs[-1]["cash_keur"] >= 0  # Closing balance never proves absence of cash deficit.
    assert (cash[-1]["ebitda_cash_keur"] - cash[-1]["cash_tax_keur"]
            - cash[-1]["senior_cash_interest_keur"]) == pytest.approx(cash[-1]["post_senior_cash_keur"], abs=.02)
    if fails:
        assert bs[-1]["date"] == "2052-07-13"
        assert bs[-1]["balance_check_keur"] == pytest.approx(555.65, abs=.02)
        assert cash[-1]["post_senior_cash_keur"] == pytest.approx(-555.65, abs=.02)
        assert cash[-1]["cash_tax_keur"] == pytest.approx(850.31, abs=.02)
    else:
        assert bs[-1]["balance_check_keur"] == pytest.approx(0, abs=.01)
        assert cash[-1]["post_senior_cash_keur"] >= 0
        if tax == 0:
            assert cash[-1]["cash_tax_keur"] == 0

    expected = "FAIL" if fails else "PASS"
    current = _get(env.client, code, "statements")
    assert current["state"] == "CURRENT"  # input match, not a financial approval
    historic = env.client.get(APP + "analysis/run-statements", params={
        "project": code, "history_id": entry.history_id,
    })
    assert historic.status_code == 200, historic.text[:300]
    for integrity in (current["integrity"], historic.json()["statements"]["integrity"]):
        assert integrity["status"] == expected
        if fails:
            assert {f["reason"] for f in integrity["failures"]} == {
                "BALANCE_SHEET_IMBALANCE", "NEGATIVE_CASH_WITHOUT_FUNDING_SOURCE",
            }
            first = integrity["first_unfunded_cash"]
            assert first["period_end"] == "2052-07-13"
            assert first["amount_keur"] == pytest.approx(555.65, abs=.02)
        else:
            assert "first_unfunded_cash" not in integrity  # never shown as zero

    xlsx = post_valid_mutation(env.client, "/v2/workbook/export",
                               data={"project": code}, follow_redirects=False)
    assert xlsx.status_code == 200 and "spreadsheetml" in xlsx.headers["content-type"]
    wb = load_workbook(BytesIO(xlsx.content), read_only=True, data_only=True)
    try:
        senior_debt = list(wb["Senior Debt"].values)
        dscr_index, dscr_row = next((i, vals) for i, vals in enumerate(senior_debt) if vals[0] == "DSCR")
        dates = [p["date"] for p in ws.last_debt_schedule["periods"]]
        header = senior_debt[dscr_index - 5]
        assert list(header[1:1 + len(dates)]) == dates
        for period, val in zip(ws.last_debt_schedule["periods"], dscr_row[1:]):
            assert val == ("n/a" if period["dscr"] is None else period["dscr"])
        exec_rows = list(wb["Executive_Overview"].values)
        assert any(row[:2] == ("Run Integrity", expected) for row in exec_rows)
        for tab in ("P&L", "Cash Flow", "Balance Sheet", "Tax", "Tax_Bridge"):
            warning = wb[tab]["A5" if tab == "Tax_Bridge" else "C3"].value
            assert bool(warning and "Run Integrity FAIL" in warning) is fails
            if fails:
                assert "lender or investment decision" in warning
                assert "First unfunded cash: 555.65 kEUR on 2052-07-13" in warning
    finally:
        wb.close()

    historical_xlsx = env.client.get("/v2/workbook/run-history/export",
                                      params={"project": code, "history_id": entry.history_id})
    assert historical_xlsx.status_code == 200 and "spreadsheetml" in historical_xlsx.headers["content-type"]
    wb = load_workbook(BytesIO(historical_xlsx.content), read_only=True, data_only=True)
    try:
        for tab in ("P&L", "Cash Flow", "Balance Sheet", "Tax_Bridge"):
            warning = wb[tab]["A5"].value
            assert bool(warning and "Run Integrity FAIL" in warning) is fails
            if fails:
                assert "lender or investment decision" in warning
                assert "First unfunded cash: 555.65 kEUR on 2052-07-13" in warning
    finally:
        wb.close()
    assert history(rec)[0].financial_statements == sheet
