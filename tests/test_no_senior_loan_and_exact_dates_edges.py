"""Places where a project without a bank loan, or on exact dates, was still treated by the rules of the other kind."""
from __future__ import annotations

import json
from datetime import date

import pytest

from app.persistence.run_history_repository import get_run_history
from app.persistence.workspace_repository import get_workspace_state, save_workspace_state
from app.runtime.model_execution import ModelExecutionConfig, ModelExecutor, reset_model_executor_for_tests
from app.workbook import calculation_methods as methods
from tests.test_finco58_http_save_run_export import USER, _eq_shl_cfg, _post_eq_shl, _project, _run_model, env  # noqa: F401


@pytest.fixture
def solar(env, monkeypatch):  # noqa: F811
    monkeypatch.setattr(methods, "NO_SENIOR_LOAN_ACTIVATION_ENABLED", True)
    reset_model_executor_for_tests(ModelExecutor(ModelExecutionConfig(mode="thread")))
    yield _project("solar")
    reset_model_executor_for_tests(None)


def alone(loan):
    return {**_eq_shl_cfg(mode="SHARE_CAPITAL_THEN_SHL" if loan else "EQUITY_ONLY", sc=500., sp=300., oe=200., pik=False),
            "senior_facility": "NONE", "owner_limit_keur": 90000.0}


def _put(record, **change):
    draft = {**get_workspace_state(USER, record.project_id).draft_snapshot, **change}
    save_workspace_state(user_id=USER, project_id=record.project_id, project_code=record.project_code, draft_snapshot=draft, saved_snapshot=draft,
                         last_runtime_snapshot={}, last_runtime_summary={}, governance_state={})


def _save(env, record, loan):  # noqa: F811
    return _post_eq_shl(env, record.project_code, {"action": "save", "config": alone(loan)})[0]


def test_the_life_of_the_project_is_not_held_by_an_unused_loan(env, solar):  # noqa: F811
    from app.workbook.update_service import FieldValidationError, validate_proposed_financing_horizon_snapshot as check
    assert _save(env, solar, False).status_code == 200
    draft = dict(get_workspace_state(USER, solar.project_id).draft_snapshot)
    check({**draft, "horizon_years": "10"})
    with pytest.raises(FieldValidationError, match="DEBT_TENOR_EXCEEDS_HORIZON"):
        check({**draft, "horizon_years": "10", "equity_shl_config_json": ""})


@pytest.mark.parametrize("years", ["10", "12"])
def test_save_and_run_judge_the_owners_loan_by_the_same_costs(env, solar, years):  # noqa: F811
    _put(solar, horizon_years=years)
    assert _save(env, solar, True).status_code == 200
    assert _run_model(env, solar.project_code)[1]["outcome"] == "COMMITTED"


def test_a_refused_run_does_not_blame_a_loan_that_is_not_there(env, solar):  # noqa: F811
    _put(solar, horizon_years="8", equity_shl_config_json=json.dumps(alone(True)))
    told = _run_model(env, solar.project_code)[1]
    assert told["outcome"] != "COMMITTED" and "senior debt tenor" not in json.dumps(told)


def test_the_repayment_plan_of_the_former_loan_is_not_used(env, solar, monkeypatch):  # noqa: F811
    from app.workbook.bankability_config import FULL_TERM
    monkeypatch.setattr(methods, "FULL_TERM_REPAYMENT_ACTIVATION_ENABLED", True)
    _put(solar, bankability_config_json=json.dumps({"version": 1, "repayment": FULL_TERM}))
    assert _save(env, solar, False).status_code == 200
    assert _run_model(env, solar.project_code)[1]["outcome"] == "COMMITTED"


def test_the_scenario_keeps_the_same_summary_as_the_run(env, solar):  # noqa: F811
    from app.persistence.scenarios_repository import list_scenarios
    assert _save(env, solar, True).status_code == 200 and _run_model(env, solar.project_code)[1]["outcome"] == "COMMITTED"
    kept = get_run_history(USER, solar.project_id)[0].runtime_summary
    summaries = [s.last_run_summary["kpis"] for s in list_scenarios(USER, solar.project_id) if (s.last_run_summary or {}).get("kpis")]
    assert summaries
    for name in ("target_dscr", "periods_in_lockup", "min_dscr"):
        assert kept[name] is None and all(s[name] is None for s in summaries), name


def test_a_file_never_offers_the_choice_of_dates():
    from types import SimpleNamespace
    from app.model_import.mapping import _index, validate_candidate
    from app.v2.import_router import _field_options
    names = {"project_setup.calendar.dates", "project_setup.calendar.payment_days", "tax.assumptions.rules_by_year"}
    for kind in ("Solar", "Data Center", "Storage"):
        assert not names & {o["id"] for o in _field_options(SimpleNamespace(project_type=kind, template_source=""))}
    assert not names & {spec.field_id for spec, *_ in _index()}
    assert not any(validate_candidate(field_id=n, project_type="Solar", template_source="")[0] for n in names)


def test_the_present_dates_are_the_dates_the_run_uses(monkeypatch):
    from app.workbook import exact_dates
    from financial_engine.adapters.project_inputs import from_project_inputs
    from financial_engine.orchestrator import _build_period_engine
    import tests.test_fable_batch3_date_authority_generation as yearly
    monkeypatch.setattr(methods, "EXACT_DATES_ACTIVATION_ENABLED", True)
    inputs = yearly._with_r04(yearly._project("solar", date(2031, 6, 24)), "solar")
    used = [p for p in _build_period_engine(from_project_inputs(inputs)).periods() if p.is_operation]
    shown = exact_dates.choice({"rev_multistream_config_json": inputs.revenue.multistream_config_json}, project_type="Solar",
                               cod=date(2031, 6, 24), months=12, horizon=inputs.info.horizon_years)["present"]
    assert shown == {"first_day": used[0].start_date.isoformat(), "last_day": used[-1].end_date.isoformat()}


def test_new_projects_keep_the_rollback_and_a_battery_waits_for_its_hours(monkeypatch):
    from app.services.new_project_calendar import stamp_new_project_date_authority as stamp
    from app.workbook.exact_dates import EXACT_DATES_VERSION
    monkeypatch.setattr(methods, "EXACT_DATES_ACTIVATION_ENABLED", True)
    monkeypatch.setattr(methods, "EXACT_DATES_FOR_NEW_PROJECTS", True)
    assert stamp({}, project_type="Solar")["date_authority_version"] == EXACT_DATES_VERSION
    assert "date_authority_version" not in stamp({}, project_type="Storage")
    monkeypatch.setattr(methods, "BESS_CALENDAR_V2_ACTIVATION_ENABLED", True)
    assert stamp({}, project_type="Storage")["date_authority_version"] == EXACT_DATES_VERSION
    monkeypatch.setenv("FINCO_NEW_PROJECT_DATE_AUTHORITY", "legacy")
    assert stamp({}, project_type="Solar") == {}
