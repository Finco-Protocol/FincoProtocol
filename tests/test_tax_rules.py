"""Tax rules by year against an oracle written apart from the engine, on synthetic rules. No figure here is the law of any country."""
from __future__ import annotations

import dataclasses as dc
import random
from datetime import date

import pytest

from app import project_factories as pf
from app.services import production_financial_authority as pfa
from app.workbook import calculation_methods as methods
from finco_core.inputs.tax_rules import InterestLimit, RateBand, TaxRules, TaxRulesError, YearRules, tax_rules_from_dict, tax_rules_to_dict
from financial_engine.tax_rules import YearFacts, bridge, written_off


def row(year=2000, kind="single", bands=((None, 20.0),), losses=5, **more):
    return YearRules(year, kind, tuple(RateBand(*b) for b in bands), losses, "synthetic example", **more)


def facts(year, ebitda=0.0, dep=0.0, bank=0.0, owner=0.0, rate=8.0, loan=0.0, paid=0.0, revenue=None):
    return YearFacts(year, ebitda if revenue is None else revenue, ebitda, dep, bank, owner, rate, loan, paid)


# ── worked by hand ──────────────────────────────────────────────────────────

def test_every_step_on_one_year_worked_by_hand():
    # Owners' interest 80 at 8 %. Cap 5 %: 30 above. Loan 1,000, capital 200 x 4 = 800: a fifth of the other 50 is 10.
    # Counted 100 + 40 = 140; limit max(120, 30 % of 500 = 150) = 150: nothing above. Profit 500 - 200 - 140 = 160; tax 20 % = 32.
    one = bridge([facts(2031, 500, 200, 100, 80, 8, 1000, 200)],
                 TaxRules((row(owner_rate_cap_pct=5.0, owner_loan_ratio=4.0, interest_limit=InterestLimit(30, 120, 3)),)))[0]
    assert (one.above_rate_keur, one.above_ratio_keur, one.interest_limit_keur, one.above_limit_keur) == pytest.approx((30, 10, 150, 0))
    assert (one.profit_before_losses_keur, one.tax_keur) == pytest.approx((160, 32))


def test_interest_above_the_limit_is_used_later_and_lapses():
    rules = TaxRules((row(interest_limit=InterestLimit(30, 0, 2)),))
    y = bridge([facts(2031, 100, 0, 90), facts(2032, 100, 0, 10), facts(2033, 100, 0, 25), facts(2034, 100, 0, 0)], rules)
    assert [v.above_limit_keur for v in y] == pytest.approx([60, 0, 0, 0])
    assert [v.earlier_interest_used_keur for v in y] == pytest.approx([0, 20, 5, 0])
    assert [v.earlier_interest_lapsed_keur for v in y] == pytest.approx([0, 0, 0, 35])
    assert [v.profit_before_losses_keur for v in y] == pytest.approx([70, 70, 70, 100])


def test_interest_set_aside_counts_in_full_once_there_is_no_limit():
    # 2031: 50 of interest, 20 % of 100 counts, 30 waits. 2032: no limit, so the 30 count: 100 - 30 = 70, tax 14.
    rules = TaxRules((row(2031, interest_limit=InterestLimit(20, 0, 3)), row(2032)))
    y = bridge([facts(2031, 100, 0, 50), facts(2032, 100), facts(2033, 100)], rules)
    assert [v.earlier_interest_used_keur for v in y] == pytest.approx([0, 30, 0])
    assert [v.earlier_interest_left_keur for v in y] == pytest.approx([30, 0, 0])
    assert [v.taxable_profit_keur for v in y] == pytest.approx([80, 70, 100]) and [v.tax_keur for v in y] == pytest.approx([16, 14, 20])


