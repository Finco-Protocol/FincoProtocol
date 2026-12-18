"""Q-F-02 year-end close: the COD-year CIT is paid in the operating period that contains the tax year end (OD-2 (a)).

A financial close on 31 December with a 12-month construction puts COD on 31 December: the COD tax year has one
operating day. Under the TAX_YEAR_LAST_PERIOD convention the payment period is the latest period whose last day falls
in the tax year; for that tax year this is the LAST CONSTRUCTION period (its last day is 30 December), while the year
itself ends inside the first operating period (31 December, whose last day is in the next year). Paying there settled
operating-year CIT before the operating earnings or any cash existed, and nothing funds it (construction sources ==
uses), so every later balance sheet column was off by exactly that liability (former strict xfail Q-F-02).

Owner decision OD-2 (a), narrowly approved: when the selected period is a construction period while operating periods
contribute to the same tax year, the payment belongs to the latest operating period of the year (the one containing
31 December). A tax year with no operating fragment keeps its construction payment period (genuine construction-period
tax is never postponed). No statutory due-date change, no extra funding, no plug, no tolerance change.

Dates are half-open [start, end); a period's last day is end - 1 day.
"""
from __future__ import annotations

import dataclasses
from datetime import date, timedelta
from decimal import Decimal
from types import SimpleNamespace

import pytest

import quarterly_acceptance_support as Q
import rc7c_frequency_reconciliation as recon
from finco_core.inputs._models import OpeningTaxLossVintageParams
from financial_engine.tax.engine import _payment_period_for_year_lean
from financial_engine.tax.tax_year import _payment_period_for_year, _split_period
from test_quarterly_acceptance_statements import YEAR_END_FC_IDS
from test_rc7b_quarterly_funding_statements import canonical_run

TOL = Decimal("0.000001")


def _d(v):
    return Decimal(str(v))


def _assert_cash_cit_total(paid, liability):
    assert abs(paid - liability) <= TOL, (paid, liability)


def test_cash_cit_total_reconciliation_rejects_both_directions():
    _assert_cash_cit_total(Decimal("100.0000005"), Decimal("100"))
    for paid in (Decimal("99"), Decimal("101")):
        with pytest.raises(AssertionError):
            _assert_cash_cit_total(paid, Decimal("100"))


def _assert_dated_payment_and_balance(result, expect_payment: bool):
    """Independent dated checks on a run: where the COD-year CIT is paid, payable roll, cash, every balance check."""
    fs = result.financial_statements_result
    fin = result.g2c_result.financing_result
    model = fin.project_model_result
    tax = model.tax_and_cfads
    periods = list(model.periods)
    pos = {p.period_index: k for k, p in enumerate(periods)}
    construction = [p for p in periods if p.is_construction]
    operating = [p for p in periods if not p.is_construction]
    cod = operating[0].period_start
    annual = {a.tax_year: a for a in tax.annual_results}
    cash_tax = {p.period_index: _d(tax.corporate_tax_cash_keur[pos[p.period_index]]) for p in periods}
    # No cash tax at all before COD in these fixtures (no construction-period taxable income exists).
    assert all(cash_tax[p.period_index] == 0 for p in construction), [cash_tax[p.period_index] for p in construction]
    liability = _d(annual[cod.year].current_tax_liability_keur) if cod.year in annual else Decimal(0)
    # Independent date rule (TAX_YEAR_LAST_PERIOD, OD-2 (a)): the latest OPERATING period whose last day falls in the COD
    # tax year; if none ends in it (one-day COD year), the operating period containing 31 December of that year.
    ending = [p for p in operating if (p.period_end - timedelta(days=1)).year == cod.year]
    year_end = date(cod.year, 12, 31)
    holder = ending[-1] if ending else next(p for p in operating if p.period_start <= year_end < p.period_end)
    if expect_payment:
        assert liability > 0
        # Paid exactly once, in the operating period containing the tax year end (TAX_YEAR_LAST_PERIOD, no lag here);
        # no other tax year ends inside that period in these fixtures. Independent of the selector: dates only.
        assert abs(cash_tax[holder.period_index] - liability) <= TOL, (cash_tax[holder.period_index], liability)
        _assert_cash_cit_total(sum(cash_tax.values()), sum(_d(a.current_tax_liability_keur) for a in annual.values()))
    # Payable roll: change in net CIT payable == accrual - cash tax, on every column (settles once, never twice).
    bs = sorted(fs.balance_sheet_periods, key=lambda b: b.period_index)
    IS = {p.period_index: p for p in fs.income_statement_periods}
    for earlier, later in zip(bs, bs[1:]):
        if earlier.net_cit_payable_keur is None or later.net_cit_payable_keur is None:
            continue
        change = _d(later.net_cit_payable_keur) - _d(earlier.net_cit_payable_keur)
        assert abs(change - (_d(IS[later.period_index].cit_accrual_keur or 0.0) - cash_tax[later.period_index])) <= TOL
    # Every balance check that exists balances; nothing unposted is silently dropped.
    checks = [b.balance_check_keur for b in fs.balance_sheet_periods]
    assert all(c is not None for c in checks), "every column must be evaluated"
    assert max(abs(_d(c)) for c in checks) <= TOL, max(abs(_d(c)) for c in checks)
    # Construction is still funded exactly by its sources (no extra funding introduced).
    assert abs(_d(fin.construction_funding.total_audit_residual_keur)) <= TOL
    return cod, liability, holder


