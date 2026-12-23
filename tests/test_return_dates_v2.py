"""One set of dates for the three IRRs, checked with an IRR solver that does not import the product."""
from __future__ import annotations

import dataclasses
import random
from datetime import date

import pytest
from dateutil.relativedelta import relativedelta

from app import project_factories as pf
from app.capex_profiles.binding import Leaf, bind
from app.capex_profiles.contract import ProfileShape, ProfileSpec
from financial_engine.dated_returns import (
    MONTHLY_DATES, PERIOD_DATES, RETURN_DATES_METHOD_ID, ReturnDatesError, ReturnDatesPolicy, with_return_dates,
)
from financial_engine.dated_returns import model as dated_model
from financial_engine.financing.generic_product_policy import derive_construction_financing, run_with_generic_financing_policy
from financial_engine.run_scope import engine_run_scope
from financial_engine.shareholder_waterfall import run_project_shareholder_waterfall_model
from financial_engine.terminal_cash import TerminalCashPolicy
from tests.terminal_cash_support import project, tax_paid_later


def oracle_xirr(flows):
    """Bisection on the definition: days / 365 from the first date."""
    base = min(d for d, _ in flows)

    def npv(rate):
        return sum(a / (1.0 + rate) ** ((d - base).days / 365.0) for d, a in flows)
    lo, hi = -0.99, 10.0
    assert npv(lo) * npv(hi) < 0
    for _ in range(300):
        mid = (lo + hi) / 2
        lo, hi = (mid, hi) if npv(lo) * npv(mid) > 0 else (lo, mid)
    return (lo + hi) / 2


def finished(p, *, terminal_cash=None):
    """(finished result with the present dates, the inputs it used)."""
    methods = {} if terminal_cash is None else {"terminal_cash": terminal_cash}
    with engine_run_scope():
        result, applied, _ = run_with_generic_financing_policy(
            p, lambda a: run_project_shareholder_waterfall_model(a, **methods))
    return result, applied


def both(p, **kw):
    before, applied = finished(p, **kw)
    return before, with_return_dates(before, project_inputs=applied, policy=ReturnDatesPolicy())


REFERENCE = {
    "solar": pf.create_generic_solar_reference, "wind": pf.create_generic_wind_reference,
    "data-center": pf.create_generic_data_center_reference, "ev-charging": pf.create_generic_ev_charging_reference,
    "solar-12-months": pf.create_default_solar_project, "wind-18-months": pf.create_default_wind_project,
}


@pytest.fixture(scope="module")
def references():
    return {name: both(make()) for name, make in REFERENCE.items()}


@pytest.mark.parametrize("name", REFERENCE)
def test_only_the_dates_of_building_costs_move(references, name):
    before, after = references[name]
    old, new, dated = before.return_summary, after.return_summary, after.return_summary.dated_returns
    # owners: same digits, same status
    assert (new.legal_equity, new.total_sponsor, new.terminal) == (old.legal_equity, old.total_sponsor, old.terminal)
    assert after.waterfall_periods is before.waterfall_periods and after.financing_result is before.financing_result
    # NPV keeps the dates of the present method: a separate decision
    assert after.valuation_summary is before.valuation_summary
    # project: every amount stays, and everything except building costs stays on its date
    for field in ("project_operating_inflow_keur", "project_tax_outflow_keur"):
        was = [(r.cashflow_date, getattr(r, field)) for r in old.project.cashflows if getattr(r, field)]
        assert [(r.cashflow_date, getattr(r, field)) for r in new.project.cashflows if getattr(r, field)] == was
    assert sum(r.project_investment_outflow_keur for r in new.project.cashflows) == pytest.approx(
        sum(r.project_investment_outflow_keur for r in old.project.cashflows), abs=1e-6)
    funding = {p.period_start for p in before.financing_result.construction_funding.periods}
    assert {r.cashflow_date for r in new.project.cashflows if r.project_investment_outflow_keur} <= funding
    assert dated.method_id == RETURN_DATES_METHOD_ID and new.project.methodology_authority.endswith(";RETURN_DATES_V2")
    assert old.project.methodology_authority in new.project.methodology_authority
    assert dated.project_xirr_before == old.project.project_xirr != new.project.project_xirr