@pytest.mark.parametrize("rows,life,used,lapsed,taxable", [
    # no limit, then one: nothing waits from before, and 20 of 50 count from then on
    ((row(2031), row(2032, interest_limit=InterestLimit(20, 0, 3))), [(100, 50), (100, 50), (100, 5)], [0, 0, 15], [0, 0, 0], [50, 80, 80]),
    # what waited too long is gone on the day the limit is, and the rest still counts
    ((row(2031, interest_limit=InterestLimit(20, 0, 1)), row(2032, interest_limit=InterestLimit(20, 0, 9)), row(2033)),
     [(100, 50), (100, 60), (100, 0)], [0, 0, 40], [0, 0, 30], [80, 80, 60]),
    # interest above a limit without years to wait is lost at once and never comes back
    ((row(2031, interest_limit=InterestLimit(20, 0, 0)), row(2032)), [(100, 50), (100, 0)], [0, 0], [30, 0], [80, 100]),
    # no room, a little room, all room; the oldest first
    ((row(2031, interest_limit=InterestLimit(20, 0, 9)), row(2034)), [(100, 50), (100, 20), (100, 10), (100, 5)], [0, 0, 10, 20], [0] * 4, [80, 80, 80, 75])])
def test_the_limit_comes_and_goes(rows, life, used, lapsed, taxable):
    y = bridge([facts(2031 + n, e, 0, i) for n, (e, i) in enumerate(life)], TaxRules(rows))
    assert [v.earlier_interest_used_keur for v in y] == pytest.approx(used)
    assert [v.earlier_interest_lapsed_keur for v in y] == pytest.approx(lapsed)
    assert [v.taxable_profit_keur for v in y] == pytest.approx(taxable)


def test_only_interest_that_waits_comes_back_and_what_it_does_not_need_becomes_a_loss():
    # Owners' interest 80 at 8 %, cap 5 %: 30 never count. Of the other 50, 20 count and 30 wait. 2032 without a limit has 10 of profit:
    # 30 are used, 20 become a loss, which 2033 uses: 100 - 20 = 80.
    rules = TaxRules((row(2031, owner_rate_cap_pct=5.0, interest_limit=InterestLimit(20, 0, 5)), row(2032)))
    y = bridge([facts(2031, 100, 0, 0, 80, 8), facts(2032, 10), facts(2033, 100)], rules)
    assert (y[0].above_rate_keur, y[0].earlier_interest_left_keur) == pytest.approx((30, 30))
    assert (y[1].earlier_interest_used_keur, y[1].loss_closing_keur, y[1].tax_keur) == pytest.approx((30, 20, 0))
    assert [v.taxable_profit_keur for v in y] == pytest.approx([80, 0, 80])


def test_a_loss_year_pays_nothing_and_old_losses_lapse():
    y = bridge([facts(2031, -100), facts(2032, -50), facts(2033, 30), facts(2034, 200)], TaxRules((row(losses=2),)))
    assert [v.tax_keur for v in y] == pytest.approx([0, 0, 0, (200 - 50) * .2])
    assert [v.loss_used_keur for v in y] == pytest.approx([0, 0, 30, 50])
    assert [v.loss_lapsed_keur for v in y] == pytest.approx([0, 0, 0, 70])


@pytest.mark.parametrize("kind,revenue,profit,tax", [
    ("by_revenue", 1000, 400, 40), ("by_revenue", 1000.01, 400, 72), ("by_profit", 9, 100, 9), ("by_profit", 9, 1500, 9 + 1400 * .12),
    ("by_profit", 9, 2000, 9 + 1400 * .12 + 500 * .15)])
def test_rates_at_and_beside_their_limits(kind, revenue, profit, tax):
    bands = ((1000.0, 10.0), (None, 18.0)) if kind == "by_revenue" else ((100.0, 9.0), (1500.0, 12.0), (None, 15.0))
    assert bridge([facts(2031, profit, revenue=revenue)], TaxRules((row(kind=kind, bands=bands),)))[0].tax_keur == pytest.approx(tax)


def test_write_off_by_days_and_what_is_left():
    rules = TaxRules((row(),), (("civil_grid", 10.0), ("solar_panels", 50.0), ("soft_costs", 0.0)))
    items = [("civil_grid", 1000.0), ("solar_panels", 300.0), ("soft_costs", 70.0)]
    years, left = written_off(items, rules, date(2031, 7, 1), date(2034, 12, 31))
    assert years[2031] == pytest.approx((100 + 150) * 184 / 365) and left == pytest.approx(1000 - 100 * (3 + 184 / 365))
    assert sum(years.values()) == pytest.approx(1300)                       # the class that is never written off is not deducted at the end either
    kept, same = written_off(items, dc.replace(rules, at_the_end="leave"), date(2031, 7, 1), date(2034, 12, 31))
    assert same == left and sum(kept.values()) == pytest.approx(1300 - left)
    with pytest.raises(TaxRulesError, match="wind_turbines"):
        written_off([("wind_turbines", 1.0)], rules, date(2031, 7, 1), date(2034, 12, 31))


