"""The choice of the repayment plan in the real application: saved, run, shown, exported; closed by default."""
from __future__ import annotations

import csv
from io import BytesIO

import pytest
from openpyxl import load_workbook

from app.persistence.run_history_repository import get_run_history_entry
from app.services.export_service import (
    build_institutional_workbook_export, build_runtime_summary_csv_export, resolve_export_authority)
from app.v2.debt_metrics_projection import build_debt_metrics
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


def _file(build, record):
    return build("generic_solar_reference", safe_project=record.project_code, project_record=record, user_id=record.user_id)


def _view(env, record):  # noqa: F811
    answer = env.client.get("/v2/model-react/financing/studio", params={"project": record.project_code}, headers=JSON)
    assert answer.status_code == 200, answer.text[:300]
    return answer.json()["bankability"]


def test_closed_the_choice_is_not_shown_and_cannot_be_saved(env, monkeypatch):  # noqa: F811
    monkeypatch.setattr(methods, "FULL_TERM_REPAYMENT_ACTIVATION_ENABLED", False)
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
    assert full_ws.last_runtime_summary["target_dscr"] == 1.2                                 # what the lender asks for, everywhere
    kept = history(record)[-1].integrity_evidence["senior_debt"]["periods"] + history(record)[0].integrity_evidence["senior_debt"]["periods"]
    assert {round(p["target_dscr"], 9) for p in kept if p["debt_service"]} == {1.2}
    metrics = next(r for r in build_debt_metrics(get_run_history_entry(record.user_id, record.project_id, history(record)[-1].history_id))["covenant_table"]
                   if r["id"] == "SIZING_TARGET")
    assert metrics["required"]["v"] == 1.2
    assert metrics["actual"]["v"] == pytest.approx(full["repayment_method"]["cover_used"], abs=1e-6)

    # what the lender sees: the limit, what the lender asks for and the cover used are three different things
    credit = env.client.get("/v2/model-react/analysis/credit-decision", params={"project": record.project_code}, headers=JSON)
    capacity = credit.json()["data"]["runs"][0]["capacity"]
    assert capacity["binding_constraint"]["v"] == "GEARING" and capacity["target_dscr"]["v"] == 1.2
    assert capacity["repayment_method"]["cover_used"]["v"] == full["repayment_method"]["cover_used"]
    assert capacity["dscr_debt_capacity"]["v"] > capacity["gearing_debt_capacity"]["v"]

    file = post_valid_mutation(env.client, "/v2/workbook/export", data={"project": record.project_code})
    assert file.status_code == 200
    rows = {row[0]: row[1] for row in load_workbook(BytesIO(file.content))["Lender_Overview"].iter_rows(values_only=True)}
    assert rows["Repayment method"] == "SAME_COVER_FULL_TERM_V2" and rows["Cover the lender asks for"] == 1.2
    assert rows["Cover used for the repayment plan"] == pytest.approx(full["repayment_method"]["cover_used"])

    # the files that calculate again show the same plan as the Run
    summary = _file(build_runtime_summary_csv_export, record)
    figures = {row["metric"]: row["value"] for row in csv.DictReader(summary.bytes_data.decode("utf-8-sig").splitlines())}
    assert float(figures["equity_irr"]) == pytest.approx(full_ws.last_runtime_summary["equity_irr"], abs=1e-9)
    assert float(figures["avg_dscr"]) == pytest.approx(full_ws.last_runtime_summary["avg_dscr"], abs=1e-3)
    assert not _file(build_institutional_workbook_export, record).has_error()

    # the release closes: the project opens, its Run stays, a new Run is refused with the way out
    monkeypatch.setattr(methods, "FULL_TERM_REPAYMENT_ACTIVATION_ENABLED", False)
    assert _view(env, record)["full_term_repayment"] is False
    for build in (build_runtime_summary_csv_export, build_institutional_workbook_export):
        answer = _file(build, record)
        assert answer.status_code == 400 and "not available now" in answer.error_content
    with pytest.raises(ValueError, match="not available now"):                                # the source of the Excel download
        resolve_export_authority(record, record.user_id)
    refused = post_valid_csrf(env.client, "/v2/workbook/run", headers={"HX-Request": "true"},
                              data=dict(project=record.project_code, **_workbook_tokens(env, record.project_code)))
    assert "not available now" in refused.text and len(history(record)) == 2
    assert save(env, record, config()).status_code == 200
    again, _ = run(env, record)
    assert "repayment_method" not in again.last_runtime_summary["financing_evidence"]["senior_debt_evidence"]


