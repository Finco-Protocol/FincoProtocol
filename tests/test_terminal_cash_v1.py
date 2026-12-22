"""Cash for coming payments (TERMINAL_CASH_V1): arithmetic, engine, dated tax after operation, refusals, both tax paths.

The expected cash comes from ``terminal_cash_support.oracle``, which finds the kept amount as the worst later running
total. The engine uses a backward recursion, so the two do not share a formula. All projects are synthetic.
"""
from __future__ import annotations

import random
from dataclasses import fields
from datetime import date

import pytest

from financial_engine.shareholder_waterfall import model as waterfall_model
from financial_engine.shareholder_waterfall.contracts import CovenantGatedWaterfallResult, DistributionGateStatus
from financial_engine.terminal_cash import (
    TerminalCashError, TerminalCashPolicy, after_operation_balances, release_after_keeping, required_cash,
)
from finco_core.inputs import DebtServiceReserveSupportMode, SponsorFundingMode
from finco_core.inputs._models import SHLRepaymentMethod
from finco_core.sponsor.xirr import robust_xirr
from tests.terminal_cash_support import operating, oracle, project, run, tax_paid_later, worst_later_total

TOL = 1e-6
LATER = TerminalCashPolicy(outside_axis_tax_payment_dates=(
    (2051, date(2053, 1, 31)), (2052, date(2053, 4, 30))))


# ── arithmetic ──────────────────────────────────────────────────────────────

def _walk(rows, locked=()):
    need, cash, out = required_cash([n for _, n in rows]), 0.0, []
    for (day, net), k in zip(rows, need):
        available = cash + net
        payout = 0.0 if day in locked else release_after_keeping(available, k)
        cash = available - payout
        out.append((round(k, 2), round(payout, 2), round(cash, 2)))
    return out


@pytest.mark.parametrize("rows,locked,expected", [
    pytest.param([("2050-12-31", 2077.50), ("2051-06-30", 2628.22), ("2051-07-13", 188.77 - 314.23)], (),
                 [(0, 2077.50, 0), (125.46, 2502.76, 125.46), (0, 0, 0)], id="A-tax-on-the-last-day"),
    pytest.param([("2052-06-30", 4125.17), ("2052-07-13", 294.65 - 850.31)], (),
                 [(555.66, 3569.51, 555.66), (0, 0, 0)], id="B-tax-on-the-last-day"),
    pytest.param([("2050-12-31", 2077.50), ("2051-06-30", 2628.22), ("2051-07-13", 188.77), ("2052-04-30", -314.23)], (),
                 [(0, 2077.50, 0), (125.46, 2502.76, 125.46), (314.23, 0, 314.23), (0, 0, 0)], id="P1-tax-after-operation"),
    pytest.param([("2050-06-30", 900.0), ("2050-12-31", 100.0), ("2051-06-30", 150.0), ("2051-07-13", 20.0),
                  ("2051-12-31", -200.0), ("2052-04-30", -250.0)], (),
                 [(180, 720, 180), (280, 0, 280), (430, 0, 430), (450, 0, 450), (250, 0, 250), (0, 0, 0)],
                 id="P2-two-payments-after-operation"),
    pytest.param([("2051-06-30", 60.0), ("2051-07-13", 40.0), ("2052-04-30", -314.23)], (),
                 [(274.23, 0, 60), (314.23, 0, 100), (0, 0, -214.23)], id="P3-not-enough-cash"),
    pytest.param([("2050-12-31", 200.0), ("2051-06-30", 300.0), ("2051-07-13", -150.0)], ("2050-12-31",),
                 [(0, 0, 200), (150, 350, 150), (0, 0, 0)], id="P4-cash-held-by-a-loan-test-counts-once"),
    pytest.param([("2050-12-31", 200.0), ("2051-06-30", 300.0), ("2051-07-13", 10.0)], (),
                 [(0, 200, 0), (0, 300, 0), (0, 10, 0)], id="P5-nothing-needed"),
])
def test_reference_cases(rows, locked, expected):
    assert _walk(rows, locked) == expected


