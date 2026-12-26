"""One set of IRR dates in the product: only for a project that chose it, and complete there."""
from __future__ import annotations

import copy
from datetime import datetime
from io import BytesIO

import pytest
from openpyxl import load_workbook

from app.services import production_financial_authority as pfa
from app.workbook import calculation_methods as methods
from app.workbook import return_method
from financial_engine.native_v10.config import NativeConfig
from financial_engine.native_v11.config import Stage3Config
from tests.terminal_cash_support import choosing, project
from tests.test_finco39_dated_native_parity import _run_production_arm
from tests.test_finco53_bess_creator_lifecycle import released  # noqa: F401
from tests.test_finco53c_bess_all_equity import _all_equity, _prepare as prepare_battery
from tests.bess_run_confirmation import run_storage
from tests.test_model_financing_f2 import run
from tests.test_model_decision_workspace_v2 import env as model_env  # noqa: F401
from tests.test_return_dates_v2 import oracle_xirr
from tests.test_sc34_statements_drilldown import env, history  # noqa: F401
from tests.test_terminal_cash_app import _app, choose, _export, _figures
from tests.test_wind_terminal_cash_statement_evidence import APP, _get, _prepare


@pytest.fixture
def opened(monkeypatch):
    """The dates alone: cash kept for later payments has tests of its own."""
    monkeypatch.setattr(methods, "TERMINAL_CASH_ACTIVATION_ENABLED", False)
    monkeypatch.setattr(return_method, "released", lambda: methods.DATED_RETURNS_ACTIVATION_ENABLED)


def test_a_project_that_did_not_choose_the_dates_gets_nothing_of_them():
    assert methods.return_dates_policy(chosen=False) is None and methods.identity_methods({"project_type": "wind"}) == {}
    result = pfa.run_clean_production(project(), project_type="wind")
    assert "return_dates_method" not in result.authority_metadata and not hasattr(result.g2c_result.return_summary, "dated_returns")


@pytest.mark.parametrize("kept", [False, True])
def test_the_two_methods_are_separate_parts_of_the_identity(opened, monkeypatch, kept):
    monkeypatch.setattr(methods, "TERMINAL_CASH_ACTIVATION_ENABLED", kept)
    expected = {"return_dates": "RETURN_DATES_V2", **({"cash_for_coming_payments": "TERMINAL_CASH_V1"} if kept else {})}
    assert methods.identity_methods({"project_type": "wind", "return_method": return_method.VALUE}) == expected
    result = pfa.run_clean_production(choosing(project()), project_type="wind")
    assert result.authority_metadata["return_dates_method"] == "RETURN_DATES_V2"
    assert ("cash_for_coming_payments_method" in result.authority_metadata) is kept


def _sheet_flows(content, title):
    """[(date, total)] of one IRR, read back from the file the way a user would select it for XIRR."""
    wb = load_workbook(BytesIO(content), data_only=True)
    rows = list(wb["IRR_Dates"].iter_rows(values_only=True))
    at = next(n for n, r in enumerate(rows) if r[0] == title)
    shown = next(r[1] for r in rows[at + 1:] if r[0] == title)
    head = next(n for n in range(at, len(rows)) if rows[n][0] == "Date")
    flows = []
    for row in rows[head + 1:]:
        if not isinstance(row[0], datetime):
            break
        flows.append((row[0].date(), row[1]))
    return shown, flows


