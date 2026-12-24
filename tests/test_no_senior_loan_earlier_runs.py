"""The earlier Run routes refuse a project that says "no senior loan" before anything is selected, calculated or written."""
from __future__ import annotations

import json
import sqlite3
import uuid

import pytest
from fastapi.testclient import TestClient

from app.auth import COOKIE_NAME, create_session_token
from app.persistence import db
from app.persistence.projects_repository import get_project_record
from app.persistence.repository import save_scenario
from app.persistence.workspace_repository import get_workspace_state, save_workspace_state
from app.runtime.model_execution import ModelExecutionConfig, ModelExecutor, reset_model_executor_for_tests
from app.services.reference_seed_service import create_reference_seeded_project
from app.workbook import calculation_methods as methods
from app.workbook.legacy_run_scope import CODE, FundingUnsupported, refusal, require_senior_loan
from tests.test_finco58_http_save_run_export import _eq_shl_cfg

USER = "admin"
CALENDAR = "date_authority_version"


def alone(loan, limit):
    return json.dumps({**_eq_shl_cfg(mode="SHARE_CAPITAL_THEN_SHL" if loan else "EQUITY_ONLY", sc=500., sp=300., oe=200., pik=False),
                       "senior_facility": "NONE", "owner_limit_keur": limit})


BANK = json.dumps(_eq_shl_cfg(mode="EQUITY_ONLY", sc=500., sp=300., oe=200., pik=False))


@pytest.fixture
def web(tmp_path, monkeypatch):
    import main_web
    monkeypatch.setattr(db, "DB_PATH", str(tmp_path / "earlier.db"))
    db.init_db()
    monkeypatch.setattr(methods, "NO_SENIOR_LOAN_ACTIVATION_ENABLED", True)
    monkeypatch.setattr(methods, "FULL_TERM_REPAYMENT_ACTIVATION_ENABLED", True)
    reset_model_executor_for_tests(ModelExecutor(ModelExecutionConfig(mode="thread")))
    with TestClient(main_web.app) as client:
        client.cookies.set(COOKIE_NAME, create_session_token(user_id=USER, username="admin"))
        yield client
    reset_model_executor_for_tests(None)


def _old_project(kind, *, base="", draft_only=False, origin="user_created"):
    """A project as it was before the dated calendar: no calendar version anywhere."""
    made = create_reference_seeded_project(user_id=USER, requested_name=f"Earlier {kind} {uuid.uuid4().hex[:6]}",
                                           template_source=f"generic_{kind}_reference", capacity_mw=16)
    before = {k: v for k, v in get_workspace_state(USER, made.project_id).draft_snapshot.items() if k != CALENDAR}
    after = {**before, **({"equity_shl_config_json": base} if base else {})}
    with sqlite3.connect(db.DB_PATH) as conn:
        conn.execute("UPDATE projects SET baseline_snapshot_json=?, project_origin=? WHERE project_id=?",
                     (json.dumps(before if draft_only else after), origin, made.project_id))
    save_workspace_state(user_id=USER, project_id=made.project_id, project_code=made.project_code, draft_snapshot=after,
                         saved_snapshot={}, last_runtime_snapshot={}, last_runtime_summary={}, governance_state={})
    with sqlite3.connect(db.DB_PATH) as conn:          # never saved on the earlier page: only then does that page run a project of today
        conn.execute("UPDATE workspace_states SET saved_snapshot_json='{}', dirty=0 WHERE project_id=?", (made.project_id,))
    return get_project_record(user_id=USER, project_id=made.project_id)


def _scenario(record, overrides):
    snapshot = dict(get_workspace_state(USER, record.project_id).draft_snapshot)
    make = lambda name, **more: save_scenario(USER, record.project_id, name, record.project_code, record.template_source, snapshot, **more)  # noqa: E731
    make("Base Case")
    row = make("Other funding")
    with sqlite3.connect(db.DB_PATH) as conn:
        conn.execute("UPDATE scenarios SET overrides_json=?, is_base_case=0 WHERE scenario_id=?", (json.dumps(overrides), row.scenario_id))
    return row.scenario_id


def _everything():
    with sqlite3.connect(db.DB_PATH) as conn:
        return "\n".join(conn.iterdump())


