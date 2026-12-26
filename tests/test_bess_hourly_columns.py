"""A battery plan with its own values for every hour, written by column (HOURLY_COLUMNS_V1). Closed by default.

Hours, revenue and energy are counted here from the typed rows and the calendar, without the product.
"""
from __future__ import annotations

import copy
import hashlib
import json
import random
from datetime import date, datetime, timedelta
from fractions import Fraction as F

import pytest
from dateutil.relativedelta import relativedelta

from app.v2.react_workspace_router import router as _router  # noqa: F401  (import order, as in the streaming test)
from app.workbook import bess_config
from app.workbook import calculation_methods as methods
from domain.bess.contracts import MAX_JSON_BYTES, BessInputError
from domain.bess.dispatch import evaluate
from domain.bess.hourly_columns import ALPHABET, COLUMNS, FORMAT, HourlyPoints, columns_of
from financial_engine.bess import operating_evidence as evidence_of_rows
from financial_engine.bess_calendar import operating_evidence
from finco_core.inputs.bess_calendar import parse_native_contract
from tests.bess_run_confirmation import run_confirmed
from tests.test_bess_calendar_v2 import STAMP, UTC, _set, axis, half_years, parsed, plan
from tests.test_finco53_bess_creator_lifecycle import USER, _projection, released  # noqa: F401
from tests.test_finco53a_bess_export import _book, _export
from tests.test_finco53c_bess_all_equity import _draft, _prepare
from tests.test_model_decision_workspace_v2 import env  # noqa: F401
from tests.test_sc34_statements_drilldown import history


@pytest.fixture
def opened(monkeypatch):
    monkeypatch.setattr(methods, "BESS_HOURLY_PLAN_ACTIVATION_ENABLED", True)
    monkeypatch.setattr(methods, "BESS_CALENDAR_V2_ACTIVATION_ENABLED", True)


def priced(start, last_day, *, included=True):
    """An hourly plan with another price in every hour."""
    config, draw = plan(start, last_day, included=included, hourly=True), random.Random(7)
    for row in config["dispatch"]:
        row["buy_price_eur_mwh"], row["sell_price_eur_mwh"] = round(draw.uniform(5, 60), 2), round(draw.uniform(150, 400), 2)
    return config


def compact(config):
    return {**config, "dispatch": columns_of(config["dispatch"])}


def native(config):
    return json.dumps({"version": 1, "configuration": config, "variable_om_eur_per_dc_mwh": 0.25}, sort_keys=True, separators=(",", ":"))


YEAR = (date(2031, 1, 1), date(2031, 12, 31))


@pytest.fixture(scope="module")
def year():
    rows = priced(*YEAR)
    return rows, compact(rows)


def test_a_year_fits_and_every_digit_is_kept(year):
    rows, columns = year
    assert len(native(rows)) > MAX_JSON_BYTES > 20 * len(native(columns))
    with pytest.raises(BessInputError):
        parsed(rows)                                                       # the obstacle: one year of rows is too long
    points = parsed(columns).points
    assert isinstance(points, HourlyPoints) and len(points) == 8760
    for row, point in zip(rows["dispatch"], points):
        assert point.coordinate.strftime(STAMP) == row["timestamp"] and point.available is row["available"] and point.source_ref == row["source_ref"]
        assert all(F(getattr(point, k)) == F(repr(v)) for k, v in row.items() if type(v) in (int, float))
    assert points[-1] == points[8759] and points[:3] == tuple(points[i] for i in range(3))
    with pytest.raises(IndexError):
        points[8760]


@pytest.mark.parametrize("start,last_day,included", [(date(2031, 1, 1), date(2031, 6, 30), False), (date(2031, 7, 14), date(2031, 12, 31), True)])
def test_the_calculation_is_the_one_of_the_same_rows(start, last_day, included):
    rows = priced(start, last_day, included=included)
    columns = compact(rows)
    assert evaluate(parsed(rows)).hours == evaluate(parsed(columns)).hours
    periods = tuple(p for p in axis(start, 1) if not p.is_operation or p.end_date <= last_day)
    of_rows, of_columns = ([json.loads(x) for x in operating_evidence(native(c), periods)] for c in (rows, columns))
    if not included:
        assert of_rows == [json.loads(x) for x in evidence_of_rows(native(rows), periods)]
    for a, b in zip(of_rows, of_columns, strict=True):
        assert b.pop("hourly_plan") == FORMAT and a.pop("input_fingerprint") != b.pop("input_fingerprint")      # another document, the same figures
        assert {k: F(v) if isinstance(v, str) and k.endswith(("keur", "mwh", "soh", "efc")) else v for k, v in a.items()} == {
            k: F(v) if isinstance(v, str) and k.endswith(("keur", "mwh", "soh", "efc")) else v for k, v in b.items()}


