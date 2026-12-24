"""The agreed loan of a Run under other prices or costs, against arithmetic that shares no code with it."""
from __future__ import annotations

import random
from dataclasses import replace
from datetime import date
from fractions import Fraction as Q
from functools import lru_cache

import pytest

from app import project_factories as pf
from app.services.agreed_loan_service import AgreedLoanRefusal, changed_inputs, parse_levels
from app.services.production_financial_authority import run_clean_production
from financial_engine.agreed_loan import (
    AgreedFacility,
    AgreedLoanError,
    AgreedLoanPolicy,
    CashPeriod,
    LoanOutcome,
    differences_from_run,
    outcome_of,
    pay_agreed_loan,
    require_run_reproduced,
    run_agreed_loan_case,
)
from finco_core.inputs import SponsorFundingMode
from finco_core.inputs._models import GearingCapRepaymentMethod
from tests.agreed_loan_support import Loan, exact, replay

q = lambda *a: tuple(Q(str(x)) for x in a)                                                             # noqa: E731
A = Loan("A", q(200, 200, 200, 200, 200), q(*[.05] * 5))
B = Loan("B", q(100, 100, 100, 100, 100), q(*[.08] * 5))
JUNIOR = replace(B, name="J", rank=2)
BALLOON = Loan("D", q(100, 100, 100, 100, 600), q(*[.05] * 5))


def _both(loans, cash, reserve=0, target=0, limit=None):
    """(independent rows, product rows) of one example; the reserve target ends with the last payment."""
    n = len(cash)
    targets = [Q(target)] * (n - 1) + [Q(0)]
    own = exact(loans, [Q(str(c)) for c in cash], Q(reserve), targets, None if limit is None else Q(str(limit)))
    product = pay_agreed_loan(
        [CashPeriod(t, date(2030 + t, 12, 31), float(c), float(targets[t])) for t, c in enumerate(cash)],
        [AgreedFacility(k.name, float(k.amount), tuple(range(n)), tuple(map(float, k.interest())), tuple(map(float, k.principal)), k.rank)
         for k in loans], opening_reserve_keur=float(reserve), payout_limit_dscr=limit)
    return own, product


FIELDS = dict(due="due_keur", paid="paid_current_keur", late="paid_late_keur", owed="overdue_closing_keur", cover="dscr",
              used="reserve_used_for_loan_keur", released="reserve_released_keur", filled="reserve_top_up_keur", reserve="reserve_closing_keur",
              shortfall="operating_shortfall_closing_keur", held="held_closing_keur", owners="available_to_owners_keur")


def _same(own, product):
    for t, (a, b) in enumerate(zip(own, product, strict=True)):
        for mine, theirs in FIELDS.items():
            value = getattr(b, theirs)
            if a[mine] is None or value is None:
                assert a[mine] is value, (t, mine)
            else:
                assert float(a[mine]) == pytest.approx(value, abs=1e-6), (t, mine)


@pytest.mark.parametrize("loans,cash,options,expected,outcome", [
    ([A], [325] * 5, dict(reserve=100, target=100), dict(due=[250, 240, 230, 220, 210], owners=[75, 85, 95, 105, 215]), "PAID_ON_TIME"),
    ([A], [240] * 5, dict(reserve=100, target=100), dict(used=[10, 0, 0, 0, 0], reserve=[90, 90, 100, 100, 0], owners=[0, 0, 0, 20, 130]),
     "PAID_WITH_RESERVE"),
    ([A], [150, 150, 150, 400, 400], dict(reserve=100, target=100), dict(owed=[0, 90, 170, 0, 0], late=[0, 0, 0, 170, 0], reserve=[0, 0, 0, 10, 0]),
     "LATE_THEN_SETTLED"),
    ([A], [150] * 5, dict(reserve=100, target=100), dict(owed=[0, 90, 170, 240, 300], owners=[0] * 5), "UNPAID"),
    ([A, B], [300, 400, 400, 400, 400], {}, dict(due=[390, 372, 354, 336, 318], owed=[90, 62, 16, 0, 0]), "LATE_THEN_SETTLED"),
    ([A, JUNIOR], [300, 400, 400, 400, 400], {}, dict(owed=[90, 62, 16, 0, 0]), "LATE_THEN_SETTLED"),
    ([], [50, -20, 40], {}, dict(cover=[None] * 3, owners=[50, 0, 20], shortfall=[0, 20, 0]), "NO_LOAN"),
    ([A], [-30, 325, 325, 325, 325], dict(reserve=100, target=100), dict(used=[100, 0, 0, 0, 0], shortfall=[30, 0, 0, 0, 0],
                                                                         owed=[150, 95, 0, 0, 0]), "LATE_THEN_SETTLED"),
    ([BALLOON], [325] * 5, dict(reserve=100, target=100), dict(owed=[0, 0, 0, 0, 205]), "UNPAID"),
    ([A], [260, 325, 325, 325, 325], dict(limit=1.1), dict(held=[10, 0, 0, 0, 0], owners=[0, 95, 95, 105, 115]), "PAID_ON_TIME"),
], ids=["on-time", "reserve-pays", "late-then-settled", "unpaid", "same-rank", "junior-last", "no-loan", "negative-cash", "balloon", "payout-limit"])
def test_worked_examples(loans, cash, options, expected, outcome):
    own, product = _both(loans, cash, **options)
    for name, values in expected.items():
        assert [None if r[name] is None else float(r[name]) for r in own] == values, name
    _same(own, product)
    assert outcome_of(product).value == outcome


