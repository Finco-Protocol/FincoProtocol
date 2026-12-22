"""Matched synthetic Solar/Wind controls through the released HTTP editors, with Senior, legal equity and SHL together.

The expected operating rows come from an independent calculation in this file (calendar days, entered MWh, price), not
from the engine. They prove operating rows only: no claim about debt, tax or returns follows from them.
"""
from __future__ import annotations

import hashlib
import json
from datetime import date, timedelta

import pytest

from tests import matched_operating_controls as M
from tests.test_model_financing_f2 import run
from tests.test_sc34_statements_drilldown import env, history  # noqa: F401

EUR = 0.005 + 1e-9   # persisted statement cells are stored to 0.01 kEUR, so half a cent of a kEUR (EUR 5) per period
MWH = 0.0001


@pytest.fixture(autouse=True)
def _react_workspace(env, monkeypatch):
    from app.v2.grid_router import router as grid
    monkeypatch.setenv("FINCO_MODEL_REACT_V1", "1")
    env.client.app.include_router(grid, prefix="/v2")


def _year_days(year):
    return (date(year + 1, 1, 1) - date(year, 1, 1)).days


def _operating_rows(ws, cod=date(2031, 1, 1)):
    """(end date, days, P&L row, cash row) for operating periods; both period ends are inclusive."""
    statements = ws.last_financial_statements
    dated = statements["pf_cash_waterfall"]["periods"]
    pnl = statements["pnl"]["periods"]
    assert len(dated) == len(pnl)
    out, previous = [], cod - timedelta(days=1)
    for cash, row in zip(dated, pnl):
        end = date.fromisoformat(cash["date"][:10])
        if row["revenues_keur"]:
            out.append((end, (end - previous).days, row, cash))
            previous = end
    return out


@pytest.mark.parametrize("technology", ["solar", "wind"])
def test_every_operating_period_matches_the_independent_control(env, technology):
    c = M.CONTROLS[technology]
    rec = M.create(env, technology, shl=True)
    assert history(rec) == [], "saving never runs the model"
    ws, _ = run(env, rec)
    rows = _operating_rows(ws)
    assert len(rows) == 40 and rows[0][0] == date(2031, 6, 30) and rows[-1][0] == date(2050, 12, 31)
    annual = {}
    for end, days, row, _cash in rows:
        share = days / _year_days(end.year)
        revenue, opex = c["mwh"] * c["price"] / 1000 * share, c["opex"] * share
        assert row["revenues_keur"] == pytest.approx(revenue, abs=EUR), end
        assert row["operating_expenses_keur"] == pytest.approx(opex, abs=EUR), end
        total = annual.setdefault(end.year, [0.0, 0.0])
        total[0] += row["revenues_keur"]
        total[1] += row["revenues_keur"] - row["operating_expenses_keur"]
    assert [days for _, days, _, _ in rows[:2]] == [181, 184]
    assert any(_year_days(end.year) == 366 for end, *_ in rows)
    expected = {"wind": (6500, 5300), "solar": (3850, 3150)}[technology]
    assert len(annual) == 20
    for year, values in annual.items():
        assert values == pytest.approx(expected, abs=2 * EUR), year

    # Senior, legal equity and shareholder loan are all present in the same Run.
    opening = ws.last_financial_statements["balance_sheet"]["periods"][0]
    assert ws.last_runtime_summary["senior_debt_keur"] > 0
    assert opening["shl_balance_keur"] > 0
    assert ws.last_runtime_summary["sponsor_equity_sources_keur"] > 0
    assert sum(cash["senior_principal_keur"] for *_, cash in rows) == pytest.approx(
        ws.last_runtime_summary["senior_debt_keur"], abs=24 * EUR)     # 24 rounded repayments


def _digest(entry):
    return hashlib.sha256(json.dumps(entry.to_dict(), sort_keys=True, default=str).encode()).hexdigest()


def _total_revenue(ws):
    return sum(row["revenues_keur"] for _, _, row, _ in _operating_rows(ws))