def test_a_year_without_a_rule_stops():
    with pytest.raises(TaxRulesError, match="TAX_RULES_YEAR_MISSING"):
        bridge([facts(2030, 1)], TaxRules((row(2031),)))


# ── another way to the same figures: every loss and every deferred interest amount kept in its own named slot ──

def oracle(rows, rules, opening=()):
    lost, deferred, taxes = dict(opening), {}, {}
    life = {y: rules.rows[0].loss_years for y in lost}
    keep = {}
    for f in rows:
        r = [x for x in rules.rows if x.from_year <= f.year][-1]
        rate = f.owner_rate_pct if r.owner_rate_cap_pct is None else min(f.owner_rate_pct, r.owner_rate_cap_pct)
        owner = f.owner_interest_keur * (rate / f.owner_rate_pct)
        if r.owner_loan_ratio is not None and f.owner_loan_keur:
            owner *= min(1.0, r.owner_loan_ratio * f.paid_in_keur / f.owner_loan_keur)
        interest = f.bank_interest_keur + owner
        limit = r.interest_limit                                       # a year without a limit has room for everything
        room = float("inf") if limit is None else max(limit.floor_keur, max(0, f.ebitda_keur) * limit.ebitda_pct / 100)
        now = min(interest, room)
        if interest > now and limit.carry_years:
            deferred[f.year], keep[f.year] = interest - now, limit.carry_years
        for y in sorted(deferred):
            if y < f.year <= y + keep[y]:
                take = min(deferred[y], room - now)
                deferred[y], now = deferred[y] - take, now + take
        interest = now
        profit = f.ebitda_keur - f.depreciation_keur - interest
        if profit <= 0:
            lost[f.year], life[f.year], taxes[f.year] = -profit, r.loss_years, 0.0
            continue
        for y in sorted(lost):
            if y < f.year <= y + life[y]:
                take = min(lost[y], profit)
                lost[y], profit = lost[y] - take, profit - take
        if r.rate_kind == "by_profit":
            edges = [0.0] + [b.up_to_keur if b.up_to_keur is not None else float("inf") for b in r.bands]
            taxes[f.year] = sum((min(profit, hi) - lo) * b.pct / 100 for lo, hi, b in zip(edges, edges[1:], r.bands) if profit > lo)
        else:
            taxes[f.year] = profit * [b for b in r.bands if b.up_to_keur is None or f.revenue_keur <= b.up_to_keur][0].pct / 100
    return taxes


def test_three_hundred_random_histories_agree_with_the_oracle():
    rnd = random.Random(557)
    for _ in range(300):
        rows = []
        for start in (2030, 2036, 2041):
            kind = rnd.choice(("single", "by_revenue", "by_profit"))
            bands = ((None, rnd.uniform(1, 35)),) if kind == "single" else ((rnd.uniform(50, 400), 9.0), (rnd.uniform(500, 900), 12.0), (None, 15.0))
            rows.append(row(start, kind, bands, rnd.randint(0, 6), owner_rate_cap_pct=rnd.choice((None, 5.0)), owner_loan_ratio=rnd.choice((None, 2.0)),
                            interest_limit=rnd.choice((None, InterestLimit(rnd.uniform(5, 40), rnd.uniform(0, 80), rnd.randint(0, 4))))))
        life = [facts(y, rnd.uniform(-200, 900), rnd.uniform(0, 300), rnd.uniform(0, 250), rnd.uniform(0, 200), rnd.uniform(3, 9), rnd.uniform(0, 2000),
                      rnd.uniform(0, 600)) for y in range(2030, 2048)]
        opening = ((2028, rnd.uniform(0, 300)),)
        rules = TaxRules(tuple(rows))
        found, expected = {y.year: y.tax_keur for y in bridge(life, rules, opening)}, oracle(life, rules, opening)
        assert found == pytest.approx(expected, abs=1e-8)


# ── the document ────────────────────────────────────────────────────────────

