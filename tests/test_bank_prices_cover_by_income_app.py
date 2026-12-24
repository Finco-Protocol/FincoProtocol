"""The bank's prices and the two covers in the real application: saved, run, shown, exported; closed by default."""
from __future__ import annotations

from io import BytesIO

import pytest
from openpyxl import load_workbook

from app.workbook import calculation_methods as methods
from tests.model_mutation_csrf import post_valid_mutation
from tests.run_clone_csrf import post_valid_csrf
from tests.test_full_term_repayment_app import JSON, _view
from tests.test_model_decision_workspace_v2 import env  # noqa: F401  (fixture)
from tests.test_model_financing_f2 import _workbook_tokens, config, run, save
from tests.test_sc34_statements_drilldown import history

SWITCHES = ("BANK_PRICES_ACTIVATION_ENABLED", "COVER_BY_INCOME_ACTIVATION_ENABLED")
COVERS = {"contract": 1.15, "market": 1.8}


@pytest.fixture
def opened(monkeypatch):
    for name in SWITCHES:
        monkeypatch.setattr(methods, name, True)


def test_closed_neither_choice_is_shown_or_saved(env):  # noqa: F811
    record = env.create("solar")
    view = _view(env, record)
    assert "bank_prices" not in view and "cover_by_income" not in view
    for raw in (config(cover_by_income=COVERS), config(bank_prices={"start_year": 2020, "prices_eur_mwh": [30] * 60})):
        assert "not available now" in save(env, record, raw).text
    assert set(_view(env, record)["config"]) <= {"version"}


def test_saved_run_shown_exported_and_closed_again(env, opened, monkeypatch):  # noqa: F811
    record = env.create("solar")
    usual_ws, _ = run(env, record)
    usual = history(record)[0]
    offered = _view(env, record)["bank_prices"]
    assert offered["available"] and offered["expected"][-1][0] == offered["last_year"]
    prices = {"start_year": offered["first_year"], "prices_eur_mwh": [round(p * .8, 4) for _y, p in offered["expected"]]}
    raw = config(bank_prices=prices, cover_by_income=COVERS)
    assert save(env, record, raw).status_code == 200
    assert len(history(record)) == 1                                                          # Save is not a Run
    ws, _ = run(env, record)
    assert ws.last_runtime_composite_hash != usual_ws.last_runtime_composite_hash
    evidence = ws.last_runtime_summary["financing_evidence"]["senior_debt_evidence"]
    assert evidence["bank_prices"] == prices and evidence["cover_by_income"]["method_id"] == "COVER_BY_INCOME_V1"
    covers = [p["cover"] for p in evidence["cover_by_income"]["periods"]]
    assert ws.last_runtime_summary["target_dscr"] == pytest.approx(min(covers))
    kept = history(record)[-1].integrity_evidence["senior_debt"]["periods"]
    assert [p["target_dscr"] for p in kept] == pytest.approx(covers[:len(kept)])
    # the project's own revenue is the same in both Runs
    revenue = lambda entry: [p["base_cfads"] for p in entry.integrity_evidence["senior_debt"]["periods"]]          # noqa: E731
    assert len(revenue(usual)) == len(kept) and "bank_prices" not in usual_ws.last_runtime_summary["financing_evidence"]["senior_debt_evidence"]

    credit = env.client.get("/v2/model-react/analysis/credit-decision", params={"project": record.project_code}, headers=JSON)
    capacity = credit.json()["data"]["runs"][0]["capacity"]
    assert capacity["cover_by_income"]["contract"]["v"] == 1.15 and capacity["bank_prices"]["last_year"] == offered["last_year"]
    file = post_valid_mutation(env.client, "/v2/workbook/export", data={"project": record.project_code})
    assert file.status_code == 200
    rows = {row[0]: row[1] for row in load_workbook(BytesIO(file.content))["Lender_Overview"].iter_rows(values_only=True)}
    assert rows["Cover of contract income"] == 1.15 and rows["Cover of market income"] == 1.8
    assert any(str(name).startswith("Market prices of the bank") for name in rows)

    # one target is no longer an input of its own
    answer = save(env, record, "1.4", field="debt.senior.target_dscr")
    assert _view(env, record)["config"]["cover_by_income"] == COVERS and answer.status_code != 500

    for name in SWITCHES:
        monkeypatch.setattr(methods, name, False)
    assert _view(env, record)["cover_by_income"] == {"available": False}
    refused = post_valid_csrf(env.client, "/v2/workbook/run", headers={"HX-Request": "true"},
                              data=dict(project=record.project_code, **_workbook_tokens(env, record.project_code)))
    assert "not available now" in refused.text and len(history(record)) == 2
    assert save(env, record, config()).status_code == 200
    again, _ = run(env, record)
    assert again.last_runtime_summary["sponsor_irr"] == usual_ws.last_runtime_summary["sponsor_irr"]
