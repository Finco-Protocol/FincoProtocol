"""Battery hours up to the last day (BESS_CALENDAR_V2). Hours are counted here from the calendar, without the product."""
from __future__ import annotations

import copy
import json
from datetime import date, datetime, timedelta, timezone
from decimal import Decimal

import pytest
from dateutil.relativedelta import relativedelta

from app.v2.react_workspace_router import router as _router  # noqa: F401  (import order, as in the streaming test)
from app.v2 import react_bess
from app.workbook import bess_config
from app.workbook import calculation_methods as methods
from domain.bess.calendar_v2 import (
    BESS_CALENDAR_V2, SETTLE_BEFORE_PERIOD_END_DAY, SETTLE_THROUGH_PERIOD_END_DAY, aggregate_to_financial_periods, operating_windows,
    parse_configuration, settle_operating_periods,
)
from domain.bess.contracts import BessInputError
from domain.bess.dispatch import evaluate
from domain.bess.synthetic import example
from financial_engine.bess import operating_evidence as earlier_evidence
from financial_engine.bess_calendar import operating_evidence
from finco_core.engine.period_engine import PeriodEngine
from tests.bess_run_confirmation import run_confirmed, run_storage
from tests.test_finco53_bess_creator_lifecycle import USER, _projection, _save, released  # noqa: F401
from tests.test_finco53c_bess_all_equity import _draft, _prepare
from tests.test_model_decision_workspace_v2 import env  # noqa: F401
from tests.test_sc34_statements_drilldown import history

UTC = timezone.utc
STAMP = "%Y-%m-%dT%H:%M:%SZ"


@pytest.fixture
def opened(monkeypatch):
    monkeypatch.setattr(methods, "BESS_CALENDAR_V2_ACTIVATION_ENABLED", True)


def axis(cod, years):
    """The full dated calendar: operation ends on the day before the anniversary of its start."""
    return tuple(PeriodEngine(cod - relativedelta(months=12), 12, years, 0, cod_date=cod,
                              dated_life_end_exclusive=cod + relativedelta(years=years)).periods())


def operating(periods):
    return tuple(p for p in periods if p.is_operation)


