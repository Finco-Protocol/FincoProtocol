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
    assert basis_of([cases[0], cases[2]])["key"] == "PARTLY", "a case that says nothing is not a different treatment"
    assert [s["treatment"] for s in shown] == ["RECALCULATED", "NO_DEBT", "UNKNOWN", "FAILED", "NO_CASE", "RECALCULATED"]
    assert debt_view({"debt": case_debt(_loan_result(payoff_status=None))})["last_repayment"] == "Not available", "no proof, no date"


def _entered(closing_b, *, commitment_b=60.0, periods=(3, 4)):
    """Two entered loans, 40 and 60 kEUR; both pay twice, the second may keep a balance."""
    dates = [{"period": p, "date": d, "senior_principal_keur": 1.0} for p, d in ((3, "2031-06-30"), (4, "2031-12-31"))]
    loan = lambda size, closing: {"commitment_keur": size, "period_indices": list(periods), "principal_keur": [size / 2, size / 2 - (closing[-1] or 0)],  # noqa: E731
                                  "closing_keur": closing}
    return {"kpis": {"senior_debt_keur": 100.0}, "debt_schedule": {"periods": dates}, "financing_evidence": {
        "senior_debt_evidence": {"status": "UNSUPPORTED_FACILITY_STRUCTURE", "reason": "F3_TWO_SENIOR: per-facility evidence lives in facility_schedules"},
        "facility_schedules": [loan(40.0, [20.0, 0.0]), loan(commitment_b, closing_b)]}}


@pytest.mark.parametrize("closing,commitment,repaid,shown", [
    ([30.0, 0.0], 60.0, True, "31 Dec 2031"),
    ([30.0, 12.5], 60.0, False, "Not fully repaid (last payment 31 Dec 2031)"),
    ([30.0, None], 60.0, None, "Repayment not confirmed (last payment 31 Dec 2031)"),
    ([30.0], 60.0, None, "Repayment not confirmed (last payment 31 Dec 2031)"),
    ([25.0, 0.0], 50.0, None, "Repayment not confirmed (last payment 31 Dec 2031)"),       # the schedules do not cover the whole loan amount
])
def test_entered_loans_are_repaid_only_when_every_balance_ends_at_zero(closing, commitment, repaid, shown):
    debt = case_debt(_entered(closing, commitment_b=commitment))
    assert debt["fully_repaid"] is repaid and debt["last_principal_date"] == "2031-12-31"
    assert debt["last_repayment_date"] == ("2031-12-31" if repaid else None)
    assert debt_view({"debt": debt})["last_repayment"] == shown
    no_schedules = _entered(closing)
    del no_schedules["financing_evidence"]["facility_schedules"]
    assert case_debt(no_schedules)["fully_repaid"] is None


@pytest.mark.parametrize("change", [{"closing_keur": [30.0, -50.0]}, {"principal_keur": [30.0, None]}, {"principal_keur": [30.0, 20.0]},
                                    {"commitment_keur": None}], ids=["negative-balance", "missing-payment", "payments-below-loan", "no-loan-amount"])
def test_a_zero_balance_without_a_complete_schedule_is_not_called_repaid(change):
    result = _entered([30.0, 0.0])
    result["financing_evidence"]["facility_schedules"][1].update(change)
    debt = case_debt(result)
    assert debt["fully_repaid"] is None and debt["last_repayment_date"] is None
    assert debt_view({"debt": debt})["last_repayment"].startswith("Repayment not confirmed")


def _two_payments(result):
    return result["financing_evidence"]["facility_schedules"][1], result["debt_schedule"]["periods"]


@pytest.mark.parametrize("change", [
    lambda loan, days: days[0].update(date=None), lambda loan, days: days[0].pop("date"),
    lambda loan, days: days[0].update(date="2031-06-31"), lambda loan, days: days[0].update(date="2032-06-30"),
    lambda loan, days: days.append({"period": 3, "date": "2031-05-31"}),
    lambda loan, days: loan.update(period_indices=[3, 3]), lambda loan, days: loan.update(period_indices=[4, 3]),
    lambda loan, days: loan.update(period_indices=[2, 4]), lambda loan, days: loan.update(period_indices=[4]),
    lambda loan, days: loan.update(principal_keur=[90.0, -30.0], closing_keur=[-30.0, 0.0]),
    lambda loan, days: loan.update(principal_keur=[float("nan"), 30.0]), lambda loan, days: loan.update(closing_keur=[45.0, 0.0]),
    lambda loan, days: loan.update(closing_keur=[None, 0.0]),
], ids=["no-date", "date-left-out", "not-a-date", "dates-out-of-order", "two-dates-for-a-period", "period-twice", "periods-out-of-order",
        "period-without-a-date", "fewer-periods", "negative-payment", "not-a-number", "balance-does-not-follow", "balance-missing"])
def test_an_earlier_payment_that_cannot_be_trusted_leaves_the_repayment_unconfirmed(change):
    """The last payment is dated and the last balance is zero in every case; the fault is before it."""
    result = _entered([30.0, 0.0])
    assert case_debt(result)["fully_repaid"] is True
    change(*_two_payments(result))
    debt = case_debt(result)
    assert debt["fully_repaid"] is None and debt["last_repayment_date"] is None
    assert not debt_view({"debt": debt})["last_repayment"].startswith("31 Dec")