@pytest.mark.parametrize("frequency", ["S", "Q"])
@pytest.mark.parametrize("sid", YEAR_END_FC_IDS[:1])
def test_year_end_close_pays_cod_year_cit_in_the_operating_period_containing_31_december(sid, frequency):
    pi, result = Q.run(Q.scenario(sid), frequency)
    cod, liability, holder = _assert_dated_payment_and_balance(result, expect_payment=True)
    assert (cod.month, cod.day) == (12, 31) and holder.period_start == cod            # the first operating period
    assert abs(liability - Decimal("0.788166720868")) <= Decimal("0.000001")        # the former Q-F-02 amount


def _boundary(kind, cod, frequency, cit_zero=False, opening_loss=None):
    pi = recon.project(recon.Case(kind, cod, ppa=0.0), frequency, Q.V2 if frequency == "Q" else None)
    if cit_zero:
        pi = dataclasses.replace(pi, tax=dataclasses.replace(pi.tax, corporate_rate=0.0, corporate_rate_override=None))
    if opening_loss is not None:
        vintage = OpeningTaxLossVintageParams(origin_tax_year=pi.info.financial_close.year - 1,
                                              opening_amount_keur=opening_loss, source_label="synthetic")
        pi = dataclasses.replace(pi, tax=dataclasses.replace(pi.tax, opening_tax_loss_vintages=(vintage,)))
    return canonical_run(pi, source_id="q_f_02_boundary")


@pytest.mark.parametrize("kind,cod,frequency,expect", [
    ("solar", date(2031, 12, 31), "S", True), ("solar", date(2031, 12, 31), "Q", True),
    ("wind", date(2031, 12, 31), "S", True),
    ("solar", date(2031, 12, 30), "S", True),             # S rolls a 30 Dec COD to 31 Dec (released roll window)
    ("solar", date(2032, 12, 31), "Q", True),             # leap year
    ("solar", date(2032, 1, 1), "S", True), ("solar", date(2032, 1, 2), "Q", True),
    ("solar", date(2031, 7, 1), "S", True),               # mid-year COD
])
def test_boundary_matrix_balances_and_pays_in_the_year_end_operating_period(kind, cod, frequency, expect):
    _assert_dated_payment_and_balance(_boundary(kind, cod, frequency), expect_payment=expect)


def test_zero_cit_and_absorbing_opening_loss_have_nothing_to_pay():
    for result in (_boundary("solar", date(2031, 12, 31), "S", cit_zero=True),
                   _boundary("solar", date(2031, 12, 31), "Q", opening_loss=1000.0)):
        cod, liability, _ = _assert_dated_payment_and_balance(result, expect_payment=False)
        assert liability == 0