@pytest.mark.parametrize("rate, total", [("0", 77_000.0), ("0.4", sum(3850 * .996 ** y for y in range(20)))])
def test_explicit_zero_and_default_rate_give_the_expected_20_year_revenue(env, rate, total):
    rec = M.create(env, "solar", shl=True, degradation=rate)
    basis = M.get(env, rec.project_code, "fields/project_setup")["production_basis"]
    assert basis["degradation_explicit"] is True
    assert basis["degradation_annual"] == pytest.approx(float(rate) / 100, abs=1e-15)
    ws, _ = run(env, rec)
    assert _total_revenue(ws) == pytest.approx(total, abs=40 * EUR)
    by_year = {}
    for end, _, row, _ in _operating_rows(ws):
        by_year[end.year] = by_year.get(end.year, 0) + row["revenues_keur"]
    assert by_year[2031] == pytest.approx(3850, abs=2 * EUR), "the first operating year carries no degradation"
    assert by_year[2032] == pytest.approx(3850 * (1 - float(rate) / 100), abs=2 * EUR)


@pytest.mark.parametrize("basis, factor", [
    ("GROSS_BEFORE_AVAILABILITY", .99 * .99), ("NET_OF_PLANT_AVAILABILITY", .99),
    ("NET_OF_GRID_AVAILABILITY", .99), ("NET_OF_PLANT_AND_GRID_AVAILABILITY", 1.0)])
def test_basis_applies_each_loss_exactly_once(env, basis, factor):
    rec = M.create(env, "solar", mwh=75_000, price=60, basis=basis, shl=True)
    shown = M.get(env, rec.project_code, "fields/project_setup")["production_basis"]
    assert shown["loss_basis"] == basis and shown["loss_basis_explicit"] is True
    assert shown["after_availability_mwh"] == pytest.approx(75_000 * factor, abs=MWH)
    ws, _ = run(env, rec)
    first = sum(row["revenues_keur"] for end, _, row, _ in _operating_rows(ws) if end.year == 2031)
    assert first == pytest.approx(75_000 * factor * 60 / 1000, abs=2 * EUR)     # 4,410.45 gross, 4,500.00 net


def test_leap_year_start_and_partial_first_year_follow_calendar_days(env):
    rec = M.create(env, "wind", cod="2032-03-01", shl=True)
    ws, _ = run(env, rec)
    end, days, row, _ = _operating_rows(ws, date(2032, 3, 1))[0]
    assert end == date(2032, 6, 30) and days == (end - date(2032, 2, 29)).days == 122
    assert row["revenues_keur"] == pytest.approx(6500 * 122 / 366, abs=EUR)


def test_basis_change_is_reversible_and_never_rewrites_a_saved_run(env):
    code = (rec := M.create(env, "wind", basis="GROSS_BEFORE_AVAILABILITY", shl=True)).project_code
    ws, _ = run(env, rec)
    before = _total_revenue(ws)
    first = history(rec)
    assert len(first) == 1
    frozen = _digest(first[0])

    r = M.save_one(env, code, M.TECH + "yield_loss_basis", "NET_OF_PLANT_AND_GRID_AVAILABILITY")
    assert r.status_code == 303 and "v2_err" not in r.headers["location"]
    overview = M.get(env, code, "overview")
    assert overview["production_basis"]["loss_basis"] == "GROSS_BEFORE_AVAILABILITY", "the last Run keeps its own basis"
    assert len(history(rec)) == 1, "Save is not a Run"

    # Back to gross restores the saved 99 % assumptions, not 100 %.
    r = M.save_one(env, code, M.TECH + "yield_loss_basis", "GROSS_BEFORE_AVAILABILITY")
    assert r.status_code == 303 and "v2_err" not in r.headers["location"]
    basis = M.get(env, code, "fields/project_setup")["production_basis"]
    assert basis["plant_availability"] == basis["grid_availability"] == pytest.approx(.99)
    ws, _ = run(env, rec)
    assert _total_revenue(ws) == pytest.approx(before, abs=EUR)
    after = history(rec)
    assert len(after) == 2
    assert _digest(next(e for e in after if e.history_id == first[0].history_id)) == frozen


