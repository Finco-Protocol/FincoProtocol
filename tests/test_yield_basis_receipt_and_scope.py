"""Yield basis: receipt with a net-valid absolute PPA, contradictory zero availability, and Solar/Wind-only outputs.

Everything goes through the released HTTP routes. Volumes are independent arithmetic: 50 MW x 1,500 h = 75,000 MWh.
"""
from __future__ import annotations

import json
from io import BytesIO

import pytest
from openpyxl import load_workbook

from tests import matched_operating_controls as M
from tests.bess_run_confirmation import post_storage_run, run_storage
from tests.model_mutation_csrf import post_valid_mutation
from tests.test_matched_operating_controls import _digest, _operating_rows, _react_workspace  # noqa: F401
from tests.test_model_financing_f2 import run
from tests.test_finco53_bess_creator_lifecycle import released  # noqa: F401
from tests.test_sc34_statements_drilldown import env, history  # noqa: F401

post_run = post_storage_run     # the plain Workbook Run request; nothing in it is Storage-specific
NET = "NET_OF_PLANT_AND_GRID_AVAILABILITY"
GROSS = "GROSS_BEFORE_AVAILABILITY"
CAP = "R04_GLOBAL_P50_CAP_EXCEEDED"
ZERO = "YIELD_BASIS_ZERO_AVAILABILITY_EMBEDDED"


def _message(response):
    from urllib.parse import unquote_plus
    return unquote_plus(response.headers.get("location", "")) + response.text


def _ok(response):
    assert response.status_code in (200, 303) and "v2_err" not in response.headers.get("location", ""), _message(response)[:400]


def _state(env, code):
    page = M.get(env, code, "fields/project_setup")
    return page["production_basis"], page["save"]["content_hash"]


def _refused(env, code, response, text):
    assert response.status_code >= 400 or "v2_err" in response.headers.get("location", "")
    assert text in _message(response), _message(response)[:400]


def _save_annual_ppa(env, code, technology, mwh, *, end="2032-01-01"):
    """One absolute annual contract from COD to ``end``; everything else is merchant at the same price."""
    revenue = M.get(env, code, "revenue")
    from datetime import date, timedelta
    window = revenue["contracts"]["operating_window"]
    stop = (date.fromisoformat(window["end"]) + timedelta(days=1)).isoformat()
    common = {"price_eur_mwh": 60, "indexation_rate": 0, "settlement": "SAME_PERIOD", "source_ref": "synthetic control"}
    book = {"version": 2, "technology": technology, "indexation_basis": "OPERATING_YEAR", "streams": [
        {"id": "ppa", "type": "ppa", "volume_share": None, "start_date": window["start"], "end_date": end or stop,
         "annual_quantity": {"mode": "ABSOLUTE_ANNUAL", "amount": str(mwh), "unit": "MWh"}, **common},
        {"id": "merchant", "type": "merchant", "volume_share": None, "start_date": window["start"], "end_date": stop,
         "capture_rate": 1, **common}]}
    save = revenue["save"]
    return env.client.post(save["url"], data={
        **{k: save[k] for k in ("csrf_token", "workbook_version", "content_hash")}, "project": code,
        "contracts_base_token": revenue["contracts"]["base_token"], "contracts": json.dumps(book)}, follow_redirects=False)


def _revenue_rows(env, code):
    response = post_valid_mutation(env.client, "/v2/workbook/export", data={"project": code}, follow_redirects=False)
    assert response.status_code == 200 and "spreadsheetml" in response.headers["content-type"], response.text[:300]
    return _factor_rows(load_workbook(BytesIO(response.content), read_only=True, data_only=True))


def _factor_rows(workbook):
    names = ("P50 operating hours", "Plant availability", "Grid availability", "Annual degradation")
    found = {}
    for sheet in workbook:
        for row in sheet.iter_rows(values_only=True):
            if row and row[0] in names and len(row) > 3:
                found.setdefault(row[0], tuple(row[1:4]))
    return found


# ---- 1. receipt under a contract that is valid only for the saved net yield -------------------------------------------

