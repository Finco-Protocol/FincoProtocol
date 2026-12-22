"""Neutral matched-assumption projects, built only through the released HTTP editors (no engine or repository shortcuts).

Round synthetic figures; every economic assumption that could blur the arithmetic is set explicitly to zero:
OPEX escalation, tariff indexation, merchant, balancing, certificates, degradation and corporate income tax.
"""
from __future__ import annotations

import json
from datetime import date, timedelta

from tests.model_react_test_helpers import react_inputs_save_contract

APP = "/v2/model-react/"
JSON_HEADERS = {"Accept": "application/json"}
TECH = "project_setup.technical."
CONTROLS = {
    # technology: MW, MWh/yr entered as net, EUR/MWh, CAPEX kEUR, OPEX kEUR
    "wind": dict(mw=40, mwh=100_000, price=65, capex=50_000, opex=1_200),
    "solar": dict(mw=50, mwh=70_000, price=55, capex=35_000, opex=700),
}


def get(env, code, section, **params):
    r = env.client.get(APP + section, params={"project": code, **params}, headers=JSON_HEADERS)
    assert r.status_code == 200, r.text[:300]
    return r.json()


def save_cells(env, code, cells):
    save = react_inputs_save_contract(env.client, code)
    return env.client.post("/v2/workbook/grid/save", headers=JSON_HEADERS, json={
        "project": code, **{k: save[k] for k in ("csrf_token", "workbook_version", "content_hash", "scenario_id")},
        "cells": [{"field_id": k, "value": str(v)} for k, v in cells.items()]})


def save_one(env, code, field_id, value):
    save = get(env, code, "fields/project_setup")["save"]
    return env.client.post(save["url"], data={
        "field_id": field_id, "value": value, "project": code, "sheet_id": "project_setup",
        **{k: save[k] for k in ("csrf_token", "workbook_version", "content_hash")}}, follow_redirects=False)


def set_costs(env, code, *, capex, opex):
    """Whole amount on the first line of each sheet, zero on every other line, no escalation."""
    from app.persistence.projects_repository import get_project_by_code
    from app.persistence.capex_sub_lines import get_active_sub_lines_for_project as capex_lines
    from app.persistence.opex_sub_lines import get_active_sub_lines_for_project as opex_lines
    pid = get_project_by_code("decision-user", code).project_id
    edits = []
    for kind, rows, total in (("capex", capex_lines(pid), capex), ("opex", opex_lines(pid), opex)):
        assert rows
        for i, row in enumerate(rows):
            edits.append({"kind": kind, "sub_line_id": row.sub_line_id, "label": row.label,
                          "amount_keur": str(total if i == 0 else 0), "row_version": row.updated_at.isoformat()
                          if hasattr(row.updated_at, "isoformat") else row.updated_at,
                          **({"inflation_pct": "0"} if kind == "opex" else {})})
    for start in range(0, len(edits), 50):      # released limit: 50 lines per atomic Save
        tok = get(env, code, "costlines", sheet="capex")["save"]
        r = env.client.post("/v2/workbook/grid/cost-lines/save", headers={"HX-Request": "true"}, data={
            "project": code, **{k: tok[k] for k in ("csrf_token", "workbook_version", "content_hash")},
            "sheet": "capex", "payload": json.dumps(edits[start:start + 50])})
        assert r.status_code == 200, r.text[:500]


def set_flat_contract(env, code, technology, price):
    revenue = get(env, code, "revenue")
    window = revenue["contracts"]["operating_window"]
    stop = (date.fromisoformat(window["end"]) + timedelta(days=1)).isoformat()
    book = {"version": 2, "technology": technology, "indexation_basis": "OPERATING_YEAR", "streams": [{
        "id": "ppa", "type": "ppa", "volume_share": 1, "price_eur_mwh": price, "start_date": window["start"],
        "end_date": stop, "indexation_rate": 0, "settlement": "SAME_PERIOD", "source_ref": "synthetic control"}]}
    save = revenue["save"]
    r = env.client.post(save["url"], data={
        **{k: save[k] for k in ("csrf_token", "workbook_version", "content_hash")}, "project": code,
        "contracts_base_token": revenue["contracts"]["base_token"], "contracts": json.dumps(book)}, follow_redirects=False)
    assert r.status_code == 303 and "v2_err" not in r.headers["location"], r.headers