def test_partial_opening_loss_pays_the_reduced_liability_in_the_year_end_operating_period():
    cod, liability, holder = _assert_dated_payment_and_balance(
        _boundary("solar", date(2031, 12, 31), "S", opening_loss=2.0), expect_payment=True)
    full = _assert_dated_payment_and_balance(_boundary("solar", date(2031, 12, 31), "S"), expect_payment=True)[1]
    assert Decimal("0.5") < liability < full                                       # 25 % x (taxable - 2.0) < unrelieved


def test_quarterly_still_refuses_a_cod_inside_the_released_roll_window():
    with pytest.raises(ValueError, match="QUARTERLY_COD_ROLL_WINDOW_PENDING_D01"):
        _boundary("solar", date(2031, 12, 30), "Q")


# ── Selector unit controls (synthetic period axes; both twins) ─────────────────────────────────────────────────
def _axis(spec):
    """spec: [(start, end_exclusive, is_construction)] -> period objects keyed by index."""
    return {i: SimpleNamespace(period_index=i, period_start=s, period_end=e, is_construction=c)
            for i, (s, e, c) in enumerate(spec)}


def _both(year, by):
    frags = tuple(f for i, p in by.items() for f in _split_period(i, p.period_start, p.period_end) if f.tax_year == year)
    full = _payment_period_for_year(year, frags, by)
    lean = _payment_period_for_year_lean(year, [(f.source_period_index, f.allocation_fraction) for f in frags],
                                         {i: p.period_end for i, p in by.items()},
                                         {i: p.is_construction for i, p in by.items()})
    assert full == lean, (year, full, lean)
    return full


def test_one_day_cod_year_moves_payment_to_the_operating_period_containing_31_december():
    by = _axis([(date(2030, 12, 31), date(2031, 6, 30), True), (date(2031, 6, 30), date(2031, 12, 31), True),
                (date(2031, 12, 31), date(2032, 6, 30), False), (date(2032, 6, 30), date(2032, 12, 31), False)])
    assert _both(2031, by) == 2
    assert _both(2032, by) == 3                                   # an ordinary year is unchanged


def test_genuine_construction_tax_year_is_never_postponed():
    """A tax year made only of construction periods (e.g. taxable construction-period financing income) keeps its
    construction payment period: the correction only applies when operating periods contribute to the year."""
    by = _axis([(date(2029, 1, 1), date(2029, 7, 1), True), (date(2029, 7, 1), date(2030, 1, 1), True),
                (date(2030, 1, 1), date(2030, 7, 1), True), (date(2030, 7, 1), date(2031, 1, 1), False)])
    assert _both(2029, by) == 1
    assert by[_both(2029, by)].is_construction


def test_year_whose_last_candidate_is_operating_is_unchanged():
    """Mid-year COD: an operating period ends inside the year, so the existing rule already selects it."""
    by = _axis([(date(2030, 7, 1), date(2031, 1, 1), True), (date(2031, 1, 1), date(2031, 7, 1), True),
                (date(2031, 7, 1), date(2032, 1, 1), False), (date(2032, 1, 1), date(2032, 7, 1), False)])
    assert _both(2031, by) == 2


def test_periods_without_a_construction_flag_keep_the_existing_rule():
    by = {i: SimpleNamespace(period_index=i, period_start=s, period_end=e) for i, (s, e) in
          enumerate([(date(2030, 12, 31), date(2031, 12, 31)), (date(2031, 12, 31), date(2032, 6, 30))])}
    frags = tuple(f for i, p in by.items() for f in _split_period(i, p.period_start, p.period_end) if f.tax_year == 2031)
    assert _payment_period_for_year(2031, frags, by) == 0
    assert _payment_period_for_year_lean(2031, [(f.source_period_index, f.allocation_fraction) for f in frags],
                                         {i: p.period_end for i, p in by.items()}) == 0
    # The shape _build_tax_plan produces for unflagged periods: a map of None values.
    assert _payment_period_for_year_lean(2031, [(f.source_period_index, f.allocation_fraction) for f in frags],
                                         {i: p.period_end for i, p in by.items()}, {i: None for i in by}) == 0


