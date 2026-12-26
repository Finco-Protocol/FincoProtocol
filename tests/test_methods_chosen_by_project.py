"""Released methods are a choice of each project: a project that did not choose them is calculated exactly as before."""
from __future__ import annotations

import copy

import pytest

from app.services import production_financial_authority as pfa
from app.workbook import calculation_methods as methods
from app.workbook import exact_dates, return_method
from app.workbook.update_service import BatchApplyError, NonEditableFieldError, WorkbookUpdateService, _assert_batch_field_applicable
from finco_core.inputs.serialization import project_inputs_from_dict, project_inputs_to_dict
from tests.terminal_cash_support import choosing, project
from tests.test_model_financing_f2 import run
from tests.test_sc34_statements_drilldown import env, history  # noqa: F401
from tests.test_terminal_cash_app import _app, choose
from tests.test_wind_terminal_cash_statement_evidence import _get, _prepare

RETURNS = ("project_irr", "equity_irr", "total_sponsor_xirr")


def test_choosing_running_and_going_back_changes_only_new_runs(env, monkeypatch):  # noqa: F811
    _app(env, monkeypatch)
    rec = _prepare(env, cod="2032-07-14", tax_rate=25, shl=True)
    first, _ = run(env, rec)
    before, stored = copy.deepcopy(first.last_runtime_summary), copy.deepcopy(history(rec)[0].financial_statements)
    digest = first.last_runtime_composite_hash
    assert "terminal_cash" not in stored and "return_dates" not in stored
    choose(env, rec)
    assert _get(env.client, rec.project_code, "statements")["state"] == "STALE" and len(history(rec)) == 1       # Save does not Run
    second, _ = run(env, rec)
    sheet = second.last_financial_statements
    assert (sheet["terminal_cash"]["method"], sheet["return_dates"]["method"]) == ("TERMINAL_CASH_V1", "RETURN_DATES_V2")
    assert sheet["terminal_cash"]["first_shortfall_date"] is None and sheet["return_dates"]["project"]["xirr"] == pytest.approx(
        second.last_runtime_summary["project_irr"], abs=1e-9)
    assert _get(env.client, rec.project_code, "statements")["integrity"]["status"] == "PASS"
    assert any(second.last_runtime_summary[k] != before[k] for k in RETURNS) and second.last_runtime_summary["senior_debt_keur"] == before["senior_debt_keur"]
    choose(env, rec, "")                                                                                         # back to the earlier method
    third, _ = run(env, rec)
    assert {k: third.last_runtime_summary[k] for k in RETURNS} == {k: before[k] for k in RETURNS} and third.last_runtime_composite_hash == digest
    assert [h for h in history(rec) if h.financial_statements == stored]                                         # the first Run is as it was


def test_a_saved_choice_is_refused_by_name_while_the_method_is_closed(env, monkeypatch):  # noqa: F811
    _app(env, monkeypatch)
    rec = _prepare(env, cod="2032-07-14", tax_rate=25, shl=True)
    choose(env, rec)
    from app.workbook.legacy_run_scope import refusal
    from app.persistence.workspace_repository import get_workspace_state
    assert "keeps cash for later payments" in refusal("decision-user", rec, get_workspace_state("decision-user", rec.project_id))
    for switch in ("TERMINAL_CASH_ACTIVATION_ENABLED", "DATED_RETURNS_ACTIVATION_ENABLED"):
        with monkeypatch.context() as m:
            m.setattr(methods, switch, False)
            with pytest.raises(pfa.CleanProductionRunUnavailable, match="RETURN_METHOD_CLOSED") as refused:
                pfa.run_clean_production(choosing(project()), project_type="wind")
            from app.v2.run_failure_explanation import explain_run_failure
            assert "earlier method" in explain_run_failure(refused.value, message="")["recovery"]
            with pytest.raises(NonEditableFieldError, match="not available now"):
                WorkbookUpdateService.validate_field_update(return_method.FIELD_ID, return_method.VALUE)
            assert WorkbookUpdateService.validate_field_update(return_method.FIELD_ID, "").is_valid               # the way back stays open
            assert return_method.choice({}, project_type="Wind") is None
            assert return_method.choice({"return_method": return_method.VALUE}, project_type="Wind")["available"] is False
    with pytest.raises(NonEditableFieldError, match="RETURN_METHOD_INVALID"):
        WorkbookUpdateService.validate_field_update(return_method.FIELD_ID, "ANOTHER")


