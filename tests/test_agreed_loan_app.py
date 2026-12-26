"""The agreed-loan analysis of a saved Run in the real application: closed by default, reads only, same figures on screen and in Excel."""
from __future__ import annotations

import json
from io import BytesIO

import pytest
from openpyxl import load_workbook

from app import project_factories as pf
from app.workbook import calculation_methods as methods
from tests.test_model_decision_workspace_v2 import env  # noqa: F401  (fixture)
from tests.test_model_financing_f2 import run
from tests.test_sc34_statements_drilldown import history

BASE = "/v2/model-react/analysis/agreed-loan"
HEADERS = {"x-finco-react-request": "1", "accept": "application/json"}


@pytest.fixture
def opened(monkeypatch):
    monkeypatch.setattr(methods, "AGREED_LOAN_STRESS_ACTIVATION_ENABLED", True)


def _get(env, record, path="", **params):  # noqa: F811
    return env.client.get(BASE + path, params={"project": record.project_code, **params}, headers=HEADERS)


def _stored(record):
    from app.persistence.workspace_repository import get_workspace_state
    ws = get_workspace_state("decision-user", record.project_id)
    return repr(ws), [repr(e) for e in history(record)]


@pytest.mark.parametrize("path", ["/runs", "", "/export"])
def test_the_closed_analysis_starts_nothing(env, monkeypatch, path):  # noqa: F811
    monkeypatch.setattr(methods, "AGREED_LOAN_STRESS_ACTIVATION_ENABLED", False)
    record = env.create("solar")
    monkeypatch.setattr("app.runtime.model_execution.run_model_process", lambda *a, **k: pytest.fail("a calculation was started"))
    answer = _get(env, record, path, run="anything")
    assert (answer.status_code, answer.json()["code"]) == (404, "AGREED_LOAN_NOT_AVAILABLE")
    catalog = env.client.get("/v2/model-react/analysis/sensitivity/catalog", params={"project": record.project_code}, headers=HEADERS)
    assert catalog.status_code == 200 and "agreed_loan" not in catalog.json()


def test_a_run_with_several_sales_contracts_is_tested_with_its_own_contracts(env, opened):  # noqa: F811
    from app.persistence.workspace_repository import get_workspace_state, save_workspace_state
    from app.workbook.revenue_multistream import SNAPSHOT_KEY
    from tests.test_agreed_loan_contracts import contracts

    record = env.create("solar")
    ws = get_workspace_state("decision-user", record.project_id)
    book = contracts(pf.create_generic_solar_reference(), "solar")
    for row in book["streams"]:
        row.pop("price_curve", None)                      # prices by row belong to the calendar of the older templates
    raw = json.dumps(book)
    snapshot = ws.draft_snapshot | {SNAPSHOT_KEY: raw}
    save_workspace_state(user_id="decision-user", project_id=record.project_id, project_code=record.project_code, draft_snapshot=snapshot,
                         saved_snapshot=snapshot)
    run(env, record)
    before = _stored(record)
    history_id = _get(env, record, "/runs").json()["runs"][0]["history_id"]
    answer = _get(env, record, run=history_id, driver="contract_price", levels="0,-30")
    assert answer.status_code == 200, answer.text[:400]
    body = answer.json()
    zero, low = body["result"]["cases"]
    assert zero["summary"]["sponsor_irr"] == pytest.approx(
        history(record)[0].integrity_evidence["sponsor"]["reported"]["total_sponsor_xirr"], abs=1e-9)
    assert low["periods"][0]["revenue_keur"] < zero["periods"][0]["revenue_keur"] and low["summary"]["min_dscr"] < zero["summary"]["min_dscr"]
    assert [p["due_keur"] for p in low["periods"]] == [p["due_keur"] for p in zero["periods"]]
    assert zero["summary"]["llcr"] is None and ["Loan life cover (LLCR)", "No discount rate for LLCR is set in this Run."] in body["view"]["loan"]
    assert _stored(record) == before


