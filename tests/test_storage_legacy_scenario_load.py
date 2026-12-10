"""The legacy whole-form routes never rewrite a Storage project.

``GET /scenarios/{id}/load`` used to replace draft and saved inputs with the creation-time form snapshot, released or rolled
back. ``POST /scenarios/save`` (draft and saved) and ``POST /scenarios/state/draft`` (draft) did the same with the posted form
while Storage was released. Each dropped the battery contract and the run confirmation."""
from dataclasses import replace

import pytest

from tests.test_finco53_bess_creator_lifecycle import USER, released  # noqa: F401
from tests.test_finco53g_bess_activation import _fingerprint, _legacy_client, _project
from tests.test_model_decision_workspace_v2 import env  # noqa: F401
from tests.bess_run_confirmation import run_storage as run


def _scenario_id(record):
    from app.persistence.db import get_cursor
    with get_cursor() as cur:
        cur.execute("SELECT scenario_id FROM scenarios WHERE project_id=?", (record.project_id,))
        rows = cur.fetchall()
    assert len(rows) == 1
    return rows[0][0]


def _close_release(monkeypatch):
    from app import product_capability as capabilities
    from app.workbook import bess_config
    monkeypatch.setattr(capabilities, "PRODUCT_CAPABILITIES", tuple(
        replace(c, status=capabilities.ProductStatus.PREVIEW, runnable=False, working_copy_editable=False,
                canonical_last_run=False, export_available=False) if c.key == "storage" else c
        for c in capabilities.PRODUCT_CAPABILITIES))
    monkeypatch.setattr(bess_config, "ACTIVATION_ENABLED", False)


@pytest.mark.parametrize("closed", [False, True], ids=["released", "rolled-back"])
def test_legacy_scenario_load_is_refused_for_storage_and_writes_nothing(released, monkeypatch, closed):
    record = _project(released, name="Load battery")
    run(released, record)
    client, _ = _legacy_client(monkeypatch)
    if closed:
        _close_release(monkeypatch)
    before = _fingerprint(record)
    assert before[-1] == 1                                  # one committed Run
    response = client.get(f"/scenarios/{_scenario_id(record)}/load", follow_redirects=False)
    assert response.status_code == 409, response.text[:300]
    assert response.json()["code"] == ("BESS_FINANCIAL_ACTIVATION_RELEASE_CLOSED" if closed
                                       else "LEGACY_SCENARIO_LOAD_STORAGE_UNSUPPORTED")
    assert _fingerprint(record) == before                   # workspace, project, scenarios and run history unchanged


def test_legacy_scenario_load_still_works_for_other_verticals(released, monkeypatch):
    from app.persistence.workspace_repository import get_workspace_state
    record = released.create("solar")
    client, _ = _legacy_client(monkeypatch)
    scenario_id = _scenario_id(record)
    response = client.get(f"/scenarios/{scenario_id}/load", follow_redirects=False)
    assert response.status_code == 200, response.text[:300]
    assert get_workspace_state(USER, record.project_id).active_scenario_id == scenario_id


@pytest.mark.parametrize("closed", [False, True], ids=["released", "rolled-back"])
@pytest.mark.parametrize("url", ["/scenarios/save", "/scenarios/state/draft"])
def test_legacy_form_writes_are_refused_for_storage_and_write_nothing(released, monkeypatch, url, closed):
    from app.auth import generate_csrf_token
    record = _project(released, name="Form battery")
    run(released, record)
    client, _ = _legacy_client(monkeypatch)
    if closed:
        _close_release(monkeypatch)
    before = _fingerprint(record)
    assert before[-1] == 1                                  # one committed Run
    # The type the form claims does not matter: the stored project decides.
    for claimed in ("Storage", "Solar", ""):
        response = client.post(url, data={"active_project": record.project_code, "project_type": claimed, "capacity_mw": "9",
                                          "scenario_name": "Legacy", "csrf_token": generate_csrf_token()})
        assert response.status_code == 409, (claimed, response.text[:300])
        assert response.json()["code"] == ("BESS_FINANCIAL_ACTIVATION_RELEASE_CLOSED" if closed
                                           else "LEGACY_FORM_SAVE_STORAGE_UNSUPPORTED")
        assert _fingerprint(record) == before, claimed      # workspace, project, scenarios and run history unchanged


@pytest.mark.parametrize("url", ["/scenarios/save", "/scenarios/state/draft"])
def test_legacy_form_writes_still_work_for_other_verticals(released, monkeypatch, url):
    from app.auth import generate_csrf_token
    from app.persistence.workspace_repository import get_workspace_state
    record = released.create("solar")
    client, _ = _legacy_client(monkeypatch)
    response = client.post(url, data={"active_project": record.project_code, "project_type": "Solar", "capacity_mw": "9",
                                      "scenario_name": "Legacy", "csrf_token": generate_csrf_token()})
    assert response.status_code == 200, response.text[:300]
    assert float(get_workspace_state(USER, record.project_id).draft_snapshot["capacity_mw"]) == 9