def test_a_loan_that_cannot_be_read_never_fails_the_case():
    from app.services.case_debt import with_debt
    broken = {"financing_evidence": {"senior_debt_evidence": {"status": "RECORDED", "sizing": 5}}}
    assert with_debt({"kpis": {"project_irr": 0.1}}, broken) == {"kpis": {"project_irr": 0.1}}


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


def test_scenario_pages_say_how_the_loan_is_treated():
    """The copied and downloaded tables themselves are read in ``test_n01_exports_browser.py``."""
    from pathlib import Path
    app = Path(__file__).resolve().parents[1] / "frontend/src/app"
    for name in ("whatif/WhatIfPanel.tsx", "workflow/ScenarioWorkspace.tsx"):
        assert "{SCENARIO_LOAN_NOTE}" in (app / name).read_text(encoding="utf-8"), name


def test_the_older_result_pages_say_the_same(env):  # noqa: F811
    record = env.create("solar")
    strip = env.client.post("/v2/workbook/scenarios/sensitivity/run", data={"project": record.project_code, "driver": "tariff"})
    assert strip.status_code == 200 and strip.text.count('data-debt-basis="RECALCULATED"') == 1 and "Senior loan" in strip.text
    matrix = env.client.post("/v2/workbook/sensitivity/matrix/run", data={
        "project": record.project_code, "driver_a": "tariff", "driver_b": "opex", "metric": "min_dscr", "grid": "3"})
    assert matrix.status_code == 200 and 'data-debt-basis="RECALCULATED"' in matrix.text and matrix.text.count("data-loan-cell") == 9
    assert matrix.text.count("Min DSCR ") >= 9 and "Min DSCR not available" not in matrix.text


def test_the_older_goal_seek_page_shows_the_loan_at_both_prices(goal_env):  # noqa: F811
    from tests.test_model_react_rcm_goal_seek_v1 import baseline_irr_pct
    record = goal_env.create("solar")
    target = f"{baseline_irr_pct(goal_env, record) + 0.4:.2f}"
    body = call(goal_env.client, "solve", project=record.project_code, target_metric="project_irr", target_value=target).json()
    page = goal_env.client.post("/v2/workbook/goal-seek/run", data={"project": record.project_code, "target_metric": "project_irr", "target_value": target})
    assert page.status_code == 200 and 'data-debt-basis="RECALCULATED"' in page.text, page.text[:600]
    for when, side in (("starting", "started"), ("solved", "solved")):
        shown = page.text.split(f'data-gs-loan="{when}"')[1].split("</div>")[0]
        for value in (body["debt"][side]["loan"], body["debt"][side]["last_repayment"], body["debt"][side]["min_dscr"]):
            assert value in shown, (when, value, shown)


def test_the_commercial_comparison_shows_the_loan_of_both_runs(env):  # noqa: F811
    import json
    from app.services import sensitivity_service
    from app.workbook.revenue_commercial_stress import compare_commercial_cases
    from tests.test_revenue_v2_advanced_curves import book
    from app.workbook.revenue_multistream import apply_config

    pi, _axis, _operating, payload = book("solar", with_cfd=False)
    before = apply_config(pi, json.dumps(payload), project_type="solar")
    result = compare_commercial_cases(before, shock="merchant_down", amount_pct=25)
    base, stress = result["debt"]["base"], result["debt"]["stress"]
    assert result["debt_basis"]["key"] == "RECALCULATED" and base["status"] == stress["status"] == "DEBT"
    kpis, loan = sensitivity_service._run_once_with_loan(before)
    assert base["loan_keur"] == loan["debt"]["loan_keur"] and base["loan_keur"] != stress["loan_keur"], "each side is its own run"
    assert kpis == sensitivity_service._run_once(before)


def test_compare_reads_the_loan_of_each_saved_run(env):  # noqa: F811
    from types import SimpleNamespace
    from app.v2.react_compare import build_loans
    def entry(result):
        return SimpleNamespace(runtime_summary={"financing_evidence": result["financing_evidence"], "kpis": result["kpis"], **result["kpis"]},
                               debt_schedule=result.get("debt_schedule"), sponsor_schedule={}, financial_statements={}, tax_schedule={}, distribution_schedule={})
    none = {"kpis": {}, "financing_evidence": {"senior_debt_evidence": {"status": "NOT_APPLICABLE_NO_SENIOR"}}}
    silent = {"kpis": {}, "financing_evidence": {}}
    shown = build_loans([entry(_loan_result()), entry(none), entry(silent)])
    assert [d["loan"] for d in shown["loans"]] == ["100 kEUR", "No loan", "Not available"]
    assert [d["last_repayment"] for d in shown["loans"]] == ["31 Dec 2041", "No loan", "Not available"]
    assert [d["treatment"] for d in shown["loans"]] == ["RECALCULATED", "NO_DEBT", "UNKNOWN"]
    assert shown["debt_basis"]["key"] == "MIXED"