def test_kept_cash_is_the_least_that_keeps_every_later_date_funded():
    rnd = random.Random(20261222)
    for _ in range(3000):
        net = [rnd.uniform(-100, 100) for _ in range(rnd.randint(1, 14))]
        keep = required_cash(net)
        assert keep == pytest.approx([worst_later_total(net, t) for t in range(len(net))], abs=1e-9)


def test_a_non_finite_amount_is_refused():
    with pytest.raises(TerminalCashError, match="TERMINAL_CASH_NON_FINITE"):
        required_cash([1.0, float("nan")])


# ── engine ──────────────────────────────────────────────────────────────────

def _check_against_oracle(result, rows=None):
    """Payouts, account balance and evidence rows of the converged Run against the independent oracle."""
    kept = result.terminal_cash
    periods = operating(result)
    dated = [(w.cashflow_date, w.distribution_account_inflow_keur) for w in periods]
    dated += [(p.cash_date, p.net_before_payout_keur) for p in kept.rows_after_operation]
    locked = {w.cashflow_date for w in periods if w.distribution_gate_status in (
        DistributionGateStatus.LOCKED_DSCR_BELOW_LOCKUP, DistributionGateStatus.LOCKED_COVENANT_GATE)}
    expected = oracle(dated, locked)
    for w, (payout, closing) in zip(periods, expected):
        paid = w.shl_cash_interest_receipt_keur + w.actual_shl_principal_paid_keur + w.legal_equity_distribution_keur
        assert paid == pytest.approx(payout, abs=TOL), w.cashflow_date
        assert w.distribution_account_closing_keur == pytest.approx(closing, abs=TOL), w.cashflow_date
    assert [r.closing_keur for r in kept.rows] == pytest.approx([c for _, c in expected], abs=TOL)
    for before, after in zip(kept.rows, kept.rows[1:]):
        assert after.opening_keur == pytest.approx(before.closing_keur, abs=1e-9)
    return expected


def _senior(result):
    s = result.financing_result.project_model_result.senior_debt
    return s.debt_size_keur, s.senior_interest_keur, s.senior_principal_keur, s.senior_debt_closing_keur


def _same_result(a, b):
    return all(getattr(a, f.name) == getattr(b, f.name) for f in fields(CovenantGatedWaterfallResult)
               if f.name != "financing_result")


def test_tax_on_the_last_day_is_paid_from_the_payout_before_it():
    p = project()
    before, after = run(p, None), run(p)
    short = -operating(before)[-1].distribution_account_available_keur
    assert short > 900 and operating(before)[-1].cashflow_date == date(2052, 7, 13)
    _check_against_oracle(after)
    old, new = operating(before)[-2], operating(after)[-2]
    assert old.legal_equity_distribution_keur - new.legal_equity_distribution_keur == pytest.approx(short, abs=TOL)
    assert after.terminal_cash.funded and after.terminal_cash.closing_cash_keur == pytest.approx(0, abs=TOL)
    assert _senior(after) == _senior(before)
    assert after.return_summary.project == before.return_summary.project      # tax and its date did not change
    assert after.total_sponsor_xirr < before.total_sponsor_xirr               # money that never existed is not paid out


PRESENT_LAST_CASH = [3304.075679, 5685.799222, -909.85843]
PRESENT_IRRS = (0.184213032433, 0.72895119192)
PRESENT_DIVIDENDS = 82410.434326


def test_without_the_request_the_result_type_and_every_figure_are_the_present_ones():
    result = run(project(), None)
    assert type(result) is CovenantGatedWaterfallResult and not hasattr(result, "terminal_cash")
    # Figures of the present method on main at the start of this work, for this synthetic project.
    assert [round(w.distribution_account_available_keur, 6) for w in operating(result)[-3:]] == PRESENT_LAST_CASH
    assert (round(result.total_sponsor_xirr, 12), round(result.pure_equity_xirr, 12)) == PRESENT_IRRS
    assert round(sum(w.legal_equity_distribution_keur for w in operating(result)), 6) == PRESENT_DIVIDENDS


