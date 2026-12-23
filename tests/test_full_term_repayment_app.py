"""The choice of the repayment plan in the real application: saved, run, shown, exported; closed by default."""
from __future__ import annotations

from io import BytesIO

import pytest
from openpyxl import load_workbook

from app.workbook import calculation_methods as methods
from tests.model_mutation_csrf import post_valid_mutation
from tests.run_clone_csrf import post_valid_csrf
from tests.test_model_decision_workspace_v2 import env  # noqa: F401  (fixture)
from tests.test_model_financing_f2 import _workbook_tokens, config, run, save
from tests.test_sc34_statements_drilldown import history

FULL = config(repayment="same_cover_full_term")
JSON = {"x-finco-react-request": "1", "accept": "application/json"}


@pytest.fixture
def opened(monkeypatch):
    monkeypatch.setattr(methods, "FULL_TERM_REPAYMENT_ACTIVATION_ENABLED", True)


def _view(env, record):  # noqa: F811
    answer = env.client.get("/v2/model-react/financing/studio", params={"project": record.project_code}, headers=JSON)
    assert answer.status_code == 200, answer.text[:300]
    return answer.json()["bankability"]


def test_closed_the_choice_is_not_shown_and_cannot_be_saved(env):  # noqa: F811
    record = env.create("solar")
    assert "full_term_repayment" not in _view(env, record)
    answer = save(env, record, FULL)
    assert "not available now" in answer.text and "bankability_config_json" not in str(_view(env, record))
    assert "repayment" not in _view(env, record)["config"]


def test_saved_run_shown_exported_and_closed_again(env, opened, monkeypatch):  # noqa: F811
    record = env.create("solar")
    usual_ws, _ = run(env, record)
    assert _view(env, record)["full_term_repayment"] is True
    assert save(env, record, FULL).status_code == 200
    assert history(record)[-1].history_id == history(record)[0].history_id                    # Save is not a Run
    full_ws, _ = run(env, record)
    assert usual_ws.last_runtime_composite_hash != full_ws.last_runtime_composite_hash
    usual, full = (w.last_runtime_summary["financing_evidence"]["senior_debt_evidence"] for w in (usual_ws, full_ws))
    assert "repayment_method" not in usual and full["repayment_method"]["limit"] == "GEARING"
    assert usual["repayment"]["payoff_status"] == "EXTINGUISHED_BEFORE_CONTRACTUAL_MATURITY"
    assert full["repayment"]["actual_payoff_date"] == full["repayment"]["contractual_maturity_date"]
    assert {e.integrity_evidence["digest"] for e in history(record)} and len(history(record)) == 2
    assert full_ws.last_runtime_summary["target_dscr"] == pytest.approx(full["repayment_method"]["cover_used"], abs=1e-3)

    # what the lender sees: the limit, what the lender asks for and the cover used are three different things
    credit = env.client.get("/v2/model-react/analysis/credit-decision", params={"project": record.project_code}, headers=JSON)
    capacity = credit.json()["data"]["runs"][0]["capacity"]
    assert capacity["binding_constraint"]["v"] == "GEARING" and capacity["target_dscr"]["v"] == 1.2
    assert capacity["repayment_method"]["cover_used"]["v"] == full["repayment_method"]["cover_used"]
    assert capacity["dscr_debt_capacity"]["v"] > capacity["gearing_debt_capacity"]["v"]

    file = post_valid_mutation(env.client, "/v2/workbook/export", data={"project": record.project_code})
    assert file.status_code == 200
    rows = {row[0]: row[1] for row in load_workbook(BytesIO(file.content))["Lender_Overview"].iter_rows(values_only=True)}
    assert rows["Repayment method"] == "SAME_COVER_FULL_TERM_V1" and rows["Cover the lender asks for"] == 1.2
    assert rows["Cover used for the repayment plan"] == pytest.approx(full["repayment_method"]["cover_used"])

    # the release closes: the project opens, its Run stays, a new Run is refused with the way out
    monkeypatch.setattr(methods, "FULL_TERM_REPAYMENT_ACTIVATION_ENABLED", False)
    assert _view(env, record)["full_term_repayment"] is False
    refused = post_valid_csrf(env.client, "/v2/workbook/run", headers={"HX-Request": "true"},
                              data=dict(project=record.project_code, **_workbook_tokens(env, record.project_code)))
    assert "not available now" in refused.text and len(history(record)) == 2
    assert save(env, record, config()).status_code == 200
    again, _ = run(env, record)
    assert "repayment_method" not in again.last_runtime_summary["financing_evidence"]["senior_debt_evidence"]
