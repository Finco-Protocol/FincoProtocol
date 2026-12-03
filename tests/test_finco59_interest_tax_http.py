"""FINCO59 HTTP and real Process Run integration on synthetic projects."""
from __future__ import annotations

from decimal import Decimal
import io
import json
import os
from pathlib import Path
from types import SimpleNamespace

from openpyxl import load_workbook
import pytest

from app.persistence.run_history_repository import get_run_history
from app.persistence.scenarios_repository import list_scenarios
from app.persistence.workspace_repository import get_workspace_state
from app.runtime.model_execution import ModelExecutionConfig, ModelExecutor, reset_model_executor_for_tests
from app.workbook.mutation_csrf import mutation_token
from tests.model_mutation_csrf import post_valid_mutation
from tests.test_finco58_http_save_run_export import (
    USER, _eq_shl_cfg, _post_eq_shl, _project, _run_model, env,  # noqa: F401
)

URL = "/v2/model-react/tax/interest"
KEY = "interest_tax_config_json"


def _get(client, code):
    response = client.get(URL, params={"project": code})
    assert response.status_code == 200, response.text
    return response.json()


def _config(mode="custom_deductible_percentage", *, share=25, cap=True, ebitda=0, threshold=10):
    return {
        "schema_version": "INTEREST_TAX_CONFIG_V1",
        "shl_deductibility": mode,
        "custom_deductible_pct": share if mode == "custom_deductible_percentage" else None,
        "atad_enabled": cap,
        "atad_ebitda_pct": ebitda if cap else None,
        "atad_annual_threshold_keur": threshold if cap else None,
    }


def _body(payload, config, action="save"):
    return {**payload["save"], "project": payload["project"], "scenario_id": payload["scenario_id"],
            "config": config, "action": action}


def _decimal(value):
    return Decimal(str(value))


@pytest.mark.parametrize("vertical", ["solar", "wind"])
def test_process_run_tax_evidence_and_cash_reconcile(env, vertical):
    reset_model_executor_for_tests(ModelExecutor(ModelExecutionConfig(mode="process")))
    project = _project(vertical)
    code = project.project_code
    if vertical == "solar":
        response, _ = _post_eq_shl(env, code, {"action": "save", "config": _eq_shl_cfg(sc=600, sp=100)})
        assert response.status_code == 200, response.text
    settings = _get(env, code)
    before = get_run_history(USER, project.project_id)
    response = env.post(URL, json=_body(settings, _config()))
    assert response.status_code == 200, response.text
    assert get_run_history(USER, project.project_id) == before
    assert _get(env, code)["effective"] == _config()
    assert get_workspace_state(USER, project.project_id).dirty

    status, data = _run_model(env, code)
    assert status == 200 and data["outcome"] == "COMMITTED", data
    history_id = data["history_id"]
    run = _get(env, code)["run"]
    assert run and not run["stale"]
    assert run["evidence"]["vat"]["recovery_status"] == "UNAVAILABLE"
    tax = run["evidence"]["interest"]
    assert tax["atad_enabled"] and tax["atad_ebitda_fraction"] == 0
    assert tax["atad_annual_threshold_keur"] == 10
    assert tax["shl_deductible_fraction"] == .25
    assert tax["tax_years"]
    reserve = run["evidence"]["legal_reserve"]
    if reserve["status"] == "NO_STATEMENT_RESERVE_POLICY":
        assert reserve["operating_periods"]
        assert all(row["accounting_dividend_capacity_keur"] is None for row in reserve["operating_periods"])
    binding_years = [y for y in tax["tax_years"] if y["eligible_aggregate_interest_keur"] > 10]
    assert binding_years
    for year in binding_years:
        assert _decimal(year["deduction_capacity_keur"]) == Decimal(10)
        assert _decimal(year["allowed_aggregate_interest_keur"]) == Decimal(10)
        expected = _decimal(year["eligible_aggregate_interest_keur"]) - Decimal(10)
        assert abs(_decimal(year["disallowed_aggregate_interest_keur"]) - expected) < Decimal("1e-8")
    operating = tax["operating_periods"]
    assert operating
    if vertical == "solar":
        assert any(p["gross_shl_interest_in_tax_keur"] > 0 for p in operating)
    for period in operating:
        gross = _decimal(period["gross_shl_interest_in_tax_keur"])
        allowed = _decimal(period["shl_eligible_before_annual_limit_keur"])
        disallowed = _decimal(period["shl_disallowed_before_annual_limit_keur"])
        assert abs(gross * Decimal(".25") - allowed) < Decimal("1e-8")
        assert abs(gross - allowed - disallowed) < Decimal("1e-8")
    accrued = sum(_decimal(year["cit_accrued_keur"]) for year in tax["tax_years"])
    paid = sum(_decimal(period["cit_paid_keur"]) for period in operating)
    assert abs(accrued - paid - _decimal(tax["terminal_unpaid_tax_keur"])) < Decimal("1e-8")

    before_history = get_run_history(USER, project.project_id)
    response = env.post(URL, json=_body(_get(env, code), _config(cap=False, share=0)))
    assert response.status_code == 200, response.text
    assert get_run_history(USER, project.project_id) == before_history
    assert _get(env, code)["run"]["stale"]
    historical = env.get(URL + "/runs", params={"project": code, "run": history_id})
    assert historical.status_code == 200 and historical.json()["evidence"] == run["evidence"]

    export = env.get("/v2/workbook/run-history/export", params={"project": code, "history_id": history_id})
    assert export.status_code == 200 and export.content.startswith(b"PK"), export.text[:200]
    evidence_dir = os.environ.get("FINCO59_EVIDENCE_DIR")
    if evidence_dir:
        (Path(evidence_dir) / f"synthetic-{vertical}-historical.xlsx").write_bytes(export.content)
    with io.BytesIO(export.content) as stream:
        workbook = load_workbook(stream, read_only=True, data_only=True)
        rows = [row for sheet in workbook.worksheets for row in sheet.values]
        assert ("Annual threshold", 10) in [(row[0], row[1]) for row in rows]
        assert any(row and row[0] == "Annual interest deduction and tax (kEUR)" for row in rows)
        workbook.close()