@pytest.mark.parametrize("change", [
    pytest.param({"tax": 0.0}, id="no-tax"),
    pytest.param({"cod": date(2033, 1, 1), "close": date(2031, 8, 1)}, id="1-january"),
    pytest.param({"cod": date(2032, 4, 1), "close": date(2030, 11, 1)}, id="1-april"),
    pytest.param({"cod": date(2032, 7, 1), "close": date(2031, 2, 1)}, id="1-july"),
    pytest.param({"cod": date(2032, 10, 1), "close": date(2031, 5, 1)}, id="1-october"),
])
def test_nothing_is_kept_and_no_figure_changes_when_later_income_covers_later_payments(change):
    p = project(**change)
    before, after = run(p, None), run(p)
    assert all(r.required_keur == 0.0 for r in after.terminal_cash.rows)
    assert _same_result(before, after)


def test_a_need_larger_than_one_payout_is_kept_over_several_dates():
    result = run(project(cost=(17, 30000.0)))
    _check_against_oracle(result)
    keeping = [r for r in result.terminal_cash.rows if r.kept_keur > 1.0 and r.cash_date.year < 2050]
    assert len(keeping) >= 4 and any(r.released_keur == 0.0 for r in keeping)
    assert result.terminal_cash.funded


def test_a_need_no_payout_can_cover_fails_with_the_first_date_and_amount_and_no_added_cash():
    result = run(project(cost=(19, 300000.0), sponsor_funding_mode=SponsorFundingMode.EQUITY_ONLY))
    expected = _check_against_oracle(result)
    kept = result.terminal_cash
    first = next(i for i, (_, closing) in enumerate(expected) if closing < -TOL)
    assert not kept.funded
    assert kept.first_shortfall_date == kept.rows[first].cash_date == date(2050, 12, 31)
    assert kept.first_shortfall_keur == pytest.approx(-expected[first][1], abs=TOL)
    assert kept.closing_cash_keur < 0


def test_senior_and_reserve_are_served_first_and_locked_cash_is_kept_once():
    p = project(cost=(17, 30000.0), lockup_dscr=1.5)
    before, after = run(p, None), run(p)
    _check_against_oracle(after)
    assert after.periods_locked_by_dscr > 0
    assert _senior(after) == _senior(before)
    dsra = after.financing_result.project_model_result.cash_dsra
    assert dsra.period_results == before.financing_result.project_model_result.cash_dsra.period_results
    # Kept cash never reports the reserve as a source: the account moves only by its own dated amounts.
    for w in operating(after):
        assert w.distribution_account_closing_keur == pytest.approx(
            w.distribution_account_opening_keur + w.distribution_account_inflow_keur
            - w.distribution_account_release_keur, abs=1e-9)


# ── shareholder loan and tax ────────────────────────────────────────────────

SLOWER_LOAN = {"cost": (12, 8500.0), "shl_rate": 0.10}
# The bank facility pays Senior, so the date's own deficit is what fails the loan test there.
LOCKED_BY_THE_DEFICIT = {"dsra_support_mode": DebtServiceReserveSupportMode.DSRF, "dsrf_commitment_keur": 4000.0}


def test_slower_loan_repayment_settles_with_the_tax_it_changes(monkeypatch):
    """The joint solution itself. Such a Run is refused afterwards (next tests), so the refusal is held open here."""
    monkeypatch.setattr(waterfall_model, "_require_interest_not_displaced", lambda *args: None)
    p = project(**SLOWER_LOAN)
    before, after = run(p, None), run(p)
    _check_against_oracle(after)
    old = [w.shl_closing_balance_keur for w in operating(before)]
    new = [w.shl_closing_balance_keur for w in operating(after)]
    assert max(n - o for n, o in zip(new, old)) > 100.0
    later_tax = [w.distribution_account_inflow_keur - b.distribution_account_inflow_keur
                 for w, b in zip(operating(after), operating(before))]
    assert max(later_tax) > 1.0      # more loan interest, less tax: solved together, not one after the other
    model = after.financing_result.project_model_result
    assert model.shareholder_loan.diagnostics.converged
    assert after.shl_schedule_reconciliation.max_abs_diff_keur <= TOL
    loan = dict(zip(model.shareholder_loan.period_indices, model.shareholder_loan.shl_closing_keur))
    assert new == pytest.approx([loan[w.period_index] for w in operating(after)], abs=TOL)
    tax = dict(zip(model.tax_and_cfads.period_indices, model.tax_and_cfads.shl_gross_interest_audit_keur))
    for w in operating(after):
        assert w.shl_gross_interest_keur == pytest.approx(tax[w.period_index], abs=TOL)
    assert new[-1] == pytest.approx(0, abs=TOL)