def test_the_document_is_exact_and_names_its_source():
    rules = TaxRules((row(interest_limit=InterestLimit(30, 3000, 3)), row(2040, "by_profit", ((5.0, 9.0), (None, 15.0)))), (("civil_grid", 5.0),), "leave")
    document = tax_rules_to_dict(rules)
    assert tax_rules_from_dict(document) == rules
    for change in ({"country": "X"}, {"version": 2}, {"at_the_end": "sell"}, {"rows": []}):
        with pytest.raises(TaxRulesError):
            tax_rules_from_dict({**document, **change})
    for change in ({"source": " "}, {"loss_years": 1.5}, {"loss_years": True}, {"rate_kind": "x"}, {"bands": [{"up_to_keur": 5, "pct": 9}]},
                   {"owner_rate_cap_pct": -1}, {"owner_rate_cap_pct": "5"}, {"bands": [{"up_to_keur": None, "pct": float("nan")}]}, {"from_year": 2050}):
        with pytest.raises(TaxRulesError):
            tax_rules_from_dict({**document, "rows": [{**document["rows"][0], **change}, document["rows"][1]]})


# ── in the Run ──────────────────────────────────────────────────────────────

LIMITED = TaxRules((
    row(2000, "by_profit", ((500.0, 9.0), (1500.0, 12.0), (None, 20.0)), owner_rate_cap_pct=5.0, owner_loan_ratio=2.0, interest_limit=InterestLimit(30, 500, 3)),
    row(2040, "by_revenue", ((1000.0, 10.0), (None, 18.0)), interest_limit=InterestLimit(30, 3000, 3))))


def _run(kind, rules, monkeypatch, **change):
    monkeypatch.setattr(methods, "TAX_RULES_BY_YEAR_ACTIVATION_ENABLED", True)
    project = dc.replace(getattr(pf, f"create_generic_{kind}_reference")(), tax_rules=rules, **change)
    return pfa.run_clean_production(project, project_type=kind)


@pytest.mark.parametrize("kind", ["solar", "wind", "data_center", "ev_charging"])
def test_the_rules_the_project_already_has_change_nothing(monkeypatch, kind):
    project = getattr(pf, f"create_generic_{kind}_reference")()
    before = pfa.run_clean_production(project, project_type=kind).g2c_result
    same = TaxRules((row(2000, bands=((None, project.tax.corporate_rate * 100),), losses=project.tax.loss_carryforward_years),), at_the_end="leave")
    after = _run(kind, same, monkeypatch).g2c_result
    assert after.financing_result.final_senior_commitment_keur == pytest.approx(before.financing_result.final_senior_commitment_keur, abs=1e-6)
    assert after.return_summary.project.project_xirr == pytest.approx(before.return_summary.project.project_xirr, abs=1e-9)
    assert after.total_sponsor_xirr == pytest.approx(before.total_sponsor_xirr, abs=1e-9)


def test_a_run_in_which_the_limit_ends_counts_the_interest_that_waited(monkeypatch):
    first = pf.create_generic_solar_reference().info.cod_date.year
    tight, free = InterestLimit(10, 0, 20), row(first + 3)
    ended = _run("solar", TaxRules((row(2000, interest_limit=tight), free)), monkeypatch)
    never = _run("solar", TaxRules((row(2000),)), monkeypatch)
    years = {y.year: y for y in ended.g2c_result.tax_rules.years}
    waited = years[first + 2].earlier_interest_left_keur
    assert waited > 100 and years[first + 3].earlier_interest_used_keur == pytest.approx(waited) and years[first + 3].earlier_interest_left_keur == 0
    assert sum(y.earlier_interest_lapsed_keur for y in years.values()) == 0
    for run in (ended, never):                                              # everything paid counts once, sooner or later
        rows = run.g2c_result.tax_rules.years
        assert sum(y.profit_before_losses_keur for y in rows) == pytest.approx(
            sum(y.ebitda_keur - y.depreciation_keur - y.bank_interest_keur - y.owner_interest_keur for y in rows), abs=1e-6)
        tax = run.g2c_result.financing_result.project_model_result.tax_and_cfads
        assert sum(tax.corporate_tax_cash_keur) == pytest.approx(sum(y.tax_keur for y in rows), abs=1e-3)
        assert all(abs(p.balance_check_keur) < 1e-4 for p in run.financial_statements_result.balance_sheet_periods)