@pytest.mark.parametrize("technology", ["solar", "wind"])
@pytest.mark.parametrize("end", ["2032-01-01", None], ids=["one-year", "full-life"])
def test_net_valid_annual_ppa_keeps_the_receipt_on_save_run_and_export(env, technology, end):
    megawatts = {"solar": 50, "wind": 25}[technology]
    rec = M.create(env, technology, mw=megawatts, mwh=75_000, price=60, capex=35_000, opex=700, basis=NET, shl=True)
    code = rec.project_code
    _ok(_save_annual_ppa(env, code, technology, 75_000, end=end))
    basis, _ = _state(env, code)
    assert basis is not None, "a valid saved basis must stay visible"
    assert basis["gross_mwh"] == basis["after_availability_mwh"] == 75_000
    assert basis["plant_assumption"] == basis["grid_assumption"] == pytest.approx(.99)
    assert basis["plant_embedded"] and basis["grid_embedded"] and not basis["plant_explicit"]
    assert basis["plant_availability"] == basis["grid_availability"] == 1 and basis["degradation_annual"] == 0
    assert history(rec) == [], "Save is not a Run"

    # The physical P90 shortfall refusal is separate from the P50 cap and stays: 67,500 MWh cannot deliver 75,000 MWh.
    short = post_run(env, code)
    assert "R04_PHYSICAL_SHORTFALL_NO_SETTLEMENT_CONTRACT" in short.text and history(rec) == []
    _ok(M.save_one(env, code, M.TECH + "p90_10y_hours", str(75_000 / megawatts)))

    ws, _ = run(env, rec)
    assert M.get(env, code, "overview")["production_basis"] == basis
    rows = _operating_rows(ws)
    assert sum(row["revenues_keur"] for when, _, row, _ in rows if when.year == 2031) == pytest.approx(4_500, abs=.02)
    sheet = _revenue_rows(env, code)
    assert sheet["Plant availability"][0] == sheet["Grid availability"][0] == 1
    assert "Already included" in sheet["Plant availability"][2]
    assert sheet["Annual degradation"][0] == 0

    # The cap still protects the actual proposed state: gross hours only support 73,507.5 MWh.
    before = _state(env, code)
    frozen = [_digest(e) for e in history(rec)]
    _refused(env, code, M.save_one(env, code, M.TECH + "yield_loss_basis", GROSS), CAP)
    batch = M.save_cells(env, code, {M.TECH + "yield_loss_basis": GROSS})
    assert batch.status_code >= 400 and CAP in batch.text
    _refused(env, code, _save_annual_ppa(env, code, technology, 75_000.01, end=end), CAP)
    assert _state(env, code) == before and [_digest(e) for e in history(rec)] == frozen


@pytest.mark.parametrize("basis, factor", [("NET_OF_PLANT_AVAILABILITY", .99), ("NET_OF_GRID_AVAILABILITY", .99), (GROSS, .9801)])
def test_partly_net_and_gross_receipts_at_their_own_cap(env, basis, factor):
    code = M.create(env, "solar", mwh=75_000, basis=basis, shl=True).project_code
    cap = 75_000 * factor
    _ok(_save_annual_ppa(env, code, "solar", round(cap, 3)))
    shown, _ = _state(env, code)
    assert shown["loss_basis"] == basis and shown["after_availability_mwh"] == pytest.approx(cap, abs=1e-6)
    _refused(env, code, _save_annual_ppa(env, code, "solar", round(cap, 3) + 1), CAP)


def test_default_degradation_allows_the_first_year_only(env):
    code = M.create(env, "solar", mwh=75_000, basis=NET, degradation="", shl=True).project_code
    _ok(_save_annual_ppa(env, code, "solar", 75_000))
    basis, _ = _state(env, code)
    assert basis["degradation_annual"] == pytest.approx(.004) and basis["degradation_explicit"] is False
    _refused(env, code, _save_annual_ppa(env, code, "solar", 75_000, end="2033-01-01"), CAP)
    _ok(M.save_one(env, code, M.TECH + "annual_degradation_pct", "0"))
    _ok(_save_annual_ppa(env, code, "solar", 75_000, end="2033-01-01"))
    before = _state(env, code)
    assert before[0]["degradation_explicit"] is True
    _refused(env, code, M.save_one(env, code, M.TECH + "annual_degradation_pct", ""), CAP)
    assert _state(env, code) == before


