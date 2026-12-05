"""FINCO53 - React JSON projection of the native BESS contract: gated, owner-scoped, read-only, truthful."""
from copy import deepcopy
import json

import pytest

from tests.test_model_decision_workspace_v2 import env  # noqa: F401
from tests.test_m7_bess_workflow import storage  # noqa: F401  (activated working copy, monkeypatched switch)
from tests.bess_run_confirmation import run_storage as run  # FINCO53C: explicit cost/tax confirmation before a Storage Run


def _get(env, record, **kw):
    return env.client.get("/v2/model-react/bess", params={"project": record.project_code}, **kw)


def test_projection_is_closed_while_the_activation_switch_is_closed(env, monkeypatch):
    # no `storage` fixture. FINCO53G: the literal switch is released; the rolled-back switch reveals nothing about any project.
    from tests.bess_rollback import close_storage
    close_storage(monkeypatch)        # FINCO53G rollback rehearsal: the original closed-posture expectation, driven explicitly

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


def _commit_competing_contract(env, record, price):
    """A real committed competing Save through the production writer (``save_contracts``: composite CAS + base token)."""
    from app.v2 import react_bess
    from app.workbook import bess_config
    from app.workbook.revenue_contracts_service import read_document_token, save_contracts
    from app.persistence.workspace_repository import get_workspace_state
    owner = "decision-user"
    ws = get_workspace_state(owner, record.project_id)
    raw = react_bess._effective_raw(ws, owner)
    contract = json.loads(bess_config.canonical_json(raw)) if raw else react_bess._starting_contract(ws.draft_snapshot or {})
    contract["configuration"]["dispatch"][20]["sell_price_eur_mwh"] = price
    tokens, failure = react_bess._identity_tokens(record, owner)
    assert failure is None
    save_contracts(owner=owner, project_id=record.project_id, expected_hash=tokens["content_hash"], raw=json.dumps(contract),
                   field_id=bess_config.FIELD_ID, base_token=read_document_token(owner, record.project_id, bess_config.FIELD_ID))


def test_a_competing_commit_during_the_read_never_pairs_an_old_contract_with_a_new_cas_identity(env, storage, monkeypatch):
    """Torn-read guard: the contract, composite hash and base token must describe ONE state, or the read is retried/refused."""
    from app.v2 import react_bess
    first = _get(env, storage).json()
    calls = {"n": 0}
    original = react_bess._workspace_or_404

    def racing(record, owner):
        result = original(record, owner)          # reads the OLD contract ...
        calls["n"] += 1
        if calls["n"] == 1:
            _commit_competing_contract(env, storage, 77)     # ... then a competitor commits before the tokens are re-read
        return result

    monkeypatch.setattr(react_bess, "_workspace_or_404", racing)
    body = _get(env, storage).json()
    assert calls["n"] >= 2                                      # the torn attempt was detected and retried
    # The returned contract is the competitor's committed one and the tokens belong to that same state.
    assert body["contract"]["configuration"]["dispatch"][20]["sell_price_eur_mwh"] == 77
    monkeypatch.setattr(react_bess, "_workspace_or_404", original)
    settled = _get(env, storage).json()
    assert body["save"]["content_hash"] == settled["save"]["content_hash"]
    assert body["save"]["contracts_base_token"] == settled["save"]["contracts_base_token"]
    assert body["identity"]["contract_sha256"] == settled["identity"]["contract_sha256"] != first["identity"]["contract_sha256"]


def test_a_state_that_never_settles_is_refused_not_guessed(env, storage, monkeypatch):
    from app.v2 import react_bess
    original = react_bess._workspace_or_404
    price = {"v": 50}

    def always_racing(record, owner):
        result = original(record, owner)
        price["v"] += 1
        _commit_competing_contract(env, storage, price["v"])
        return result

    monkeypatch.setattr(react_bess, "_workspace_or_404", always_racing)
    response = _get(env, storage)
    assert response.status_code == 409 and response.json()["code"] == "BESS_STATE_MOVING"
