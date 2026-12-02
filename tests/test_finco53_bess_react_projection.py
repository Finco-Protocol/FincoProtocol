"""FINCO53 - React JSON projection of the native BESS contract: gated, owner-scoped, read-only, truthful."""
from copy import deepcopy
import json

import pytest

from tests.test_model_decision_workspace_v2 import env  # noqa: F401
from tests.test_m7_bess_workflow import storage  # noqa: F401  (activated working copy, monkeypatched switch)
from tests.test_model_financing_f2 import run


def _get(env, record, **kw):
    return env.client.get("/v2/model-react/bess", params={"project": record.project_code}, **kw)


def test_projection_is_closed_while_the_activation_switch_is_closed(env):
    # no `storage` fixture: the literal switch is False, so the route reveals nothing about any project.
    response = env.client.get("/v2/model-react/bess", params={"project": "anything"})
    assert response.status_code == 404
    assert response.json()["code"] == "BESS_FINANCIAL_ACTIVATION_RELEASE_CLOSED"


def test_projection_returns_explicit_contract_tokens_and_truthful_scope(env, storage):
    response = _get(env, storage)
    assert response.status_code == 200, response.text
    body = response.json()
    assert body["starting_values"] is True and body["project"]["read_only"] is False
    battery = body["contract"]["configuration"]["battery"]
    assert {"discharge_power_mw", "usable_energy_mwh", "charge_efficiency", "minimum_soh"} <= set(battery)
    assert len(body["contract"]["configuration"]["dispatch"]) == 24
    save = body["save"]
    assert save["url"] == "/v2/workbook/bess/save" and save["csrf_token"] and save["content_hash"]
    ev = body["evidence"]
    assert (ev["present"], ev["periods"], ev["input_contract_matches_saved"], ev["freshness"]) == (False, [], False, "NOT_RUN")
    assert body["identity"]["project"] == storage.project_code and body["identity"]["contract_sha256"] is None
    assert body["identity"]["composite_hash"] == body["save"]["content_hash"]
    codes = {row["code"] for row in body["unsupported"]}
    assert {"BESS_POST_COD_ACCOUNTING_RELEASE_CLOSED", "BESS_INVENTORY_FINANCIAL_BASIS_UNRESOLVED", "NO_DEBT_CAPACITY"} <= codes
    # A read never persists the starting document.
    from app.persistence.workspace_repository import get_workspace_state
    assert "bess_native_config_json" not in (get_workspace_state("decision-user", storage.project_id).draft_snapshot or {})


def test_saved_contract_and_run_evidence_round_trip_through_the_projection(env, storage):
    first = _get(env, storage).json()
    contract = deepcopy(first["contract"])
    contract["configuration"]["dispatch"][20]["sell_price_eur_mwh"] = 111
    from tests.test_m7_bess_workflow import save
    data = {"project": storage.project_code, "content_hash": first["save"]["content_hash"],
            "csrf_token": first["save"]["csrf_token"], "workbook_version": first["save"]["workbook_version"],
            "configuration": json.dumps(contract), "contracts_base_token": first["save"]["contracts_base_token"]}
    assert save(env, storage, data).status_code == 303
    saved = _get(env, storage).json()
    assert saved["starting_values"] is False
    assert saved["contract"]["configuration"]["dispatch"][20]["sell_price_eur_mwh"] == 111
    ran, _ = run(env, storage)
    after = _get(env, storage).json()
    assert after["evidence"]["present"] is True and after["evidence"]["input_contract_matches_saved"] is True
    assert after["evidence"]["freshness"] == "CURRENT" and after["evidence"]["same_scenario_as_editor"] is True
    assert after["identity"]["contract_sha256"] == saved["identity"]["contract_sha256"]
    # A change OUTSIDE the BESS contract (project timeline/cost) makes the Run STALE although the contract still matches.
    from app.persistence.workspace_repository import get_workspace_state, save_workspace_state
    ws = get_workspace_state("decision-user", storage.project_id)
    snap = dict(ws.draft_snapshot); snap["total_capex_keur"] = str(float(snap.get("total_capex_keur") or 0) + 1)
    save_workspace_state(user_id="decision-user", project_id=storage.project_id, project_code=storage.project_code,
                         draft_snapshot=snap, saved_snapshot=ws.saved_snapshot, last_runtime_snapshot=ws.last_runtime_snapshot,
                         last_runtime_summary=ws.last_runtime_summary, governance_state=ws.governance_state or {})
    moved = _get(env, storage).json()["evidence"]
    assert moved["input_contract_matches_saved"] is True and moved["freshness"] == "STALE"
    periods = after["evidence"]["periods"]
    assert periods == [{k: row.get(k) for k in periods[0]} for row in ran.last_runtime_summary["bess_operating_audit"]]
    assert all(row["gross_sale_revenue_keur"] is not None for row in periods)


def test_anonymous_request_cannot_read_a_project(env, storage):
    # Cross-user isolation with a real second session is covered in the Chromium suite (stranger -> 404, anonymous -> 401).
    response = env.client.get("/v2/model-react/bess", params={"project": storage.project_code},
                              cookies={"finco_session": "invalid"})
    assert response.status_code == 401
