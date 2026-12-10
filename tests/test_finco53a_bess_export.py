"""FINCO53A - canonical Last Run and historical Run XLSX export for standalone Storage.

The workbook is built ONLY from the committed Run (its persisted evidence and its own recorded battery contract): never from the current
draft. Technology, assumptions and the per-period operating audit are the Storage ones; no Wind / PPA / P50 / generation placeholders.
"""
from copy import deepcopy
from dataclasses import replace
from io import BytesIO
import json

import pytest

from tests.test_finco53_bess_creator_lifecycle import (  # noqa: F401  (fixtures + helpers)
    BASE, USER, _projection, _save, _shorten, released,
)
from tests.test_model_decision_workspace_v2 import env  # noqa: F401
from tests.bess_run_confirmation import run_storage as run  # FINCO53C: explicit cost/tax confirmation before a Storage Run

openpyxl = pytest.importorskip("openpyxl")


def _project(env, name="Export battery", capacity=10.0):
    options = env.client.get(f"{BASE}/options").json()
    created = env.client.post(f"{BASE}/create", json={
        "request_id": options["request_id"], "csrf_token": options["csrf_token"], "name": name, "technology": "storage",
        "country": "XC", "capacity_mw": capacity, "acknowledge_preview": True}).json()
    from app.persistence.projects_repository import get_project_by_code
    record = get_project_by_code(USER, created["project"]["code"])
    _shorten(env, record)
    return record


def _export(env, record):
    from tests.model_mutation_csrf import post_valid_mutation
    return post_valid_mutation(env.client, "/v2/workbook/export", data={"project": record.project_code})


def _book(response):
    assert response.status_code == 200, response.text[:300]
    assert "spreadsheetml" in response.headers["content-type"]
    return openpyxl.load_workbook(BytesIO(response.content), data_only=True)


def _cells(sheet):
    return [[c for c in row] for row in sheet.iter_rows(values_only=True)]


def _find(sheet, label):
    for row in sheet.iter_rows(values_only=True):
        if row and row[0] == label:
            return row
    return None


def _audit_table(sheet):
    rows = _cells(sheet)
    head = next(i for i, r in enumerate(rows) if r and r[0] == "Period")
    header, body = rows[head], []
    for r in rows[head + 1:]:
        if r[0] is None:
            break
        body.append(dict(zip(header, r)))
    return header, body