def test_loans_of_one_rank_share_by_what_is_due_and_a_junior_loan_waits():
    _, same_rank = _both([A, B], [300, 400, 400, 400, 400])
    a, b = same_rank[0].facilities
    assert (a.interest_paid_keur, b.interest_paid_keur) == pytest.approx((50, 40))
    assert (a.principal_paid_keur, b.principal_paid_keur) == pytest.approx((140, 70))          # 210 left for 200 and 100 due
    _, ranked = _both([A, JUNIOR], [300, 400, 400, 400, 400])
    a, j = ranked[0].facilities
    assert (a.interest_paid_keur + a.principal_paid_keur, j.interest_paid_keur, j.principal_paid_keur) == pytest.approx((250, 40, 10))


def test_the_reserve_never_pays_operation_and_stays_while_the_bank_is_owed():
    _, rows = _both([A], [-500, -500, 0, 0, 0], reserve=100, target=100)
    assert rows[0].reserve_used_for_loan_keur == 100 and rows[1].operating_shortfall_closing_keur == 1000
    assert all(r.reserve_released_keur == 0 and r.available_to_owners_keur == 0 for r in rows)
    assert rows[0].dscr == -2 and outcome_of(rows) is LoanOutcome.UNPAID


def test_random_cases_agree_with_exact_fractions():
    rnd = random.Random(20261223)
    for _ in range(1500):
        n = rnd.randint(1, 8)
        loans = [Loan(str(k), tuple(Q(rnd.randint(0, 200)) for _ in range(n)), tuple(Q(rnd.randint(0, 9), 100) for _ in range(n)), rnd.randint(1, 2))
                 for k in range(rnd.randint(0, 3))]
        loans = [k for k in loans if k.amount]
        target = rnd.randint(0, 200)
        own, product = _both(loans, [rnd.randint(-100, 700) for _ in range(n)], target, target, rnd.choice([None, 1.1]))
        _same(own, product)
        for f in (f for r in product for f in r.facilities):
            assert min(f.overdue_interest_keur, f.overdue_principal_keur) >= 0
        for k in loans:           # amount = paid + not yet due + overdue
            mine = [f for r in product for f in r.facilities if f.facility_id == k.name]
            paid = sum(f.principal_paid_keur + f.late_principal_paid_keur for f in mine)
            assert paid + mine[-1].not_yet_due_principal_keur + mine[-1].overdue_principal_keur == pytest.approx(float(k.amount), abs=1e-6)


@pytest.mark.parametrize("change,code", [
    (dict(commitment_keur=11.0), "AGREED_LOAN_SCHEDULE_INCOMPLETE"), (dict(principal_due_keur=(5.0,)), "AGREED_LOAN_SCHEDULE_INCOMPLETE"),
    (dict(period_indices=(2, 1)), "AGREED_LOAN_SCHEDULE_INCOMPLETE"), (dict(interest_due_keur=(-1.0, 0.0)), "AGREED_LOAN_SCHEDULE_INVALID"),
    (dict(interest_due_keur=(float("nan"), 0.0)), "AGREED_LOAN_SCHEDULE_INVALID"), (dict(rank=0), "AGREED_LOAN_SCHEDULE_INVALID")])