def test_the_agreed_loan_analysis_keeps_the_same_cover_plan(env, opened, monkeypatch):  # noqa: F811
    monkeypatch.setattr(methods, "AGREED_LOAN_STRESS_ACTIVATION_ENABLED", True)
    record = env.create("solar")
    assert save(env, record, FULL).status_code == 200
    run(env, record)
    kept = history(record)[0]
    due = {p["period_index"]: p["interest"] + p["principal"] for p in kept.integrity_evidence["senior_debt"]["periods"]}
    answer = env.client.get("/v2/model-react/analysis/agreed-loan", headers=JSON,
                            params={"project": record.project_code, "run": kept.history_id, "driver": "price", "levels": "0,-30"})
    assert answer.status_code == 200, answer.text[:400]
    zero, lower = answer.json()["result"]["cases"]
    assert zero["outcome"] == "PAID_ON_TIME" and lower["summary"]["min_dscr"] < zero["summary"]["min_dscr"]
    for case in (zero, lower):
        assert {p["period"]: p["due_keur"] for p in case["periods"] if p["due_keur"]} == pytest.approx({i: v for i, v in due.items() if v}, abs=1e-6)


def test_excel_shows_one_cover_used_when_the_lender_asks_for_a_cover_by_period(env, opened):  # noqa: F811
    record = env.create("solar")
    assert save(env, record, config(repayment="same_cover_full_term", targets=[1.6 - i / 100 for i in range(30)])).status_code == 200
    ws, _ = run(env, record)
    method = ws.last_runtime_summary["financing_evidence"]["senior_debt_evidence"]["repayment_method"]
    assert (method["required_cover"], method["required_cover_highest"]) == pytest.approx((1.31, 1.6))
    file = post_valid_mutation(env.client, "/v2/workbook/export", data={"project": record.project_code})
    rows = {row[0]: row for row in load_workbook(BytesIO(file.content))["Lender_Overview"].iter_rows(values_only=True)}
    for name in ("Cover used for the repayment plan", "Cover used for the repayment plan / basis"):
        assert rows[name][1] == pytest.approx(method["cover_used"]), name
    assert f"highest {method['cover_used_highest']:.4f}" in str(rows["Cover used for the repayment plan"])


def test_many_cases_at_once_are_refused_before_any_calculation(env, opened, monkeypatch):  # noqa: F811
    """One case takes 10 to 18 seconds here: seven inputs down and up ran into the time limit of three minutes and showed nothing."""
    from app.runtime import model_execution
    record = env.create("solar")
    ran = []

    async def counted(_call, _key, batch):
        ran.append(len(batch))
        return [{"error": "not calculated in this test"}] * len(batch)
    monkeypatch.setattr(model_execution, "run_model_process", counted)
    url, project = "/v2/model-react/analysis/sensitivity/", {"project": record.project_code}
    header = {"X-Finco-React-Request": "1"}
    assert env.client.get(url + "tornado", params=project, headers=header).status_code == 200 and ran == [15]      # the usual repayment: as before
    assert save(env, record, FULL).status_code == 200
    refused = env.client.get(url + "tornado", params=project, headers=header)
    assert refused.status_code == 422 and refused.json()["code"] == "ANALYSIS_TOO_LONG_FOR_REPAYMENT"
    assert "until its last date" in refused.json()["message"] and ran == [15]
    strip = lambda levels: env.client.get(url + "strip", params={**project, "driver": "tariff", "levels": levels}, headers=header)  # noqa: E731
    assert strip("-10,-5,0,5,10").status_code == 422 and ran == [15]
    assert strip("-10,5,10").status_code == 422 and ran == [15]                 # three levels and the base make four
    assert strip("-10,0,10").status_code == 200 and ran == [15, 3]
    sought = env.client.get("/v2/model-react/analysis/goal-seek/solve", headers=header,
                            params={**project, "target_metric": "total_sponsor_irr", "target_value": "12"})
    assert sought.status_code == 422 and sought.json()["code"] == "ANALYSIS_TOO_LONG_FOR_REPAYMENT" and len(ran) == 2
    typed = env.client.get("/v2/model-react/analysis/goal-seek/solve-typed", headers=header,      # the one the page uses
                           params={**project, "target_metric": "total_sponsor_irr", "target_value": "12", "target_unit": "percent"})
    assert typed.status_code == 422 and typed.json()["code"] == "ANALYSIS_TOO_LONG_FOR_REPAYMENT" and len(ran) == 2


def test_the_earlier_sensitivity_page_refuses_them_too(monkeypatch):
    import json
    from types import SimpleNamespace

    import main_web
    from app import project_factories as pf
    from app.services import sensitivity_service
    from app.workbook.bankability_config import apply_config
    usual = pf.create_generic_solar_reference()
    inputs = [apply_config(usual, json.dumps({"version": 1, "repayment": "same_cover_full_term"}), project_type="Solar")]
    monkeypatch.setattr(sensitivity_service, "resolve_sensitivity_source",
                        lambda *_: SimpleNamespace(inputs=inputs[0], vertical="solar", snapshot={}))
    with pytest.raises(sensitivity_service.SensitivitySourceError) as refused:
        main_web._sensitivity_request(None, "p", "", "capex", "")
    assert refused.value.status == 422 and b"until its last date" in (said := main_web._sensitivity_refusal(refused.value).body) and b"two levels: for example -10, 10." in said
    assert main_web._sensitivity_request(None, "p", "", "capex", "-10,10")[1] == ["capex"]        # with the base three calculations
    inputs[0] = usual
    assert main_web._sensitivity_request(None, "p", "", "capex", "")[1] == ["capex"]