@pytest.mark.parametrize("name", REFERENCE)
def test_each_irr_repeats_from_its_dated_list(references, name):
    dated = references[name][1].return_summary.dated_returns
    for series in (dated.project, dated.equity, dated.sponsor):
        assert series.xirr_status == "OK" and series.xirr == pytest.approx(oracle_xirr(series.net), abs=1e-6)
        total = {}
        for m in series.movements:
            total[m.cashflow_date] = total.get(m.cashflow_date, 0.0) + m.amount_keur
        assert total == pytest.approx(dict(series.net))
    # one list of construction payments: what is paid and what the owners pay in have the same first days
    paid_in = {r.period_start: (r.equity_paid_in_keur, r.shareholder_loan_paid_in_keur) for r in dated.construction}
    for day, (equity, loan) in paid_in.items():
        assert -sum(m.amount_keur for m in dated.equity.movements if m.cashflow_date == day) == pytest.approx(equity)
        assert -sum(m.amount_keur for m in dated.sponsor.movements if m.cashflow_date == day) == pytest.approx(equity + loan)


def timed(months, *, close=date(2030, 1, 1), cod=None):
    return project(close=close, cod=cod or close + relativedelta(months=months), months=months)


@pytest.mark.parametrize("months,count", [(12, 2), (18, 3), (24, 4), (48, 8)])
def test_without_a_monthly_plan_the_dates_are_the_half_years(months, count):
    dated = both(timed(months))[1].return_summary.dated_returns
    assert dated.construction_dates == PERIOD_DATES and len(dated.construction) == count
    assert [r.period_start for r in dated.construction] == [date(2030, 1, 1) + relativedelta(months=6 * k) for k in range(count)]
    assert all(b.period_start == a.period_end + relativedelta(days=1) for a, b in zip(dated.construction, dated.construction[1:]))


@pytest.mark.parametrize("close,cod,months", [
    (date(2031, 2, 14), date(2032, 7, 14), 17),      # a short last period
    (date(2030, 8, 29), date(2032, 2, 29), 18),      # leap day
    (date(2027, 8, 31), date(2028, 9, 30), 13),      # month ends that clamp
])
def test_partial_periods_keep_their_own_first_day(close, cod, months):
    before, after = both(timed(months, close=close, cod=cod))
    rows = after.return_summary.dated_returns.construction
    funded = before.financing_result.construction_financing
    assert [(r.period_start, r.period_end) for r in rows] == list(zip(funded.period_start_dates, funded.period_end_dates))
    assert rows[0].period_start == close and rows[-1].period_end == cod - relativedelta(days=1)
    assert [r.building_costs_keur for r in rows] == list(funded.hard_capex_uses_keur)
    assert after.return_summary.legal_equity.xirr == before.return_summary.legal_equity.xirr


def test_a_monthly_plan_gives_its_months():
    p = timed(12)
    semester = derive_construction_financing(p)
    amounts = {i.code: getattr(p.capex, i.code).amount_keur for i in semester.capex_items}
    leaves = [Leaf(code, code, amount, ProfileSpec(code, ProfileShape.UNIFORM)) for code, amount in amounts.items() if amount > 0]
    plan = bind(semester, construction_months=12, category_amounts_keur=amounts, leaves=leaves).construction
    before, after = both(dataclasses.replace(p, financing=dataclasses.replace(p.financing, construction_financing=plan)))
    dated = after.return_summary.dated_returns
    assert dated.construction_dates == MONTHLY_DATES
    assert [r.period_start for r in dated.construction] == [date(2030, 1, 1) + relativedelta(months=k) for k in range(12)]
    planned = [sum(amounts[i.code] * i.payment_weights[k] for i in plan.capex_items) for k in range(12)]
    assert [r.building_costs_keur for r in dated.construction] == pytest.approx(planned)
    assert after.return_summary.total_sponsor == before.return_summary.total_sponsor
    # one month instead of six between the two conventions, so the result moves much less than without a plan
    without = both(p)[1].return_summary.dated_returns
    moved = lambda d: abs(d.project.xirr - d.project_xirr_before)
    assert 0 < moved(dated) < moved(without) / 2


def test_first_months_paid_before_the_project_spends_stay_where_they_are():
    """Developer costs and prefunding have their own dates; they are not moved onto the building costs."""
    p = timed(18)
    before, after = both(p)
    dated = after.return_summary.dated_returns
    funding = before.financing_result.construction_funding.periods
    assert [r.shareholder_loan_paid_in_keur for r in dated.construction] == [f.shl_cash_draw_keur for f in funding]
    assert dated.first_difference is not None


