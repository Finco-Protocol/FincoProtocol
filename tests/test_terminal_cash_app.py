"""Cash for coming payments in the product: only for a project that chose it, and complete there."""
from __future__ import annotations

import copy
from datetime import date
from io import BytesIO

import pytest
from openpyxl import load_workbook

from app.run_integrity import build_run_integrity_evidence, run_integrity_checks
from app.run_integrity.checks import dated_unfunded_cash, first_unfunded_cash
from app.services import production_financial_authority as pfa
from app.workbook import calculation_methods as methods
from app.workbook import return_method
from financial_engine.native_v10.config import NativeConfig
from financial_engine.native_v11.config import Stage3Config
from financial_engine.shareholder_waterfall import model as waterfall_model
from financial_engine.terminal_cash import TerminalCashPolicy
from tests.terminal_cash_support import choosing, project, tax_paid_later
from tests.test_finco39_dated_native_parity import _run_production_arm
from tests.test_model_financing_f2 import run
from tests.test_sc34_statements_drilldown import env, history  # noqa: F401
from tests.model_react_test_helpers import react_inputs_save_contract
from tests.test_wind_terminal_cash_statement_evidence import APP, JSON_HEADERS, _get, _prepare


@pytest.fixture
def opened(monkeypatch):
    _kept_cash_alone(monkeypatch)


def _kept_cash_alone(monkeypatch):
    """The choice of a project has two parts; the dates of the returns have tests of their own."""
    monkeypatch.setattr(methods, "DATED_RETURNS_ACTIVATION_ENABLED", False)
    monkeypatch.setattr(return_method, "released", lambda: methods.TERMINAL_CASH_ACTIVATION_ENABLED)


def choose(env, rec, value=return_method.VALUE):  # noqa: F811
    """Saved through the workbook, as the page does it."""
    save = react_inputs_save_contract(env.client, rec.project_code)
    r = env.client.post("/v2/workbook/grid/save", headers=JSON_HEADERS, json={
        "project": rec.project_code, **{k: save[k] for k in ("csrf_token", "workbook_version", "content_hash", "scenario_id")},
        "cells": [{"field_id": return_method.FIELD_ID, "value": value}]})
    assert r.status_code == 200, r.text[:300]


def test_a_project_that_did_not_choose_the_method_gets_nothing_of_it():
    assert methods.TERMINAL_CASH_ACTIVATION_ENABLED and methods.DATED_RETURNS_ACTIVATION_ENABLED and not methods.BESS_CALENDAR_V2_ACTIVATION_ENABLED
    assert methods.terminal_cash_policy("wind", chosen=False) is None and methods.return_dates_policy(chosen=False) is None and methods.identity_methods({"project_type": "wind"}) == {}
    result = pfa.run_clean_production(project(), project_type="wind")
    assert "cash_for_coming_payments_method" not in result.authority_metadata
    evidence = build_run_integrity_evidence(result)
    assert "terminal_cash" not in evidence and not any("kept_cash" in row for row in evidence["cash"])
    assert run_integrity_checks(evidence).to_dict()["overall"] == "FAIL"      # the present method still reports the shortfall


@pytest.mark.parametrize("project_type,covered", [
    ("Wind", True), ("solar", True), ("Generic Wind Reference", True), ("storage", False), ("data_center", False),
    ("ev_charging", False), ("", False), (None, False)])
def test_only_wind_and_solar_use_the_method(opened, project_type, covered):
    assert (methods.terminal_cash_policy(project_type, chosen=True) is not None) is covered
    assert bool(methods.identity_methods({"project_type": project_type, "return_method": return_method.VALUE})) is covered


def _app(env, monkeypatch):
    from app.v2.grid_router import router as grid
    monkeypatch.setenv("FINCO_MODEL_REACT_V1", "1")
    env.client.app.include_router(grid, prefix="/v2")


def _export(env, code, entry):
    r = env.client.get("/v2/workbook/run-history/export", params={"project": code, "history_id": entry.history_id})
    assert r.status_code == 200, r.text[:300]
    return r.content


def _figures(content):
    """Every number and date in the file. Text also says whether the Run still matches the present inputs, so it may change."""
    wb = load_workbook(BytesIO(content), read_only=True, data_only=True)
    try:
        return {s.title: [[v for v in row if v is not None and not isinstance(v, str)]
                          for row in s.iter_rows(values_only=True)] for s in wb.worksheets}
    finally:
        wb.close()


def _labels(content):
    wb = load_workbook(BytesIO(content), read_only=True, data_only=True)
    try:
        return {row[0] for s in wb.worksheets for row in s.iter_rows(values_only=True) if row}
    finally:
        wb.close()