def test_a_daily_plan_whose_source_bears_the_name_is_still_a_daily_plan():
    config = plan(date(2031, 1, 1), date(2031, 6, 30), included=False)
    periods = tuple(p for p in axis(date(2031, 1, 1), 1) if not p.is_operation or p.end_date <= date(2031, 6, 30))
    named = copy.deepcopy(config)
    named["source_ref"] = FORMAT
    assert operating_evidence(native(named), periods) == evidence_of_rows(native(named), periods)
    assert not any("hourly_plan" in json.loads(row) for row in operating_evidence(native(named), periods))


def _signed(config, /, **changes):
    """The plan with a changed part and a right check value, so that only the change itself can be refused."""
    d = {**copy.deepcopy(config["dispatch"]), **changes}
    lines = [FORMAT, d["first_hour"], str(d["hours"]), *d["sources"], *(f"{n}:{d['columns'][n]['places']}:{d['columns'][n]['width']}:{d['columns'][n]['text']}" for n in COLUMNS)]
    return {**config, "dispatch": {**d, "sha256": hashlib.sha256("\n".join(lines).encode()).hexdigest()}}


def test_missing_partial_moved_or_damaged_hours_are_refused(year):
    rows, columns = year
    parsed(_signed(columns))
    d = columns["dispatch"]

    def column(name, **changes):
        return {"columns": {**d["columns"], name: {**d["columns"][name], **changes}}}
    price = d["columns"]["sell_price_eur_mwh"]
    size = price["width"]
    flat = d["columns"]["import_charge_eur_mwh"]
    cases = [
        ("BESS_HOURLY_COUNT", _signed(columns, **column("sell_price_eur_mwh", text=price["text"][:-size]))),        # part of the file
        ("BESS_HOURLY_HOURS", _signed(columns, hours=8000)), ("BESS_HOURLY_HOURS", _signed(columns, first_hour="2031-01-01T01:00:00Z")),
        ("BESS_HOURLY_HOURS", {**columns, "end": "2033-01-01T00:00:00Z"}),                                          # dates changed later
        ("BESS_HOURLY_DIGEST", {**columns, "dispatch": {**d, "columns": column("sell_price_eur_mwh", text=price["text"][size:] + price["text"][:size])["columns"]}}),
        ("BESS_HOURLY_COLUMN", _signed(columns, **column("sell_price_eur_mwh", text=price["text"][:-1] + "="))),
        ("BESS_HOURLY_FORM", _signed(columns, **column("import_charge_eur_mwh", text="A" + flat["text"]))),
        ("BESS_HOURLY_FORM", _signed(columns, **column("import_charge_eur_mwh", width=1, text=flat["text"] * 8760))),
        ("BESS_HOURLY_FORM", _signed(columns, **column("import_charge_eur_mwh", places=1, text=ALPHABET[20]))),     # 2.0 is written as 2
        ("BESS_HOURLY_COLUMN", _signed(columns, **column("available", text="C"))),
        ("BESS_HOURLY_SOURCES", _signed(columns, sources=["x", "y"])), ("BESS_HOURLY_SOURCES", _signed(columns, sources=["a\nb"])),
        ("BESS_HOURLY_FORMAT", _signed(columns, format="HOURLY_COLUMNS_V2")), ("BESS_SCHEMA", _signed(columns, more=1)),
        ("BESS_LAST_DAY_PRICES_MISSING", _signed(columns, hours=8736)),
        ("BESS_SCHEMA", {**columns, "dispatch": {}}), ("BESS_NUMBER", {**columns, "battery": {**columns["battery"], "charge_power_mw": -1}}),
        ("BESS_POLICY", {**columns, "settlement_policy": None}),
    ]
    for code, broken in cases:
        with pytest.raises(BessInputError, match=code):
            parsed(broken)
    for change, code in ((lambda r: r[:5] + r[6:], "BESS_CONTINUITY"), (lambda r: r[:5] + r[4:], "BESS_CONTINUITY"),
                         (lambda r: [r[1], r[0], *r[2:]], "BESS_CONTINUITY"), (lambda r: [{**r[0], "buy_price_eur_mwh": float("nan")}, *r[1:]], "BESS_NUMBER"),
                         (lambda r: [{**r[0], "buy_price_eur_mwh": -1}, *r[1:]], "BESS_NUMBER"), (lambda r: [{**r[0], "charge_mw": None}, *r[1:]], "BESS_NUMBER"),
                         (lambda r: [{**r[0], "sell_price_eur_mwh": 5e-324}, *r[1:]], "BESS_HOURLY_PRECISION"), (lambda r: [], "BESS_HOURLY_COUNT")):
        with pytest.raises(BessInputError, match=code):
            columns_of(change(rows["dispatch"]))