@pytest.mark.parametrize("change", [
    pytest.param({"cost": (17, 60000.0)}, id="nothing-left-on-a-date-that-keeps-cash"),
    pytest.param(SLOWER_LOAN, id="kept-cash-pays-only-the-deficit"),
    pytest.param({"clean_shl_repayment_method": SHLRepaymentMethod.BULLET}, id="loan-still-open-on-the-last-day"),
    pytest.param(LOCKED_BY_THE_DEFICIT | {"cost": (8, 8300.0), "shl_rate": 0.02}, id="deficit-also-fails-the-loan-test"),
    pytest.param(LOCKED_BY_THE_DEFICIT | {"cost": (8, 8400.0), "shl_rate": 0.10}, id="deficit-also-fails-the-loan-test-10-percent"),
])
def test_loan_interest_left_unpaid_by_kept_cash_is_refused_not_added_to_the_loan(change):
    with pytest.raises(TerminalCashError, match="TERMINAL_CASH_SHL_INTEREST_UNPAID"):
        run(project(**change))


def test_an_early_loss_with_no_cash_kept_before_it_is_not_refused():
    """The date is in deficit and leaves interest unpaid, but nothing was kept for it: the present method's own result."""
    result = run(project(cost=(2, 9500.0), shl_rate=0.01))
    _check_against_oracle(result)
    assert result.terminal_cash.first_shortfall_date is None
    assert all(row.kept_keur == pytest.approx(0, abs=TOL) for row in result.terminal_cash.rows[:10])


def test_a_completed_run_adds_no_loan_interest_to_the_loan_on_a_date_that_uses_kept_cash():
    result = run(project(cost=(12, 8500.0), shl_rate=0.0))       # no interest: the loan is only repaid later
    before = run(project(cost=(12, 8500.0), shl_rate=0.0), None)
    _check_against_oracle(result)
    assert max(w.shl_closing_balance_keur - b.shl_closing_balance_keur
               for w, b in zip(operating(result), operating(before))) > 100.0
    locked = run(project(cost=(17, 30000.0), lockup_dscr=1.5))      # interest unpaid under a real lock-up stays as it is
    assert locked.periods_locked_by_dscr > 0
    for r in (result, run(project()), locked):
        kept = 0.0
        for w, row in zip(operating(r), r.terminal_cash.rows):
            held_back = w.distribution_gate_status is not DistributionGateStatus.OPEN and w.distribution_account_inflow_keur >= 0
            if (kept > TOL or row.kept_keur > TOL) and not held_back:
                assert w.shl_pik_keur == pytest.approx(0, abs=TOL), w.cashflow_date
            kept = row.kept_keur


@pytest.mark.parametrize("policy", [None, TerminalCashPolicy()], ids=["present", "cash-for-coming-payments"])
def test_a_loan_left_unpaid_at_maturity_fails_the_same_way_with_and_without_the_method(policy):
    with pytest.raises(ValueError, match="SHL_MATURITY_RESIDUAL_FAILS_CLOSED"):
        run(project(shl_rate=0.185), policy)


def test_a_solution_that_does_not_settle_is_a_typed_failure(monkeypatch):
    p = project(cost=(12, 8500.0), shl_rate=0.10)
    monkeypatch.setattr(waterfall_model, "TERMINAL_CASH_TOLERANCE_KEUR", -1.0)
    with pytest.raises(TerminalCashError, match="TERMINAL_CASH_NOT_SETTLED"):
        run(p)


# ── tax after operation ─────────────────────────────────────────────────────

