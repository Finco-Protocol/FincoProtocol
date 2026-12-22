"""N-01: every sensitivity, matrix and Goal Seek case says what happened to the senior loan, from that case's own run.

The loan amount and the last repayment date are compared with an independent ``run_project`` on inputs shocked here, not by the
service. The figures of the analysis itself are unchanged. Synthetic data only.
"""
from __future__ import annotations

from dataclasses import fields, replace

import pytest

from app.services.case_debt import basis_of, case_debt, debt_view
from tests.test_model_decision_workspace_v2 import env as decision_env  # noqa: F401
from tests.test_model_react_rcm_goal_seek_v1 import call, env as goal_env  # noqa: F401
from tests.test_model_react_rcm_sensitivity_v1 import OWNER, env, get  # noqa: F401


def _inputs(record):
    """The unshocked inputs exactly as a Run of the saved project gets them; the tests apply the shocks themselves."""
    from app.persistence.workspace_repository import get_workspace_state
    from app.services import sensitivity_matrix as svc
    ws = get_workspace_state(record.user_id, record.project_id)
    basis = svc.resolve_basis(workspace_owner=record.user_id, project_record=record, ws=ws, scenario_id=None)
    pi, pis, _info = svc.pre_financing_inputs(basis, [])
    return svc.materialise_financing(basis, pi, pis)


def _run(pi, kind):
    from app.api.project_runner import run_project
    from app.services.sensitivity_matrix import RUNTIME_KEYS
    return run_project(RUNTIME_KEYS[kind], "Base", project_inputs_override=pi)


def _truth(result):
    evidence = result["financing_evidence"]["senior_debt_evidence"]
    return result["kpis"]["senior_debt_keur"], evidence["repayment"]["actual_payoff_date"]


def _scaled_capex(pi, factor):
    from finco_core.inputs._models import CapexItem
    items = {f.name: getattr(pi.capex, f.name) for f in fields(pi.capex)}
    return replace(pi, capex=replace(pi.capex, **{
        k: replace(v, amount_keur=v.amount_keur * factor) if isinstance(v, CapexItem) else v * factor
        for k, v in items.items() if isinstance(v, (CapexItem, int, float)) and not isinstance(v, bool)}))


def _loan_result(**repayment):
    return {"kpis": {"senior_debt_keur": 100.0}, "financing_evidence": {"senior_debt_evidence": {
        "status": "RECORDED", "sizing": {"debt_size_keur": 100.0, "debt_sizing_mode": "flat_dscr_sculpted"},
        "repayment": {"actual_payoff_date": "2041-12-31", "payoff_status": "EXTINGUISHED_BEFORE_CONTRACTUAL_MATURITY", **repayment}}}}


def test_no_loan_failed_missing_and_not_repaid_are_told_apart():
    none = {"kpis": {"senior_debt_keur": 0.0}, "financing_evidence": {"senior_debt_evidence": {"status": "NOT_APPLICABLE_NO_SENIOR"}}}
    cases = [{"debt": case_debt(_loan_result())}, {"debt": case_debt(none)}, {"debt": case_debt({"kpis": {"senior_debt_keur": 5.0}})}, {"error": "X"}, None,
             {"debt": case_debt(_loan_result(actual_payoff_date=None, payoff_status="NOT_EXTINGUISHED_AT_CONTRACTUAL_MATURITY"))}]
    shown = [debt_view(c) for c in cases]
    assert [(s["status"], s["loan"], s["last_repayment"]) for s in shown] == [
        ("DEBT", "100 kEUR", "31 Dec 2041"), ("NO_DEBT", "No loan", "No loan"), ("MISSING", "Not available", "Not available"),
        ("FAILED", "Failed", "Failed"), ("NO_CASE", "—", "—"), ("DEBT", "100 kEUR", "Not fully repaid")]
    assert all(s["loan_keur"] is None for s in shown[1:5]), "a loan that is not known is never a zero"
    assert [basis_of([c])["key"] for c in cases] == ["RECALCULATED", "NO_DEBT", "UNKNOWN", "UNKNOWN", "UNKNOWN", "RECALCULATED"]
    assert basis_of(cases)["key"] == "MIXED"


