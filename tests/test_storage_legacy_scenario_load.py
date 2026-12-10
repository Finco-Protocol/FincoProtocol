"""The legacy ``GET /scenarios/{id}/load`` never rewrites a Storage project.

It used to answer 200 and replace draft and saved inputs with the creation-time form snapshot (battery contract and run
confirmation dropped, capacity and horizon reset), released or rolled back, while the sibling legacy routes refuse."""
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


@pytest.mark.parametrize("closed", [False, True], ids=["released", "rolled-back"])
def test_legacy_scenario_load_is_refused_for_storage_and_writes_nothing(released, monkeypatch, closed):
    record = _project(released, name="Load battery")
    run(released, record)
    client, _ = _legacy_client(monkeypatch)
    if closed:
        from app import product_capability as capabilities
        from app.workbook import bess_config
        monkeypatch.setattr(capabilities, "PRODUCT_CAPABILITIES", tuple(
            replace(c, status=capabilities.ProductStatus.PREVIEW, runnable=False, working_copy_editable=False,
                    canonical_last_run=False, export_available=False) if c.key == "storage" else c
            for c in capabilities.PRODUCT_CAPABILITIES))
        monkeypatch.setattr(bess_config, "ACTIVATION_ENABLED", False)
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