@pytest.mark.parametrize("kind", ["solar", "wind"])
def test_a_saved_run_keeps_its_loan_and_nothing_is_stored(env, opened, kind):  # noqa: F811
    record = env.create(kind)
    run(env, record)
    before = _stored(record)
    listed = _get(env, record, "/runs").json()
    assert len(listed["runs"]) == 1 and [d["key"] for d in listed["drivers"]] == ["price", "contract_price", "market_price", "opex"]
    history_id = listed["runs"][0]["history_id"]

    answer = _get(env, record, run=history_id, driver="price", levels="0,-15,-40")
    assert answer.status_code == 200, answer.text[:400]
    body = answer.json()
    zero, mild, hard = body["result"]["cases"]
    evidence = history(record)[0].integrity_evidence
    assert body["run"]["evidence_digest"] == evidence["digest"] and body["run"]["history_id"] == history_id
    assert body["result"]["method"] == "AGREED_LOAN_STRESS_V1" and body["result"]["largest_difference_from_run"] <= 1e-6
    # the loan is the one stored with the Run, to the last figure
    due = {p["period_index"]: p["interest"] + p["principal"] for p in evidence["senior_debt"]["periods"]}
    for case in (zero, mild, hard):
        for p in case["periods"]:
            assert p["due_keur"] == pytest.approx(due.get(p["period"], 0.0), abs=1e-6)
    assert zero["complete"] and zero["outcome"] == "PAID_ON_TIME"
    assert zero["summary"]["sponsor_irr"] == pytest.approx(evidence["sponsor"]["reported"]["total_sponsor_xirr"], abs=1e-9)
    assert hard["summary"]["min_dscr"] < mild["summary"]["min_dscr"] < zero["summary"]["min_dscr"]
    assert not hard["complete"] and hard["summary"]["first_unpaid_date"] and hard["summary"]["highest_overdue_keur"] > 0
    assert all(p["distribution_keur"] == 0 for p in hard["periods"] if p["overdue_keur"] > 0)
    assert _stored(record) == before

    # Excel: the same request, the same digest, the same figures
    file = _get(env, record, "/export", run=history_id, driver="price", levels="0,-15,-40")
    assert file.status_code == 200 and file.headers["x-finco-result-digest"] == body["result_digest"]
    book = load_workbook(BytesIO(file.content))
    assert book.sheetnames == ["Summary", "Loan as agreed", "Case 1 (no change)", "Case 2 (-15%)", "Case 3 (-40%)"]
    summary = {row[0]: row[1:] for row in book["Summary"].iter_rows(values_only=True) if row[0]}
    assert summary["Method"][0] == "AGREED_LOAN_STRESS_V1" and summary["This result (SHA-256)"][0] == body["result_digest"]
    assert summary["Highest overdue (kEUR)"][:3] == pytest.approx([c["summary"]["highest_overdue_keur"] for c in body["result"]["cases"]])
    assert summary["Total sponsor IRR"][:3] == pytest.approx([c["summary"]["sponsor_irr"] for c in body["result"]["cases"]])
    assert summary["Returns"][0] == "Complete" and summary["Returns"][2].startswith("Failed case")
    head, *rows = book["Case 3 (-40%)"].iter_rows(values_only=True)
    for name, key in (("Overdue at the end of the period (kEUR)", "overdue_keur"), ("Paid to equity (kEUR)", "distribution_keur")):
        assert [r[head.index(name)] for r in rows] == pytest.approx([p[key] for p in hard["periods"]])
    assert _stored(record) == before


def test_a_saved_change_does_not_reach_the_loan_and_an_older_run_is_refused(env, opened):  # noqa: F811
    from app.workbook.input_set import ProjectInputSet
    from tests.test_model_financing_f2 import config, save
    record = env.create("solar")
    ws, _ = run(env, record)
    old = history(record)[0].history_id
    first = _get(env, record, run=old, levels="0,-20").json()
    n = ProjectInputSet.from_snapshot(ws.draft_snapshot).to_projectinputs().financing.senior_tenor_years * 2
    assert save(env, record, config(lender_case="P_50", targets=[1.4] * n, rates_pct=[6.5] * n)).status_code == 200
    # saved but not run: the chosen Run still has its own inputs
    assert _get(env, record, run=old, levels="0,-20").json()["result_digest"] == first["result_digest"]
    run(env, record)
    new = history(record)[-1].history_id
    later = _get(env, record, run=new, levels="0,-20")
    assert later.status_code == 200 and later.json()["result"]["loan"] != first["result"]["loan"]
    # the older Run keeps its results only, so its loan is refused instead of being guessed from the new inputs
    refused = _get(env, record, run=old, levels="0,-20")
    assert (refused.status_code, refused.json()["code"]) == (422, "AGREED_LOAN_INPUTS_NOT_KEPT")


def _scenario(env, record, name, overrides):  # noqa: F811
    from app.persistence.scenarios_repository import list_scenarios, update_scenario_overrides
    from tests.model_mutation_csrf import post_valid_mutation
    assert post_valid_mutation(env.client, "/v2/workbook/scenarios/create", headers={"HX-Request": "true"},
                               data={"project": record.project_code, "scenario_name": name}).status_code == 200
    scenario = next(s for s in list_scenarios("decision-user", record.project_id) if s.scenario_name == name)
    assert post_valid_mutation(env.client, "/v2/workbook/scenarios/select", headers={"HX-Request": "true"},
                               data={"project": record.project_code, "scenario_id": scenario.scenario_id}).status_code == 200
    if overrides:
        assert update_scenario_overrides("decision-user", scenario.scenario_id, overrides)
    return scenario