def test_a_plan_has_one_written_form(year):
    rows, columns = year
    shuffled = json.loads(json.dumps(columns), object_pairs_hook=lambda pairs: dict(reversed(pairs)))
    assert parsed(shuffled).canonical_json == parsed(columns).canonical_json
    typed = [{**r, "sell_price_eur_mwh": float(r["sell_price_eur_mwh"]), "import_charge_eur_mwh": 2.0} for r in rows["dispatch"]]      # 2 and 2.0
    assert columns_of(typed) == columns["dispatch"]


def test_twenty_five_years_with_two_decimals_fit_in_one_document():
    start, hours = datetime(2031, 1, 1, tzinfo=UTC), 219_144
    assert datetime(2056, 1, 1, tzinfo=UTC) - start == timedelta(hours=hours)
    draw = random.Random(3)
    wide = lambda top: {"places": 2, "width": 3, "text": "".join(ALPHABET[v // 4096] + ALPHABET[v // 64 % 64] + ALPHABET[v % 64] for v in (draw.randrange(top) for _ in range(hours)))}  # noqa: E731
    config = plan(date(2031, 1, 1), date(2031, 1, 2))
    day = {**config, "dispatch": columns_of([{**{k: v for k, v in r.items() if k != "utc_hour"}, "timestamp": (start + timedelta(hours=i)).strftime(STAMP)}
                                             for i, r in enumerate(config["dispatch"])])}
    columns = {n: c if c["width"] == 0 else {**c, "text": c["text"] * (hours // 24)} for n, c in day["dispatch"]["columns"].items()}
    columns["buy_price_eur_mwh"], columns["sell_price_eur_mwh"] = wide(20_000), wide(20_000)
    config = _signed({**day, "dispatch_mode": "EXPLICIT_HOURLY", "end": "2056-01-01T00:00:00Z"}, hours=hours, columns=columns)
    raw = native(config)
    assert len(raw) < MAX_JSON_BYTES and len(parse_native_contract(raw).configuration.points) == hours


# ── Save, Run, file and history ────────────────────────────────────────────────

def _dated(record, cod, years):
    from app.persistence.workspace_repository import save_workspace_state
    draft = {**_draft(record), "cod_date": cod.isoformat(), "horizon_years": str(years), "tenor_years": str(max(years - 1, 1))}
    save_workspace_state(user_id=USER, project_id=record.project_id, project_code=record.project_code, draft_snapshot=draft, saved_snapshot=draft,
                         last_runtime_snapshot={}, last_runtime_summary={}, governance_state={})


def _hourly_contract(released, record, cod, last_day):  # noqa: F811
    p = _projection(released, record)
    config = priced(cod, last_day)
    config["battery"] = {**p["contract"]["configuration"]["battery"], "useful_life_years": 30}
    return p, config, {**p["contract"], "configuration": compact(config)}


@pytest.mark.parametrize("cod,years,last_day", [
    (date(2028, 1, 1), 2, date(2029, 12, 31)), (date(2030, 1, 1), 1, date(2030, 12, 31)), (date(2031, 7, 14), 2, date(2033, 6, 30))],
    ids=["leap", "one-year", "partial-first-period"])
def test_save_run_export_and_history(released, opened, cod, years, last_day):  # noqa: F811
    record = _prepare(released, "Own hours")
    _dated(record, cod, years)
    p, typed, contract = _hourly_contract(released, record, cod, last_day)
    assert _set(released, record, contract, p).status_code == 303
    assert history(record) == []                                                                   # Save does not Run
    back = _projection(released, record)
    assert back["contract"] == contract and not back["starting_values"]                            # restored hour for hour
    answer = run_confirmed(released, record.project_code)
    assert answer.status_code == 200 and len(history(record)) == 1, answer.text[-1500:]
    first = history(record)[0]
    audit, calendar = first.runtime_summary["bess_operating_audit"], half_years(cod, last_day)
    assert [r["hours"] for r in audit] == [((b - a).days + 1) * 24 for a, b in calendar]
    sums = [[F(0), F(0), F(0)] for _ in calendar]
    for row in typed["dispatch"]:
        day = date.fromisoformat(row["timestamp"][:10])
        at = next(i for i, (a, b) in enumerate(calendar) if a <= day <= b)
        number = lambda key: F(repr(row[key]))  # noqa: E731,B023
        sums[at][0] += number("discharge_mw") * number("sell_price_eur_mwh") / 1000
        sums[at][1] += number("charge_mw") * number("buy_price_eur_mwh") / 1000
        sums[at][2] += number("discharge_mw")
    assert [(F(r["gross_sale_revenue_keur"]), F(r["charging_purchase_cost_keur"]), F(r["grid_export_mwh"])) for r in audit] == [tuple(s) for s in sums]
    from app.persistence.workspace_repository import get_workspace_state
    pnl = {str(r["date"]): r for r in get_workspace_state(USER, record.project_id).last_financial_statements["pnl"]["periods"]}
    assert [pnl[r["cash_date"]]["revenues_keur"] for r in audit] == pytest.approx([float(s[0]) for s in sums], abs=0.0051)
    cells = [c.value for sheet in _book(_export(released, record)).worksheets for row in sheet.iter_rows() for c in row]
    assert contract["configuration"]["dispatch"]["sha256"] in cells and len(typed["dispatch"]) in cells
    kept = copy.deepcopy(first.runtime_summary)
    # another price in one hour: the saved Run stays as it was and is out of date
    typed["dispatch"][20]["sell_price_eur_mwh"] = 500.25
    changed = {**contract, "configuration": compact(typed)}
    assert _set(released, record, changed, _projection(released, record)).status_code == 303
    after = _projection(released, record)
    assert after["evidence"]["freshness"] == "STALE" and history(record)[0].runtime_summary == kept
    assert _set(released, record, contract, back).status_code != 303                               # an older page cannot write over it
    assert _projection(released, record)["contract"] == changed


def test_a_refused_plan_leaves_the_project_as_it_was(released, opened):  # noqa: F811
    record = _prepare(released, "Refused hours")
    _dated(record, date(2030, 1, 1), 1)
    p, _typed, contract = _hourly_contract(released, record, date(2030, 1, 1), date(2030, 12, 31))
    before = _draft(record)
    damaged = copy.deepcopy(contract)
    text = damaged["configuration"]["dispatch"]["columns"]["sell_price_eur_mwh"]["text"]
    damaged["configuration"]["dispatch"]["columns"]["sell_price_eur_mwh"]["text"] = text[:-3] + "AAB"
    assert _set(released, record, damaged, p).status_code != 303 and _draft(record) == before
    _dated(record, date(2030, 1, 1), 2)                                                            # hours for one year, two years of operation
    before = _draft(record)
    _set(released, record, contract, _projection(released, record))
    answer = run_confirmed(released, record.project_code) if _draft(record) != before else None
    assert history(record) == [] and (answer is None or answer.status_code != 200 or "BESS_FINANCE_AXIS" in answer.text)


def test_two_projects_keep_their_own_hours(released, opened):  # noqa: F811
    made = []
    for name, cod in (("First hours", date(2030, 1, 1)), ("Second hours", date(2031, 1, 1))):
        record = _prepare(released, name)
        _dated(record, cod, 1)
        p, _typed, contract = _hourly_contract(released, record, cod, cod + relativedelta(years=1, days=-1))
        assert _set(released, record, contract, p).status_code == 303
        made.append((record, contract))
    for record, contract in made:
        assert _projection(released, record)["contract"] == contract


def test_closed_it_is_neither_saved_nor_calculated(released, monkeypatch):  # noqa: F811
    monkeypatch.setattr(methods, "BESS_CALENDAR_V2_ACTIVATION_ENABLED", True)
    assert methods.BESS_HOURLY_PLAN_ACTIVATION_ENABLED is False
    record = _prepare(released, "Closed hours")
    _dated(record, date(2030, 1, 1), 1)
    p, _typed, contract = _hourly_contract(released, record, date(2030, 1, 1), date(2030, 12, 31))
    before = _draft(record)
    assert _set(released, record, contract, p).status_code != 303 and _draft(record) == before
    with pytest.raises(ValueError, match="BESS_HOURLY_PLAN_RELEASE_CLOSED"):
        bess_config.writable_json(json.dumps(contract))
    from app.input_adapter import build_projectinputs_from_snapshot
    with pytest.raises(ValueError, match="BESS_HOURLY_PLAN_RELEASE_CLOSED"):
        build_projectinputs_from_snapshot({**before, bess_config.SNAPSHOT_KEY: json.dumps(contract)})
    assert json.loads(bess_config.canonical_json(json.dumps(contract)))["configuration"]["dispatch"] == contract["configuration"]["dispatch"]      # stays readable


def test_the_page_packs_hours_as_the_server_does():
    """The same two days as in frontend/src/app/frame/__tests__/frame.test.mjs, with the check value written there."""
    from pathlib import Path
    first = datetime(2031, 1, 1, tzinfo=UTC)
    made = columns_of([{"timestamp": (first + timedelta(hours=i)).strftime(STAMP), "charge_mw": 0, "discharge_mw": 0, "auxiliary_grid_mw": 0, "available": True,
                        "buy_price_eur_mwh": 30.5, "sell_price_eur_mwh": 100 + i / 4, "import_charge_eur_mwh": 2, "export_charge_eur_mwh": 1, "source_ref": "Own hours"}
                       for i in range(48)])
    assert made["sha256"] in (Path(__file__).parents[1] / "frontend/src/app/frame/__tests__/frame.test.mjs").read_text()
