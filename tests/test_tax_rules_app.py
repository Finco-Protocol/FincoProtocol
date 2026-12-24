"""Tax rules by year in the real application: saved, run, shown, exported, refused by name; closed by default. Synthetic rules."""
from __future__ import annotations

import json
from io import BytesIO

import pytest
from openpyxl import load_workbook

from app.workbook import calculation_methods as methods
from tests.model_mutation_csrf import post_valid_mutation
from tests.run_clone_csrf import post_valid_csrf
from tests.test_model_decision_workspace_v2 import env  # noqa: F401  (fixture)
from tests.test_model_financing_f2 import _workbook_tokens, run, save
from tests.test_sc34_statements_drilldown import history

FIELD, SWITCH = "tax.assumptions.rules_by_year", "TAX_RULES_BY_YEAR_ACTIVATION_ENABLED"
ROW = {"from_year": 2025, "rate_kind": "by_profit", "bands": [{"up_to_keur": 500, "pct": 9}, {"up_to_keur": None, "pct": 20}], "loss_years": 5,
       "source": "Synthetic example, article 1", "owner_rate_cap_pct": 5, "owner_loan_ratio": 2,
       "interest_limit": {"ebitda_pct": 30, "floor_keur": 500, "carry_years": 3}}
RULES = {"version": 1, "at_the_end": "write_off", "write_off_pct": {}, "rows": [ROW]}


@pytest.fixture
def opened(monkeypatch):
    monkeypatch.setattr(methods, SWITCH, True)


def _page(env, record):  # noqa: F811
    return env.client.get("/v2/model-react/tax/rules", params={"project": record.project_code}).json()


def _run_text(env, record):  # noqa: F811
    return post_valid_csrf(env.client, "/v2/workbook/run", headers={"HX-Request": "true"},
                           data=dict(project=record.project_code, **_workbook_tokens(env, record.project_code))).text


def test_closed_the_rules_are_neither_shown_nor_saved(env):  # noqa: F811
    record = env.create("solar")
    assert _page(env, record) == {"ok": True, "offered": False}
    assert "not available now" in save(env, record, json.dumps(RULES), field=FIELD).text
    assert _page(env, record)["offered"] is False


@pytest.mark.parametrize("kind", ["solar", "ev_charging"])
def test_saved_run_shown_exported_and_closed_again(env, opened, monkeypatch, kind):  # noqa: F811
    record = env.create(kind)
    before, _ = run(env, record)
    page = _page(env, record)
    assert page["available"] is True and page["saved"] == "" and page["run"] is None and page["classes"] and page["years"][0] < page["years"][1]
    for bad, words in (({**RULES, "rows": [{**ROW, "source": ""}]}, "where this rule comes from"), ({**RULES, "rows": []}, "at least one row"),
                       ({**RULES, "country": "X"}, "must have exactly")):
        assert words in save(env, record, json.dumps(bad), field=FIELD).text
    assert save(env, record, json.dumps(RULES), field=FIELD).status_code == 200 and len(history(record)) == 1          # Save is not a Run
    ws, _ = run(env, record)
    assert ws.last_runtime_composite_hash != before.last_runtime_composite_hash and len(history(record)) == 2
    shown = _page(env, record)["run"]
    assert shown["stale"] is False and shown["method_id"] == "TAX_RULES_BY_YEAR_V1"
    assert "tax_rules" not in before.last_financial_statements

    from app.run_integrity import CheckStatus, run_integrity_checks
    kept = history(record)[-1].integrity_evidence
    assert [(c.check_id, c.reason) for c in run_integrity_checks(kept).checks if c.status is CheckStatus.FAIL] == []
    assert kept["tax_rules"]["years"][-1]["tax"] == pytest.approx(shown["years"][-1]["tax_keur"], abs=.01)
    from app.v2 import diagnostics_dx_checks as dx
    facts = dx.Facts.from_workspace(ws, digest_ok=True)
    for name, evaluator in dx.EVALUATORS.items():
        periods, _ = evaluator(facts)
        assert not [p for p in periods if p["status"] == dx.FAIL], name

    file = post_valid_mutation(env.client, "/v2/workbook/export", data={"project": record.project_code})
    assert file.status_code == 200
    text = {str(c) for sheet in load_workbook(BytesIO(file.content), read_only=True) for line in sheet.iter_rows(values_only=True) for c in line if isinstance(c, str)}
    assert "Tax by year, from the user's own rules" in text and ROW["source"] in text

    monkeypatch.setattr(methods, SWITCH, False)
    assert _page(env, record)["available"] is False
    assert "not available now" in _run_text(env, record) and len(history(record)) == 2
    assert save(env, record, "", field=FIELD).status_code == 200
    again, _ = run(env, record)
    assert again.last_sponsor_schedule["summary"] == before.last_sponsor_schedule["summary"]


def test_years_without_a_rule_and_a_missing_class_are_named(env, opened):  # noqa: F811
    record = env.create("solar")
    save(env, record, json.dumps({**RULES, "rows": [{**ROW, "from_year": 2045}]}), field=FIELD)
    assert "There is no rule for the first years" in _run_text(env, record)
    save(env, record, json.dumps({**RULES, "write_off_pct": {"soft_costs": 10}}), field=FIELD)
    assert "entered for some kinds of cost and missing for others" in _run_text(env, record) and history(record) == []


def test_a_battery_keeps_its_own_tax():
    from app.workbook import tax_rules
    with pytest.raises(ValueError, match="TAX_RULES_TECHNOLOGY"):
        tax_rules.apply(None, {tax_rules.SNAPSHOT_KEY: json.dumps(RULES)}, project_type="Storage")