def test_a_scenario_run_uses_the_inputs_of_that_run(env, opened):  # noqa: F811
    from app.persistence.scenarios_repository import archive_scenario, update_scenario_overrides
    record = env.create("solar")
    run(env, record)
    scenario = _scenario(env, record, "Lower price", {"tariff_eur_mwh": 52.0})
    run(env, record)
    listed = _get(env, record, "/runs").json()["runs"]
    fresh = next(r for r in listed if r["scenario"] == "Lower price")
    assert fresh["usable"]
    answer = _get(env, record, run=fresh["history_id"], levels="0,-10")
    assert answer.status_code == 200, answer.text[:400]
    evidence = next(e for e in history(record) if e.history_id == fresh["history_id"]).integrity_evidence
    zero = answer.json()["result"]["cases"][0]["summary"]
    assert zero["sponsor_irr"] == pytest.approx(evidence["sponsor"]["reported"]["total_sponsor_xirr"], abs=1e-9)
    # the scenario is changed, or put away: its Run keeps results only
    for change in (lambda: update_scenario_overrides("decision-user", scenario.scenario_id, {"tariff_eur_mwh": 50.0}),
                   lambda: archive_scenario("decision-user", scenario.scenario_id)):
        assert change()
        refused = _get(env, record, run=fresh["history_id"], levels="0,-10")
        assert (refused.status_code, refused.json()["code"]) == (422, "AGREED_LOAN_INPUTS_NOT_KEPT")
        assert not next(r for r in _get(env, record, "/runs").json()["runs"] if r["history_id"] == fresh["history_id"])["usable"]


def test_a_scenario_put_away_or_damaged_closes_its_own_run_only(env, opened):  # noqa: F811
    from app.persistence.db import get_connection
    from app.persistence.scenarios_repository import archive_scenario
    record = env.create("solar")
    base = run(env, record)[0]
    assert base is not None
    first = history(record)[0].history_id
    away = _scenario(env, record, "Put away", {})
    run(env, record)
    with get_connection() as connection:                   # an unreadable scenario record
        connection.execute("UPDATE scenarios SET overrides_json = '{broken' WHERE scenario_id = ?", (away.scenario_id,))
        connection.commit()
    listing = _get(env, record, "/runs")
    assert listing.status_code == 200
    usable = {r["scenario"]: r["usable"] for r in listing.json()["runs"]}
    assert usable["Put away"] is False and sum(usable.values()) == 1
    newest = history(record)[-1].history_id
    refused = _get(env, record, run=newest, levels="0,-10")
    assert (refused.status_code, refused.json()["code"]) == (422, "AGREED_LOAN_INPUTS_NOT_KEPT")
    assert _get(env, record, run=first, levels="0").status_code == 200
    with get_connection() as connection:
        connection.execute("UPDATE scenarios SET overrides_json = '{}' WHERE scenario_id = ?", (away.scenario_id,))
        connection.commit()
    again = {r["scenario"]: r["usable"] for r in _get(env, record, "/runs").json()["runs"]}
    assert again["Put away"] is True
    assert archive_scenario("decision-user", away.scenario_id)          # nothing else changed
    assert {r["scenario"]: r["usable"] for r in _get(env, record, "/runs").json()["runs"]}["Put away"] is False


def test_a_run_with_costs_by_month_gives_its_own_figures_again(env, opened):  # noqa: F811
    from tests.test_model_react_rcm_capex_profile_v1 import _profile
    record = env.create("solar")
    usual, _ = run(env, record)
    _profile(record)
    monthly, _ = run(env, record)
    assert monthly.last_runtime_summary["sponsor_irr"] != usual.last_runtime_summary["sponsor_irr"]
    entry = history(record)[-1]
    answer = _get(env, record, run=entry.history_id, levels="0,-10")
    assert answer.status_code == 200, answer.text[:400]
    zero = answer.json()["result"]["cases"][0]["summary"]
    assert zero["sponsor_irr"] == pytest.approx(entry.integrity_evidence["sponsor"]["reported"]["total_sponsor_xirr"], abs=1e-9)