def test_interest_tax_scope_and_refusals(env):
    project, another = _project(), _project()
    code = project.project_code
    current = _get(env, code)
    body = _body(current, _config())
    before = get_workspace_state(USER, project.project_id)
    request = SimpleNamespace(cookies=env.cookies, state=SimpleNamespace())
    for additions, status in (
        ({"csrf_token": "bad"}, 403),
        ({"csrf_token": mutation_token(request, code, "equity-shl-save")}, 403),
        ({"csrf_token": _get(env, another.project_code)["save"]["csrf_token"]}, 403),
        ({"content_hash": "stale"}, 409),
        ({"base_token": "stale"}, 409),
        ({"workbook_version": None}, 409),
        ({"scenario_id": "wrong"}, 409),
        ({"config": _config(share=True)}, 422),
        ({"config": _config(threshold=None)}, 422),
        ({"config": _config(mode="THIN_CAP")}, 422),
        ({"config": {**_config(), "thin_cap_enabled": True}}, 422),
        ({"config": _config(mode="subject_to_limitations", cap=False)}, 422),
    ):
        result = env.post(URL, json={**body, **additions})
        assert result.status_code == status, result.text
    for missing in ("base_token", "workbook_version", "scenario_id"):
        result = env.post(URL, json={k: v for k, v in body.items() if k != missing})
        assert result.status_code == 422, result.text
    duplicate = json.dumps(body).replace('"action": "save"', '"action": "save", "action": "clear"')
    assert env.post(URL, content=duplicate).status_code == 400
    assert get_workspace_state(USER, project.project_id) == before
    assert not get_run_history(USER, project.project_id)
    assert env.post(URL, json=body).status_code == 200
    assert env.post(URL, json=body).status_code == 409

    base_draft = get_workspace_state(USER, project.project_id).draft_snapshot
    created = post_valid_mutation(env, "/v2/workbook/scenarios/create",
                                  data={"project": code, "scenario_name": "Tax sensitivity"})
    assert created.status_code == 200, created.text
    scenario = next(s for s in list_scenarios(USER, project.project_id) if not s.is_base_case)
    selected = post_valid_mutation(env, "/v2/workbook/scenarios/select",
                                   data={"project": code, "scenario_id": scenario.scenario_id})
    assert selected.status_code in (200, 303), selected.text
    inherited = _get(env, code)
    assert inherited["scenario_edit"] and not inherited["scenario_override"] and inherited["configured"]
    assert inherited["effective"] == _config()
    override = _config(mode="fully_non_deductible", cap=False)
    assert env.post(URL, json=_body(inherited, override)).status_code == 200
    overridden = _get(env, code)
    assert overridden["scenario_override"] and overridden["effective"] == override
    params = {"project": code, "scenario_id": scenario.scenario_id}
    editor = env.get("/v2/model-react/scenario-overrides", params=params)
    assert editor.status_code == 200 and editor.json()["interest_tax_override"]
    assert KEY not in editor.json()["unsupported_override_keys"]
    comparison = env.get("/v2/model-react/scenario-compare", params=params)
    assert comparison.status_code == 200, comparison.text
    diff = next(d for d in comparison.json()["differences"] if d["label"] == "Interest deductibility")
    assert diff["base_value"] == "25% deductible · higher of 0% of EBITDA or 10 kEUR"
    assert diff["scenario_value"] == "Non-deductible · annual limit disabled"
    assert get_workspace_state(USER, project.project_id).draft_snapshot[KEY] == base_draft[KEY]
    reset_model_executor_for_tests(ModelExecutor(ModelExecutionConfig(mode="process")))
    status, data = _run_model(env, code)
    assert status == 200 and data["outcome"] == "COMMITTED", data
    scenario_run = _get(env, code)["run"]["evidence"]["interest"]
    assert scenario_run["shl_deductibility"] == "fully_non_deductible"
    assert not scenario_run["atad_enabled"]
    persisted = get_workspace_state(USER, project.project_id).last_runtime_summary["effective_input_evidence"]
    assert persisted["status"] == "ESTABLISHED" and KEY in persisted["bound_fields"]
    assert all(year["deduction_capacity_keur"] is None for year in scenario_run["tax_years"])
    assert env.post(URL, json=_body(overridden, None, "inherit")).status_code == 200
    assert _get(env, code)["effective"] == _config()

    for excluded in (_project("data_center"), _project("ev_charging")):
        excluded_code = excluded.project_code
        bad = {**body, "project": excluded_code,
               "csrf_token": mutation_token(request, excluded_code, "interest-tax-save")}
        assert env.post(URL, json=bad).status_code == 422