def test_a_run_shows_and_exports_the_dated_list_and_excel_repeats_it(env, monkeypatch, opened):  # noqa: F811
    _app(env, monkeypatch)
    rec = _prepare(env, cod="2032-07-14", tax_rate=25, shl=True)
    choose(env, rec)
    ws, _ = run(env, rec)
    dated = ws.last_financial_statements["return_dates"]
    assert dated["method"] == "RETURN_DATES_V2" and dated["construction_dates"] == "CONSTRUCTION_PERIODS"
    shown = ws.last_runtime_summary
    assert (dated["project"]["xirr"], dated["equity"]["xirr"], dated["sponsor"]["xirr"]) == pytest.approx(
        (shown["project_irr"], shown["equity_irr"], shown["total_sponsor_xirr"]), abs=1e-9)
    entry = history(rec)[0]
    old = env.client.get(APP + "analysis/run-statements", params={
        "project": rec.project_code, "history_id": entry.history_id}).json()["statements"]
    table = next(t for t in old["drilldown"]["statements"] if t["id"] == "return_dates")
    labels = [n["label"] for n in table["views"]["model"]["nodes"]]
    assert labels[:2] == ["Project: total", "Project: building costs"] and "Total sponsor: shareholder loan paid in" in labels
    current = _get(env.client, rec.project_code, "statements")
    assert current["integrity"]["status"] == "FAIL"        # the present cash method; not a matter of dates
    assert "Building costs are dated on 3 dates. Add a monthly plan for closer dates." in table["note"]
    content = _export(env, rec.project_code, entry)
    for title, key in (("Project IRR", "project"), ("Equity IRR", "equity"), ("Total sponsor IRR", "sponsor")):
        figure, flows = _sheet_flows(content, title)
        assert len(flows) > 30 and figure == pytest.approx(dated[key]["xirr"])
        assert oracle_xirr(flows) == pytest.approx(figure, abs=1e-6)


def test_a_stored_run_keeps_its_figures_and_the_comparison_says_the_methods_differ(env, opened, monkeypatch):  # noqa: F811
    from app.v2.react_compare import build_method_differences
    _app(env, monkeypatch)
    rec = _prepare(env, cod="2032-07-14", tax_rate=25, shl=True)
    ws, _ = run(env, rec)
    first = history(rec)[0]
    sheet, summary, file = copy.deepcopy(first.financial_statements), copy.deepcopy(first.runtime_summary), _export(env, rec.project_code, first)
    choose(env, rec)
    assert _get(env.client, rec.project_code, "statements")["state"] == "STALE"
    again = history(rec)[0]
    assert (again.financial_statements, again.runtime_summary) == (sheet, summary) and "return_dates" not in sheet
    assert _figures(_export(env, rec.project_code, again)) == _figures(file) and "IRR_Dates" not in _figures(file)
    after, _ = run(env, rec)
    runs = history(rec)
    assert len(runs) == 2 and after.last_runtime_summary["project_irr"] != summary["project_irr"]
    changed = {k for k in summary if after.last_runtime_summary.get(k) != summary[k]}
    assert not {"equity_irr", "total_sponsor_xirr", "project_npv_keur", "pure_equity_npv_keur", "sponsor_npv_keur", "min_dscr",
                "senior_debt_keur"} & changed
    assert build_method_differences(runs) == {"method_differences": [
        "These Runs use different methods for dates behind the IRRs. Part of the difference comes from the method."]}
    assert build_method_differences([runs[0], runs[0]]) == {}


@pytest.mark.parametrize("dates", [False, True])
def test_a_battery_without_debt_has_one_irr_on_one_set_of_dates(released, monkeypatch, dates):  # noqa: F811
    record = prepare_battery(released, "Equity battery")
    _all_equity(released, record)
    if dates:
        _app(released, monkeypatch)
        choose(released, record)
    ws, _ = run_storage(released, record)
    project_irr, equity_irr = ws.last_runtime_summary["project_irr"], ws.last_runtime_summary["equity_irr"]
    if dates:
        assert project_irr == pytest.approx(equity_irr, abs=1e-9)
        assert ws.last_financial_statements["return_dates"]["first_difference"] is None
    else:
        assert abs(project_irr - equity_irr) > 1e-3


@pytest.mark.usefixtures("stage3_artifacts")
@pytest.mark.parametrize("v10,v11", [
    (NativeConfig(mode="candidate", stage2_experimental=True), Stage3Config(mode="off")),
    (NativeConfig(mode="off"), Stage3Config(mode="candidate"))], ids=["v10", "v11"])
def test_native_and_python_give_the_same_dated_list(opened, v10, v11):
    python, _, _ = _run_production_arm(choosing(project()), "wind", NativeConfig(mode="off"), Stage3Config(mode="off"))
    native, _, _ = _run_production_arm(choosing(project()), "wind", v10, v11)
    assert repr(native.g2c_result.return_summary.dated_returns) == repr(python.g2c_result.return_summary.dated_returns)