def test_closing_storage_preserves_committed_history_and_blocks_new_writes(released, monkeypatch):
    """Rehearse release closure against an owned project with a committed Run."""
    from app import product_capability as capabilities
    from app.v2.grid_router import router as grid_router
    from app.workbook import bess_config
    from tests.bess_run_confirmation import post_storage_run
    from tests.model_mutation_csrf import post_valid_mutation

    released.client.app.include_router(grid_router, prefix="/v2")

    record = _project(released, name="Storage rollback")
    projection = _projection(released, record)
    contract = projection["contract"]
    assert _save(released, record, contract, projection).status_code == 303
    committed, _ = run(released, record)
    projection = _projection(released, record)
    project = {"project": record.project_code}
    open_workspace = released.client.get("/v2/model-react/workspace", params=project).json()
    workbook = open_workspace["workbook"]
    workbook_cas = {
        "content_hash": workbook["composite_hash"], "workbook_version": workbook["version"],
    }
    scenarios_url = "/v2/model-react/scenarios"
    open_scenarios = released.client.get(scenarios_url, params=project).json()
    open_costs = released.client.get("/v2/model-react/costlines", params=project).json()

    def history():
        response = released.client.get("/v2/model-react/runs", params=project)
        assert response.status_code == 200
        return response.json()["runs"]

    entries = history()
    assert len(entries) == 1
    export_params = {**project, "history_id": entries[0]["history_id"]}
    export_url = "/v2/workbook/run-history/export"
    original_book = _book(released.client.get(export_url, params=export_params))

    # Undo the released fixture's Storage row and runtime switch together.
    monkeypatch.setattr(capabilities, "PRODUCT_CAPABILITIES", tuple(
        replace(capability, status=capabilities.ProductStatus.PREVIEW, runnable=False,
                working_copy_editable=False, canonical_last_run=False, export_available=False)
        if capability.key == "storage" else capability
        for capability in capabilities.PRODUCT_CAPABILITIES
    ))
    monkeypatch.setattr(bess_config, "ACTIVATION_ENABLED", False)

    workspace = released.client.get("/v2/model-react/workspace", params=project)
    assert workspace.status_code == 200
    assert workspace.json()["vertical"]["runnable"] is False
    assert workspace.json()["save_all"]["available"] is False
    inputs = released.client.get("/v2/model-react/inputs", params=project)
    assert inputs.status_code == 409 and inputs.json()["code"] == bess_config.RELEASE_CLOSED
    options = released.client.get(f"{BASE}/options").json()
    create = released.client.post(f"{BASE}/create", json={
        "request_id": options["request_id"], "csrf_token": options["csrf_token"],
        "name": "Storage after rollback", "technology": "storage", "country": "XC",
        "capacity_mw": 10, "acknowledge_preview": True,
    })
    assert create.status_code == 422 and create.json()["code"] == "VALIDATION_FAILED"

    # Replay a still-valid token issued before closure through every scalar writer.
    tax = {"field_id": "tax.assumptions.cit_rate_pct", "value": "27"}
    batch = {**project, **workbook_cas, "scenario_id": workbook["scenario_id"], "cells": [tax]}
    save_all = released.client.post("/v2/workbook/save-all", json={
        **batch, "request_id": "rollback-save-all", "csrf_token": open_workspace["save_all"]["csrf_token"],
    })
    assert save_all.status_code == 422 and save_all.json()["code"] == bess_config.RELEASE_CLOSED
    grid = post_valid_mutation(released.client, "/v2/workbook/grid/save", json=batch)
    assert grid.status_code == 422 and grid.json()["code"] == bess_config.RELEASE_CLOSED
    single = post_valid_mutation(released.client, "/v2/workbook/update",
                                 data={**project, **workbook_cas, **tax}, follow_redirects=False)
    assert single.status_code == 303 and bess_config.RELEASE_CLOSED in single.headers["location"]

    scenario = open_scenarios["mutations"]["create"]
    create_scenario = released.client.post(scenario["url"], data={
        **project, "scenario_name": "Scenario after rollback", "csrf_token": scenario["csrf_token"],
    })
    assert create_scenario.status_code == 409 and create_scenario.json()["code"] == bess_config.RELEASE_CLOSED
    closed_scenarios = released.client.get(scenarios_url, params=project).json()
    assert closed_scenarios["scenarios"] == open_scenarios["scenarios"]
    assert closed_scenarios["mutations"]["create"]["csrf_token"] == ""

    cost_save = open_costs["save"]
    save_cost = released.client.post(cost_save["url"], data={
        **project, **workbook_cas, "csrf_token": cost_save["csrf_token"], "payload": "[]",
    })
    assert save_cost.status_code == 409 and save_cost.json()["code"] == bess_config.RELEASE_CLOSED
    closed_costs = released.client.get("/v2/model-react/costlines", params=project).json()
    assert closed_costs["lines"] == open_costs["lines"]
    assert closed_costs["save"]["csrf_token"] == ""

    refused = _save(released, record, contract, projection)
    assert refused.status_code == 404
    assert refused.json()["error"] == "BESS_FINANCIAL_ACTIVATION_RELEASE_CLOSED"
    assert post_storage_run(released, record.project_code).status_code == 409

    from app.persistence.workspace_repository import get_workspace_state
    after = get_workspace_state(USER, record.project_id)
    assert after.draft_snapshot == committed.draft_snapshot
    assert after.last_runtime_summary == committed.last_runtime_summary
    assert history() == entries
    restored_book = _book(released.client.get(export_url, params=export_params))
    assert restored_book.sheetnames == original_book.sheetnames
    for sheet in original_book.sheetnames:
        assert _cells(restored_book[sheet]) == _cells(original_book[sheet]), sheet


