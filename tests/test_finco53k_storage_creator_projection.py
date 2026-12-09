"""FINCO53K - scoped Storage release/creator projection for the BESS setup preview (contract level, no browser).

The preview-only booleans and ``release_state`` keep describing the preview itself (always False / ACTIVATION_BLOCKED).
``storage_creator`` is a separate, additive field from the literal activation switch, the registry and the New project
creator's own eligibility; every inconsistent or unreadable state is reported closed.
"""
from dataclasses import replace

import pytest

BASE = "/v2/model-react/new-project"
PREVIEW_ONLY = {"create_supported": False, "save_supported": False, "run_supported": False,
                "release_state": "ACTIVATION_BLOCKED", "persistence": "BROWSER_MEMORY_ONLY"}
CLOSED = {"scope": "STORAGE_DEDICATED_CREATOR", "technology_key": "storage", "public_release": "NOT_RELEASED",
          "creator_available": False, "creator_path": None}


@pytest.fixture
def client(tmp_path, monkeypatch):
    from fastapi import FastAPI
    from fastapi.testclient import TestClient
    from app.auth import COOKIE_NAME, create_session_token
    from app.persistence import db
    from app.v2.bess_setup_router import router as bess_router
    from app.v2.react_new_project import router

    monkeypatch.setattr(db, "DB_PATH", str(tmp_path / "synthetic.db"))
    monkeypatch.setenv("FINCO_MODEL_REACT_V1", "1")
    db.init_db()
    app = FastAPI()
    app.include_router(router, prefix="/v2")
    app.include_router(bess_router, prefix="/v2")
    with TestClient(app) as c:
        c.cookies.set(COOKIE_NAME, create_session_token(user_id="synthetic-finco53k", username="admin"))
        yield c


def _storage(client):
    return next(t for t in client.get(BASE + "/options").json()["technologies"] if t["key"] == "storage")


def test_literal_release_reports_the_dedicated_creator_and_keeps_preview_only_contract(client):
    from app.workbook import bess_config
    assert bess_config.ACTIVATION_ENABLED is True                       # literal accepted main, no monkeypatch
    cap = client.get(BASE + "/bess-options").json()["capability"]
    assert {k: cap[k] for k in PREVIEW_ONLY} == PREVIEW_ONLY
    assert cap["storage_creator"] == {**CLOSED, "public_release": "LIMITED_RELEASE", "creator_available": True,
                                      "creator_path": "#new-project/new"}
    assert _storage(client)["creatable"] is True                        # the wizard's own creator agrees


def test_rollback_reports_not_released_and_the_creator_refuses(client, monkeypatch):
    from tests.bess_rollback import close_storage
    close_storage(monkeypatch)
    cap = client.get(BASE + "/bess-options").json()["capability"]
    assert {k: cap[k] for k in PREVIEW_ONLY} == PREVIEW_ONLY
    assert cap["storage_creator"] == CLOSED
    storage = _storage(client)
    assert storage["creatable"] is False and "not released" in storage["reason"]
    opts = client.get(BASE + "/options").json()
    refused = client.post(BASE + "/create", json={
        "request_id": opts["request_id"], "csrf_token": opts["csrf_token"], "name": "Rollback battery",
        "technology": "storage", "country": "XC", "capacity_mw": 10, "acknowledge_preview": True})
    assert refused.status_code == 422 and refused.json()["code"] == "VALIDATION_FAILED"
    from app.persistence.projects_repository import list_project_records
    assert list_project_records(user_id="synthetic-finco53k", include_archived=True) == []


@pytest.mark.parametrize("break_it", ["switch_only", "registry_not_runnable", "registry_missing", "registry_duplicate",
                                      "creator_raises"])
def test_inconsistent_or_unreadable_capability_fails_closed(client, monkeypatch, break_it):
    from app import product_capability as pc
    from app.v2 import react_new_project
    from app.workbook import bess_config
    rows = pc.PRODUCT_CAPABILITIES
    if break_it == "switch_only":
        monkeypatch.setattr(bess_config, "ACTIVATION_ENABLED", False)
    elif break_it == "registry_not_runnable":
        monkeypatch.setattr(pc, "PRODUCT_CAPABILITIES",
                            tuple(replace(c, runnable=False) if c.key == "storage" else c for c in rows))
    elif break_it == "registry_missing":
        monkeypatch.setattr(pc, "PRODUCT_CAPABILITIES", tuple(c for c in rows if c.key != "storage"))
    elif break_it == "registry_duplicate":
        monkeypatch.setattr(pc, "PRODUCT_CAPABILITIES", rows + tuple(c for c in rows if c.key == "storage"))
    else:
        def broken(_technology):
            raise RuntimeError("synthetic")
        monkeypatch.setattr(react_new_project, "_creatable", broken)
    from app.v2.bess_setup_router import storage_creator
    assert storage_creator() == CLOSED


def test_truthy_non_boolean_switch_is_not_a_release(monkeypatch):
    from app.workbook import bess_config
    from app.v2.bess_setup_router import storage_creator
    monkeypatch.setattr(bess_config, "ACTIVATION_ENABLED", "yes")
    assert storage_creator() == CLOSED


def test_validation_response_carries_the_same_projection_and_persists_nothing(client):
    import json
    from domain.bess.synthetic import example
    opts = client.get(BASE + "/bess-options").json()
    body = client.post(BASE + "/bess-preview", json={
        "request_id": opts["request_id"], "csrf_token": opts["csrf_token"],
        "native_json": json.dumps({"version": 1, "configuration": example(), "variable_om_eur_per_dc_mwh": 0}),
        "edits": {}}).json()
    assert body["ok"] is True and body["persisted"] is False and body["financial_calculation_count"] == 0
    assert body["capability"]["storage_creator"]["creator_available"] is True
    assert {k: body["capability"][k] for k in PREVIEW_ONLY} == PREVIEW_ONLY
    from app.persistence.projects_repository import list_project_records
    assert list_project_records(user_id="synthetic-finco53k", include_archived=True) == []