@pytest.mark.parametrize("shl", [True, False], ids=["with-shareholder-loan", "equity-only"])
def test_a_wind_run_keeps_the_cash_shows_it_and_passes_its_checks(env, monkeypatch, opened, shl):  # noqa: F811
    _app(env, monkeypatch)
    rec = _prepare(env, cod="2032-07-14", tax_rate=25, shl=shl)
    choose(env, rec)
    ws, _ = run(env, rec)
    sheet = ws.last_financial_statements
    cash = sheet["pf_cash_waterfall"]["periods"]
    assert cash[-1]["date"] == "2052-07-13" and cash[-1]["cash_tax_keur"] == pytest.approx(850.31, abs=.02)
    assert cash[-2]["net_dividends_keur"] == pytest.approx(3569.52, abs=.02)
    assert cash[-2]["distribution_account_closing_keur"] == pytest.approx(555.65, abs=.02)
    assert sheet["balance_sheet"]["periods"][-1]["balance_check_keur"] == pytest.approx(0, abs=.01)
    kept = sheet["terminal_cash"]
    assert kept["method"] == "TERMINAL_CASH_V1" and kept["first_shortfall_date"] is None
    row = kept["periods"][-2]
    assert (row["cash_needed_keur"], row["cash_kept_keur"], row["cash_released_keur"]) == pytest.approx(
        (555.65, 555.65, 3569.52), abs=.02)
    assert kept["periods"][-1]["closing_cash_keur"] == pytest.approx(0, abs=.01)

    current = _get(env.client, rec.project_code, "statements")
    assert current["integrity"]["status"] == "PASS" and "first_unfunded_cash" not in current["integrity"]
    entry = history(rec)[0]
    old = env.client.get(APP + "analysis/run-statements", params={
        "project": rec.project_code, "history_id": entry.history_id}).json()["statements"]
    assert old["integrity"]["status"] == "PASS"
    table = next(t for t in old["drilldown"]["statements"] if t["id"] == "terminal_cash")
    assert [n["label"] for n in table["views"]["model"]["nodes"]] == [
        "Opening cash", "Needed for coming payments", "Kept", "Released", "Payment", "Closing cash"]
    assert "Needed for coming payments" in _labels(_export(env, rec.project_code, entry))


def test_a_stored_run_keeps_its_figures_and_file_after_the_method_changes(env, opened, monkeypatch):  # noqa: F811
    _app(env, monkeypatch)
    rec = _prepare(env, cod="2032-07-14", tax_rate=25, shl=True)
    ws, _ = run(env, rec)
    entry = history(rec)[0]
    sheet, file, first_hash = copy.deepcopy(entry.financial_statements), _export(env, rec.project_code, entry), ws.last_runtime_composite_hash
    assert _get(env.client, rec.project_code, "statements")["state"] == "CURRENT"
    choose(env, rec)
    assert _get(env.client, rec.project_code, "statements")["state"] == "STALE"      # the same numbers, another method
    again = history(rec)
    assert len(again) == 1 and again[0].financial_statements == sheet and "terminal_cash" not in sheet
    assert _figures(_export(env, rec.project_code, again[0])) == _figures(file)
    ws, _ = run(env, rec)
    assert len(history(rec)) == 2 and ws.last_runtime_composite_hash != first_hash
    assert next(h for h in history(rec) if h.history_id == entry.history_id).financial_statements == sheet
    monkeypatch.setattr(methods, "TERMINAL_CASH_ACTIVATION_ENABLED", False)
    assert _get(env.client, rec.project_code, "statements")["state"] == "STALE"


# ── Run Integrity recomputes the funding ────────────────────────────────────

@pytest.fixture(scope="module")
def evidence():
    with pytest.MonkeyPatch.context() as m:
        _kept_cash_alone(m)
        return build_run_integrity_evidence(pfa.run_clean_production(choosing(project()), project_type="wind"))


def _cash_check(evidence):
    from app.run_integrity.checks import check_no_unfunded_deficit
    return check_no_unfunded_deficit(evidence)


def test_a_deficit_paid_from_kept_cash_passes_with_its_reason(evidence):
    check = _cash_check(evidence)
    assert (check.status.value, check.reason_code) == ("PASS", "PAID_FROM_CASH_KEPT_EARLIER")


def _deficit(evidence):
    return next(r for r in evidence["cash"] if "kept_cash" in r)


@pytest.mark.parametrize("change,reason", [
    (lambda e: _deficit(e)["kept_cash"].update(opening=0.0), "RESERVE_FUNDING_MOVEMENTS_INCONSISTENT"),
    (lambda e: _deficit(e)["kept_cash"].update(net_cash=0.0, released=_deficit(e)["kept_cash"]["opening"]),
     "RESERVE_FUNDING_MOVEMENTS_INCONSISTENT"),
    (lambda e: _deficit(e).pop("kept_cash"), "NEGATIVE_CASH_WITHOUT_FUNDING_SOURCE"),
])
def test_a_claim_of_kept_cash_that_does_not_add_up_fails(evidence, change, reason):
    e = copy.deepcopy(evidence)
    change(e)
    check = _cash_check(e)
    assert (check.status.value, check.reason_code) == ("FAIL", reason)


def _with_later_payment(evidence, closing_cash, payment):
    e = copy.deepcopy(evidence)
    e["balance_sheet"][-1].update(distribution_account=closing_cash, net_cit_payable=payment)
    kept = _deficit(e)["kept_cash"]
    kept["opening"] += closing_cash
    kept["closing"] = closing_cash
    e["balance_sheet"][-2]["distribution_account"] += closing_cash
    e["terminal_cash"]["after_operation"] = [
        {"date": "2053-04-30", "opening": closing_cash, "payment": payment, "closing": closing_cash - payment}]
    return e