# ---- 2. a zero availability cannot already be contained in a positive yield ---------------------------------------------

@pytest.mark.parametrize("factor, basis", [("plant", "NET_OF_PLANT_AVAILABILITY"), ("plant", NET),
                                           ("grid", "NET_OF_GRID_AVAILABILITY"), ("grid", NET)])
def test_embedded_zero_availability_is_refused_in_every_order(env, factor, basis):
    code = M.create(env, "solar", basis=GROSS, shl=True).project_code
    field, choice = f"{M.TECH}{factor}_availability_pct", M.TECH + "yield_loss_basis"
    start = _state(env, code)

    # Gross: an actual 0 % availability is valid and means no energy.
    _ok(M.save_one(env, code, field, "0"))
    zero = _state(env, code)
    assert zero[0][f"{factor}_availability"] == zero[0]["after_availability_mwh"] == 0
    assert zero[0][f"{factor}_explicit"] is True and zero[1] != start[1]
    _refused(env, code, M.save_one(env, code, choice, basis), ZERO)
    batch = M.save_cells(env, code, {choice: basis, M.TECH + "annual_degradation_pct": "1"})
    assert batch.status_code >= 400 and ZERO in batch.text
    assert _state(env, code) == zero, "a refused batch saves nothing"

    # Correcting both together is one valid change; then 0 is refused from the other side.
    fixed = M.save_cells(env, code, {field: "98", choice: basis})
    assert fixed.status_code == 200, fixed.text[:300]
    net = _state(env, code)
    assert net[0][f"{factor}_assumption"] == pytest.approx(.98) and net[0][f"{factor}_availability"] == 1
    _refused(env, code, M.save_one(env, code, field, "0"), ZERO)
    batch = M.save_cells(env, code, {field: "0"})
    assert batch.status_code >= 400 and ZERO in batch.text
    assert _state(env, code) == net

    # Clearing the entry returns to the template; back on gross the state is exactly the first one.
    _ok(M.save_one(env, code, field, ""))
    _ok(M.save_one(env, code, choice, GROSS))
    assert _state(env, code) == start


def test_zero_in_the_factor_that_is_not_embedded_is_still_applied(env):
    code = M.create(env, "solar", basis="NET_OF_PLANT_AVAILABILITY", shl=True).project_code
    _ok(M.save_one(env, code, M.TECH + "grid_availability_pct", "0"))
    basis, _ = _state(env, code)
    assert basis["plant_embedded"] and not basis["grid_embedded"] and basis["after_availability_mwh"] == 0


def _save_all(env, rec, cells):
    import uuid
    from types import SimpleNamespace
    from app.persistence.workspace_repository import get_workspace_state
    from app.workbook.financing_csrf import issue_token
    from app.workbook.registry import WORKBOOK
    from app.workbook.workbook_identity import assemble_consistent_for_get
    request = SimpleNamespace(cookies=dict(env.client.cookies.items()), state=SimpleNamespace())
    return env.client.post("/v2/workbook/save-all", json={
        "project": rec.project_code, "csrf_token": issue_token(request, rec.project_code, purpose="model-save-all-v1"),
        "workbook_version": WORKBOOK.version, "request_id": "req-" + uuid.uuid4().hex[:16],
        "content_hash": assemble_consistent_for_get("decision-user", rec.project_id, WORKBOOK.version).composite_hash,
        "scenario_id": get_workspace_state("decision-user", rec.project_id).active_scenario_id,
        "cells": [{"field_id": k, "value": v} for k, v in cells.items()]})


