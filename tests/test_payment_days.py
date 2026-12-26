"""Days until revenue is collected and cost is paid (``COLLECTION_PAYMENT_DAYS_V1``), against a calendar that moves the money of every day."""
from __future__ import annotations

import json
import random
from collections import defaultdict
from dataclasses import replace
from datetime import date, timedelta
from fractions import Fraction
from functools import lru_cache
from types import SimpleNamespace

import pytest

from app import project_factories as pf
from app.services import production_financial_authority as pfa
from app.workbook import calculation_methods as methods
from app.workbook.equity_shl_config import apply_config
from financial_engine.payment_days import PaymentDaysError, open_at_period_ends
from finco_core.inputs import YieldScenario
from finco_core.inputs.payment_days import PaymentDays
from finco_core.sponsor.xirr import robust_xirr

PROJECTS = {"solar": "solar_reference", "wind": "wind_reference", "data_center": "data_center_reference", "ev_charging": "ev_charging_reference"}


@pytest.fixture(autouse=True)
def opened(monkeypatch):
    monkeypatch.setattr(methods, "PAYMENT_DAYS_ACTIVATION_ENABLED", True)


def _project(kind, collect=None, pay=0, **financing):
    project = getattr(pf, "create_generic_" + PROJECTS[kind])()
    if financing:
        project = replace(project, financing=replace(project.financing, **financing))
    return project if collect is None else replace(project, payment_days=PaymentDays(collect, pay))


@lru_cache(maxsize=None)
def _run(kind, collect=None, pay=0):
    return pfa.run_clean_production(_project(kind, collect, pay), project_type=kind)


def _model(run):
    return run.g2c_result.financing_result.project_model_result


def _by_day(run, field, days, rows=None):
    """Every day's amount, on the day its money moves: {period index or 'after': amount}. Nothing is shared with the calculation."""
    rows = rows or [p for p in _model(run).periods if p.is_operation]
    first = max(rows[0].period_start, run.project_inputs.info.cod_date)
    out, before = defaultdict(float), first - timedelta(days=1)
    ends = [(p.period_end, p.period_index) for p in rows]
    for p in rows:
        length = (p.period_end - before).days
        for n in range(1, length + 1):
            moved = before + timedelta(days=n + days)
            out[next((i for end, i in ends if moved <= end), "after")] += getattr(p, field) / length
        before = p.period_end
    return out


@pytest.mark.parametrize("kind,collect,pay", [("solar", 45, 30), ("wind", 60, 0), ("data_center", 45, 60), ("ev_charging", 10, 10)])
def test_only_the_money_moves(kind, collect, pay):
    usual, late = _run(kind), _run(kind, collect, pay)
    income, cost = _by_day(late, "revenue_keur", collect), _by_day(late, "opex_keur", pay)
    model = _model(late)
    tax = dict(zip(model.tax_and_cfads.period_indices, model.tax_and_cfads.corporate_tax_cash_keur))
    cash = dict(zip(model.tax_and_cfads.period_indices, model.tax_and_cfads.cfads_keur))
    rows = [p for p in model.periods if p.is_operation]
    assert [(p.revenue_keur, p.opex_keur) for p in model.periods] == [(p.revenue_keur, p.opex_keur) for p in _model(usual).periods]
    statements = late.financial_statements_result
    pf_rows = {p.period_index: p for p in statements.pf_cash_waterfall_periods}
    sheet = {p.period_index: p for p in statements.balance_sheet_periods}
    open_income = open_cost = 0.0
    for p in rows:
        i = p.period_index
        assert cash[i] == pytest.approx(income[i] - cost[i] - tax[i], abs=1e-6), i
        assert pf_rows[i].revenue_cash_keur == pytest.approx(income[i], abs=1e-6)
        assert pf_rows[i].opex_cash_keur == pytest.approx(cost[i], abs=1e-6)
        assert pf_rows[i].fcf_banks_keur == pytest.approx(pf_rows[i].revenue_cash_keur - pf_rows[i].opex_cash_keur - tax[i], abs=1e-6)
        open_income += p.revenue_keur - income[i]
        open_cost += p.opex_keur - cost[i]
        assert (sheet[i].receivables_keur, sheet[i].payables_keur) == pytest.approx((open_income, open_cost), abs=1e-6)
        assert abs(sheet[i].balance_check_keur) < 1e-4
    # what is left after the last day is not lost
    settled = late.g2c_result.payment_days
    assert settled.settlement_date == rows[-1].period_end + timedelta(days=max(collect, pay))
    assert settled.settlement_keur == pytest.approx(income["after"] - cost["after"], abs=1e-6)
    last = late.g2c_result.waterfall_periods[-1]
    assert (last.cashflow_date, last.legal_equity_distribution_keur) == (settled.settlement_date, settled.settlement_keur)
    # the returns are those of the dated lists
    flows = [(w.cashflow_date, w.total_sponsor_net_cashflow_keur) for w in late.g2c_result.waterfall_periods]
    assert late.g2c_result.total_sponsor_xirr == pytest.approx(robust_xirr([a for _, a in flows], [d for d, _ in flows]), abs=1e-12)
    assert late.g2c_result.total_sponsor_xirr < usual.g2c_result.total_sponsor_xirr
    project = late.g2c_result.return_summary.project
    assert project.total_operating_inflow_keur == pytest.approx(sum(p.revenue_keur - p.opex_keur for p in rows), abs=1e-6)
    assert project.cashflows[-1].cashflow_date == settled.settlement_date