def test_an_incomplete_or_impossible_schedule_is_refused(change, code):
    good = dict(facility_id="A", commitment_keur=10.0, period_indices=(1, 2), interest_due_keur=(1.0, 1.0), principal_due_keur=(5.0, 5.0))
    with pytest.raises(AgreedLoanError) as failure:
        AgreedFacility(**{**good, **change})
    assert failure.value.code == code


def test_payments_outside_the_operating_periods_and_default_interest_are_refused():
    loan = AgreedFacility("A", 10.0, (1, 9), (1.0, 1.0), (5.0, 5.0))
    with pytest.raises(AgreedLoanError, match="AGREED_LOAN_SCHEDULE_OUTSIDE_AXIS"):
        pay_agreed_loan([CashPeriod(1, date(2030, 6, 30), 10.0)], [loan])
    with pytest.raises(AgreedLoanError, match="AGREED_LOAN_DEFAULT_INTEREST_NOT_SUPPORTED"):
        AgreedLoanPolicy(default_interest_rate=0.02)


# ── Whole projects ────────────────────────────────────────────────────────────

def _fin(project, **change):
    return replace(project, financing=replace(project.financing, **change))


def _two_loans():
    from tests.test_financing_f3_multisenior import case
    return case("solar")[0]


def _later_start(project, **info):
    return replace(project, info=replace(project.info, **info))


PROJECTS = {
    "solar": ("solar", pf.create_generic_solar_reference),
    "solar-half-loan": ("solar", lambda: _fin(pf.create_generic_solar_reference(), gearing_ratio=.5)),
    "solar-cover-bound": ("solar", lambda: _fin(pf.create_generic_solar_reference(), target_dscr=1.35)),
    "solar-equity-only": ("solar", lambda: _fin(pf.create_generic_solar_reference(), sponsor_funding_mode=SponsorFundingMode.EQUITY_ONLY)),
    "solar-two-loans-grace-fees": ("solar", _two_loans),
    "solar-long-construction": ("solar", lambda: _later_start(
        pf.create_generic_solar_reference(), financial_close=date(2029, 3, 1), construction_months=24)),
    "wind": ("wind", pf.create_generic_wind_reference),
    "wind-14-years": ("wind", lambda: _fin(pf.create_generic_wind_reference(), senior_tenor_years=14)),
    "wind-level-principal": ("wind", lambda: _fin(
        pf.create_generic_wind_reference(), gearing_ratio=.5, debt_sizing_mode=_gearing_cap(),
        gearing_cap_repayment_method=GearingCapRepaymentMethod.LEVEL_PRINCIPAL)),
    "wind-payout-limit-holds-cash": ("wind", lambda: _fin(pf.create_generic_wind_reference(), lockup_dscr=1.5)),
    "wind-fixed-reserve": ("wind", lambda: _fin(pf.create_generic_wind_reference(), dsra_target_policy="fixed_amount")),
}


def _gearing_cap():
    from finco_core.inputs._models import DebtSizingMode
    return DebtSizingMode.GEARING_CAP


@lru_cache(maxsize=None)
def _run(name):
    kind, build = PROJECTS[name]
    clean = run_clean_production(build(), project_type=kind)
    return clean.g2c_result, clean.project_inputs


@pytest.mark.parametrize("name", PROJECTS)
def test_without_a_change_every_ledger_is_the_ledger_of_the_run(name):
    run, inputs = _run(name)
    case = run_agreed_loan_case(run, inputs)
    found = require_run_reproduced(case, run)
    assert set(found) == {"cfads", "tax", "loan_paid", "reserve", "held_cash", "owner_loan", "owner_loan_paid", "distributions", "equity_irr",
                          "sponsor_irr"} and max(found.values()) <= 1e-6
    assert case.outcome is LoanOutcome.PAID_ON_TIME and case.is_complete
    assert case.project_irr == run.return_summary.project.project_xirr


def test_the_projects_are_really_different():
    seen = set()
    for name in PROJECTS:
        run, _ = _run(name)
        case = run_agreed_loan_case(*_run(name))
        seen.add((round(sum(f.commitment_keur for f in case.facilities)), case.last_contracted_due_date, len(case.facilities),
                  round(case.sponsor_irr, 5), sum(r.held_closing_keur > 0 for r in case.rows)))
    assert len(seen) >= len(PROJECTS) - 1 and any(s[2] == 2 for s in seen) and any(s[4] for s in seen)


