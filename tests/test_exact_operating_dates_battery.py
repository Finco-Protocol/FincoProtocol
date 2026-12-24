"""OD-TIME-02/v1 for a battery: hours, income and construction from the actual start to the contractual end (closed by default)."""
from __future__ import annotations

import json
from datetime import date, timedelta
from decimal import Decimal

import pytest

from app.input_adapter import build_projectinputs_from_snapshot
from app.workbook import bess_config, calculation_methods as methods
from domain.bess.dispatch import evaluate
from finco_core.engine.date_authority import EXACT_DATES_VERSION
from tests.bess_run_confirmation import run_confirmed
from tests.test_bess_calendar_v2 import _plan_for, half_years, parsed
from tests.test_finco53_bess_creator_lifecycle import USER, _projection, released  # noqa: F401
from tests.test_finco53c_bess_all_equity import _draft, _prepare
from tests.test_model_decision_workspace_v2 import env  # noqa: F401
from tests.test_sc34_statements_drilldown import history

START, YEARS, LAST = date(2031, 6, 24), 3, date(2034, 6, 23)


@pytest.fixture
def opened(monkeypatch):
    monkeypatch.setattr(methods, "EXACT_DATES_ACTIVATION_ENABLED", True)
    monkeypatch.setattr(methods, "BESS_CALENDAR_V2_ACTIVATION_ENABLED", True)


def _put(record, **changes):
    from app.persistence.workspace_repository import get_workspace_state, save_workspace_state
    ws = get_workspace_state(USER, record.project_id)
    draft = {**_draft(record), **changes}
    save_workspace_state(user_id=USER, project_id=record.project_id, project_code=record.project_code, draft_snapshot=draft, saved_snapshot=draft,
                         last_runtime_snapshot=ws.last_runtime_snapshot or {}, last_runtime_summary=ws.last_runtime_summary or {}, governance_state=ws.governance_state or {})


def _dates(env, record, **params):  # noqa: F811
    return env.client.get("/v2/model-react/bess/plan-dates", params={"project": record.project_code, **params})


def test_a_battery_run_covers_every_hour_between_the_two_dates(released, opened):  # noqa: F811
    record = _prepare(released, "Exact battery")
    _put(record, date_authority_version=EXACT_DATES_VERSION)
    _plan_for(released, record, START, YEARS, LAST)
    answer = run_confirmed(released, record.project_code)
    assert answer.status_code == 200 and len(history(record)) == 1, answer.text[-1500:]
    audit = history(record)[0].runtime_summary["bess_operating_audit"]
    calendar = half_years(START, LAST)
    assert calendar[0] == (START, date(2031, 6, 30)) and calendar[-1] == (date(2034, 1, 1), LAST)
    assert [(r["first_hour_utc"], r["last_hour_utc"]) for r in audit] == [(f"{a}T00:00:00Z", f"{b}T23:00:00Z") for a, b in calendar]
    assert sum(r["hours"] for r in audit) == ((LAST - START).days + 1) * 24
    hours = evaluate(parsed(json.loads(_draft(record)[bess_config.SNAPSHOT_KEY])["configuration"])).hours
    for row, (first, last) in zip(audit, calendar):
        own = [h for h in hours if first <= h.start.date() <= last]
        assert len(own) == row["hours"] and Decimal(row["gross_sale_revenue_keur"]) == sum((h.gross_sale_revenue_keur for h in own), Decimal(0))
    from financial_engine.financing.generic_product_policy import derive_construction_financing
    building = derive_construction_financing(build_projectinputs_from_snapshot(_draft(record))).periods
    assert building[-1].end_date == START - timedelta(days=1)


def test_the_plan_moves_with_the_dates_or_is_refused(released, opened):  # noqa: F811
    """The server names the hours exact dates add and drop; a plan left at the earlier dates cannot run."""
    record = _prepare(released, "Exact battery preview")
    _put(record, cod_date=START.isoformat(), horizon_years=str(YEARS), tenor_years="2")
    now = _dates(released, record, cod_date=START.isoformat()).json()
    assert now["required"]["start"] == "2031-06-30T00:00:00Z" and "settlement_policy" not in now
    then = _dates(released, record, calendar=EXACT_DATES_VERSION).json()
    assert then["required"] == {"start": "2031-06-24T00:00:00Z", "end": "2034-06-24T00:00:00Z"}
    assert then["changed"] is True and then["blocked"] == "" and then["settlement_policy"] == "FINANCIAL_PERIOD_END_DAY_INCLUDED"
    assert then["hours"]["required"] == ((LAST - START).days + 1) * 24
    assert _dates(released, record, calendar="OD-TIME-01/v1").status_code == 422
    _put(record, date_authority_version=EXACT_DATES_VERSION)
    with pytest.raises(ValueError, match="EXACT_DATES_LAST_DAY_REQUIRED"):
        build_projectinputs_from_snapshot(_draft(record))


def test_a_new_battery_plan_starts_with_exact_hours(released, opened):  # noqa: F811
    from app.v2.react_bess import _starting_contract
    snapshot = {"cod_date": START.isoformat(), "construction_months": "12", "horizon_years": str(YEARS)}
    exact = _starting_contract({**snapshot, "date_authority_version": EXACT_DATES_VERSION})["configuration"]
    assert (exact["start"], exact["end"], exact["settlement_policy"]) == ("2031-06-24T00:00:00Z", "2034-06-24T00:00:00Z", "FINANCIAL_PERIOD_END_DAY_INCLUDED")
    earlier = _starting_contract(snapshot)["configuration"]
    assert earlier["start"] == "2031-06-30T00:00:00Z" and earlier["settlement_policy"] == "CANONICAL_FINANCIAL_PERIOD_END"


def test_closed_dates_are_refused_before_anything_is_read(released):  # noqa: F811
    record = _prepare(released, "Closed battery dates")
    answer = _dates(released, record, calendar=EXACT_DATES_VERSION)
    assert answer.status_code == 422 and answer.json()["message"] == "Exact operating dates are not available for this project."