@pytest.mark.parametrize("field, value", [
    ("annual_degradation_pct", "-0.1"), ("annual_degradation_pct", "101"), ("annual_degradation_pct", "abc"),
    ("plant_availability_pct", "100.5"), ("grid_availability_pct", "nan"), ("yield_loss_basis", "NET")])
def test_invalid_values_are_refused_and_nothing_is_saved(env, field, value):
    code = env.create("solar").project_code
    before = M.get(env, code, "fields/project_setup")
    r = M.save_one(env, code, M.TECH + field, value)
    assert r.status_code >= 400 or "v2_err" in r.headers.get("location", "")
    batch = M.save_cells(env, code, {M.TECH + field: value})
    assert batch.status_code >= 400, batch.text[:200]
    after = M.get(env, code, "fields/project_setup")
    assert after["production_basis"] == before["production_basis"]
    assert after["save"]["content_hash"] == before["save"]["content_hash"]


def test_explicit_zero_is_a_saved_value_and_clearing_it_restores_the_template_and_hash(env):
    code = env.create("solar").project_code
    # The first Save of any field normalises the seeded draft; compare states after it.
    assert M.save_one(env, code, M.TECH + "annual_degradation_pct", "").status_code == 303
    start = M.get(env, code, "fields/project_setup")
    basis = start["production_basis"]
    assert basis["degradation_explicit"] is False and basis["loss_basis_explicit"] is False
    assert M.save_one(env, code, M.TECH + "annual_degradation_pct", "0").status_code == 303
    zero = M.get(env, code, "fields/project_setup")
    assert zero["production_basis"]["degradation_annual"] == 0 and zero["production_basis"]["degradation_explicit"]
    assert zero["save"]["content_hash"] != start["save"]["content_hash"], "0 % is a saved value, not a blank"
    assert M.save_one(env, code, M.TECH + "annual_degradation_pct", "").status_code == 303
    cleared = M.get(env, code, "fields/project_setup")
    assert cleared["production_basis"] == basis
    assert cleared["save"]["content_hash"] == start["save"]["content_hash"]


@pytest.mark.parametrize("kind", ["data_center", "ev_charging"])
def test_other_technologies_refuse_the_inputs(env, kind):
    code = env.create(kind).project_code
    r = M.save_one(env, code, M.TECH + "annual_degradation_pct", "0")
    assert r.status_code >= 400 or "v2_err" in r.headers.get("location", "")


@pytest.mark.parametrize("basis, annual", [(50_000, 2_500), (35_000, 1_750)])
def test_one_asset_20_year_straight_line_control(basis, annual):
    """Engine schedule for one explicit 20-year asset. Project cost lines keep their own asset lives; this does not change them."""
    from finco_core.engine.contractual_calendar import (
        ContractualInterval, ContractualReportingPeriod, contractual_depreciation_schedule)
    from finco_core.inputs import AssetClass, CapexItem
    ends = [date(y, *md) for y in range(2031, 2051) for md in ((6, 30), (12, 31))]
    starts = [date(2031, 1, 1), *(d + timedelta(days=1) for d in ends[:-1])]
    summary = contractual_depreciation_schedule(
        [CapexItem("asset", basis, asset_class=AssetClass.WIND_TURBINES, useful_life_override=20)],
        cod=date(2031, 1, 1), reporting_periods=[
            ContractualReportingPeriod(i, i, ContractualInterval(a, b + timedelta(days=1)), False, False, ())
            for i, (a, b) in enumerate(zip(starts, ends))])
    charge = list(summary.period_depreciation_keur.values())
    assert len(charge) == 40 and sum(charge) == pytest.approx(basis, abs=1e-6)
    life_days = (date(2051, 1, 1) - date(2031, 1, 1)).days
    for start, end, value in zip(starts, ends, charge):
        assert value == pytest.approx(basis * ((end - start).days + 1) / life_days, abs=1e-6)
    assert charge[0] + charge[1] == pytest.approx(annual, abs=annual * .001)      # 365 of 7,305 days, not exactly 1/20