def _draft(rec):
    from app.persistence.workspace_repository import get_workspace_state
    return dict(get_workspace_state("decision-user", rec.project_id).draft_snapshot)


def _store(rec, **values):
    """Put values straight into storage: a draft written before the current checks existed."""
    from app.persistence import db
    with db.get_cursor() as cur:
        cur.execute("UPDATE workspace_states SET draft_snapshot_json=? WHERE project_id=?",
                    (json.dumps({**_draft(rec), **values}), rec.project_id))


@pytest.mark.parametrize("stored", [{}, {"total_capex_keur": "-5"}], ids=["readable-draft", "unreadable-draft"])
def test_save_all_refuses_the_contradiction_and_writes_nothing(env, stored):
    rec = env.create("solar")
    _store(rec, **stored)
    before = _draft(rec)
    cells = {M.TECH + "yield_loss_basis": NET, M.TECH + "plant_availability_pct": "0"}
    response = _save_all(env, rec, cells)
    assert response.status_code == 422 and ZERO in response.text, response.text[:300]
    assert _draft(rec) == before
    response = _save_all(env, rec, {**cells, M.TECH + "plant_availability_pct": "98"})
    assert response.status_code == 200, response.text[:300]
    assert _draft(rec)["yield_loss_basis"] == NET


def test_stored_contradiction_names_both_fields_and_is_repaired_one_at_a_time(env):
    from app.workbook.draft_recovery import diagnose_draft
    rec = env.create("solar")
    _store(rec, yield_loss_basis=NET, plant_availability_pct="0", grid_availability_pct="0")
    fields = [M.TECH + "plant_availability_pct", M.TECH + "grid_availability_pct"]
    recovery = diagnose_draft(_draft(rec))
    assert [(i.field_id, i.repairable, i.stored_value) for i in recovery.issues] == [(f, True, "0") for f in fields]
    for field, value in zip(fields, ("98", "")):
        response = _save_all(env, rec, {field: value})
        assert response.status_code == 200, response.text[:300]
    assert diagnose_draft(_draft(rec)) is None


def test_run_refuses_a_stored_contradiction_and_keeps_history(env):
    """A draft that reached storage by another route is refused by the input adapter, not read as a valid net yield."""
    from app.input_adapter import SnapshotInputError, build_projectinputs_from_snapshot
    from app.persistence.workspace_repository import get_workspace_state
    rec = M.create(env, "wind", shl=True)
    run(env, rec)
    frozen = _digest(history(rec)[0])
    draft = dict(get_workspace_state("decision-user", rec.project_id).draft_snapshot)
    with pytest.raises(SnapshotInputError, match=ZERO):
        build_projectinputs_from_snapshot({**draft, "plant_availability_pct": "0"})
    _refused(env, rec.project_code, M.save_one(env, rec.project_code, M.TECH + "plant_availability_pct", "0"), ZERO)
    assert [_digest(e) for e in history(rec)] == [frozen]


@pytest.mark.parametrize("entered, expected", [("0", 0.0), ("", None), ("0.35", .0035)])
def test_wind_context_separates_entered_zero_from_no_assumption(env, entered, expected):
    from app.input_adapter import build_projectinputs_from_snapshot
    from app.persistence.workspace_repository import get_workspace_state
    from app.ui.project_context import build_project_context_for_record
    rec = M.create(env, "wind", degradation=entered, basis=GROSS, shl=True)
    _ok(M.save_one(env, rec.project_code, M.TECH + "plant_availability_pct", "0"))
    draft = dict(get_workspace_state("decision-user", rec.project_id).draft_snapshot)
    context = build_project_context_for_record(
        project_code=rec.project_code, project_name=rec.project_name, project_type=rec.project_type,
        project_origin=rec.project_origin, template_source=rec.template_source, baseline_snapshot=draft,
        current_snapshot=draft, effective_project_inputs=build_projectinputs_from_snapshot(draft))
    assert context.pv_degradation == (None if expected is None else pytest.approx(expected))
    assert context.plant_availability == 0
    assert next(i["value"] for i in context.revenue_items if i["code"] == "plant_availability") == 0

    from jinja2 import Environment, FileSystemLoader
    html = Environment(loader=FileSystemLoader("app/templates")).get_template("partials/sheet_production.html").render(
        project_ctx=context)
    shown = " ".join(html.split())
    assert 'Plant Availability</span> <span class="metric-value">0%' in shown
    assert ("0% (wind)" if entered == "" else f"{entered}%/yr") in shown
    assert "(solar)" not in shown


