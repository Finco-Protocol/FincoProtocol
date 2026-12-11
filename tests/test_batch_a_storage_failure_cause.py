"""Batch A / PR A — a refused Storage Run reports its real dispatch cause (end-of-life SoH, SoC closure, useful life), never the
debt-tenor prefix the clean authority adds from the input shape. Creator-made synthetic Storage projects; nothing is committed.
The decision is unchanged (same refusal, same ledger code); only the reviewed wording, allow-listed code and editor pointer change.
"""
from __future__ import annotations

import copy
import json
import uuid

import pytest

from tests.test_batch_a_run_failure_locator import LEAK_PROBES
from tests.test_model_decision_workspace_v2 import env  # noqa: F401

from tests.test_finco53_bess_creator_lifecycle import released, _projection, _save  # noqa: F401
from tests.test_finco53a_bess_export import _project as _storage_project


def _storage_run_json(env, record):
    from tests.bess_run_confirmation import confirm_through_offer
    from tests.run_clone_csrf import post_valid_csrf
    from tests.test_model_financing_f2 import _workbook_tokens

    def post():
        return post_valid_csrf(env.client, "/v2/workbook/run", headers={"Accept": "application/json"}, follow_redirects=False,
                               data=dict(project=record.project_code, run_intent_id=str(uuid.uuid4()),
                                         **_workbook_tokens(env, record.project_code)))
    response = post()
    if response.status_code == 409 and response.json().get("bess_run_confirmation"):
        confirm_through_offer(env, record.project_code)
        response = post()
    return response


def _mutate(case, contract):
    configuration = contract["configuration"]
    battery = configuration["battery"]
    if case == "soh":
        battery["minimum_soh"], battery["calendar_loss_per_year"] = 0.999999, 0.2
    elif case == "closing":
        for row in configuration["dispatch"]:
            row["charge_mw"] = 0
        configuration["dispatch"][5]["discharge_mw"] = 1
    elif case == "life":
        battery["useful_life_years"] = 1
    return contract


@pytest.mark.parametrize("case, code", (("soh", "BESS_MINIMUM_SOH_BREACHED"), ("closing", "BESS_DISPATCH_SOC_INFEASIBLE"),
                                        ("life", "BESS_USEFUL_LIFE_EXCEEDED")))
def test_storage_dispatch_refusal_reports_its_real_cause_not_the_debt_tenor_prefix(released, case, code):
    record = _storage_project(released, name=f"Batch A {case}")
    projection = _projection(released, record)
    assert _save(released, record, _mutate(case, copy.deepcopy(projection["contract"])), projection).status_code == 303
    response = _storage_run_json(released, record)
    body = response.json()
    assert response.status_code == 409 and body["outcome"] == "FAILED" and body["error_code"] == "ENGINE_FAILED"
    assert body["reason_code"] == code, body
    assert "tenor" not in body["message"].lower(), body["message"]
    assert body["locator"] == {"kind": "STORAGE_CONTRACT", "editor": {"href": "#inputs/technical", "label": "Technical (Storage panel)"}}
    for probe in LEAK_PROBES + ("BESS_SOH:", "BESS_CLOSING_SOC:", "BESS_USEFUL_LIFE:", "no silent capacity clamp", "paid replacement required"):
        assert probe not in json.dumps(body), probe
    from tests.test_finco53g_bess_activation import _history_count
    assert _history_count(record) == 0


def test_storage_control_contract_still_commits(released):
    record = _storage_project(released, name="Batch A control")
    projection = _projection(released, record)
    assert _save(released, record, copy.deepcopy(projection["contract"]), projection).status_code == 303
    assert _storage_run_json(released, record).json()["outcome"] == "COMMITTED"