@pytest.mark.parametrize("name", ["solar", "solar-half-loan", "solar-equity-only", "wind", "wind-14-years", "wind-payout-limit-holds-cash",
                                  "wind-fixed-reserve"])
@pytest.mark.parametrize("driver,level", [("price", -10.0), ("price", -30.0), ("price", -45.0), ("opex", 60.0)])
def test_a_changed_case_agrees_with_an_independent_replay(name, driver, level):
    run, inputs = _run(name)
    case = run_agreed_loan_case(run, inputs, changed_inputs=changed_inputs(inputs, driver, level))
    before = {p.period_index: p.ebitda_keur for p in run.financing_result.project_model_result.periods}
    change = {row[0]: row[2] - row[3] - before[row[0]] for row in case.operating}
    if driver == "price":
        revenue = {p.period_index: p.revenue_keur for p in run.financing_result.project_model_result.periods}
        energy = {p.period_index: p.production_mwh for p in run.financing_result.project_model_result.periods}
        balancing = inputs.revenue.balancing_cost_wind_eur_mwh if name.startswith("wind") else 0.0       # EUR/MWh, does not follow the price
        assert all(row[2] == pytest.approx(revenue[row[0]] + level / 100 * (revenue[row[0]] + energy[row[0]] * balancing / 1000))
                   for row in case.operating)
    else:
        cost = {p.period_index: p.opex_keur for p in run.financing_result.project_model_result.periods}
        assert all(row[3] == pytest.approx(cost[row[0]] * (1 + level / 100)) for row in case.operating)
    own = replay(run, inputs, change)
    owners = [o for o in case.owners if not o.is_construction]
    for r, o, mine in zip(case.rows, owners, own, strict=True):
        assert (r.cfads_keur, r.overdue_closing_keur, r.reserve_closing_keur, r.reserve_used_for_loan_keur, r.held_closing_keur,
                o.loan_closing_keur, o.loan_interest_received_keur + o.loan_principal_received_keur, o.distribution_keur) == pytest.approx(
            (mine["cfads"], mine["owed"], mine["reserve"], mine["used"], mine["held"], mine["loan"], mine["owners"], mine["equity"]), abs=1e-5)


def _bullet(project, **change):
    from finco_core.inputs._models import SHLRepaymentMethod
    return _fin(project, share_capital_keur=7000.0, clean_shl_repayment_method=SHLRepaymentMethod.BULLET, **change)


@pytest.mark.parametrize("level,late", [(-5.0, False), (-10.0, True), (-25.0, True)])
@pytest.mark.parametrize("maturity", [40, 44])
def test_a_short_shareholder_loan_is_repaid_before_anything_goes_to_equity(maturity, level, late):
    """One repayment date. What is missing on it is repaid from the next cash, and only then equity is paid. No cash disappears."""
    clean = run_clean_production(_bullet(pf.create_generic_solar_reference(), shl_maturity_period_index=maturity), project_type="solar")
    run, inputs = clean.g2c_result, clean.project_inputs
    require_run_reproduced(run_agreed_loan_case(run, inputs), run)
    case = run_agreed_loan_case(run, inputs, changed_inputs=changed_inputs(inputs, "price", level))
    owners = [o for o in case.owners if not o.is_construction]
    for r, o in zip(case.rows, owners, strict=True):
        assert o.loan_interest_received_keur + o.loan_principal_received_keur + o.distribution_keur == pytest.approx(r.available_to_owners_keur)
        assert o.period_index < maturity or o.loan_closing_keur == 0 or o.distribution_keur == 0
    before = {p.period_index: p.ebitda_keur for p in run.financing_result.project_model_result.periods}
    own = replay(run, inputs, {row[0]: row[2] - row[3] - before[row[0]] for row in case.operating}, bullet=maturity)
    for r, o, mine in zip(case.rows, owners, own, strict=True):
        assert (r.cfads_keur, r.overdue_closing_keur, o.loan_closing_keur, o.distribution_keur) == pytest.approx(
            (mine["cfads"], mine["owed"], mine["loan"], mine["equity"]), abs=1e-5)
    if late:
        assert case.owner_loan_late_keur > 1 and "OWNER_LOAN" in case.problems and not case.is_complete