@pytest.mark.parametrize("kind", ["solar", "wind", "data_center"])
def test_a_cost_case_shows_the_loan_of_its_own_run(env, kind):  # noqa: F811
    record = env.create(kind)
    body = get(env.client, "strip", project=record.project_code, driver="capex", levels="-10,0,10").json()
    assert body["ok"], body
    assert body["debt_basis"]["key"] == "RECALCULATED" and "not a stress test" in body["debt_basis"]["text"]
    pi, seen = _inputs(record), []
    for row in body["rows"]:
        if row["status"] == "FAILED":        # the model refuses this case; no loan may be shown for it
            assert kind == "data_center" and row["debt"] == debt_view({"error": "X"})
            with pytest.raises(Exception, match="SHL_MATURITY_RESIDUAL_FAILS_CLOSED"):
                _run(_scaled_capex(pi, 1 + row["level"] / 100), kind)
            continue
        result = _run(_scaled_capex(pi, 1 + row["level"] / 100), kind)
        loan, last = _truth(result)
        assert row["debt"]["loan_keur"] == pytest.approx(loan, abs=1e-6) and row["debt"]["last_repayment_date"] == last
        assert row["values"]["min_dscr"]["raw"] == pytest.approx(result["kpis"]["min_dscr"], abs=1e-12)
        seen.append(loan)
    if kind == "data_center":            # the cash cover, not the cost share, sets this loan
        cost_share = [result["kpis"]["gearing_cap_pct"] * pi.capex.hard_capex_keur * f for f in (0.9, 1.0, 1.1)]
        assert len(seen) == 2 and all(abs(a - b) > 1000 for a, b in zip(seen, cost_share)), "the loan is not cost times gearing"
    else:
        assert seen[0] < seen[1] < seen[2]


def test_the_price_matrix_shows_a_smaller_loan_and_a_later_last_repayment(env):  # noqa: F811
    record = env.create("solar")
    body = get(env.client, "matrix", project=record.project_code, driver_a="tariff", driver_b="opex", metric="min_dscr", grid="3",
               levels_a="-40,-20,0", levels_b="-10,0,10").json()
    assert body["ok"] and body["debt_basis"]["key"] == "RECALCULATED", body
    pi = _inputs(record)
    for cell in body["matrix"]["cells"]:
        shocked = replace(pi, revenue=replace(pi.revenue, ppa_base_tariff=pi.revenue.ppa_base_tariff * (1 + cell["level_a"] / 100)),
                          opex=tuple(replace(o, y1_amount_keur=o.y1_amount_keur * (1 + cell["level_b"] / 100)) for o in pi.opex))
        loan, last = _truth(_run(shocked, "solar"))
        assert cell["debt"]["loan_keur"] == pytest.approx(loan, abs=1e-6) and cell["debt"]["last_repayment_date"] == last
        assert cell["debt"]["min_dscr"] == cell["display"]
    low, base = (next(c["debt"] for c in body["matrix"]["cells"] if (c["level_a"], c["level_b"]) == at) for at in ((-40, 0), (0, 0)))
    assert low["loan_keur"] < base["loan_keur"] and low["last_repayment_date"] > base["last_repayment_date"]


def test_goal_seek_shows_the_loan_at_the_starting_and_at_the_solved_price(goal_env):  # noqa: F811
    from tests.test_model_react_rcm_goal_seek_v1 import baseline_irr_pct

    record = goal_env.create("solar")
    body = call(goal_env.client, "solve", project=record.project_code, target_metric="project_irr",
                target_value=f"{baseline_irr_pct(goal_env, record) + 0.4:.2f}").json()
    assert body["ok"] and body["result"]["solved"], body
    assert body["debt"]["basis"]["key"] == "RECALCULATED"
    pi = _inputs(record)
    for side, price in (("started", body["result"]["started_from"]), ("solved", body["result"]["solved_input_value"])):
        result = _run(replace(pi, revenue=replace(pi.revenue, ppa_base_tariff=price)), "solar")
        loan, last = _truth(result)
        assert (body["debt"][side]["loan_keur"], body["debt"][side]["last_repayment_date"]) == (pytest.approx(loan, abs=1e-6), last)
        assert body["debt"][side]["min_dscr"] == f"{result['kpis']['min_dscr']:.2f}x"