def test_inputs_view_says_when_a_factor_is_already_in_the_yield():
    from dataclasses import replace
    from jinja2 import Environment, FileSystemLoader
    from app.ui.project_context import _CONTEXTS
    view = Environment(loader=FileSystemLoader("app/templates")).get_template("partials/inputs_section.html")
    solar = replace(_CONTEXTS["generic_solar_reference"], plant_availability=1.0, grid_availability=.985,
                    pv_degradation=0.0, yield_loss_basis="NET_OF_PLANT_AVAILABILITY")
    html = view.render(project_ctx=solar)
    assert html.count("data-driver-status=\"In yield\"") == 1 and "98.5%" in html and "0%/yr" in html
    other = replace(solar, technology="EV Charging", yield_loss_basis=None)
    html = view.render(project_ctx=other)
    assert "In yield" not in html and "0%/yr" not in html, "other technologies keep their wording"


# ---- 3. outputs of other technologies ----------------------------------------------------------------------------------

@pytest.mark.parametrize("kind", ["solar", "wind", "data_center", "ev_charging"])
def test_exported_production_rows_by_technology(env, kind):
    rec = env.create(kind)
    run(env, rec)
    rows = _revenue_rows(env, rec.project_code)
    if kind in ("solar", "wind"):
        assert rows["Annual degradation"][1] == "input assumption"
        assert rows["Plant availability"][1:] == ("input assumption", "Applied to the entered yield.")
        return
    assert "Annual degradation" not in rows
    assert not any("yield" in str(cell).lower() for row in rows.values() for cell in row)
    if kind == "ev_charging":
        assert rows["Plant availability"][1:] == ("template assumption", "Read-only project context.")


def test_storage_export_has_no_renewable_production_rows(released):
    from tests.test_finco53_bess_creator_lifecycle import _projection, _save
    from tests.test_finco53a_bess_export import _project as storage_project
    rec = storage_project(released, "Scope control")
    projection = _projection(released, rec)
    assert _save(released, rec, projection["contract"], projection).status_code == 303
    run_storage(released, rec)
    assert _revenue_rows(released, rec.project_code) == {}


@pytest.mark.parametrize("kind", ["Solar", "Wind", "Data Center", "EV Charging", "Storage"])
def test_scenario_comparison_lists_the_yield_inputs_for_solar_and_wind_only(monkeypatch, kind):
    from types import SimpleNamespace
    from app.persistence import repository
    from app.persistence.exports_repository import diff_scenario_inputs
    base = {"project_type": kind, "p50_hours": "1500", "annual_degradation_pct": "", "plant_availability_pct": 0}
    other = {**base, "annual_degradation_pct": "0"}
    saved = {"a": SimpleNamespace(snapshot=base), "b": SimpleNamespace(snapshot=other)}
    monkeypatch.setattr(repository, "get_scenario", lambda sid, _user: saved[sid])
    rows = {r["field"]: r for r in diff_scenario_inputs("u", "a", "b")["rows"]}
    added = {"Yield already includes", "Plant Availability (%)", "Grid Availability (%)", "Annual Degradation (%)"}
    if kind not in ("Solar", "Wind"):
        assert not added & set(rows)
        assert "P50 Hours" in rows, "the rows that existed before stay as they were"
        return
    assert added <= set(rows)
    assert (rows["Annual Degradation (%)"]["base_val"], rows["Annual Degradation (%)"]["other_val"]) == ("—", "0")
    assert rows["Annual Degradation (%)"]["changed"] is True
    assert rows["Plant Availability (%)"]["base_val"] == 0