def _form(record, **more):
    snapshot = get_workspace_state(USER, record.project_id).draft_snapshot
    return {**{k: str(v) for k, v in snapshot.items() if v is not None and not k.endswith("_json") and not k.startswith("_")},
            "active_project": record.project_code, "project_type": record.project_type, "scenario": "Base", **more}


def _told(response):
    return response.json()["error"] if "json" in response.headers.get("content-type", "") else response.text


def _refused(web, path, record, **more):
    before = _everything()
    response = web.post(path, data=_form(record, **more), follow_redirects=False)
    assert response.status_code == 409 and CODE in _told(response) and "Nothing was run or saved" in _told(response), _told(response)[:600]
    assert _everything() == before                      # drafts, workspaces, scenarios, Runs, history and exports: byte for byte


@pytest.mark.parametrize("opened", [True, False])
@pytest.mark.parametrize("kind", ["solar", "wind"])
@pytest.mark.parametrize("loan,limit", [(False, 100.0), (True, 100.0), (False, 90000.0)])
def test_the_base_project_is_refused(web, monkeypatch, kind, loan, limit, opened):
    record = _old_project(kind, base=alone(loan, limit))
    monkeypatch.setattr(methods, "NO_SENIOR_LOAN_ACTIVATION_ENABLED", opened)
    for path in ("/run", "/save-run", "/compare"):
        _refused(web, path, record)


@pytest.mark.parametrize("path", ["/run", "/save-run"])
def test_the_working_copy_counts_even_when_the_first_version_still_has_a_loan(web, path):
    _refused(web, path, _old_project("solar", base=alone(False, 100.0), draft_only=True))


def test_a_copy_of_a_template_is_refused_too(web):
    _refused(web, "/run", _old_project("solar", base=alone(False, 100.0), origin="factory_template"))


def test_the_scenario_decides_and_is_not_selected_by_a_refusal(web):
    record = _old_project("solar", base=BANK)
    scenario = _scenario(record, {"equity_shl_config_json": alone(False, 100.0)})
    _refused(web, "/run", record, scenario_id=scenario)                          # named in the form only
    _refused(web, f"/matrix/scenario/{scenario}/run", record)
    ws = get_workspace_state(USER, record.project_id)
    assert ws.active_scenario_id != scenario and refusal(USER, record, ws) is None
    with sqlite3.connect(db.DB_PATH) as conn:
        conn.execute("UPDATE workspace_states SET active_scenario_id=? WHERE project_id=?", (scenario, record.project_id))
    for path in ("/run", "/save-run", "/compare"):
        _refused(web, path, record)


@pytest.mark.parametrize("opened", [True, False])
def test_an_archived_scenario_is_no_way_around(web, monkeypatch, opened):
    record = _old_project("solar", base=BANK)
    scenario = _scenario(record, {"equity_shl_config_json": alone(False, 100.0)})
    monkeypatch.setattr(methods, "NO_SENIOR_LOAN_ACTIVATION_ENABLED", opened)
    with sqlite3.connect(db.DB_PATH) as conn:
        conn.execute("UPDATE scenarios SET archived=1 WHERE scenario_id=?", (scenario,))
    _refused(web, f"/matrix/scenario/{scenario}/run", record)
    # the project itself has a loan and is not held by it, also while the archived scenario is still the selected one
    with sqlite3.connect(db.DB_PATH) as conn:
        conn.execute("UPDATE workspace_states SET active_scenario_id=? WHERE project_id=?", (scenario, record.project_id))
    ws = get_workspace_state(USER, record.project_id)
    assert ws.active_scenario_id == scenario and refusal(USER, record, ws) is None and refusal(USER, record, ws, scenario) is None
    answer = web.post("/save-run", data=_form(record))
    assert answer.status_code == 200 and "Run saved" in answer.text


def test_an_archived_loan_does_not_excuse_a_project_without_one(web):
    record = _old_project("solar", base=alone(False, 100.0))
    scenario = _scenario(record, {"equity_shl_config_json": BANK})
    with sqlite3.connect(db.DB_PATH) as conn:
        conn.execute("UPDATE scenarios SET archived=1 WHERE scenario_id=?", (scenario,))
    _refused(web, "/run", record, scenario_id=scenario)