@pytest.mark.parametrize("level", [-20.0, -35.0])
def test_a_loan_repaid_from_surplus_cash_follows_the_same_rule_after_its_last_date(level):
    """No interest after the last date, whichever way the shareholder loan is repaid."""
    project = _fin(pf.create_generic_solar_reference(), gearing_ratio=.5, share_capital_keur=500.0, shl_maturity_period_index=43)
    clean = run_clean_production(project, project_type="solar")
    run, inputs = clean.g2c_result, clean.project_inputs
    require_run_reproduced(run_agreed_loan_case(run, inputs), run)
    case = run_agreed_loan_case(run, inputs, changed_inputs=changed_inputs(inputs, "price", level))
    owners = [o for o in case.owners if not o.is_construction]
    assert case.owner_loan_late_keur > 1000 and "OWNER_LOAN" in case.problems
    assert all(o.loan_interest_received_keur == 0 for o in owners if o.period_index > 43)
    before = {p.period_index: p.ebitda_keur for p in run.financing_result.project_model_result.periods}
    own = replay(run, inputs, {row[0]: row[2] - row[3] - before[row[0]] for row in case.operating}, last_date=43)
    for r, o, mine in zip(case.rows, owners, own, strict=True):
        assert (r.cfads_keur, o.loan_closing_keur, o.distribution_keur) == pytest.approx((mine["cfads"], mine["loan"], mine["equity"]), abs=1e-5)


def test_a_run_whose_own_shareholder_loan_is_short_is_refused():
    clean = run_clean_production(_bullet(pf.create_generic_solar_reference(), shl_maturity_period_index=36), project_type="solar")
    with pytest.raises(AgreedLoanError, match="AGREED_LOAN_OWNER_LOAN_SHORT_IN_RUN"):
        run_agreed_loan_case(clean.g2c_result, clean.project_inputs)


def test_two_loans_in_a_whole_project_share_what_there_is():
    run, inputs = _run("solar-two-loans-grace-fees")
    case = run_agreed_loan_case(run, inputs, changed_inputs=changed_inputs(inputs, "price", -88.0))
    short = [r for r in case.rows if r.unpaid_this_period_keur > 0]
    assert short and case.problems[0] == "BANK_LOAN"
    seen = 0
    for r in short:
        for due, paid in (("interest_due_keur", "interest_paid_keur"), ("principal_due_keur", "principal_paid_keur")):
            parts = [(getattr(f, due), getattr(f, paid)) for f in r.facilities if getattr(f, due) > 0]
            if len(parts) == 2:
                assert parts[0][1] / parts[0][0] == pytest.approx(parts[1][1] / parts[1][0])
                seen += 0 < parts[0][1] < parts[0][0]
    assert seen


def test_cash_that_exactly_covers_what_is_due_pays_it():
    rng = random.Random(5)
    for _ in range(3000):
        loans = [AgreedFacility(f"L{n}", p, (1,), (i,), (p,)) for n in range(rng.randint(1, 3))
                 for i, p in [(rng.uniform(1, 900), rng.uniform(1, 4000))]]
        cash = sum(f.interest_due_keur[0] + f.principal_due_keur[0] for f in loans)
        assert outcome_of(pay_agreed_loan([CashPeriod(1, date(2030, 6, 30), cash, 0.0)], loans)) is LoanOutcome.PAID_ON_TIME


def test_the_loan_stays_as_agreed_and_the_run_is_not_changed():
    run, inputs = _run("solar")
    senior = run.financing_result.project_model_result.senior_debt
    before = (senior.senior_principal_keur, run.total_sponsor_xirr, inputs.revenue, inputs.opex)
    zero = run_agreed_loan_case(run, inputs)
    low = run_agreed_loan_case(run, inputs, changed_inputs=changed_inputs(inputs, "price", -30.0))
    assert low.facilities == zero.facilities and [r.due_keur for r in low.rows] == [r.due_keur for r in zero.rows]
    assert low.last_contracted_due_date == zero.last_contracted_due_date
    # the ordinary sensitivity works the loan out again: smaller, so it looks safe where the agreed loan is not paid on time
    again = run_clean_production(changed_inputs(pf.create_generic_solar_reference(), "price", -30.0), project_type="solar").g2c_result
    assert again.financing_result.project_model_result.senior_debt.debt_size_keur < .95 * senior.debt_size_keur
    assert low.first_unpaid_date is not None and low.min_dscr < 1 and not low.is_complete
    assert low.sponsor_irr is not None and low.sponsor_irr > 0          # a positive return, on a case that is marked as failed
    assert (senior.senior_principal_keur, run.total_sponsor_xirr, inputs.revenue, inputs.opex) == before