def test_closing_storage_blocks_legacy_scenario_state_and_investor_writers(released, monkeypatch):
    """Every legacy writer refuses a Storage project after closure; investor agreement and scenario add are shown writing while open."""
    import re
    from app import product_capability as capabilities
    from app.auth import COOKIE_NAME, create_session_token, generate_csrf_token
    from app.persistence.db import get_cursor
    from app.persistence.scenarios_repository import list_scenarios
    from app.workbook import bess_config
    from starlette.testclient import TestClient
    from tests.test_investor_f4_workspace import document

    monkeypatch.setenv("FINCO_APP_MODE", "development")
    import main_web

    record = _project(released, name="Storage legacy rollback")
    projection = _projection(released, record)
    assert _save(released, record, projection["contract"], projection).status_code == 303
    run(released, record)
    code = record.project_code
    legacy = TestClient(main_web.app, base_url="https://legacy-rollback.local", raise_server_exceptions=False)
    legacy.cookies.set(COOKIE_NAME, create_session_token(user_id=USER, username="admin"))
    token = generate_csrf_token()

    def fingerprint():
        with get_cursor() as cur:
            cur.execute("SELECT * FROM workspace_states WHERE project_id=?", (record.project_id,))
            workspace = [tuple(row) for row in cur.fetchall()]
            cur.execute("SELECT * FROM scenarios WHERE project_id=? ORDER BY scenario_id", (record.project_id,))
            scenarios = [tuple(row) for row in cur.fetchall()]
            cur.execute("SELECT COUNT(*) FROM projects")
            projects = cur.fetchone()[0]
        return workspace, scenarios, projects

    def agreement_form(version):
        page = legacy.get("/v2/workbook/investor/agreement", params={"project": code})
        assert page.status_code == 200
        doc = document()
        doc["version"] = version
        return dict(
            project=code, action="save", agreement=json.dumps(doc),
            content_hash=re.search('name="content_hash" value="([^"]*)"', page.text).group(1),
            csrf_token=re.search('name="csrf_token" value="([^"]*)"', page.text).group(1))

    # Open: these two routes really write, so their closed refusal below is the closure and not a fallback.
    assert legacy.post("/v2/workbook/investor/agreement", data=agreement_form(1),
                       headers={"HX-Request": "true"}).status_code == 200
    created = legacy.post("/scenarios/add", data={"project_code": code, "scenario_name": "Legacy", "csrf_token": token})
    assert created.status_code == 200
    target = next(s for s in list_scenarios(USER, record.project_id) if not s.is_base_case).scenario_id
    state_form = {"active_project": code, "csrf_token": token, "capacity_mw": "7"}
    # The legacy form autosave is refused even while open: it would drop the battery contract.
    refused = legacy.post("/scenarios/state/draft", data=state_form)
    assert refused.status_code == 409 and refused.json()["code"] == bess_config.LEGACY_FORM_UNSUPPORTED
    stale_investor = agreement_form(2)  # valid CAS at closure: only the release closure can refuse it

    monkeypatch.setattr(capabilities, "PRODUCT_CAPABILITIES", tuple(
        replace(capability, status=capabilities.ProductStatus.PREVIEW, runnable=False,
                working_copy_editable=False, canonical_last_run=False, export_available=False)
        if capability.key == "storage" else capability for capability in capabilities.PRODUCT_CAPABILITIES))
    monkeypatch.setattr(bess_config, "ACTIVATION_ENABLED", False)

    before = fingerprint()
    attempts = {
        "investor agreement": lambda: legacy.post("/v2/workbook/investor/agreement", data=stale_investor,
                                                  headers={"HX-Request": "true"}),
        "legacy scenario add": lambda: legacy.post("/scenarios/add", data={
            "project_code": code, "scenario_name": "After", "csrf_token": token}),
        "legacy scenario save": lambda: legacy.post("/scenarios/save", data={**state_form, "scenario_name": "After"}),
        "legacy scenario duplicate": lambda: legacy.post(f"/scenarios/{target}/duplicate",
                                                         data={"csrf_token": token, "project_code": code}),
        "legacy scenario select": lambda: legacy.post(f"/scenarios/{target}/select",
                                                      data={"csrf_token": token, "project_code": code}),
        "legacy scenario rename": lambda: legacy.post(f"/scenarios/{target}/rename", data={
            "csrf_token": token, "project_code": code, "scenario_name": "Renamed"}),
        "legacy scenario archive": lambda: legacy.post(f"/scenarios/{target}/archive",
                                                       data={"csrf_token": token, "project_code": code}),
        "legacy draft": lambda: legacy.post("/scenarios/state/draft", data={**state_form, "capacity_mw": "9"}),
    }
    for name, attempt in attempts.items():
        response = attempt()
        assert response.status_code == 409, (name, response.status_code, response.text[:200])
        assert bess_config.RELEASE_CLOSED in response.text, name
        assert fingerprint() == before, name