@pytest.mark.parametrize("lag,payments", [(1, 1), (3, 2)])
def test_tax_due_after_operation_is_kept_and_paid_on_its_date(monkeypatch, lag, payments):
    p = project()
    with tax_paid_later(monkeypatch, lag):
        before, after = run(p, None), run(p, LATER)
    _check_against_oracle(after)
    model = after.financing_result.project_model_result
    kept = after.terminal_cash
    assert len(kept.rows_after_operation) == payments and kept.rows[-1].cash_date == date(2053, 4, 30)
    assert sum(t.amount_keur for t in kept.tax_payments_after_operation) == pytest.approx(
        model.tax_and_cfads.terminal_unpaid_tax_keur, abs=TOL)
    assert operating(after)[-1].distribution_account_closing_keur == pytest.approx(
        model.tax_and_cfads.terminal_unpaid_tax_keur, abs=TOL)
    assert kept.funded and kept.closing_cash_keur == pytest.approx(0, abs=TOL)
    assert _senior(after) == _senior(before)
    # The present method has no Project IRR here; with dated rows it is the XIRR of the published dated list.
    old, new = before.return_summary.project, after.return_summary.project
    assert old.project_xirr is None and old.project_xirr_status.value == "TERMINAL_PROJECT_TAX_PAYMENT_OUTSIDE_MODEL_HORIZON"
    assert new.project_xirr_status.value == "OK" and new.terminal_unpaid_project_tax_keur == 0.0
    assert new.cashflows[-1].cashflow_date == date(2053, 4, 30)
    assert new.total_project_tax_outflow_keur == pytest.approx(
        old.total_project_tax_outflow_keur + old.terminal_unpaid_project_tax_keur, abs=TOL)
    assert new.project_xirr == pytest.approx(robust_xirr(
        [r.net_unlevered_project_cashflow_keur for r in new.cashflows], [r.cashflow_date for r in new.cashflows]), abs=1e-12)


def test_the_balance_sheet_balances_on_every_date_after_operation(monkeypatch):
    from financial_engine.financial_statements import assemble_decision_complete_financial_statements
    p = project()
    with tax_paid_later(monkeypatch, 3):
        result = run(p, LATER)
        statements = assemble_decision_complete_financial_statements(result, p)
    last = statements.balance_sheet_periods[-1]
    unpaid = statements.terminal_unpaid_tax_keur
    assert last.balance_check_keur == pytest.approx(0, abs=0.01)
    assert last.net_cit_payable_keur == pytest.approx(unpaid, abs=1e-4)
    assert last.distribution_account_balance_keur == pytest.approx(unpaid, abs=1e-4)
    rows = after_operation_balances(
        result.terminal_cash, closing_cash_keur=last.distribution_account_balance_keur,
        closing_tax_payable_keur=last.net_cit_payable_keur, closing_balance_check_keur=last.balance_check_keur)
    assert [r.balance_date for r in rows] == [date(2053, 1, 31), date(2053, 4, 30)]
    assert all(abs(r.balance_check_keur) <= 0.01 for r in rows)
    assert 0 < rows[0].cash_keur < unpaid and rows[0].tax_payable_keur == pytest.approx(rows[0].cash_keur, abs=1e-4)
    assert rows[-1].cash_keur == pytest.approx(0, abs=1e-4) and rows[-1].tax_payable_keur == pytest.approx(0, abs=1e-4)


@pytest.mark.parametrize("dates,code", [
    ((), "TERMINAL_CASH_PAYMENT_DATE_MISSING"),
    (((2052, date(2052, 7, 13)),), "TERMINAL_CASH_PAYMENT_DATE_INVALID"),
])
def test_tax_after_operation_needs_a_date_after_operation(monkeypatch, dates, code):
    with tax_paid_later(monkeypatch, 1), pytest.raises(TerminalCashError, match=code):
        run(project(), TerminalCashPolicy(outside_axis_tax_payment_dates=dates))


@pytest.mark.parametrize("kwargs", [
    {"method_id": "TERMINAL_CASH_V9"},
    {"outside_axis_tax_payment_dates": ((2052, "2053-04-30"),)},
    {"outside_axis_tax_payment_dates": ((2052, date(2053, 4, 30)), (2052, date(2053, 5, 31)))},
])
def test_a_malformed_request_is_refused(kwargs):
    with pytest.raises(TerminalCashError):
        TerminalCashPolicy(**kwargs)


def test_storage_is_refused():
    from dataclasses import replace
    p = project()
    with pytest.raises(TerminalCashError, match="TERMINAL_CASH_STORAGE_NOT_SUPPORTED"):
        run(replace(p, technical=replace(p.technical, bess_enabled=True)))
