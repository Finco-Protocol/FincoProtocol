"""Solar and wind paid by the owners alone, with or without a shareholder loan (closed by default). Synthetic projects.

The expected owners' money is made here from the project's cash before funding and a plain loan account; it does not use the
engine's shareholder-loan schedule or its returns.
"""
from __future__ import annotations

import io
import json
from calendar import isleap
from datetime import timedelta
from types import SimpleNamespace

import pytest
from openpyxl import load_workbook

from app import project_factories as pf
from app.services import production_financial_authority as pfa
from app.workbook import calculation_methods as methods, no_senior
from app.workbook.equity_shl_config import GAP_CODE, apply_config, canonical_json, funding_gap, parse_config
from app.workbook.mutation_csrf import mutation_token
from tests.test_finco58_http_save_run_export import _eq_shl_cfg, _get_eq_shl, _post_eq_shl, _project, _run_model, env  # noqa: F401
from tests.test_funding_who_pays_the_rest import _history


@pytest.fixture
def opened(monkeypatch):
    monkeypatch.setattr(methods, "NO_SENIOR_LOAN_ACTIVATION_ENABLED", True)


def _alone(loan: bool, limit=90000.0, coupon=8.0, **changes) -> dict:
    doc = _eq_shl_cfg(mode="SHARE_CAPITAL_THEN_SHL" if loan else "EQUITY_ONLY", sc=500.0, sp=300.0, oe=200.0, coupon=coupon, pik=False)
    return {**doc, "senior_facility": "NONE", "owner_limit_keur": limit, **changes}


def _calculate(kind, doc, **info):
    base = getattr(pf, f"create_generic_{kind}_reference")()
    inputs = apply_config(base, json.dumps(doc))
    return inputs, pfa.run_clean_production(inputs, project_type=kind).g2c_result


def _yearly_rate(flows):
    first = flows[0][0]
    low, high = -0.9, 1.0
    for _ in range(200):
        mid = (low + high) / 2
        if sum(v / (1 + mid) ** ((d - first).days / 365.0) for d, v in flows) > 0:
            low = mid
        else:
            high = mid
    return mid


@pytest.mark.parametrize("kind", ["solar", "wind"])
@pytest.mark.parametrize("loan", [False, True])
def test_owners_pay_everything_and_receive_everything(opened, kind, loan):
    inputs, result = _calculate(kind, _alone(loan))
    funding, model = result.financing_result, result.financing_result.project_model_result
    costs = sum(getattr(inputs.capex, n).amount_keur for n in inputs.capex._CAPEX_ITEM_FIELDS)
    assert funding.gearing_basis_keur == pytest.approx(costs, abs=1e-6)                       # no interest, fee or reserve of a bank
    assert funding.final_senior_commitment_keur == 0.0 and funding.junior_or_other_main_project_funding_keur == 0.0
    assert (funding.derived_shl_cash_principal_keur, funding.additional_equity_keur) == pytest.approx(
        (costs - 1000.0, 0.0) if loan else (0.0, costs - 1000.0), abs=1e-6)

    rows, operating = result.waterfall_periods, [p for p in model.periods if p.is_operation]
    paid = [(r.cashflow_date, r.total_sponsor_net_cashflow_keur) for r in rows]
    assert -sum(v for _, v in paid if v < 0) == pytest.approx(costs, abs=1e-6)
    running = [r for r in rows if not r.is_construction]
    balance = costs - 1000.0 if loan else 0.0
    received = 0.0
    for row, period in zip(running, operating, strict=True):
        days, day, share = 0, period.period_start, 0.0
        while day <= period.period_end:
            share += 1 / (366 if isleap(day.year) else 365)
            day, days = day + timedelta(days=1), days + 1
        cash = row.signed_post_senior_keur
        interest = balance * 0.08 * share
        repaid = min(balance, max(0.0, cash - interest))
        assert row.shl_cash_interest_receipt_keur == pytest.approx(min(cash, interest), rel=1e-2, abs=1e-6)
        assert row.actual_shl_principal_paid_keur == pytest.approx(repaid, rel=3e-2, abs=1e-6)
        balance = row.shl_closing_balance_keur                       # the first half-year counts one day less (known, unchanged)
        received += cash
        assert row.dsra_top_up_keur == row.senior_dsra_closing_keur == row.covenant_locked_keur == 0.0
    if loan:
        assert balance == 0.0 and running[0].actual_shl_principal_paid_keur > 0.0            # nobody is repaid ahead of the owners
    assert sum(v for _, v in paid if v > 0) == pytest.approx(received, abs=1e-6)
    assert result.total_sponsor_xirr == pytest.approx(_yearly_rate(paid), abs=1e-7)