def test_operating_period_before_the_selected_construction_period_never_pulls_payment_earlier():
    """Defensive: on a (non-real) axis where an operating period precedes the construction candidate, the payment
    is never moved earlier than the existing rule's choice."""
    by = _axis([(date(2031, 1, 1), date(2031, 7, 1), False), (date(2031, 7, 1), date(2032, 1, 1), True)])
    assert _both(2031, by) == 1


def test_clean_adapter_fixes_the_cash_tax_lag_at_zero():
    """The released clean cash-tax convention is TAX_YEAR_LAST_PERIOD with lag 0, so the corrected base period is the
    payment period; a lag would apply on top of it exactly as for every other year."""
    import inspect
    import financial_engine.adapters.tax_inputs as adapter
    assert "cash_tax_payment_lag_periods=0," in inspect.getsource(adapter)


def test_twins_agree_on_every_generated_axis():
    """Both twins (full tax path and the numeric solver plan) select the same period on many axes."""
    import itertools
    n = 0
    for fc_month, fc_day, months, step, cons_n in itertools.product((1, 6, 7, 12), (1, 30, 31), (6, 12), (3, 6), (1, 2, 3, 4)):
        try:
            start = date(2030, fc_month, fc_day)
        except ValueError:
            continue
        spec, cur = [], start
        for k in range(cons_n + 6):
            m = cur.month - 1 + step
            nxt = date(cur.year + m // 12, m % 12 + 1, 1) if cur.day == 1 else cur + timedelta(days=30 * step + (1 if step == 6 else 0))
            spec.append((cur, nxt, k < cons_n))
            cur = nxt
        by = _axis(spec)
        for year in range(spec[0][0].year, spec[-1][1].year + 1):
            if any(f.tax_year == year for i, p in by.items() for f in _split_period(i, p.period_start, p.period_end)):
                _both(year, by)
                n += 1
    assert n > 100


# ── Shared tax-loss ledger placement (reuses the payment-period rule; presentation only) ─────────────────────
def _annual(year, idx, opening, generated, used, closing):
    return SimpleNamespace(tax_year=year, period_indices=tuple(idx), loss_opening_keur=opening, loss_expired_keur=0.0,
                           loss_used_keur=used, loss_generated_keur=generated, loss_closing_keur=closing)


def test_one_day_cod_year_ledger_row_sits_on_the_operating_period_with_its_payment():
    from financial_engine.tax.loss_ledger_placement import place_annual_loss_ledger
    by = _axis([(date(2030, 12, 31), date(2031, 6, 30), True), (date(2031, 6, 30), date(2031, 12, 31), True),
                (date(2031, 12, 31), date(2032, 6, 30), False), (date(2032, 6, 30), date(2032, 12, 31), False)])
    pl = place_annual_loss_ledger([_annual(2030, (0,), 0, 5, 0, 5), _annual(2031, (0, 1, 2), 5, 7, 0, 12),
                                   _annual(2032, (2, 3), 12, 0, 12, 0)], list(by.values()))
    assert pl.available and {y.tax_year: y.period_index for y in pl.years} == {2030: 0, 2031: 2, 2032: 3}
    assert pl.per_period[1] == (5, 0.0, 5) and pl.per_period[2] == (5, 0, 12) and pl.per_period[3] == (12, 12, 0)


def test_two_tax_years_on_one_period_are_explicitly_unplaceable_never_merged():
    """Annual axis [31 Dec, 31 Dec): the period holding the one-day COD year also ends the next tax year. Both annual
    records stay visible with their stocks; the per-period ledger is unavailable with a named reason (no zeroing)."""
    from financial_engine.tax.loss_ledger_placement import place_annual_loss_ledger
    by = _axis([(date(2030, 12, 31), date(2031, 12, 31), True), (date(2031, 12, 31), date(2032, 12, 31), False),
                (date(2032, 12, 31), date(2033, 12, 31), False)])
    pl = place_annual_loss_ledger([_annual(2031, (0, 1), 0, 4, 0, 4), _annual(2032, (1, 2), 4, 0, 3, 1)],
                                  list(by.values()))
    assert not pl.available and pl.per_period == {} and pl.reason and "2032" in pl.reason
    assert [(y.tax_year, y.opening_keur, y.closing_keur) for y in pl.years] == [(2031, 0, 4), (2032, 4, 1)]


def test_nonzero_lag_applies_on_top_of_the_corrected_base_and_leaves_the_liability_unchanged(monkeypatch):
    """The released clean adapter fixes the lag at 0; with a (test-forced) lag of 1 the COD-year CIT moves to the
    period after the corrected base, exactly as every other year's payment does. Accrual and liability unchanged."""
    import financial_engine.adapters.tax_inputs as tax_inputs
    import app.services.production_financial_authority as authority

    pi = Q.project(Q.scenario(YEAR_END_FC_IDS[0]), "S")
    base = canonical_run(pi, source_id="q_f_02_lag0")
    real = tax_inputs.build_tax_contract_from_project_inputs

    def lag_one(*a, **kw):
        contract = real(*a, **kw)
        return dataclasses.replace(contract, policy=dataclasses.replace(contract.policy, cash_tax_payment_lag_periods=1))

    monkeypatch.setattr(tax_inputs, "build_tax_contract_from_project_inputs", lag_one)
    authority._POLICY_RUN_CACHE.clear()
    try:
        lagged = canonical_run(pi, source_id="q_f_02_lag1")
    finally:
        authority._POLICY_RUN_CACHE.clear()
    out = []
    for result in (base, lagged):
        model = result.g2c_result.financing_result.project_model_result
        tax = model.tax_and_cfads
        periods = list(model.periods)
        cash = dict(zip(tax.period_indices, tax.corporate_tax_cash_keur))
        cod = next(p for p in periods if not p.is_construction)
        annual = {a.tax_year: a for a in tax.annual_results}
        out.append((cod.period_index, _d(annual[cod.period_start.year].current_tax_liability_keur),
                    {p.period_index: _d(cash[p.period_index]) for p in periods},
                    [p.period_index for p in periods if p.is_construction]))
    (cod0, liab0, cash0, cons), (cod1, liab1, cash1, _) = out
    assert cod0 == cod1 and abs(liab0 - liab1) <= TOL and liab0 > 0
    assert all(cash0[i] == 0 and cash1[i] == 0 for i in cons)                  # never paid in construction
    assert abs(cash0[cod0] - liab0) <= TOL                                      # lag 0: the corrected base
    # Lag 1: the COD-year CIT is paid at corrected base + 1 (under S the next tax year's own base is cod0 + 1, so
    # lag 1 moves that one to cod0 + 2 and period cod0 + 1 carries the COD-year CIT alone).
    assert cash1[cod0] == 0 and abs(cash1[cod0 + 1] - liab1) <= TOL
    # Per tax year (lag changes cash timing, so later liabilities move slightly through the existing tax / interest /
    # CFADS fixed point): each year's OWN lag-1 liability is paid exactly at its independently dated base + 1, once.
    model = lagged.g2c_result.financing_result.project_model_result
    periods = list(model.periods)
    ops = [p for p in periods if not p.is_construction]
    expected = {p.period_index: Decimal(0) for p in periods}
    for a in model.tax_and_cfads.annual_results:
        ending = [p for p in ops if (p.period_end - timedelta(days=1)).year == a.tax_year]
        holder = ending[-1] if ending else next(
            (p for p in ops if p.period_start <= date(a.tax_year, 12, 31) < p.period_end), None)
        if holder is not None and holder.period_index + 1 in expected:
            expected[holder.period_index + 1] += _d(a.current_tax_liability_keur)
    assert all(abs(cash1[i] - expected[i]) <= TOL for i in expected), [
        (i, cash1[i], expected[i]) for i in expected if abs(cash1[i] - expected[i]) > TOL]