def test_last_run_export_is_the_storage_workbook_of_the_committed_run(released):
    env = released
    record = _project(env)
    p = _projection(env, record)
    contract = deepcopy(p["contract"]); contract["configuration"]["dispatch"][20]["sell_price_eur_mwh"] = 111
    assert _save(env, record, contract, p).status_code == 303
    ran, _ = run(env, record)
    book = _book(_export(env, record))
    names = book.sheetnames
    assert "BESS_Assumptions" in names and "BESS_Operating_Audit" in names
    inputs, revenue = book["Inputs"], book["Revenue"]
    assert _find(inputs, "Technology")[1] == "Storage (standalone BESS)"
    blob = json.dumps([_cells(inputs), _cells(revenue)], default=str)
    for forbidden in ("Wind", "PPA", "P50", "P90", "Generation MWh"):
        assert forbidden not in blob, forbidden
    # Assumptions are the contract the Run recorded.
    assumptions = book["BESS_Assumptions"]
    assert _find(assumptions, "Discharge power (MW)")[1] == 10
    assert _find(assumptions, "Plan source reference")[1] == contract["configuration"]["source_ref"]
    plan = [r for r in _cells(assumptions) if r and r[0] == 20]
    assert plan and plan[0][5] == 111
    # The per-period audit equals the committed Run's own audit, value for value.
    committed = ran.last_runtime_summary["bess_operating_audit"]
    _, body = _audit_table(book["BESS_Operating_Audit"])
    assert len(body) == len(committed)
    pairs = {"Gross sales kEUR": "gross_sale_revenue_keur", "Charging purchases kEUR": "charging_purchase_cost_keur",
             "Auxiliary purchases kEUR": "auxiliary_purchase_cost_keur", "Import charges kEUR": "grid_import_charge_keur",
             "Export charges kEUR": "grid_export_charge_keur", "Variable O&M kEUR": "variable_om_keur",
             "Charged: grid import MWh": "grid_import_mwh", "Discharged: grid export MWh": "grid_export_mwh",
             "DC throughput MWh": "dc_throughput_mwh", "Closing SOH": "closing_soh", "Cumulative cycles": "cumulative_efc"}
    for row, source in zip(body, committed):
        for column, key in pairs.items():
            assert float(row[column]) == pytest.approx(float(source[key]), rel=0, abs=1e-9), (column, row[column], source[key])
    check = _find(book["BESS_Operating_Audit"], "Difference (kEUR)")
    assert check is not None and str(check[3]).startswith("PASS"), check
    # The statements in the same workbook describe this Run (debt + returns present, integrity evidence included).
    assert "Run_Integrity" in names and "Senior Debt" in names
    # Coverage metrics on the legacy summary sheets are the Run's own persisted values (not "None" / NOT_AVAILABLE).
    summary = (ran.last_debt_schedule or {}).get("summary")
    returns_min = _find(book["Returns"], "Min DSCR")[1]
    assert isinstance(returns_min, (int, float)) and returns_min > 0, returns_min
    if summary:
        assert returns_min == pytest.approx(float(summary["actual_min_dscr"]), abs=1e-9)
    assert _find(book["Runtime Summary"], "Minimum DSCR")[1] not in (None, "None", "NOT_AVAILABLE")


def test_stale_working_copy_never_leaks_into_the_export_and_history_is_immutable(released):
    env = released
    record = _project(env, name="Export stale")
    p = _projection(env, record)
    first_contract = deepcopy(p["contract"]); first_contract["configuration"]["dispatch"][20]["sell_price_eur_mwh"] = 111
    assert _save(env, record, first_contract, p).status_code == 303
    first, _ = run(env, record)
    first_book = _book(_export(env, record))
    # Edit + Save (workbook becomes STALE) but do NOT run: the export must still be the first Run.
    p2 = _projection(env, record)
    second_contract = deepcopy(first_contract); second_contract["configuration"]["dispatch"][20]["sell_price_eur_mwh"] = 125
    assert _save(env, record, second_contract, p2).status_code == 303
    assert _projection(env, record)["evidence"]["freshness"] == "STALE"
    stale_book = _book(_export(env, record))
    plan = [r for r in _cells(stale_book["BESS_Assumptions"]) if r and r[0] == 20]
    assert plan[0][5] == 111                                           # the Run's contract, not the draft's 125
    assert _audit_table(stale_book["BESS_Operating_Audit"])[1] == _audit_table(first_book["BESS_Operating_Audit"])[1]
    # Run again; the historical export of the FIRST Run is unchanged and distinct from the new Last Run.
    second, _ = run(env, record)
    from app.persistence.run_history_repository import get_run_history
    history = get_run_history(USER, record.project_id)
    assert len(history) == 2
    old = [h for h in history if h.runtime_snapshot_id == first.last_runtime_snapshot_id][0]
    response = env.client.get("/v2/workbook/run-history/export", params={"project": record.project_code, "history_id": old.history_id})
    hist_book = _book(response)
    assert "BESS_Operating_Audit" in hist_book.sheetnames
    hist_plan = [r for r in _cells(hist_book["BESS_Assumptions"]) if r and r[0] == 20]
    assert hist_plan[0][5] == 111
    assert _audit_table(hist_book["BESS_Operating_Audit"])[1] == _audit_table(first_book["BESS_Operating_Audit"])[1]
    new_book = _book(_export(env, record))
    assert [r for r in _cells(new_book["BESS_Assumptions"]) if r and r[0] == 20][0][5] == 125
    assert _audit_table(new_book["BESS_Operating_Audit"])[1] != _audit_table(first_book["BESS_Operating_Audit"])[1]