def test_generic_scenario_edit_preserves_dedicated_document_and_reviewed_sensitivity_is_locked(env):
    from app.persistence.db import get_cursor
    from app.persistence.scenarios_repository import get_scenario, update_scenario_overrides
    from app.workbook.scenario_override_authority import Q4_ACTION

    rec = _project("wind")
    code = rec.project_code
    assert post_valid_mutation(env, "/v2/workbook/scenarios/create",
                               data={"project": code, "scenario_name": "Tax review"}
                               ).status_code == 200
    scenario = next(s for s in list_scenarios(USER, rec.project_id) if not s.is_base_case)
    assert post_valid_mutation(env, "/v2/workbook/scenarios/select",
                               data={"project": code, "scenario_id": scenario.scenario_id}
                               ).status_code in (200, 303)
    assert env.post(URL, json=_body(_get(env, code), _config())).status_code == 200
    stored = get_scenario(scenario.scenario_id, USER).overrides[KEY]
    assert update_scenario_overrides(USER, scenario.scenario_id, {"tariff_eur_mwh": 99}).overrides[KEY] == stored
    with pytest.raises(ValueError, match="Interest Tax editor"):
        update_scenario_overrides(USER, scenario.scenario_id, {KEY: ""})
    assert get_scenario(scenario.scenario_id, USER).overrides[KEY] == stored
    assert env.post(URL, json=_body(_get(env, code), None, "inherit")).status_code == 200

    with get_cursor() as cursor:
        cursor.execute("UPDATE scenarios SET replay_metadata_json=? WHERE scenario_id=?",
                       (json.dumps({"action": Q4_ACTION}), scenario.scenario_id))
    settings = _get(env, code)
    assert not settings["editable"] and "reviewed sensitivity" in settings["lock_reason"]
    unchanged = get_scenario(scenario.scenario_id, USER)
    result = env.post(URL, json=_body(settings, _config()))
    assert result.status_code == 422, result.text
    after = get_scenario(scenario.scenario_id, USER)
    assert (after.overrides, after.snapshot, after.updated_at) == (
        unchanged.overrides, unchanged.snapshot, unchanged.updated_at,
    )
    assert not get_run_history(USER, rec.project_id)


def test_reference_and_foreign_interest_tax_writes_refused(env):
    from app.auth import COOKIE_NAME, create_session_token
    from app.persistence.projects_repository import get_reference_by_template_source
    from app.services.project_library_service import ensure_reference_models

    project = _project()
    body = _body(_get(env, project.project_code), _config())
    ensure_reference_models()
    reference = get_reference_by_template_source("generic_solar_reference")
    settings = _get(env, reference.project_code)
    assert not settings["editable"]
    assert env.post(URL, json=_body(settings, _config())).status_code == 403
    env.cookies.set(COOKIE_NAME, create_session_token(user_id="synthetic-other-owner", username="admin"))
    assert env.post(URL, json=body).status_code == 404
    assert not get_run_history(USER, project.project_id)
    assert KEY not in get_workspace_state(USER, project.project_id).draft_snapshot