def test_two_entered_loans_keep_their_amounts_and_are_not_called_recalculated(decision_env, monkeypatch):  # noqa: F811
    from app.services import sensitivity_matrix as svc
    from app.v2.sensitivity_matrix_projection import DRIVERS
    from app.persistence.workspace_repository import get_workspace_state
    from tests.test_financing_f37_instrument_su import _two_senior_run

    record, _committed, _rr = _two_senior_run(decision_env, monkeypatch, "solar")
    ws = get_workspace_state("decision-user", record.project_id)
    basis = svc.resolve_basis(workspace_owner="decision-user", project_record=record, ws=ws, scenario_id=None)
    work, failures, *_ = svc.build_all(basis, DRIVERS["tariff"], (-10.0, 0.0, 10.0), DRIVERS["capex"], (0.0,))
    assert not failures
    outputs = svc.run_matrix_points(svc.RUNTIME_KEYS["solar"], [pi for _idx, pi in work])
    assert all("error" not in o for o in outputs), outputs
    commitments = sum(i.commitment_keur for i in work[0][1].financing_collection.instruments)
    maturity = max(i.repayment.maturity_date for i in work[0][1].financing_collection.instruments)
    for output in outputs:
        assert output["debt"]["loan_keur"] == pytest.approx(commitments, abs=0.01)
        assert output["debt"]["last_repayment_date"] == maturity.isoformat()
    assert basis_of(outputs)["key"] == "ENTERED"


def test_reading_the_loan_changes_no_figure(env):  # noqa: F811
    from app.services.sensitivity_execution import run_sensitivity_points
    from app.services.sensitivity_matrix import RUNTIME_KEYS, enrich_kpis, run_matrix_points

    pi = _inputs(env.create("wind"))
    result = _run(pi, "wind")
    assert run_matrix_points(RUNTIME_KEYS["wind"], [pi])[0]["kpis"] == enrich_kpis(result)
    assert run_sensitivity_points(RUNTIME_KEYS["wind"], [pi])[0]["kpis"] == result["kpis"]


def test_the_copied_and_downloaded_tables_say_how_the_loan_was_treated():
    from pathlib import Path
    app = Path(__file__).resolve().parents[1] / "frontend/src/app"
    panel = (app / "analysis/SensitivityPanel.tsx").read_text(encoding="utf-8")
    assert panel.count("const exported = [basisLine(result.debt_basis)") == 2
    assert panel.count("copyTsv(exported)") == 2 and panel.count(", exported)") == 2
    for name in ("whatif/WhatIfPanel.tsx", "workflow/ScenarioWorkspace.tsx", "runs/CompareWorkspace.tsx"):
        assert "{SCENARIO_LOAN_NOTE}" in (app / name).read_text(encoding="utf-8"), name


def test_the_older_result_pages_say_the_same(env):  # noqa: F811
    record = env.create("solar")
    strip = env.client.post("/v2/workbook/scenarios/sensitivity/run", data={"project": record.project_code, "driver": "tariff"})
    assert strip.status_code == 200 and strip.text.count('data-debt-basis="RECALCULATED"') == 1 and "Senior loan" in strip.text
    matrix = env.client.post("/v2/workbook/sensitivity/matrix/run", data={
        "project": record.project_code, "driver_a": "tariff", "driver_b": "opex", "metric": "min_dscr", "grid": "3"})
    assert matrix.status_code == 200 and 'data-debt-basis="RECALCULATED"' in matrix.text and matrix.text.count("data-loan-cell") == 9