@pytest.mark.parametrize("released", [True, False])
def test_a_method_this_version_does_not_know_is_refused_and_never_replaced(monkeypatch, released):
    """It was calculated with the earlier method and nothing said so. The saved values cannot carry it, but the typed inputs could."""
    import dataclasses
    from app.v2.run_failure_explanation import explain_run_failure
    for switch in ("TERMINAL_CASH_ACTIVATION_ENABLED", "DATED_RETURNS_ACTIVATION_ENABLED"):
        monkeypatch.setattr(methods, switch, released)
    earlier = project()
    assert "return_method" not in project_inputs_to_dict(earlier) and project_inputs_from_dict(project_inputs_to_dict(earlier)).return_method is None
    for unknown in ("KEPT_CASH_AND_PAYMENT_DATES_V2", "kept_cash_and_payment_dates_v1", "", 0, False, ["PAYMENT_DATES_V1"], return_method.DATES_ONLY):
        inputs = dataclasses.replace(earlier, return_method=unknown)
        read = project_inputs_from_dict(project_inputs_to_dict(inputs))
        assert read.return_method == unknown                                                     # reading a document never changes what it says
        with pytest.raises(pfa.CleanProductionRunUnavailable) as refused:
            pfa.run_clean_production(read, project_type="wind")
        assert refused.value.reason_code == (return_method.UNKNOWN if released else return_method.CLOSED)
    if released:
        assert "does not know" in explain_run_failure(refused.value, message="")["explanation"]
        assert return_method.known(dataclasses.replace(earlier, return_method=return_method.DATES_ONLY), "data center")
        assert return_method.known(dataclasses.replace(earlier, return_method=return_method.VALUE), "wind")
    assert return_method.known(earlier, "wind") and pfa.run_clean_production(earlier, project_type="wind").g2c_result


@pytest.mark.parametrize("kind", ["solar", "data_center", "ev_charging"])
def test_every_kind_of_project_runs_with_the_choice(env, monkeypatch, kind):  # noqa: F811
    _app(env, monkeypatch)
    rec = env.create(kind)
    choose(env, rec)
    ws, _ = run(env, rec)
    assert ws.last_financial_statements["return_dates"]["method"] == "RETURN_DATES_V2" and len(history(rec)) == 1
    assert ("terminal_cash" in ws.last_financial_statements) is (kind == "solar")


def test_the_choice_travels_with_the_inputs_and_is_absent_without_it():
    plain, chosen = project_inputs_to_dict(project()), project_inputs_to_dict(choosing(project()))
    assert "return_method" not in plain and {k: v for k, v in chosen.items() if k != "return_method"} == plain
    assert project_inputs_from_dict(chosen).return_method == return_method.VALUE and project_inputs_from_dict(plain).return_method is None


def test_a_battery_is_not_moved_to_exact_dates_while_its_last_day_is_closed(monkeypatch):
    """Exact dates cannot be taken back, so a battery project that saved them could never run again."""
    assert not methods.BESS_CALENDAR_V2_ACTIVATION_ENABLED and exact_dates.released()
    with pytest.raises(BatchApplyError, match="BATCH_FIELD_NOT_APPLICABLE"):
        _assert_batch_field_applicable(exact_dates.FIELD_ID, project_type="Storage", template_source="")
    for other in ("Solar", "Wind", "Data Center", "EV Charging"):
        _assert_batch_field_applicable(exact_dates.FIELD_ID, project_type=other, template_source="")
    monkeypatch.setattr(methods, "BESS_CALENDAR_V2_ACTIVATION_ENABLED", True)
    _assert_batch_field_applicable(exact_dates.FIELD_ID, project_type="Storage", template_source="")