@pytest.mark.parametrize("kind,collect,pay", [("solar", 45, 30), ("wind", 60, 0)])
def test_the_loan_is_sized_on_the_lenders_own_late_cash(kind, collect, pay):
    late = _run(kind, collect, pay)
    fin = late.project_inputs.financing
    assert fin.debt_sizing_case.production_yield_scenario is not YieldScenario.P50      # so the two cases differ
    from financial_engine.adapters.project_inputs import build_senior_debt_model_input_from_project_inputs
    from financial_engine.orchestrator import derive_debt_sizing_operating_input, run_operating_model
    plain = build_senior_debt_model_input_from_project_inputs(_project(kind))
    bank = [p for p in run_operating_model(derive_debt_sizing_operating_input(plain.operating, plain.debt_sizing_case)).periods if p.is_operation]
    income, cost = _by_day(late, "revenue_keur", collect, bank), _by_day(late, "opex_keur", pay, bank)
    model, debt = _model(late), _model(late).senior_debt
    sizing = dict(zip(model.debt_sizing.period_indices, model.debt_sizing.bank_cfads_keur))
    checked = 0
    for index, paid, left in zip(debt.period_indices, debt.senior_debt_service_keur, debt.senior_debt_closing_keur):
        own_tax = income[index] - cost[index] - sizing[index]
        assert -1e-6 <= own_tax < income[index]                                          # the rest is the lender's case tax
        if left > 1.0 and debt.binding_constraint == "DSCR":
            assert paid == pytest.approx(max(0.0, sizing[index]) / fin.target_dscr, abs=1e-5)
            checked += 1
    assert debt.senior_debt_closing_keur[-1] == pytest.approx(0, abs=1e-4)
    first = debt.period_indices[0]
    assert debt.senior_debt_service_keur[0] <= max(0.0, sizing[first]) / fin.target_dscr + 1e-5
    return checked


def test_open_amounts_by_hand():
    assert open_at_period_ends([10, 20, 5], [100.0, 40.0, 30.0], 0) == [0.0, 0.0, 0.0]
    assert open_at_period_ends([10, 20, 5], [100.0, 40.0, 30.0], 4) == [40.0, 8.0, 24.0]
    assert open_at_period_ends([10, 20, 5], [100.0, 40.0, 30.0], 30) == [100.0, 140.0, 120.0]       # longer than a period


def _end(lengths, income, cost, collect, pay):
    """The settlement of made-up periods; ``lengths`` in days, amounts in kEUR."""
    from financial_engine.payment_days import _settlement, open_amounts
    start = day = date(2055, 1, 1)
    periods = []
    for n, (length, i, c) in enumerate(zip(lengths, income, cost)):
        periods.append(SimpleNamespace(is_operation=True, period_index=n, period_start=day, period_end=day + timedelta(days=length - 1),
                                       revenue_keur=i, opex_keur=c))
        day += timedelta(days=length)
    days = PaymentDays(collect, pay)
    return periods[-1].period_end, _settlement(open_amounts(periods, start, days), lengths, days)


def test_a_bill_due_before_the_money_is_refused_although_the_end_is_positive():
    # Two half-years of 180 days, both paid 360 days later: costs of 150 fall due in the first 180 days, income of 200 comes in the next 180.
    with pytest.raises(PaymentDaysError, match="PAYMENT_DAYS_END_NOT_COVERED") as told:
        _end([180, 180], [0.0, 200.0], [150.0, 0.0], 360, 360)
    text = str(told.value)                                                 # from the first day after operation; the most, 150, on its 180th day
    assert "from 2055-12-27" in text and "on 2056-06-23 150.00 kEUR is missing" in text
    last, (when, net) = _end([180, 180], [200.0, 0.0], [0.0, 150.0], 360, 360)
    assert net == pytest.approx(50) and when == last + timedelta(days=360)
    assert _end([180, 180], [150.0, 0.0], [0.0, 150.0], 360, 360)[1][1] == pytest.approx(0)        # exactly covered


