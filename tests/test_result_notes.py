"""The facts beside the results are read from the stored statements: first date and amount, nothing when the rows are missing."""
from __future__ import annotations

import copy

from app.v2.result_notes import building_cost_dates, dividends_with_negative_retained_earnings, senior_repaid_on


def pnl(*rows):
    return {"pnl": {"periods": [{"date": d, "net_dividends_keur": paid, "retained_earnings_keur": kept} for d, paid, kept in rows]}}


def test_the_first_dividend_with_negative_retained_earnings_is_named_and_nothing_is_changed():
    run = pnl(("2033-12-31", 0.0, -50.0), ("2034-06-30", 80.0, -120.0), ("2034-12-31", 80.0, -90.0), ("2035-06-30", 80.0, 10.0))
    before = copy.deepcopy(run)
    assert dividends_with_negative_retained_earnings(run) == {"date": "2034-06-30", "retained_earnings_keur": -120.0, "dividends_keur": 80.0, "periods": 2}
    assert run == before


def test_no_dividend_no_negative_balance_or_an_old_run_gives_no_warning():
    assert dividends_with_negative_retained_earnings(pnl(("2034-06-30", 0.0, -120.0), ("2034-12-31", 5.0, 0.0), ("2035-06-30", 5.0, 3.0))) is None
    for old in ({}, {"pnl": None}, {"pnl": {"periods": []}}, pnl(("2034-06-30", None, -120.0)), pnl(("2034-06-30", 80.0, None)),
                {"pnl": {"periods": [{"date": "2034-06-30"}]}}):
        assert dividends_with_negative_retained_earnings(old) is None


def bridge(*rows):
    return {"construction_bridge": {"periods": [{"period_start": a, "period_end": b, "hard_capex_uses_keur": v} for a, b, v in rows]}}


def test_dates_of_building_costs_are_counted_and_a_monthly_plan_is_recognised():
    assert building_cost_dates(bridge(("2030-01-01", "2030-06-30", 5.0), ("2030-07-01", "2030-12-31", 5.0))) == {"count": 2, "monthly": False}
    assert building_cost_dates(bridge(("2030-01-01", "2030-01-31", 5.0), ("2030-02-01", "2030-02-28", 5.0), ("2030-03-01", "2030-03-31", 0.0))) == {"count": 2, "monthly": True}
    assert building_cost_dates({"return_dates": {"construction": [1] * 12, "construction_dates": "MONTHLY"}}) == {"count": 12, "monthly": True}
    assert building_cost_dates({}) is None and building_cost_dates(bridge(("x", "y", 5.0))) is None


def test_the_loan_is_repaid_only_when_nothing_is_owed_at_the_end():
    def run(last):
        return {"pf_cash_waterfall": {"periods": [{"date": "2040-06-30", "senior_principal_keur": 5.0}, {"date": "2040-12-31", "senior_principal_keur": 5.0},
                                                  {"date": "2041-06-30", "senior_principal_keur": 0.0}]},
                "balance_sheet": {"periods": [{"senior_balance_keur": 5.0}, {"senior_balance_keur": last}]}}
    assert senior_repaid_on(run(0.0)) == "2040-12-31"
    assert senior_repaid_on(run(3.0)) is None and senior_repaid_on(run(None)) is None and senior_repaid_on({}) is None