def test_export_boundaries_no_run_foreign_user_and_anonymous(released):
    env = released
    record = _project(env, name="Export boundary")
    no_run = _export(env, record)
    assert no_run.status_code == 400 and "spreadsheetml" not in no_run.headers.get("content-type", "")
    p = _projection(env, record)
    assert _save(env, record, p["contract"], p).status_code == 303
    run(env, record)
    assert _export(env, record).status_code == 200
    from tests.model_mutation_csrf import post_valid_mutation
    anon = env.client.__class__(env.client.app)
    unauth = anon.post("/v2/workbook/export", data={"project": record.project_code}, follow_redirects=False)
    assert unauth.status_code in (302, 401, 403)
    hist = anon.get("/v2/workbook/run-history/export", params={"project": record.project_code, "history_id": "x"}, follow_redirects=False)
    assert hist.status_code in (302, 401, 403)


def test_scenario_run_export_uses_the_scenario_contract_and_labels_the_scenario(released):
    """A scenario-bound contract is what the Run recorded: export it, never the Base draft, and name the scenario."""
    from tests.model_mutation_csrf import post_valid_mutation
    from app.persistence.scenarios_repository import list_scenarios, get_scenario
    from app.persistence.workspace_repository import get_workspace_state
    env = released
    record = _project(env, name="Scenario battery")
    base_p = _projection(env, record)
    assert _save(env, record, base_p["contract"], base_p).status_code == 303
    base_ran, _ = run(env, record)
    base_sales = sum(float(a["gross_sale_revenue_keur"]) for a in base_ran.last_runtime_summary["bess_operating_audit"])
    project = {"project": record.project_code}
    assert post_valid_mutation(env.client, "/v2/workbook/scenarios/create", data={**project, "scenario_name": "Alt"}).status_code == 200
    scenario = next(s for s in list_scenarios(USER, record.project_id) if not s.is_base_case)
    assert post_valid_mutation(env.client, "/v2/workbook/scenarios/select", data={**project, "scenario_id": scenario.scenario_id}).status_code == 200
    p = _projection(env, record)
    assert p["identity"]["scenario_id"] == scenario.scenario_id
    contract = deepcopy(p["contract"])
    for row in contract["configuration"]["dispatch"]:
        row["sell_price_eur_mwh"] = float(row["sell_price_eur_mwh"]) + 10          # a different, higher-priced scenario contract
    assert _save(env, record, contract, p).status_code == 303
    ws = get_workspace_state(USER, record.project_id)
    base_contract = json.loads(ws.draft_snapshot["bess_native_config_json"])
    assert base_contract["configuration"]["dispatch"][20]["sell_price_eur_mwh"] == base_p["contract"]["configuration"]["dispatch"][20]["sell_price_eur_mwh"], "Base draft must be untouched"
    scen_ran, _ = run(env, record)
    scen_sales = sum(float(a["gross_sale_revenue_keur"]) for a in scen_ran.last_runtime_summary["bess_operating_audit"])
    assert scen_sales > base_sales
    book = _book(_export(env, record))
    assumptions = book["BESS_Assumptions"]
    exported_plan = [r for r in _cells(assumptions) if r and r[0] == 20][0]
    assert exported_plan[5] == contract["configuration"]["dispatch"][20]["sell_price_eur_mwh"]
    audit_total = sum(float(r["Gross sales kEUR"]) for r in _audit_table(book["BESS_Operating_Audit"])[1])
    assert audit_total == pytest.approx(scen_sales, abs=1e-6) and audit_total != pytest.approx(base_sales, abs=1e-6)
    blob = json.dumps([_cells(book[name]) for name in ("Export_Metadata", "Run Identity") if name in book.sheetnames], default=str)
    assert "Alt" in blob, "the scenario must be named in the export"