def test_an_input_that_shows_only_in_a_changed_case_is_not_taken_from_another_state(env, opened):  # noqa: F811
    """The years for which losses can be used change nothing in this Run, only in a weak case. Its stored figures cannot show the difference."""
    from dataclasses import replace
    from app.persistence.workspace_repository import get_workspace_state
    from app.services.agreed_loan_service import AgreedLoanRefusal, load_saved_run
    record = env.create("solar")
    run(env, record)
    ws, entry = get_workspace_state("decision-user", record.project_id), history(record)[0]
    assert load_saved_run(record=record, owner="decision-user", ws=ws, history_id=entry.history_id)
    other = replace(ws, last_runtime_snapshot={**ws.last_runtime_snapshot, "tax_loss_carryforward_years": "25"})
    assert other.last_runtime_snapshot != ws.last_runtime_snapshot
    with pytest.raises(AgreedLoanRefusal) as failure:
        load_saved_run(record=record, owner="decision-user", ws=other, history_id=entry.history_id)
    assert failure.value.code == "AGREED_LOAN_INPUTS_NOT_KEPT"


def test_a_run_with_a_changed_record_is_refused(env, opened):  # noqa: F811
    record = env.create("solar")
    run(env, record)
    entry = history(record)[0]
    evidence = json.loads(json.dumps(entry.integrity_evidence))
    evidence["senior_debt"]["periods"][3]["principal"] += 1.0
    from app.services.agreed_loan_service import AgreedLoanRefusal, load_saved_run
    from app.persistence.workspace_repository import get_workspace_state
    from dataclasses import replace
    ws = get_workspace_state("decision-user", record.project_id)
    broken = replace(entry, integrity_evidence=evidence)
    with pytest.MonkeyPatch.context() as patch:
        patch.setattr("app.persistence.run_history_repository.get_run_history_entry", lambda *a: broken)
        with pytest.raises(AgreedLoanRefusal) as failure:
            load_saved_run(record=record, owner="decision-user", ws=ws, history_id=entry.history_id)
    assert failure.value.code == "AGREED_LOAN_RUN_DAMAGED"


@pytest.mark.parametrize("params,status,code", [
    (dict(run=""), 404, "AGREED_LOAN_RUN_NOT_FOUND"), (dict(run="unknown"), 404, "AGREED_LOAN_RUN_NOT_FOUND"),
    (dict(driver="rate"), 422, "AGREED_LOAN_DRIVER_UNKNOWN"), (dict(levels="0,0"), 422, "AGREED_LOAN_LEVELS_INVALID"),
    (dict(levels="0,1,2,3,4,5"), 422, "AGREED_LOAN_LEVELS_INVALID"), (dict(levels="-99"), 422, "AGREED_LOAN_LEVELS_INVALID")])
def test_unusable_requests_are_refused_in_plain_words(env, opened, params, status, code):  # noqa: F811
    record = env.create("solar")
    answer = _get(env, record, **params)
    assert (answer.status_code, answer.json()["code"]) == (status, code) and answer.json()["message"].endswith(".")


@pytest.mark.parametrize("kind", ["data_center", "ev_charging"])
def test_other_technologies_are_not_offered_it(env, opened, kind):  # noqa: F811
    record = env.create(kind)
    answer = _get(env, record, "/runs")
    assert answer.status_code in (404, 409) and answer.json()["ok"] is False


def test_a_busy_model_engine_is_told_and_nothing_waits(env, opened, monkeypatch):  # noqa: F811
    from app.runtime.model_execution import ModelExecutionBusy
    record = env.create("solar")
    run(env, record)

    async def busy(*_a, **_k):
        raise ModelExecutionBusy
    monkeypatch.setattr("app.runtime.model_execution.run_model_process", busy)
    answer = _get(env, record, run=history(record)[0].history_id)
    assert (answer.status_code, answer.json()["code"], answer.headers["retry-after"]) == (429, "MODEL_BUSY", "5")


def test_inputs_that_give_another_run_are_refused():
    from app import project_factories as pf
    from app.run_integrity import build_run_integrity_evidence
    from app.services.agreed_loan_service import changed_inputs, run_agreed_loan_cases
    from app.services.production_financial_authority import run_clean_production
    project = pf.create_generic_solar_reference()
    evidence = json.loads(json.dumps(build_run_integrity_evidence(run_clean_production(project, project_type="solar")), default=str))
    assert "refused" not in run_agreed_loan_cases("solar", project, evidence, None, "price", (0.0,))
    refused = run_agreed_loan_cases("solar", changed_inputs(project, "opex", 0.1), evidence, None, "price", (0.0,))["refused"]
    assert refused["code"] == "AGREED_LOAN_RUN_NOT_REPRODUCED"