def test_an_unfunded_payment_after_operation_fails_with_its_date_and_amount(evidence):
    assert _cash_check(_with_later_payment(evidence, 314.23, 314.23)).status.value == "PASS"
    short = _with_later_payment(evidence, 100.0, 314.23)
    assert _cash_check(short).reason_code == "NEGATIVE_CASH_WITHOUT_FUNDING_SOURCE"
    item = dated_unfunded_cash(first_unfunded_cash(short), None)
    assert item["period_end"] == "2053-04-30" and item["amount_keur"] == pytest.approx(214.23)
    broken = _with_later_payment(evidence, 314.23, 314.23)
    broken["terminal_cash"]["after_operation"][0]["opening"] = 900.0
    assert _cash_check(broken).reason_code == "RESERVE_FUNDING_MOVEMENTS_INCONSISTENT"


@pytest.fixture(scope="module")
def later_tax_evidence():
    """A real Run whose last two tax payments fall after operation (engine contract lagged, dates given)."""
    dates = TerminalCashPolicy(outside_axis_tax_payment_dates=((2051, date(2053, 1, 31)), (2052, date(2053, 4, 30))))
    with pytest.MonkeyPatch.context() as m:
        _kept_cash_alone(m)
        m.setattr(methods, "terminal_cash_policy", lambda project_type, *, chosen: dates)
        with tax_paid_later(m, 3):
            return build_run_integrity_evidence(pfa.run_clean_production(choosing(project()), project_type="wind"))


def _last_payment(e):
    return e["terminal_cash"]["after_operation"][-1]


@pytest.mark.parametrize("change,status", [
    (lambda e: None, "PASS"),
    (lambda e: e["terminal_cash"].update(after_operation=[]), "FAIL"),
    (lambda e: _last_payment(e).update(payment=1.0, closing=_last_payment(e)["opening"] - 1.0), "FAIL"),
    (lambda e: e["terminal_cash"]["after_operation"][0].update(date="1999-01-01"), "FAIL"),
    (lambda e: e["terminal_cash"].pop("after_operation"), "UNAVAILABLE"),
    (lambda e: e.pop("terminal_cash"), "UNAVAILABLE"),
], ids=["as-recorded", "all-dropped", "one-reduced", "dated-before-the-end", "payments-missing", "section-missing"])
def test_payments_after_operation_must_pay_exactly_the_tax_still_owed(later_tax_evidence, change, status):
    e = copy.deepcopy(later_tax_evidence)
    assert e["balance_sheet"][-1]["net_cit_payable"] > 1000
    change(e)
    assert _cash_check(e).status.value == status


# ── both engine paths ───────────────────────────────────────────────────────

@pytest.mark.usefixtures("stage3_artifacts")
@pytest.mark.parametrize("change", [{}, {"cost": (12, 8500.0), "shl_rate": 0.10}], ids=["tax-stub", "loan-and-tax"])
def test_both_engine_paths_give_the_same_digits(opened, monkeypatch, change):
    if change:      # the joint solution of loan and tax; the refusal that follows it is tested below and held open here
        monkeypatch.setattr(waterfall_model, "_require_interest_not_displaced", lambda *args: None)
    p = choosing(project(**change))
    python, _, _ = _run_production_arm(p, "wind", NativeConfig(mode="off"), Stage3Config(mode="off"))
    base = build_run_integrity_evidence(python)["digest"]
    arms = ((NativeConfig(mode="candidate", stage2_experimental=True), Stage3Config(mode="off")),
            (NativeConfig(mode="off"), Stage3Config(mode="candidate")))
    for n, (v10, v11) in enumerate(arms):
        native, s10, s11 = _run_production_arm(p, "wind", v10, v11)
        assert (s10["native_tax_evaluations"] if n == 0 else s11["native_full_tax"]) > 0, (s10, s11)
        assert repr(native.g2c_result.terminal_cash) == repr(python.g2c_result.terminal_cash)
        assert native.g2c_result.waterfall_periods == python.g2c_result.waterfall_periods
        assert build_run_integrity_evidence(native)["digest"] == base


@pytest.mark.usefixtures("stage3_artifacts")
def test_both_engine_paths_refuse_unpaid_loan_interest_with_the_same_amount(opened):
    p = choosing(project(cost=(12, 8500.0), shl_rate=0.10))
    said = []
    for v10, v11 in ((NativeConfig(mode="off"), Stage3Config(mode="off")),
                     (NativeConfig(mode="candidate", stage2_experimental=True), Stage3Config(mode="off")),
                     (NativeConfig(mode="off"), Stage3Config(mode="candidate"))):
        with pytest.raises(pfa.CleanProductionRunUnavailable, match="TERMINAL_CASH_SHL_INTEREST_UNPAID") as refused:
            _run_production_arm(p, "wind", v10, v11)
        said.append(str(refused.value))
    assert len(set(said)) == 1