def test_what_a_scenario_was_made_from_counts_where_nothing_replaces_it(web):
    record = _old_project("solar", base=BANK)
    scenario = _scenario(record, {"equity_shl_config_json": ""})
    with sqlite3.connect(db.DB_PATH) as conn:
        snapshot = {k: v for k, v in get_workspace_state(USER, record.project_id).draft_snapshot.items() if k != "equity_shl_config_json"}
        conn.execute("UPDATE scenarios SET base_input_set_json=?, snapshot_json=? WHERE scenario_id=?",
                     (json.dumps({"equity_shl_config_json": alone(False, 100.0)}), json.dumps(snapshot), scenario))
    _refused(web, f"/matrix/scenario/{scenario}/run", record)


def test_a_scenario_with_its_own_loan_is_not_held_by_the_base(web):
    record = _old_project("solar", base=alone(False, 100.0))
    scenario = _scenario(record, {"equity_shl_config_json": BANK})
    ws = get_workspace_state(USER, record.project_id)
    assert CODE in refusal(USER, record, ws) and refusal(USER, record, ws, scenario) is None
    assert CODE in refusal("somebody else", record, ws, scenario)                # another user's scenario changes nothing


@pytest.mark.parametrize("saved,words", [
    ({"bankability_config_json": json.dumps({"version": 1, "repayment": "same_cover_full_term"})}, "same cover until the last date"),
    ({"bankability_config_json": json.dumps({"version": 1, "bank_prices": {"start_year": 2030, "prices_eur_mwh": [40]}})}, "bank prices"),
    ({"bankability_config_json": json.dumps({"version": 1, "cover_by_income": {"contract": 1.2, "market": 1.8}})}, "market income"),
    ({"payment_days": "45/30"}, "revenue is collected"), ({"tax_rules_json": "{}"}, "tax rules by year")])
def test_a_choice_these_routes_would_lose_is_refused(web, saved, words):
    record = _old_project("solar")
    ws = get_workspace_state(USER, record.project_id)
    save_workspace_state(user_id=USER, project_id=record.project_id, project_code=record.project_code,
                         draft_snapshot={**ws.draft_snapshot, **saved},
                         saved_snapshot={}, last_runtime_snapshot={}, last_runtime_summary={}, governance_state={})
    assert words in refusal(USER, record, get_workspace_state(USER, record.project_id))
    _refused(web, "/save-run", record)


def test_an_ordinary_project_is_calculated_and_stored_there_as_before(web):
    record = _old_project("solar")
    answer = web.post("/save-run", data=_form(record))
    assert answer.status_code == 200 and "Run saved" in answer.text
    with sqlite3.connect(db.DB_PATH) as conn:
        kpis = json.loads(conn.execute("SELECT kpis_json FROM runs").fetchall()[-1][0])
    assert kpis["senior_debt_keur"] > 0


@pytest.mark.parametrize("kind", ["solar", "wind"])
def test_a_loan_share_of_zero_is_not_the_choice_of_no_loan(web, kind):
    record = _old_project(kind)
    ws = get_workspace_state(USER, record.project_id)
    save_workspace_state(user_id=USER, project_id=record.project_id, project_code=record.project_code, saved_snapshot={},
                         draft_snapshot={**ws.draft_snapshot, "gearing_pct": "0"}, last_runtime_snapshot={}, last_runtime_summary={}, governance_state={})
    assert refusal(USER, record, get_workspace_state(USER, record.project_id)) is None


def test_earlier_lender_and_report_pages_say_why_they_show_nothing(web):
    record = _old_project("solar", base=alone(False, 100.0))
    for path in ("/scenarios/lender-case", "/scenarios/exec-summary", "/scenarios/ic-pack", "/scenarios/credit-pack"):
        page = web.get(path, params={"project": record.project_code})
        assert page.status_code in (200, 404), path
        if page.status_code == 200:
            assert ("Results unavailable" in page.text) if path.endswith("lender-case") else (CODE in page.text), path
    from types import SimpleNamespace as N
    from finco_core.inputs._models import DebtSizingMode
    with pytest.raises(FundingUnsupported):
        require_senior_loan((N(financing=N(debt_sizing_mode=DebtSizingMode.NO_SENIOR_FACILITY)), "x"))
