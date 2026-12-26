"""OD-TIME-02/v1: operation from the actual start to the contractual end, for every technology (closed by default).

The expected money is made here from the project's own drivers and a plain day-by-day calendar. Nothing in the oracle
uses the engine's periods, day counts or schedules.
"""
from __future__ import annotations

import json
from calendar import isleap
from dataclasses import replace
from datetime import date, timedelta

import pytest

from app import project_factories as pf
from app.services import production_financial_authority as pfa
from app.workbook import calculation_methods as methods, exact_dates
from finco_core.engine.date_authority import DATE_AUTHORITY_VERSION, EXACT_DATES_VERSION
from financial_engine.financing.generic_product_policy import derive_construction_financing

DAY = timedelta(days=1)


@pytest.fixture
def opened(monkeypatch):
    monkeypatch.setattr(methods, "EXACT_DATES_ACTIVATION_ENABLED", True)


def _anniversary(start: date, years: int) -> date:
    """The same day ``years`` later; 29 February becomes 28 February in a common year."""
    try:
        return start.replace(year=start.year + years)
    except ValueError:
        return date(start.year + years, 2, 28)


def _months_before(day: date, months: int) -> date:
    n = day.year * 12 + day.month - 1 - months
    return date(n // 12, n % 12 + 1, day.day)


def _dated(kind: str, cod: date, *, months=None, version=EXACT_DATES_VERSION, **info):
    base = getattr(pf, f"create_generic_{kind}_reference")()
    months = months or base.info.construction_months
    base = replace(base, info=replace(base.info, financial_close=_months_before(cod, months), cod_date=cod,
                                      construction_months=months, date_authority_version=version, **info))
    if kind == "ev_charging":
        from app.ev_charging_economics import apply_ev_charging_runtime_adapter
        base = apply_ev_charging_runtime_adapter(base)
    return base


def _paid_at_close(inputs):
    """The same costs, all paid on the first day, so any number of construction months can be used."""
    items = {name: replace(getattr(inputs.capex, name), y0_share=1.0, spending_profile=()) for name in inputs.capex._CAPEX_ITEM_FIELDS}
    return replace(inputs, capex=replace(inputs.capex, **items))


def _yearly(kind: str, year: int) -> tuple[float, float]:
    """(income, bought electricity) in kEUR of one full year of operation, from the published generic drivers."""
    if kind == "data_center":            # 20 MW of IT load
        filled = {1: .55, 2: .70}.get(year, .85)
        return 20 * 12 * 175.0 * filled * 1.02 ** (year - 1), 20 * filled * 1.30 * 8760 * 70.0 / 1000 * 1.02 ** (year - 1)
    hours = {1: 1200, 2: 1600}.get(year, 2000)      # 5 MW of chargers
    return 5 * hours * .40 * 1.02 ** (year - 1), 5 * hours / .94 * .12 * 1.02 ** (year - 1)


def _by_period(kind: str, cod: date, years: int, periods, which: int) -> list[float]:
    """Each day carries 1/365 or 1/366 of its own year of operation and belongs to one half-year."""
    end, out = _anniversary(cod, years), []
    starts = [_anniversary(cod, n) for n in range(years + 1)]
    day, last = cod, periods[0]
    for p in periods:
        total = 0.0
        while day < end and day <= p.period_end:
            year = max(n for n, s in enumerate(starts) if s <= day) + 1
            total += _yearly(kind, year)[which] / (366 if isleap(day.year) else 365)
            day += DAY
        out.append(total)
        last = p
    assert day == end and last.period_end == end - DAY
    return out


def _run(inputs, kind):
    clean = pfa.run_clean_production(inputs, project_type=kind)
    return clean, clean.g2c_result.financing_result.project_model_result


STARTS = [date(2031, 6, 23), date(2031, 6, 24), date(2031, 6, 30), date(2031, 7, 1), date(2031, 12, 25), date(2032, 1, 1), date(2032, 2, 28)]


@pytest.mark.parametrize("cod", STARTS, ids=str)
@pytest.mark.parametrize("kind", ["data_center", "ev_charging"])
def test_every_day_of_operation_is_paid_once_and_in_its_own_year(kind, cod):
    inputs = _dated(kind, cod)
    clean, model = _run(inputs, kind)
    rows = [p for p in model.periods if p.is_operation]
    years = inputs.info.horizon_years
    assert rows[0].period_start == cod and rows[-1].period_end == _anniversary(cod, years) - DAY
    assert [p.revenue_keur for p in rows] == pytest.approx(_by_period(kind, cod, years, rows, 0), abs=1e-6)
    assert clean.authority_metadata["date_authority_version"] == EXACT_DATES_VERSION
    assert clean.authority_metadata["calendar_mode"] == "DATED_CONTRACTUAL"


@pytest.mark.parametrize("kind", ["data_center", "ev_charging"])
def test_bought_electricity_follows_the_same_days(kind):
    """The cost with and without the electricity line, against the electricity counted here."""
    from financial_engine.adapters.project_inputs import from_project_inputs
    from financial_engine.orchestrator import run_operating_model
    cod = date(2031, 6, 24)
    inputs = _dated(kind, cod)
    name = "Electricity Procurement" if kind == "ev_charging" else __import__("app.data_center_authority", fromlist=["x"]).DC_POWER_OPEX_ITEM_NAME
    plain = tuple(i for i in inputs.opex if not i.percentage_of_opex)
    assert sum(i.name == name for i in plain) == 1
    costs = lambda items: [p for p in run_operating_model(from_project_inputs(replace(inputs, opex=items))).periods if p.is_operation]  # noqa: E731
    whole, without = costs(plain), costs(tuple(i for i in plain if i.name != name))
    found = [a.opex_keur - b.opex_keur for a, b in zip(whole, without)]
    assert found == pytest.approx(_by_period(kind, cod, inputs.info.horizon_years, whole, 1), abs=1e-6)


@pytest.mark.parametrize("months", [1, 12, 18, 48])
@pytest.mark.parametrize("kind", ["solar", "wind", "data_center", "ev_charging"])
def test_construction_ends_the_day_before_operation(kind, months):
    for cod in (date(2031, 6, 23), date(2031, 6, 24), date(2031, 6, 30), date(2031, 12, 25), date(2032, 2, 28)):
        periods = derive_construction_financing(_paid_at_close(_dated(kind, cod, months=months))).periods
        assert periods[0].start_date == _months_before(cod, months) and periods[-1].end_date == cod - DAY
        assert all(b.start_date == a.end_date + DAY for a, b in zip(periods, periods[1:]))
        assert sum((p.end_date - p.start_date).days + 1 for p in periods) == (cod - _months_before(cod, months)).days


def test_the_released_calendars_keep_their_construction_columns():
    """The defect stays visible where it is: interest until 30 June although operation starts on 24 June."""
    for version in (None, "LEGACY_CALENDAR/v0", DATE_AUTHORITY_VERSION):
        assert derive_construction_financing(_dated("solar", date(2031, 6, 24), version=version)).periods[-1].end_date == date(2031, 6, 29)
    assert derive_construction_financing(_dated("solar", date(2031, 6, 23), version=None)).periods[-1].end_date == date(2031, 6, 22)


@pytest.mark.parametrize("kind", ["solar", "wind"])
def test_one_day_later_is_one_day_of_difference(kind):
    """The project uses of 23 and 24 June differ by about one day of interest, not by a week."""
    uses = {}
    for cod in (date(2031, 6, 23), date(2031, 6, 24)):
        for version in (DATE_AUTHORITY_VERSION, EXACT_DATES_VERSION):
            _clean, _model = _run(_dated(kind, cod, version=version), kind)
            uses[cod.day, version] = _clean.g2c_result.financing_result.gearing_basis_keur
    assert uses[23, DATE_AUTHORITY_VERSION] == uses[23, EXACT_DATES_VERSION]        # no gap on this day, so nothing to correct
    assert abs(uses[24, EXACT_DATES_VERSION] - uses[23, EXACT_DATES_VERSION]) < 5.0
    assert uses[24, DATE_AUTHORITY_VERSION] - uses[23, DATE_AUTHORITY_VERSION] > 15.0


def test_a_leap_day_start_and_a_long_and_a_short_life():
    base = _paid_at_close(_dated("data_center", date(2032, 1, 29), months=1))
    inputs = replace(base, info=replace(base.info, financial_close=date(2031, 1, 29), cod_date=date(2032, 2, 29), construction_months=13))
    _clean, model = _run(inputs, "data_center")
    rows = [p for p in model.periods if p.is_operation]
    assert rows[0].period_start == date(2032, 2, 29) and rows[-1].period_end == date(2052, 2, 28)
    assert sum(p.revenue_keur for p in rows) == pytest.approx(sum(_by_period("data_center", date(2032, 2, 29), 20, rows, 0)), abs=1e-6)
    for years in (1, 2, 40):
        axis = exact_dates.operating_periods(date(2031, 6, 24), 12, years, {exact_dates.SNAPSHOT_KEY: EXACT_DATES_VERSION})
        assert axis[0].start_date == date(2031, 6, 24) and axis[-1].end_date == _anniversary(date(2031, 6, 24), years) - DAY


# ── closed ─────────────────────────────────────────────────────────────────────────────────────────

def test_closed_everywhere_when_the_switch_is_closed(monkeypatch):
    from app.workbook.update_service import NonEditableFieldError, WorkbookUpdateService
    from app.services.new_project_calendar import stamp_new_project_date_authority
    assert methods.EXACT_DATES_FOR_NEW_PROJECTS is False
    monkeypatch.setattr(methods, "EXACT_DATES_ACTIVATION_ENABLED", False)
    with pytest.raises(NonEditableFieldError, match="EXACT_DATES_RELEASE_CLOSED"):
        WorkbookUpdateService.validate_field_update(exact_dates.FIELD_ID, EXACT_DATES_VERSION)
    assert exact_dates.choice({}, project_type="Solar", cod=date(2031, 6, 24), months=12, horizon=25) is None
    assert stamp_new_project_date_authority({}, project_type="Data Center") == {}


def test_a_project_can_only_move_forward(opened):
    from app.workbook.update_service import NonEditableFieldError, WorkbookUpdateService
    assert WorkbookUpdateService.validate_field_update(exact_dates.FIELD_ID, EXACT_DATES_VERSION).is_valid
    for other in ("", "LEGACY_CALENDAR/v0", DATE_AUTHORITY_VERSION, "OD-TIME-03/v1"):
        with pytest.raises(NonEditableFieldError, match="EXACT_DATES_CHOICE_INVALID"):
            WorkbookUpdateService.validate_field_update(exact_dates.FIELD_ID, other)


def test_new_projects_need_the_second_decision(opened, monkeypatch):
    from app.services.new_project_calendar import stamp_new_project_date_authority as stamp
    assert stamp({}, project_type="Data Center") == {} and stamp({}, project_type="Solar")["date_authority_version"] == DATE_AUTHORITY_VERSION
    monkeypatch.setattr(methods, "EXACT_DATES_FOR_NEW_PROJECTS", True)
    assert stamp({}, project_type="Storage") == {}                                        # a battery also needs the hours of its last day
    monkeypatch.setattr(methods, "BESS_CALENDAR_V2_ACTIVATION_ENABLED", True)
    for kind in ("Solar", "Wind", "Data Center", "Ev Charging", "Storage"):
        assert stamp({}, project_type=kind)["date_authority_version"] == EXACT_DATES_VERSION
    assert stamp({}, template_source="generic_ev_charging_reference")["date_authority_version"] == EXACT_DATES_VERSION
    assert stamp({"date_authority_version": "LEGACY_CALENDAR/v0"}, project_type="Solar")["date_authority_version"] == "LEGACY_CALENDAR/v0"
    assert stamp({}, project_type="Portfolio") == {}


def test_the_choice_names_both_sets_of_dates(opened):
    found = exact_dates.choice({}, project_type="EV Charging", cod=date(2031, 6, 24), months=12, horizon=20)
    assert found["used"] is False
    assert found["present"] == {"first_day": "2031-06-30", "last_day": "2051-06-30"} and found["present_last_construction_day"] == "2031-06-29"
    assert found["exact"] == {"first_day": "2031-06-24", "last_day": "2051-06-23"} and found["exact_last_construction_day"] == "2031-06-23"
    dated = exact_dates.choice({"date_authority_version": DATE_AUTHORITY_VERSION}, project_type="Solar", cod=date(2031, 6, 24), months=12, horizon=20)
    assert dated["present"] == dated["exact"] and dated["present_last_construction_day"] == "2031-06-29"
    assert exact_dates.choice({}, project_type="Portfolio", cod=date(2031, 6, 24), months=12, horizon=20) is None
    json.dumps(found)


# ── the whole application ─────────────────────────────────────────────────────────────────────────────────────

from app.persistence.workspace_repository import get_workspace_state  # noqa: E402
from tests.test_finco45b_dated_calendar_default import _edit, _run as _http_run, _version  # noqa: E402
from tests.test_model_react_wf2_projections_v1 import OWNER, env  # noqa: E402,F401


@pytest.fixture(autouse=True)
def _in_process(monkeypatch):
    from app.runtime.model_execution import ModelExecutionConfig, ModelExecutor, reset_model_executor_for_tests
    monkeypatch.setenv("FINCO_MODEL_EXECUTION_MODE", "thread")
    reset_model_executor_for_tests(ModelExecutor(ModelExecutionConfig(mode="thread")))


def _move(env, record):  # noqa: F811
    from app.workbook.registry import WORKBOOK
    from app.workbook.update_service import WorkbookUpdateService
    offer = env.client.get("/v2/model-react/construction-timing", params={"project": record.project_code}).json()["exact_dates"]
    save = env.client.get("/v2/model-react/fields/project_setup", params={"project": record.project_code}).json()["save"]
    ws = get_workspace_state(OWNER, record.project_id)
    WorkbookUpdateService.apply_batch_draft_update(
        ws=ws, updates=[(offer["cell"]["field_id"], offer["cell"]["value"])], content_hash=save["content_hash"],
        workbook_version=WORKBOOK.version, expected_scenario_id=ws.active_scenario_id, project_record=record, actor_user_id=record.user_id)
    return offer


def _meta_of(env, record):  # noqa: F811
    return env.client.get("/v2/model-react/runs", params={"project": record.project_code}).json()["exports"]["last_run"]["csrf_token"]


def _history(record):
    from app.persistence.run_history_repository import get_run_history
    return sorted(get_run_history(OWNER, record.project_id), key=lambda h: h.created_at)


@pytest.mark.parametrize("kind", ["solar", "data_center", "ev_charging"])
def test_an_earlier_project_moves_only_when_the_user_chooses_it(env, opened, monkeypatch, kind):  # noqa: F811
    """Saved, moved, run and exported through the application; the earlier Run keeps its dates and results."""
    import io
    import openpyxl
    from app.services import new_project_calendar as npc
    monkeypatch.setenv(npc.ENV, "legacy")                      # a project made before dated calendars
    record = env.create(kind)
    _edit(env, record, cod_date="2031-06-24")
    first, _meta = _http_run(env, record)
    assert first.status_code == 200 and _version(record) is None, first.text[:800]
    before = json.dumps(_history(record)[0].runtime_summary, sort_keys=True, default=str)
    offer = _move(env, record)
    assert offer["present"]["first_day"] == "2031-06-30" and offer["exact"]["first_day"] == "2031-06-24"
    assert _version(record) == EXACT_DATES_VERSION and len(_history(record)) == 1                 # Save is not Run
    second, _meta = _http_run(env, record)
    assert second.status_code == 200, second.text[:800]
    runs = _history(record)
    assert len(runs) == 2 and json.dumps(runs[0].runtime_summary, sort_keys=True, default=str) == before
    pnl = [r for r in get_workspace_state(OWNER, record.project_id).last_financial_statements["pnl"]["periods"] if str(r["date"]) > "2031-06-24"]
    assert str(pnl[-1]["date"]) == offer["exact"]["last_day"] and str(pnl[0]["date"]) == "2031-06-30"
    assert runs[1].runtime_summary.get("date_authority_version", EXACT_DATES_VERSION) == EXACT_DATES_VERSION
    book = env.client.post("/v2/workbook/export", data={"project": record.project_code, "csrf_token": _meta_of(env, record)})
    assert book.status_code == 200, book.text[:500]
    text = {str(c.value) for sheet in openpyxl.load_workbook(io.BytesIO(book.content)).worksheets for row in sheet.iter_rows() for c in row if c.value is not None}
    assert any(offer["exact"]["last_day"] in value for value in text)


def test_closed_again_nothing_is_offered_and_a_moved_project_is_refused_by_name(env, opened, monkeypatch):  # noqa: F811
    record = env.create("data_center")
    _move(env, record)
    monkeypatch.setattr(methods, "EXACT_DATES_ACTIVATION_ENABLED", False)
    payload = env.client.get("/v2/model-react/construction-timing", params={"project": record.project_code}).json()
    assert "exact_dates" not in payload
    from app.input_adapter import SnapshotInputError, build_projectinputs_from_snapshot
    with pytest.raises(SnapshotInputError, match="EXACT_DATES_RELEASE_CLOSED"):
        build_projectinputs_from_snapshot(get_workspace_state(OWNER, record.project_id).draft_snapshot)
    _http_run(env, record)
    assert _history(record) == []