def test_the_project_return_does_not_depend_on_how_the_owners_pay(opened):
    returns = {loan: _calculate("solar", _alone(loan))[1].return_summary.project.project_xirr for loan in (False, True)}
    with_bank = pfa.run_clean_production(pf.create_generic_solar_reference(), project_type="solar").g2c_result
    assert returns[False] == pytest.approx(returns[True], abs=1e-12)
    assert with_bank.financing_result.final_senior_commitment_keur > 0.0


@pytest.mark.parametrize("change, code", [
    ({"senior_facility": "ZERO"}, "SENIOR_FACILITY_INVALID"), ({"owner_limit_keur": -1}, "INVALID_NUMBER"),
    ({"owner_limit_keur": True}, "INVALID_NUMBER"), ({"remainder_payer": "NOBODY"}, "SENIOR_FACILITY_INVALID")])
def test_the_choice_is_explicit_and_complete(opened, change, code):
    with pytest.raises(ValueError, match=code):
        parse_config(json.dumps(_alone(False, **change)))
    without = _alone(False)
    del without["owner_limit_keur"]
    with pytest.raises(ValueError, match="SENIOR_FACILITY_INVALID"):
        parse_config(json.dumps(without))


def test_costs_of_a_bank_loan_are_never_dropped_in_silence(opened):
    from dataclasses import replace
    base = pf.create_generic_solar_reference()
    for name in ("idc_keur", "bank_fees_keur"):
        with pytest.raises(ValueError, match="NO_SENIOR_LOAN_LENDER_COSTS"):
            apply_config(replace(base, capex=replace(base.capex, **{name: 10.0})), json.dumps(_alone(False)))


def test_missing_money_is_exact_for_capital_and_for_a_loan(opened):
    for loan in (False, True):
        terms = {"additional_equity_keur": 0.0 if loan else 700.0, "derived_shl_cash_principal_keur": 700.0 if loan else 0.0}
        result = {"financing_evidence": {"equity_shl_credit_v1": {"equity_shl_terms_evidence": terms}}}
        assert funding_gap(json.dumps(_alone(loan, limit=700.0)), result) is None
        assert funding_gap(json.dumps(_alone(loan, limit=650.0)), result)["gap_keur"] == pytest.approx(50.0)
        assert funding_gap(json.dumps(_alone(loan)), {})["code"] == "FUNDING_CHECK_NOT_FINISHED"


def test_closed_means_no_new_choice_and_no_calculation(monkeypatch):
    monkeypatch.setattr(methods, "NO_SENIOR_LOAN_ACTIVATION_ENABLED", False)
    assert no_senior.available("solar") is False
    with pytest.raises(ValueError, match=no_senior.NOT_RELEASED):
        canonical_json(json.dumps(_alone(True)))
    with pytest.raises(ValueError, match=no_senior.NOT_RELEASED):
        apply_config(pf.create_generic_solar_reference(), json.dumps(_alone(True)))
    assert "senior_facility" not in canonical_json(json.dumps(_eq_shl_cfg()))


def _book(client, code):
    config = client.get("/v2/model-react/runs", params={"project": code}).json()["exports"]["last_run"]
    request = SimpleNamespace(cookies=client.cookies, state=SimpleNamespace())
    reply = client.post(config["url"], follow_redirects=False, data={
        "project": code, "csrf_token": mutation_token(request, code, "workbook-export"), "export_kind": "last_run"})
    assert reply.status_code == 200 and reply.content[:2] == b"PK", reply.text[:300]
    return load_workbook(io.BytesIO(reply.content), read_only=True, data_only=True)