@pytest.mark.parametrize("dates", [False, True])
@pytest.mark.parametrize("kept", [False, True])
def test_with_and_without_cash_kept_for_coming_payments(monkeypatch, kept, dates):
    policy = TerminalCashPolicy(outside_axis_tax_payment_dates=(
        (2051, date(2053, 1, 31)), (2052, date(2053, 4, 30)))) if kept else None
    with tax_paid_later(monkeypatch, 3):
        before, applied = finished(project(), terminal_cash=policy)
    result = with_return_dates(before, project_inputs=applied, policy=ReturnDatesPolicy()) if dates else before
    assert (getattr(result, "terminal_cash", None) is not None) is kept
    assert result.waterfall_periods == before.waterfall_periods
    assert hasattr(result.return_summary, "dated_returns") is dates
    if dates:
        assert type(result) is type(before) and getattr(result, "terminal_cash", None) is getattr(before, "terminal_cash", None)
        tax = [m for m in result.return_summary.dated_returns.project.movements if m.cashflow_date > date(2052, 7, 13)]
        assert [(m.cashflow_date, m.kind) for m in tax] == (
            [(date(2053, 1, 31), "PROJECT_TAX"), (date(2053, 4, 30), "PROJECT_TAX")] if kept else [])
        status = result.return_summary.project.project_xirr_status.value
        assert (status == "OK") is kept, "tax without a payment date stays an explicit refusal"
        assert (result.return_summary.project.project_xirr is None) is not kept


def test_a_moved_owner_return_or_a_lost_amount_is_refused():
    before, applied = finished(timed(12))

    def changed(**summary):
        s = dataclasses.replace(before.return_summary, **summary)
        return dataclasses.replace(before, return_summary=s)
    s = before.return_summary
    wrong = changed(legal_equity=dataclasses.replace(s.legal_equity, xirr=s.legal_equity.xirr + 1e-9))
    with pytest.raises(ReturnDatesError, match="RETURN_DATES_OWNER_RETURN_MOVED"):
        with_return_dates(wrong, project_inputs=applied, policy=ReturnDatesPolicy())
    lost = changed(project=dataclasses.replace(s.project, cashflows=s.project.cashflows[1:]))
    with pytest.raises(ReturnDatesError, match="RETURN_DATES_AMOUNTS_DIFFER"):
        with_return_dates(lost, project_inputs=applied, policy=ReturnDatesPolicy())
    with pytest.raises(ReturnDatesError, match="RETURN_DATES_METHOD_UNKNOWN"):
        ReturnDatesPolicy(method_id="RETURN_DATES_V9")


def test_no_solution_and_several_solutions_are_said():
    """No money back means no IRR, never zero; a second change of sign means the equation can have two solutions."""
    p = timed(12)
    before, applied = finished(p)
    s = before.return_summary
    only_out = dataclasses.replace(s.project, project_xirr=None, cashflows=tuple(
        dataclasses.replace(r, project_operating_inflow_keur=0.0, project_tax_outflow_keur=0.0,
                            net_unlevered_project_cashflow_keur=-r.project_investment_outflow_keur) for r in s.project.cashflows),
        project_xirr_status=type(s.project.project_xirr_status)("NO_POSITIVE_CASHFLOW"))
    result = with_return_dates(dataclasses.replace(before, return_summary=dataclasses.replace(s, project=only_out)),
                               project_inputs=applied, policy=ReturnDatesPolicy())
    dated = result.return_summary.dated_returns
    assert (dated.project.xirr, dated.project.xirr_status) == (None, "NO_POSITIVE_CASHFLOW")
    day = [date(2030 + k, 1, 1) for k in range(4)]
    assert dated_model._sign_changes(tuple(zip(day, (-100.0, 230.0, 0.0, -132.0)))) == 2
    assert dated_model._sign_changes(tuple(zip(day, (-100.0, 0.0, 60.0, 60.0)))) == 1


def test_the_same_dated_amounts_give_the_same_irr():
    from finco_core.sponsor.xirr import robust_xirr
    rng = random.Random(7)
    for _ in range(200):
        start = date(2027, 1, 1) + relativedelta(days=rng.randrange(700))
        flows = [(start, -rng.uniform(50, 900)), (start + relativedelta(months=6), -rng.uniform(50, 900))]
        flows += [(start + relativedelta(days=400 + 181 * k), rng.uniform(40, 300)) for k in range(rng.randrange(8, 40))]
        got = robust_xirr([a for _, a in flows], [d for d, _ in flows])
        assert got == pytest.approx(oracle_xirr(flows), abs=1e-6)
