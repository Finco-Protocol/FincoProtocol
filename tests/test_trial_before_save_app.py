"""Unsaved changes calculated before a Save: the digits of Save and Run, nothing stored, refused where a Run or a Save would refuse."""
from __future__ import annotations

import pytest

from app.v2 import react_trial
from app.workbook import calculation_methods as methods
from tests.run_clone_csrf import post_valid_csrf
from tests.test_b2_one_save import (  # noqa: F401  (client and new_workspace are fixtures)
    CELLS, URL, body, client, cost_lines, documents, everything, project, scenario, workspace)
from tests.test_n05_scenario_grid import new_workspace  # noqa: F401


@pytest.fixture
def opened(monkeypatch):
    monkeypatch.setattr(methods, "TRIAL_BEFORE_SAVE_ACTIVATION_ENABLED", True)


def hours(kind):
    return [{"field_id": "project_setup.technical.p50_hours", "value": "1611" if kind == "solar" else "3111"}]


def paid_lines(record):
    """Two lines that already have an amount and with it a payment plan; a line that was zero has none."""
    return [line for line in cost_lines(record, 99) if float(line["amount_keur"]) > 7][:2]


def trial(client, sent, **over):  # noqa: F811
    offer = workspace(client, sent["project"])["trial"]
    return client.post(offer["url"], json={**sent, "csrf_token": offer["csrf_token"], **over})


def run(client, record):  # noqa: F811
    page = workspace(client, record.project_code)["workbook"]
    text = post_valid_csrf(client, "/v2/workbook/run", headers={"HX-Request": "true"},
                           data={"project": record.project_code, "workbook_version": page["version"], "content_hash": page["composite_hash"]}).text
    assert workspace(client, record.project_code)["freshness"]["state"] == "CURRENT", text[:900]


def figures(answer, column):
    return {r["key"]: r[column] for r in answer["rows"]}


def same_after_save_and_run(client, record, sent):  # noqa: F811
    before = everything()
    reply = trial(client, sent)
    assert reply.status_code == 200, reply.text[:600]
    tried = reply.json()
    assert everything() == before                                            # not one row of any table
    saved = client.post(URL, json=sent)
    assert saved.status_code == 200 and saved.json()["content_hash"] == tried["version_if_saved"], saved.text[:600]
    run(client, record)
    again = trial(client, body(client, record, {}, cost_lines=paid_lines(record))).json()
    kept = figures(again, "last_raw")
    assert figures(tried, "trial_raw") == kept and kept["project_irr"] is not None
    return tried


def test_closed_it_is_not_offered_and_not_answered(client, monkeypatch):  # noqa: F811
    monkeypatch.setattr(methods, "TRIAL_BEFORE_SAVE_ACTIVATION_ENABLED", False)
    record = project()
    assert "trial" not in workspace(client, record.project_code)
    before = everything()
    assert client.post(react_trial.URL, json=body(client, record, {}, cells=CELLS)).status_code == 404
    assert everything() == before


@pytest.mark.parametrize("kind", ["solar", "wind"])
def test_the_trial_gives_the_digits_of_save_and_run_for_many_kinds_of_change(client, opened, kind):  # noqa: F811
    record = project(kind)
    cells = hours(kind)
    first = trial(client, body(client, record, {}, cells=cells)).json()
    assert first["last_run"] is None and {r["last"] for r in first["rows"]} == {"—"} == {r["difference"] for r in first["rows"]}
    run(client, record)
    tried = same_after_save_and_run(client, record, body(client, record, {}, cells=cells, cost_lines=paid_lines(record)))
    rows = {r["key"]: r for r in tried["rows"]}
    assert rows["project_irr"]["last_raw"] != rows["project_irr"]["trial_raw"] and rows["project_irr"]["difference"].endswith("pp")
    assert tried["saved"] is False and tried["is_a_run"] is False


def test_the_documents_of_other_editors_and_a_scenario_in_use_are_in_the_trial(client, opened):  # noqa: F811
    record = project()
    scenario(client, record, "Lower price", active=True)
    parts = documents(client, record, "merchant_curve", "co2_curve", "contingency_capex", "scenarios")
    tried = same_after_save_and_run(client, record, body(client, record, parts))
    assert tried["scenario"] == "Lower price"


@pytest.mark.parametrize("kind", ["ev_charging", "data_center"])
def test_other_technologies(client, opened, kind):  # noqa: F811
    record = project(kind)
    same_after_save_and_run(client, record, body(client, record, {}, cost_lines=paid_lines(record)))


def test_what_a_save_refuses_the_trial_refuses(client, opened):  # noqa: F811
    record = project()
    sent = body(client, record, {}, cells=CELLS)
    offer = workspace(client, record.project_code)["trial"]["csrf_token"]
    before = everything()
    assert client.post(react_trial.URL, json=sent).status_code == 403                               # the token of Save is not the token of a trial
    assert client.post(URL, json={**sent, "csrf_token": offer}).status_code == 403                  # and the other way round
    assert trial(client, sent, cells=[{**CELLS[0], "value": "many"}]).status_code == 422
    stale = trial(client, sent, content_hash="0" * 64)
    assert stale.status_code == 409 and stale.json()["reload"] is True
    assert everything() == before


def test_a_busy_model_and_a_refused_calculation_store_nothing(client, opened, monkeypatch):  # noqa: F811
    from app.runtime import model_execution
    record = project()
    before, sent = everything(), body(client, record, {}, cells=CELLS)
    for problem, status, code in ((model_execution.ModelExecutionBusy(), 429, "MODEL_BUSY"), (model_execution.ModelExecutionTimeout(), 504, "TRIAL_NOT_FINISHED"),
                                  (ValueError("SHL_MATURITY_RESIDUAL_FAILS_CLOSED"), 422, "TRIAL_REFUSED")):
        async def fails(*_a, **_k):
            raise problem
        monkeypatch.setattr(model_execution, "run_model_process", fails)
        reply = trial(client, sent)
        assert (reply.status_code, reply.json()["code"]) == (status, code) and reply.json()["message"]
    assert everything() == before


def test_a_battery_is_not_offered_and_another_user_gets_nothing(client, opened):  # noqa: F811
    from types import SimpleNamespace
    assert not react_trial.available(SimpleNamespace(project_type="Storage"))
    record = project(user="somebody-else")
    page = client.get("/v2/model-react/workspace", params={"project": record.project_code})
    assert page.status_code == 404 or "trial" not in page.json()