@pytest.mark.parametrize("kind, loan", [("solar", True), ("wind", False)])
def test_save_run_pages_and_workbook(env, opened, kind, loan):  # noqa: F811
    record = _project(kind)
    code = record.project_code
    status, first = _run_model(env, code)                                                     # an ordinary Run with a bank
    assert status == 200 and first["outcome"] == "COMMITTED"

    short = _post_eq_shl(env, code, {"action": "save", "config": _alone(loan, limit=1000.0)})[0]
    assert short.status_code == 200, short.text[:300]
    status, answer = _run_model(env, code)
    assert (status, answer["error_code"]) == (409, GAP_CODE) and answer["gap_keur"] > 1000 and len(_history(record)) == 1

    assert _post_eq_shl(env, code, {"action": "save", "config": _alone(loan, limit=1000.0 + answer["gap_keur"] + 1.0)})[0].status_code == 200
    page = _get_eq_shl(env, code)["equity_shl"]
    assert page["config"]["senior_facility"] == "NONE" and page["capabilities"]["solar_wind_zero_senior_supported"] is True
    status, second = _run_model(env, code)
    assert status == 200 and second["outcome"] == "COMMITTED", second

    runs = _history(record)
    new = next(r for r in runs if r.history_id == second["history_id"])
    old = next(r for r in runs if r.history_id == first["history_id"])
    summary = new.runtime_summary
    assert summary["financing_structure"]["mode"] == "NO_SENIOR_LOAN" and summary["financing_structure"]["shareholder_loan"] is loan
    assert summary["senior_debt_keur"] == 0.0 and all(summary[k] is None for k in ("min_dscr", "avg_dscr", "min_llcr", "plcr", "target_dscr"))
    assert "financing_structure" not in old.runtime_summary and old.runtime_summary["senior_debt_keur"] > 0

    credit = env.get("/v2/model-react/analysis/credit-decision", params={"project": code, "run": new.history_id})
    assert credit.status_code == 200, credit.text[:300]
    metrics = next(r for r in credit.json()["data"]["runs"] if r["identity"]["history_id"] == new.history_id)["debt_metrics"]
    assert metrics["kpis"]["llcr"]["available"] is False and metrics["kpis"]["plcr"]["available"] is False
    assert "NOT_APPLICABLE_NO_SENIOR" in json.dumps(metrics)
    for path in ("statements", "overview", "financing"):
        reply = env.get(f"/v2/model-react/{path}", params={"project": code})
        assert reply.status_code == 200, (path, reply.text[:300])
    text = {str(c) for sheet in _book(env, code).worksheets for row in sheet.iter_rows(values_only=True) for c in row if c is not None}
    assert "NO_SENIOR_LOAN" in text and "NO_SENIOR_LOAN/v1" in text


def test_comparisons_report_no_loan_and_say_what_they_assume(env, opened):  # noqa: F811
    record = _project("solar")
    assert _post_eq_shl(env, record.project_code, {"action": "save", "config": _alone(True)})[0].status_code == 200
    reply = env.get("/v2/model-react/analysis/sensitivity/strip", headers={"X-Finco-React-Request": "1"},
                    params={"project": record.project_code, "driver": "opex", "levels": "0,10,20"})
    assert reply.status_code == 200, reply.text[:300]
    assert "no senior loan" in reply.json()["debt_basis"]["text"] and "as if the owners paid" in reply.json()["debt_basis"]["text"]


def test_a_scenario_can_leave_the_bank_out(env, opened):  # noqa: F811
    record = _project("solar")
    from app.workbook.equity_shl_config import SNAPSHOT_KEY, bind_scenario_equity_shl
    snapshot = bind_scenario_equity_shl({"project_type": "Solar"}, {SNAPSHOT_KEY: json.dumps(_alone(True))})
    assert json.loads(snapshot[SNAPSHOT_KEY])["senior_facility"] == "NONE"
    assert _history(record) == []
