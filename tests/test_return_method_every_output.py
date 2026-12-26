"""The chosen way of returns is the same in the Run, its exports, the earlier reports and the price stress."""
from __future__ import annotations

import csv
import io
from dataclasses import replace
from types import SimpleNamespace

import pytest
from openpyxl import load_workbook

from app.persistence.workspace_repository import get_workspace_state
from app.services import production_financial_authority as pfa
from app.services.production_waterfall_seam import execute_production_waterfall
from app.workbook import exact_dates, legacy_run_scope, return_method
from tests.terminal_cash_support import project
from tests.test_model_financing_f2 import run
from tests.test_no_senior_loan_earlier_runs import web  # noqa: F401
from tests.test_terminal_cash_app import choose
from tests.test_wind_terminal_cash_statement_evidence import _prepare

OWNER = "decision-user"


@pytest.mark.parametrize("kind,keeps", [("Wind", True), ("solar", True), ("Data Center", False), ("Storage", False)])
def test_the_inputs_say_whether_cash_is_kept(kind, keeps):
    chosen = return_method.apply(project(), {"return_method": return_method.VALUE}, project_type=kind)
    assert return_method.chosen_by(chosen) and return_method.keeps_cash(chosen, "") is return_method.keeps_cash(chosen, kind) is keeps
    assert return_method.apply(project(), {}, project_type=kind) == project()


def test_a_calculation_without_the_name_of_the_technology_is_the_same():
    chosen = replace(project(), return_method=return_method.VALUE)
    named, bare = pfa.run_clean_production(chosen, project_type="wind"), execute_production_waterfall(chosen)
    paid = [sum(p.distribution_keur for p in view.result.periods if p.is_operation) for view in (execute_production_waterfall(chosen, project_type="wind"), bare)]
    assert paid[0] == paid[1] > 0
    assert {k: v for k, v in named.authority_metadata.items() if "method" in k} == {k: v for k, v in bare.clean_run.authority_metadata.items() if "method" in k}
    assert "cash_for_coming_payments_method" in bare.clean_run.authority_metadata
    dates = pfa.run_clean_production(replace(chosen, return_method=return_method.DATES_ONLY))
    assert "cash_for_coming_payments_method" not in dates.authority_metadata


@pytest.mark.usefixtures("stage3_artifacts")
def test_both_engine_paths_give_the_same_with_both_parts_of_the_choice():
    from app.run_integrity import build_run_integrity_evidence
    from financial_engine.native_v10.config import NativeConfig
    from financial_engine.native_v11.config import Stage3Config
    from tests.test_finco39_dated_native_parity import _run_production_arm
    chosen, off = replace(project(), return_method=return_method.VALUE), (NativeConfig(mode="off"), Stage3Config(mode="off"))
    python, _, _ = _run_production_arm(chosen, "wind", *off)
    for v10, v11 in ((NativeConfig(mode="candidate", stage2_experimental=True), off[1]), (off[0], Stage3Config(mode="candidate"))):
        native, s10, s11 = _run_production_arm(chosen, "wind", v10, v11)
        assert s10["native_tax_evaluations"] + s11["native_full_tax"] > 0
        assert build_run_integrity_evidence(native)["digest"] == build_run_integrity_evidence(python)["digest"]
        assert repr(native.g2c_result.return_summary) == repr(python.g2c_result.return_summary)