def test_the_end_agrees_with_a_ledger_of_every_day():
    rnd, refused, paid = random.Random(559), 0, 0
    for _ in range(400):
        lengths = [rnd.choice((6, 90, 181, 182, 184)) for _ in range(rnd.randint(1, 5))]
        income, cost = ([rnd.choice((0.0, rnd.uniform(-20, 300))) for _ in lengths], [rnd.choice((0.0, rnd.uniform(0, 200))) for _ in lengths])
        collect, pay = rnd.choice((0, 30, 60, 200, 360, 365)), rnd.choice((0, 30, 90, 360, 365))
        ledger, day, total = defaultdict(Fraction), 0, sum(lengths)
        for length, i, c in zip(lengths, income, cost):                    # days are counted from the first day of operation
            for _day in range(length):
                ledger[day + collect] += Fraction(i) / length
                ledger[day + pay] -= Fraction(c) / length
                day += 1
        balance, lowest = Fraction(0), Fraction(0)
        for d in range(total, total + 366):
            balance += ledger[d]
            lowest = min(lowest, balance)
        if lowest < Fraction(-1, 1000):
            with pytest.raises(PaymentDaysError, match=f"{float(-lowest):,.2f} kEUR is missing"):
                _end(lengths, income, cost, collect, pay)
            refused += 1
        elif lowest > Fraction(-9, 10000):
            assert _end(lengths, income, cost, collect, pay)[1][1] == pytest.approx(float(balance), abs=1e-8)
            paid += 1
    assert refused > 50 and paid > 50


def test_no_days_are_the_project_as_it_is():
    for kind in ("solar", "data_center"):
        zero, usual = _run(kind, 0, 0), _run(kind)
        assert zero.g2c_result.total_sponsor_xirr == usual.g2c_result.total_sponsor_xirr
        assert zero.g2c_result.return_summary.project.project_xirr == usual.g2c_result.return_summary.project.project_xirr
        assert _model(zero).senior_debt.senior_debt_service_keur == _model(usual).senior_debt.senior_debt_service_keur
        assert not zero.g2c_result.payment_days.settlement_keur


def test_tax_and_profit_belong_to_the_days_of_sale():
    usual, late = _run("solar"), _run("solar", 45, 30)
    before = {p.period_index: p for p in usual.financial_statements_result.income_statement_periods}
    for p in late.financial_statements_result.income_statement_periods:
        assert (p.revenue_keur, p.opex_keur, p.ebitda_keur) == (before[p.period_index].revenue_keur, before[p.period_index].opex_keur, before[p.period_index].ebitda_keur)
        assert p.financing_income_keur == before[p.period_index].financing_income_keur
    a, b = _model(usual).tax_and_cfads, _model(late).tax_and_cfads
    assert b.fiscal_reintegration_audit_keur == pytest.approx(a.fiscal_reintegration_audit_keur, abs=1e-6)


def test_money_that_does_not_reach_is_named(monkeypatch):
    with pytest.raises(pfa.CleanProductionRunUnavailable, match="PAYMENT_DAYS_END_NOT_COVERED"):
        _run("solar", 0, 90)
    with pytest.raises(pfa.CleanProductionRunUnavailable, match="PAYMENT_DAYS_NO_LOAN"):
        _run("solar", 330, 0)
    from tests.test_no_senior_loan import _alone
    monkeypatch.setattr(methods, "NO_SENIOR_LOAN_ACTIVATION_ENABLED", True)
    alone = apply_config(_project("solar"), json.dumps(_alone(False)))                          # no loan: only costs and tax are due
    fine = pfa.run_clean_production(replace(alone, payment_days=PaymentDays(45, 30)), project_type="solar")
    assert fine.g2c_result.payment_days.settlement_keur > 0
    with pytest.raises(pfa.CleanProductionRunUnavailable, match=r"PAYMENT_DAYS_CASH_SHORT.*kEUR short"):
        pfa.run_clean_production(replace(alone, payment_days=PaymentDays(200, 0)), project_type="solar")
    monkeypatch.setattr(methods, "TERMINAL_CASH_ACTIVATION_ENABLED", True)
    monkeypatch.setattr(methods, "DATED_RETURNS_ACTIVATION_ENABLED", True)
    from tests.terminal_cash_support import choosing
    with pytest.raises(pfa.CleanProductionRunUnavailable, match="PAYMENT_DAYS_WITH_KEPT_CASH"):
        pfa.run_clean_production(choosing(_project("solar", 45, 30)), project_type="solar")
    monkeypatch.setattr(methods, "PAYMENT_DAYS_ACTIVATION_ENABLED", False)
    with pytest.raises(pfa.CleanProductionRunUnavailable, match="not available now"):
        _run.__wrapped__("solar", 45, 30)
    for bad in (-1, 366, 1.5, True):
        with pytest.raises(ValueError, match="whole number of days"):
            PaymentDays(bad, 0)
    from financial_engine.shareholder_waterfall import run_project_shareholder_waterfall_model
    with pytest.raises(ValueError, match="PAYMENT_DAYS_NOT_RESOLVED"):
        run_project_shareholder_waterfall_model(_project("solar", 30, 30))