def set_sponsor_funding(env, code, *, shl, share_capital_keur=1000, share_premium_keur=500):
    equity = get(env, code, "financing/equity-shl")
    save = equity["save"]
    config = {
        "schema_version": "EQUITY_SHL_CONFIG_V1", "amount_unit": "kEUR", "rate_unit": "human_percent_v1",
        "sponsor_funding_mode": "SHARE_CAPITAL_THEN_SHL" if shl else "EQUITY_ONLY",
        "share_capital_keur": share_capital_keur, "share_premium_keur": share_premium_keur,
        "other_equity_before_shl_keur": 0, "sponsor_funding_timing_policy": "PRO_RATA_CONSTRUCTION",
        "shl": {"annual_coupon_pct": 6, "day_count_convention": "PERIOD_AXIS_ACTUAL_YEAR",
                "construction_pik_enabled": True, "construction_interest_method": "SIMPLE",
                "repayment_method": "CASH_SWEEP", "priority": "SUBORDINATED_AFTER_SENIOR",
                "timing_basis": "COD_RELATIVE", "principal_eligibility_start_period": None,
                "maturity_period_index": None} if shl else None}
    return env.client.post(save["url"], json={
        **{k: save[k] for k in ("csrf_token", "workbook_version", "content_hash", "base_token")},
        "project": code, "action": "save", "config": config,
        "scenario_id": equity["equity_shl"]["scope"]["scenario_id"]})


def create(env, technology, **over):
    """A saved, not yet run, control project entered as already-net hours with explicit zero degradation."""
    from app.persistence.projects_repository import get_project_by_code
    c = {**CONTROLS[technology], **over}
    opts = env.client.get(APP + "new-project/options").json()
    new = env.client.post(APP + "new-project/create", json={
        "request_id": opts["request_id"], "csrf_token": opts["csrf_token"], "name": f"Matched {technology}",
        "technology": technology, "country": "XC", "capacity_mw": c["mw"]})
    assert new.status_code == 200, new.text[:300]
    code = new.json()["project"]["code"]
    set_costs(env, code, capex=c["capex"], opex=c["opex"])
    cells = {
        TECH + "cod_date": c.get("cod", "2031-01-01"), TECH + "construction_months": 12, TECH + "horizon_years": 20,
        TECH + "p50_hours": repr(c["mwh"] / c["mw"]), TECH + "p90_10y_hours": repr(c["mwh"] / c["mw"] * .9),
        TECH + "annual_degradation_pct": c.get("degradation", "0"),
        "revenue.balancing.cost_eur_per_mwh": 0, "revenue.balancing.merchant_pct": 0,
        "tax.assumptions.cit_rate_pct": c.get("cit", 0),
        "debt.senior.gearing_pct": c.get("gearing", 60), "debt.senior.interest_rate_pct": 5,
        "debt.senior.target_dscr": 1.3, "debt.senior.tenor_years": 12,
    }
    r = save_cells(env, code, cells)
    assert r.status_code == 200, r.text[:500]
    r = save_one(env, code, TECH + "yield_loss_basis", c.get("basis", "NET_OF_PLANT_AND_GRID_AVAILABILITY"))
    assert r.status_code == 303 and "v2_err" not in r.headers["location"], r.headers
    set_flat_contract(env, code, technology, c["price"])
    if "shl" in c:
        r = set_sponsor_funding(env, code, shl=c["shl"])
        assert r.status_code == 200, r.text[:400]
    return get_project_by_code("decision-user", code)