def test_operating_cost_changes_also_in_years_with_their_own_amount():
    inputs = pf.create_generic_wind_reference()
    inputs = replace(inputs, opex=(replace(inputs.opex[0], annual_overrides=((3, 900.0),), step_changes=((5, 700.0),)),) + inputs.opex[1:])
    changed = changed_inputs(inputs, "opex", 10.0)
    for year in (1, 3, 5, 9):
        assert sum(o.amount_at_year(year) for o in changed.opex) == pytest.approx(1.1 * sum(o.amount_at_year(year) for o in inputs.opex))


def test_a_price_changes_in_every_form_a_project_can_hold():
    inputs = pf.create_generic_wind_reference()
    inputs = replace(inputs, revenue=replace(inputs.revenue, ppa_tariff_by_operating_period=(50.0, 51.0), market_price_calendar_start_year=2033,
                                             market_prices_by_calendar_year_eur_mwh=(70.0, 80.0)))
    old, both = inputs.revenue, changed_inputs(inputs, "price", -50.0).revenue
    contract, market = changed_inputs(inputs, "contract_price", -50.0).revenue, changed_inputs(inputs, "market_price", -50.0).revenue
    for names, mine, other in ((("ppa_base_tariff", "ppa_tariff_by_operating_period"), contract, market),
                               (("market_prices_curve", "market_prices_by_calendar_year_eur_mwh"), market, contract)):
        for name in names:
            before = getattr(old, name)
            half = before / 2 if isinstance(before, float) else tuple(v / 2 for v in before)
            assert getattr(both, name) == getattr(mine, name) == half and getattr(other, name) == before


def test_any_other_change_is_refused():
    run, inputs = _run("solar")
    other = replace(inputs, technical=replace(inputs.technical, operating_hours_p50=inputs.technical.operating_hours_p50 * .9))
    with pytest.raises(AgreedLoanError, match="AGREED_LOAN_CHANGE_NOT_SUPPORTED"):
        run_agreed_loan_case(run, inputs, changed_inputs=other)


def test_runs_outside_the_scope_are_refused():
    run, inputs = _run("solar")
    from finco_core.inputs import DebtServiceReserveSupportMode
    from finco_core.inputs.payment_days import PaymentDays
    for change, code in ((_fin(inputs, dsra_support_mode=DebtServiceReserveSupportMode.DSRF), "AGREED_LOAN_RESERVE_FACILITY_NOT_SUPPORTED"),
                         (replace(inputs, technical=replace(inputs.technical, bess_enabled=True)), "AGREED_LOAN_STORAGE_NOT_SUPPORTED"),
                         (replace(inputs, payment_days=PaymentDays(45, 30)), "AGREED_LOAN_PAYMENT_DAYS_NOT_SUPPORTED")):
        with pytest.raises(AgreedLoanError, match=code):
            run_agreed_loan_case(run, change)


def test_a_run_that_is_not_reproduced_is_refused():
    run, inputs = _run("solar")
    case = run_agreed_loan_case(run, inputs)
    assert differences_from_run(case, replace(run, total_sponsor_xirr=run.total_sponsor_xirr + 1e-4))["sponsor_irr"] > 1e-6
    with pytest.raises(AgreedLoanError, match="AGREED_LOAN_RUN_NOT_REPRODUCED"):
        require_run_reproduced(case, replace(run, total_sponsor_xirr=run.total_sponsor_xirr + 1e-4))


@pytest.mark.parametrize("raw,driver", [("1,1", "price"), ("x", "price"), ("nan", "price"), ("-95", "price"), ("1,2,3,4,5,6", "opex"), ("5", "rate")])
def test_unusable_changes_are_refused(raw, driver):
    with pytest.raises(AgreedLoanRefusal):
        parse_levels(raw, driver)