def plan(start, last_day, *, included=True, hourly=False):
    end = datetime(last_day.year, last_day.month, last_day.day, tzinfo=UTC) + timedelta(days=1 if included else 0)
    config = example(f"{start.isoformat()}T00:00:00Z", end.strftime(STAMP))
    config["battery"].update(calendar_loss_per_year=0.001, cycle_loss_per_efc=0.000001, useful_life_years=30)
    config["settlement_policy"] = SETTLE_THROUGH_PERIOD_END_DAY if included else SETTLE_BEFORE_PERIOD_END_DAY
    if hourly:
        first = datetime(start.year, start.month, start.day, tzinfo=UTC)
        count = int((end - first).total_seconds() // 3600)
        config["dispatch_mode"] = "EXPLICIT_HOURLY"
        config["dispatch"] = [{**{k: v for k, v in config["dispatch"][n % 24].items() if k != "utc_hour"},
                               "timestamp": (first + timedelta(hours=n)).strftime(STAMP), "source_ref": "x"} for n in range(count)]
    return config


def parsed(config):
    return parse_configuration(json.dumps(config, separators=(",", ":")))


def half_years(start, last_day):
    """Independent calendar: (first day, last day) of each half-year from the first to the last day of operation."""
    out, day = [], start
    while day <= last_day:
        end = min(date(day.year, 6, 30) if day.month <= 6 else date(day.year, 12, 31), last_day)
        out.append((day, end))
        day = end + timedelta(days=1)
    return out



@pytest.mark.parametrize("start,years,last_day,hours", [
    (date(2027, 1, 1), 1, date(2027, 12, 31), 8760), (date(2028, 1, 1), 1, date(2028, 12, 31), 8784),
    (date(2031, 7, 14), 3, date(2034, 7, 13), 26304), (date(2028, 1, 1), 25, date(2052, 12, 31), 219168)])
def test_every_day_counts_from_the_first_to_the_last(start, years, last_day, hours):
    periods = operating(axis(start, years))
    assert periods[-1].end_date == last_day and ((last_day - start).days + 1) * 24 == hours
    windows = operating_windows(periods, SETTLE_THROUGH_PERIOD_END_DAY)
    calendar = half_years(start, last_day)
    assert [(a.date(), (b - timedelta(days=1)).date()) for a, b in windows] == calendar
    assert sum((b - a).total_seconds() // 3600 for a, b in windows) == hours
    assert all(a == before for (a, _), (_, before) in zip(windows[1:], windows))
    if start.month == 7:      # the real count of days; the financial calendar counts 170 and is not compared or changed
        assert (windows[0][1] - windows[0][0]).days == 171 and periods[0].days_in_period == 170
    old = operating_windows(periods, SETTLE_BEFORE_PERIOD_END_DAY)
    assert old == tuple((datetime(p.start_date.year, p.start_date.month, p.start_date.day, tzinfo=UTC),
                         datetime(p.end_date.year, p.end_date.month, p.end_date.day, tzinfo=UTC)) for p in periods)
    assert sum((b - a).total_seconds() // 3600 for a, b in old) == hours - 24
    assert parsed(plan(start, last_day)).end == windows[-1][1]


def test_a_window_of_364_days_has_364_days():
    config = parsed(plan(date(2027, 1, 1), date(2027, 12, 30)))
    assert (config.end - config.start) == timedelta(hours=8736)


@pytest.mark.parametrize("hourly", [False, True], ids=["24-hour-plan", "hourly-plan"])
def test_both_settlement_paths_agree_and_put_each_hour_in_one_period(hourly):
    start, last_day = date(2031, 7, 14), date(2032, 7, 13)
    periods, config = axis(start, 1), parsed(plan(start, last_day, hourly=hourly))
    result = evaluate(config)
    whole = aggregate_to_financial_periods(result, periods, settlement_policy=config.settlement_policy)
    streamed = settle_operating_periods(config, periods)
    assert tuple(p.proposal for p in streamed.periods) == whole
    assert [p.cash_date for p in whole] == [p.end_date.isoformat() for p in operating(periods)]      # cash dates do not change
    calendar = half_years(start, last_day)
    assert [p.hours for p in whole] == [((b - a).days + 1) * 24 for a, b in calendar]
    at = [h.start for h in result.hours]
    assert at == [datetime(start.year, start.month, start.day, tzinfo=UTC) + timedelta(hours=n) for n in range(len(at))]
    assert at[-1] == datetime(last_day.year, last_day.month, last_day.day, 23, tzinfo=UTC)
    # independent sums over the real days of each period
    for proposal, (first, last) in zip(whole, calendar):
        own = [h for h in result.hours if first <= h.start.date() <= last]
        assert proposal.gross_sale_revenue_keur == sum((h.gross_sale_revenue_keur for h in own), Decimal(0))
        assert proposal.grid_import_mwh == sum((h.grid_import_mwh for h in own), Decimal(0))
    # the battery sells every day, the last one included: 0.81 MW for one hour at 100 EUR/MWh
    assert sum(p.gross_sale_revenue_keur for p in whole) == Decimal(((last_day - start).days + 1) * 81) / 1000
    sold = [h for h in result.hours if h.start.date() == last_day and h.grid_export_mwh]
    assert [h.start.hour for h in sold] == [20]


def test_the_two_methods_cannot_be_mixed():
    start, last_day = date(2028, 1, 1), date(2028, 12, 31)
    periods, new, old = axis(start, 1), parsed(plan(start, last_day)), parsed(plan(start, last_day, included=False))
    for config, policy in ((new, SETTLE_BEFORE_PERIOD_END_DAY), (old, SETTLE_THROUGH_PERIOD_END_DAY)):
        with pytest.raises(BessInputError, match="complete dispatch must exactly cover"):
            aggregate_to_financial_periods(evaluate(config), periods, settlement_policy=policy)
    with pytest.raises(BessInputError, match="BESS_POLICY"):
        parsed({**plan(start, last_day), "settlement_policy": "ANYTHING_ELSE"})


def test_an_hourly_plan_without_the_last_day_is_refused_and_nothing_is_copied():
    config = plan(date(2028, 1, 1), date(2028, 12, 31), hourly=True)
    short = {**config, "dispatch": config["dispatch"][:-24]}
    with pytest.raises(BessInputError, match=r"BESS_LAST_DAY_PRICES_MISSING: Add prices for the last day\.$"):
        parsed(short)
    with pytest.raises(BessInputError, match="Add prices for the last day"):
        parsed({**config, "dispatch": config["dispatch"][:-1]})
    # the same plan with the old end: the horizon says it
    left_out = parsed({**plan(date(2028, 1, 1), date(2028, 12, 31), included=False, hourly=True),
                       "settlement_policy": SETTLE_THROUGH_PERIOD_END_DAY})
    with pytest.raises(ValueError, match="Add prices for the last day"):
        bess_config.require_complete_hours(left_out, date(2028, 1, 1), date(2028, 12, 31))
    with pytest.raises(ValueError, match="BESS_FINANCE_AXIS"):
        bess_config.require_complete_hours(left_out, date(2028, 1, 1), date(2029, 12, 31))


@pytest.mark.parametrize("bad", ["NaN", "Infinity", "1e999"])
def test_a_number_that_is_not_a_number_is_refused_with_its_own_code(bad):
    import re
    text = json.dumps(plan(date(2028, 1, 1), date(2028, 12, 31)))
    broken = re.sub(r'("installed_energy_mwh": ?)[0-9.]+', lambda m: m.group(1) + bad, text, count=1)
    assert broken != text
    with pytest.raises(BessInputError, match="BESS_"):
        parse_configuration(broken)


def test_old_plans_keep_every_character():
    """No key, no default and no evidence field is added to a plan or a period of the earlier method."""
    config = plan(date(2028, 1, 1), date(2028, 12, 31), included=False)
    raw = json.dumps({"version": 1, "configuration": config, "variable_om_eur_per_dc_mwh": 0})
    assert json.loads(bess_config.writable_json(raw)) == json.loads(raw)
    rows = [json.loads(r) for r in operating_evidence(raw, axis(date(2028, 1, 1), 1))]
    assert [r["hours"] for r in rows] == [4344, 4416] and not any("battery_hours_method" in r for r in rows)
    assert bess_config._hours_method_values(json.loads(raw)) == {}


def test_the_run_evidence_is_the_unchanged_calculation_over_the_real_days():
    start = date(2031, 7, 14)
    periods, config = axis(start, 2), plan(start, date(2033, 7, 13))
    raw = json.dumps({"version": 1, "configuration": config, "variable_om_eur_per_dc_mwh": 0.5})
    settled, rows = settle_operating_periods(parsed(config), periods), [json.loads(r) for r in operating_evidence(raw, periods)]
    assert len(rows) == len(settled.periods) == len(operating(periods))
    for row, own, period in zip(rows, settled.periods, operating(periods)):
        assert row["input_fingerprint"] == settled.input_fingerprint
        assert (row["hours"], row["cash_date"], row["canonical_accrual_days"]) == (own.proposal.hours, period.end_date.isoformat(), period.days_in_period)
        assert row["net_merchant_contribution_keur"] == str(own.proposal.net_merchant_contribution_keur)
    earlier = json.dumps({"version": 1, "configuration": plan(start, date(2033, 7, 13), included=False), "variable_om_eur_per_dc_mwh": 0.5})
    assert operating_evidence(earlier, periods) == earlier_evidence(earlier, periods)
    with pytest.raises(BessInputError, match="BESS_POLICY"):      # the unchanged function never takes the new method for the old one
        earlier_evidence(raw, periods)


def _set(env, record, contract, projection):  # noqa: F811
    return _save(env, record, contract, projection)


def test_the_method_is_refused_while_closed(released):  # noqa: F811
    assert (methods.BESS_CALENDAR_V2_ACTIVATION_ENABLED, methods.BESS_CALENDAR_V2_FOR_NEW_PROJECTS) == (False, False)
    record = _prepare(released, "Closed hours")
    before = _draft(record)
    p = _projection(released, record)
    contract = copy.deepcopy(p["contract"])
    assert contract["configuration"]["settlement_policy"] == SETTLE_BEFORE_PERIOD_END_DAY
    contract["configuration"].update(settlement_policy=SETTLE_THROUGH_PERIOD_END_DAY, end="2034-01-01T00:00:00Z")
    response = _set(released, record, contract, p)
    assert response.status_code != 303 or "closed" in response.headers.get("location", "").lower() or _draft(record) == before
    assert _draft(record) == before
    from app.input_adapter import build_projectinputs_from_snapshot
    with pytest.raises(ValueError, match="BESS_CALENDAR_V2_RELEASE_CLOSED"):
        build_projectinputs_from_snapshot({**before, bess_config.SNAPSHOT_KEY: json.dumps(contract)})


def test_an_old_battery_project_runs_with_the_same_digits_while_the_method_is_open(released, monkeypatch):  # noqa: F811
    record = _prepare(released, "Old hours")
    first, _ = run_storage(released, record)
    kpis, audit = copy.deepcopy(first.last_runtime_summary), copy.deepcopy(first.last_runtime_summary["bess_operating_audit"])
    monkeypatch.setattr(methods, "BESS_CALENDAR_V2_ACTIVATION_ENABLED", True)
    assert _projection(released, record)["contract"]["configuration"]["settlement_policy"] == SETTLE_BEFORE_PERIOD_END_DAY
    again, _ = run_storage(released, record)
    assert again.last_runtime_summary["bess_operating_audit"] == audit
    assert again.last_runtime_composite_hash == first.last_runtime_composite_hash
    assert {k: v for k, v in again.last_runtime_summary.items() if isinstance(v, (int, float))} == {
        k: v for k, v in kpis.items() if isinstance(v, (int, float))}


def test_changing_the_method_asks_for_the_confirmation_again_and_the_run_shows_its_hours(released, opened):  # noqa: F811
    from app.v2.react_compare import build_method_differences
    record = _prepare(released, "New hours")
    old, _ = run_storage(released, record)
    old_audit = copy.deepcopy(old.last_runtime_summary["bess_operating_audit"])
    p = _projection(released, record)
    contract = json.loads(bess_config.with_last_day(json.dumps(p["contract"])))
    assert contract["configuration"]["dispatch"] == p["contract"]["configuration"]["dispatch"]      # a 24-hour plan repeats
    assert _set(released, record, contract, p).status_code == 303
    assert _draft(record)[bess_config.SNAPSHOT_KEY] == bess_config.writable_json(json.dumps(contract))
    from tests.run_clone_csrf import post_valid_csrf
    from tests.test_model_financing_f2 import _workbook_tokens
    refused = post_valid_csrf(released.client, "/v2/workbook/run", headers={"HX-Request": "true"},
                              data=dict(project=record.project_code, **_workbook_tokens(released, record.project_code)))
    assert "BESS_RUN_CONFIRMATION_STALE" in refused.text and len(history(record)) == 1
    assert run_confirmed(released, record.project_code).status_code == 200
    runs = history(record)
    assert len(runs) == 2
    from app.persistence.workspace_repository import get_workspace_state
    audit = get_workspace_state(USER, record.project_id).last_runtime_summary["bess_operating_audit"]
    assert sum(r["hours"] for r in audit) == sum(r["hours"] for r in old_audit) + 24
    assert [r["cash_date"] for r in audit] == [r["cash_date"] for r in old_audit]
    assert [r["hours"] - o["hours"] for r, o in zip(audit, old_audit)] == [24] + [0] * (len(audit) - 1)
    assert {r["battery_hours_method"] for r in audit} == {BESS_CALENDAR_V2}
    assert (audit[0]["first_hour_utc"], audit[-1]["last_hour_utc"]) == ("2028-01-01T00:00:00Z", "2033-12-31T23:00:00Z")
    assert all(datetime.strptime(b["first_hour_utc"], STAMP) - datetime.strptime(a["last_hour_utc"], STAMP) == timedelta(hours=1)
               for a, b in zip(audit, audit[1:]))
    assert next(r for r in runs if r.runtime_summary["bess_operating_audit"] == old_audit)      # the earlier Run is not changed
    assert "battery hours" in build_method_differences(runs)["method_differences"][0]
    shown = _projection(released, record)["evidence"]["periods"]
    assert shown[-1]["last_hour_utc"] == "2033-12-31T23:00:00Z"


def test_the_engine_asks_the_module_that_knows_both_methods_and_the_release_stays_closed():
    import inspect
    from financial_engine import orchestrator
    source = inspect.getsource(orchestrator.run_operating_model)
    assert source.count("from financial_engine.bess_calendar import operating_evidence") == 1
    assert "from financial_engine.bess import operating_evidence" not in source
    assert (methods.BESS_CALENDAR_V2_ACTIVATION_ENABLED, methods.BESS_CALENDAR_V2_FOR_NEW_PROJECTS) == (False, False)


def test_a_stored_plan_of_the_new_method_does_not_run_after_the_switch_was_closed(released, monkeypatch):  # noqa: F811
    monkeypatch.setattr(methods, "BESS_CALENDAR_V2_ACTIVATION_ENABLED", True)
    record = _prepare(released, "Closed again")
    p = _projection(released, record)
    assert _set(released, record, json.loads(bess_config.with_last_day(json.dumps(p["contract"]))), p).status_code == 303
    assert run_confirmed(released, record.project_code).status_code == 200
    stored = history(record)
    monkeypatch.setattr(methods, "BESS_CALENDAR_V2_ACTIVATION_ENABLED", False)
    answer = run_confirmed(released, record.project_code)
    assert "banner-error" in answer.text and history(record) == stored           # the Run made before stays as it was


def _plan_for(env, record, cod, years, last_day):  # noqa: F811
    """The project moved to other dates, with a plan of the new method made from the calendar above."""
    from app.persistence.workspace_repository import get_workspace_state, save_workspace_state
    from app.workbook.bess_config import SNAPSHOT_KEY
    draft = _draft(record)
    contract = json.loads(draft[SNAPSHOT_KEY])
    config = plan(cod, last_day)
    config["battery"] = {**contract["configuration"]["battery"], "useful_life_years": 30}
    for row in config["dispatch"]:
        row["sell_price_eur_mwh"] *= 3
    draft = {**draft, "cod_date": cod.isoformat(), "horizon_years": str(years), "tenor_years": str(max(years - 1, 1)),
             SNAPSHOT_KEY: bess_config.writable_json(json.dumps({**contract, "configuration": config}))}
    ws = get_workspace_state(USER, record.project_id)
    save_workspace_state(user_id=USER, project_id=record.project_id, project_code=record.project_code, draft_snapshot=draft, saved_snapshot=draft,
                         last_runtime_snapshot=ws.last_runtime_snapshot or {}, last_runtime_summary=ws.last_runtime_summary or {}, governance_state=ws.governance_state or {})
    return config


@pytest.mark.parametrize("cod,years,last_day", [
    (date(2028, 1, 1), 2, date(2029, 12, 31)), (date(2031, 1, 1), 3, date(2033, 12, 31)),
    (date(2031, 7, 14), 3, date(2034, 6, 30))], ids=["leap-first-year", "365-days", "partial-first-period"])      # the project's calendar ends with a half-year
def test_a_full_run_counts_every_hour_once_and_its_revenue_is_the_plan(released, opened, cod, years, last_day):  # noqa: F811
    """Hours, revenue and costs of the stored Run against sums made here from the plan and the calendar alone."""
    record = _prepare(released, "Whole run")
    _plan_for(released, record, cod, years, last_day)
    answer = run_confirmed(released, record.project_code)
    assert answer.status_code == 200 and len(history(record)) == 1, answer.text[-1500:]
    summary = history(record)[0].runtime_summary
    audit = summary["bess_operating_audit"]
    calendar = half_years(cod, last_day)
    assert [r["hours"] for r in audit] == [((b - a).days + 1) * 24 for a, b in calendar]
    assert [(r["first_hour_utc"][:10], r["last_hour_utc"][:10]) for r in audit] == [(a.isoformat(), b.isoformat()) for a, b in calendar]
    whole = (last_day - cod).days + 1
    assert sum(r["hours"] for r in audit) == whole * 24
    parsed_plan = parsed(json.loads(_draft(record)[bess_config.SNAPSHOT_KEY])["configuration"])
    hours = evaluate(parsed_plan).hours
    assert len(hours) == whole * 24
    for row, (first, last) in zip(audit, calendar):
        own = [h for h in hours if first <= h.start.date() <= last]
        assert Decimal(row["gross_sale_revenue_keur"]) == sum((h.gross_sale_revenue_keur for h in own), Decimal(0))
        assert Decimal(row["grid_export_mwh"]) == sum((h.grid_export_mwh for h in own), Decimal(0))
    from app.persistence.workspace_repository import get_workspace_state
    pnl = {str(r["date"]): r for r in get_workspace_state(USER, record.project_id).last_financial_statements["pnl"]["periods"]}
    assert [pnl[r["cash_date"]]["revenues_keur"] for r in audit] == pytest.approx([float(r["gross_sale_revenue_keur"]) for r in audit], abs=0.0051)      # stored to 2 decimals


def test_the_file_shows_the_first_and_last_working_hour():
    from types import SimpleNamespace
    from openpyxl import Workbook
    from app.export import bess_reporting
    start, last_day = date(2028, 1, 1), date(2028, 12, 31)
    for included in (False, True):
        raw = json.dumps({"version": 1, "configuration": plan(start, last_day, included=included), "variable_om_eur_per_dc_mwh": 0})
        audit = [json.loads(r) for r in operating_evidence(raw, axis(start, 1))]
        ev = SimpleNamespace(runtime_summary={"bess_operating_audit": audit, "bess_input_contract": raw}, state="CURRENT", snapshot_id="S",
                             ran_at="", engine_version="", evidence_digest="0" * 64, source="LAST_RUN", state_reason="", history_id="")
        wb = Workbook()
        bess_reporting.write_bess_sheets(wb, ev)
        cells = [c for row in wb[bess_reporting.SHEET_BESS_AUDIT].iter_rows(values_only=True) for c in row if c is not None]
        assert ("2028-12-31T23:00:00Z" in cells) is included and ("First working hour (UTC)" in cells) is included


def test_new_projects_start_with_the_present_method_until_that_is_decided(opened, monkeypatch):
    snapshot = {"cod_date": "2031-07-14", "construction_months": 12, "horizon_years": 3}
    now = react_bess._starting_contract(snapshot)["configuration"]
    assert (now["settlement_policy"], now["end"]) == (SETTLE_BEFORE_PERIOD_END_DAY, "2034-06-30T00:00:00Z")
    monkeypatch.setattr(methods, "BESS_CALENDAR_V2_FOR_NEW_PROJECTS", True)
    then = react_bess._starting_contract(snapshot)["configuration"]
    assert (then["settlement_policy"], then["end"]) == (SETTLE_THROUGH_PERIOD_END_DAY, "2034-07-01T00:00:00Z")


@pytest.mark.usefixtures("stage3_artifacts")
@pytest.mark.parametrize("included", [False, True], ids=["earlier-hours", "last-day-included"])
@pytest.mark.parametrize("arm", ["v10", "v11"])
def test_a_battery_run_is_the_same_with_the_native_kernels(opened, monkeypatch, included, arm):
    """The hours come from Python in both; what the kernels calculate from them must not differ in one bit."""
    from financial_engine.native_v10.config import NativeConfig
    from financial_engine.native_v11.config import Stage3Config
    from tests.native_v10_support import evidence_of
    from tests.test_finco39_dated_native_parity import _run_production_arm
    from tests.test_m7_bess_canonical_finance import candidate
    project, raw = candidate(monkeypatch)
    if included:
        project = bess_config.apply_config(project, bess_config.with_last_day(json.dumps(raw)))
    off10, off11 = NativeConfig(mode="off"), Stage3Config(mode="off")
    v10, v11 = (NativeConfig(mode="candidate", stage2_experimental=True), off11) if arm == "v10" else (off10, Stage3Config(mode="candidate"))
    python, before10, before11 = _run_production_arm(project, "storage", off10, off11)
    native, used10, used11 = _run_production_arm(project, "storage", v10, v11)
    assert before10["native_solves"] == before11["native_models"] == 0
    assert (used10["native_solves"] if arm == "v10" else used11["native_models"]) > 0, (used10, used11)
    assert evidence_of(native) == evidence_of(python)
    notes = [n for e in python.g2c_result.financing_result.project_model_result.provenance.derivation_evidence for n in e.notes if "bess_native_hourly_v1" in n]
    hours = {r["period_index"]: r["hours"] for r in map(json.loads, notes)}.values()
    assert sum(hours) == (731 if included else 730) * 24