@pytest.mark.parametrize("kind", ["solar", "wind"])
def test_tax_cash_and_statements_follow_the_rules(monkeypatch, kind):
    run = _run(kind, LIMITED, monkeypatch)
    g2c, result = run.g2c_result, run.g2c_result.tax_rules
    model = g2c.financing_result.project_model_result
    # the tax that is paid is the tax of the bridge, and the bridge is the oracle's
    paid = {}
    for index, amount in zip(model.tax_and_cfads.period_indices, model.tax_and_cfads.corporate_tax_cash_keur):
        paid[index] = amount
    ends = {p.period_index: p.period_end for p in model.periods}
    assert {ends[i].year: v for i, v in paid.items() if v} == pytest.approx({y.year: y.tax_keur for y in result.years if y.tax_keur}, abs=1e-5)
    mine = [YearFacts(y.year, y.revenue_keur, y.ebitda_keur, y.depreciation_keur, y.bank_interest_keur, y.owner_interest_keur,
                      run.project_inputs.financing.shl_rate * 100, 0.0, 1.0) for y in result.years]
    without_ratio = TaxRules(tuple(dc.replace(r, owner_loan_ratio=None) for r in LIMITED.rows))
    left = [dc.replace(f, owner_interest_keur=f.owner_interest_keur - (y.above_ratio_keur / (5 / 8 if f.owner_rate_pct == 8 and y.rules_from == 2000 else 1)))
            for f, y in zip(mine, result.years)]
    assert oracle(left, without_ratio) == pytest.approx({y.year: y.tax_keur for y in result.years}, abs=1e-6)
    # interest in the bridge is all the interest the loans were charged after the first day of operation
    debt = model.senior_debt
    assert sum(y.bank_interest_keur for y in result.years) == pytest.approx(sum(debt.senior_interest_keur), rel=1e-6)
    # depreciation in full: the rest is deducted in the last year
    from financial_engine.tax_rules import _items
    assert sum(y.depreciation_keur for y in result.years) == pytest.approx(sum(a for _, a in _items(run.project_inputs)))
    assert run.financial_statements_result.status.value.lower() == "ok"
    # the loan uses the lender's own tax by the same rules at the cover the user asked for
    sizing, target = model.debt_sizing, run.project_inputs.financing.target_dscr
    due = dict(zip(debt.period_indices, debt.senior_debt_service_keur))
    for index, cash, cover in zip(sizing.period_indices, sizing.bank_cfads_keur, sizing.bank_sizing_dscr):
        if cover is not None and due.get(index):
            assert cash / due[index] == pytest.approx(cover) and cover >= target - 1e-6


def test_faster_write_off_and_leaving_the_rest(monkeypatch):
    classes = (("solar_panels", 10.0), ("civil_grid", 5.0), ("soft_costs", 20.0), ("wind_turbines", 5.0), ("bess_pe", 5.0), ("financial_costs", 5.0))
    ended = _run("solar", TaxRules((row(),), classes), monkeypatch).g2c_result
    left = _run("solar", TaxRules((row(),), classes, "leave"), monkeypatch).g2c_result
    rest = ended.tax_rules.not_written_off_keur
    assert rest == pytest.approx(left.tax_rules.not_written_off_keur) and rest >= 0.0
    assert ended.tax_rules.years[-1].depreciation_keur - left.tax_rules.years[-1].depreciation_keur == pytest.approx(rest)


def test_closed_and_other_methods_are_refused_by_name(monkeypatch):
    from finco_core.inputs.payment_days import PaymentDays
    project = dc.replace(pf.create_generic_solar_reference(), tax_rules=LIMITED)
    with pytest.raises(pfa.CleanProductionRunUnavailable, match="not available now"):
        pfa.run_clean_production(project, project_type="solar")
    monkeypatch.setattr(methods, "PAYMENT_DAYS_ACTIVATION_ENABLED", True)
    with pytest.raises(pfa.CleanProductionRunUnavailable, match="days of collection and payment"):
        _run("solar", LIMITED, monkeypatch, payment_days=PaymentDays(30, 30))
    from finco_core.inputs._models import ShlInterestDeductibilityMode
    base = pf.create_generic_solar_reference()
    with pytest.raises(pfa.CleanProductionRunUnavailable, match="a share of the owners' loan interest"):
        _run("solar", LIMITED, monkeypatch, tax=dc.replace(base.tax, shl_interest_deductibility=ShlInterestDeductibilityMode.FULLY_NON_DEDUCTIBLE))