def test_every_export_and_report_shows_the_returns_of_the_run(web, monkeypatch):  # noqa: F811
    from app.auth import COOKIE_NAME, create_session_token
    from app.services.sensitivity_service import _resolve_sensitivity_project, _run_once
    monkeypatch.setenv("FINCO_MODEL_REACT_V1", "1")
    web.cookies.clear()
    web.cookies.set(COOKIE_NAME, create_session_token(user_id=OWNER, username=OWNER))
    env = SimpleNamespace(client=web)
    record = _prepare(env, cod="2032-07-14", tax_rate=25, shl=True)
    run(env, record)
    earlier = get_workspace_state(OWNER, record.project_id).last_runtime_summary["equity_irr"]
    choose(env, record)
    run(env, record)
    stored = get_workspace_state(OWNER, record.project_id).last_runtime_summary
    equity = stored["equity_irr"]
    assert abs(equity - earlier) > 1e-6                                    # the two ways differ here, so a mix would be seen
    inputs = _resolve_sensitivity_project(SimpleNamespace(user_id=OWNER), record.project_code, "")[0]
    assert _run_once(inputs)["equity_irr"] == pytest.approx(equity, abs=1e-12)            # sensitivity, price stress, lender case and packs

    params = {"project": record.project_code}
    text = web.get("/exports/runtime-summary.csv", params=params)
    assert text.status_code == 200
    cells = [c for row in csv.reader(io.StringIO(text.text)) if "equity_irr" in ",".join(row).lower().replace(" ", "_") for c in row]
    assert _has(cells, equity) and not _has(cells, earlier)
    for url in ("/exports/institutional-workbook.xlsx", "/scenarios/report/export"):
        reply = web.get(url, params=params)
        assert reply.status_code == 200, url
        cells = [c for sheet in load_workbook(io.BytesIO(reply.content), data_only=True) for row in sheet.iter_rows(values_only=True)
                 if "equity irr" in " ".join(str(c) for c in row).lower().replace("_", " ") for c in row]
        assert _has(cells, equity) and not _has(cells, earlier), (url, equity, cells)


@pytest.mark.parametrize("url", ["/exports/runtime-summary.csv", "/exports/institutional-workbook.xlsx"])
def test_an_earlier_file_with_other_figures_than_the_stored_run_is_refused(web, monkeypatch, url):  # noqa: F811
    """These files calculate again. After a new version of the program the figures could differ from the stored Run, and nothing said so."""
    import json

    from app.auth import COOKIE_NAME, create_session_token
    from app.persistence.db import get_connection
    monkeypatch.setenv("FINCO_MODEL_REACT_V1", "1")
    web.cookies.clear()
    web.cookies.set(COOKIE_NAME, create_session_token(user_id=OWNER, username=OWNER))
    env = SimpleNamespace(client=web)
    record = _prepare(env, cod="2032-07-14", tax_rate=25, shl=True)
    run(env, record)
    params = {"project": record.project_code}
    true = dict(get_workspace_state(OWNER, record.project_id).last_runtime_summary)

    def stored(**change):
        with get_connection() as con:
            row = con.execute("SELECT last_runtime_summary_json FROM workspace_states WHERE project_id=?", (record.project_id,)).fetchone()
            con.execute("UPDATE workspace_states SET last_runtime_summary_json=? WHERE project_id=?",
                        (json.dumps({**json.loads(row[0]), **change}), record.project_id))
            con.commit()

    assert web.get(url, params=params).status_code == 200
    for change in ({"equity_irr": true["equity_irr"] + 1e-6}, {"total_revenue_keur": true["total_revenue_keur"] + 0.01}, {"min_dscr": None}):
        stored(**change)
        reply = web.get(url, params=params)
        assert reply.status_code == 400 and "LAST_RUN_FIGURES_DIFFER" in reply.text and "Run History" in reply.text, change
        stored(**{k: true[k] for k in change})
    assert web.get(url, params=params).status_code == 200


def _has(cells, value):
    def number(c):
        try:
            return float(str(c).rstrip("%")) / (100 if str(c).endswith("%") else 1)
        except ValueError:
            return None
    found = [n for n in map(number, cells) if n is not None]
    return any(abs(n - value) < 1e-9 or abs(n - value * 100) < 1e-7 for n in found)


def test_the_run_of_the_scenario_table_refuses_exact_dates():
    ws = SimpleNamespace(draft_snapshot={exact_dates.SNAPSHOT_KEY: exact_dates.EXACT_DATES_VERSION}, saved_snapshot=None, active_scenario_id=None)
    record = SimpleNamespace(project_id="p", baseline_snapshot=None)
    assert "uses exact operating dates" in legacy_run_scope.refusal("u", record, ws, table_run=True)
    assert legacy_run_scope.refusal("u", record, ws) is None               # the other earlier routes have a refusal of their own
    ws.draft_snapshot = {exact_dates.SNAPSHOT_KEY: "OD-TIME-01/v1"}
    assert legacy_run_scope.refusal("u", record, ws, table_run=True) is None
