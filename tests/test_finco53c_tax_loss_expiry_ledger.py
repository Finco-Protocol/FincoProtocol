"""FINCO53C D2 - non-vacuous 5-year loss expiry and an independent FIFO vintage ledger (no tax math is changed).

The engine's annual FIFO ledger (``financial_engine.tax.loss_ledger.run_annual_fifo_ledger``) is replayed against an
independent implementation written here from the stated rule: a loss generated in tax year Y is usable in years Y+1..Y+N
(N = ``loss_carryforward_years``), oldest first, and the unused remainder expires at the start of year Y+N+1. The
expiry cases are built so that a loss really expires (asserted > 0), so the test cannot pass vacuously. N is the value the
Storage default project carries (5), read from the factory, not hard-coded.
"""
import pytest

from financial_engine.tax.loss_ledger import run_annual_fifo_ledger


def _oracle(income, years, n):
    pool = []          # [origin_year, amount], oldest first
    rows = []
    for year, ti in zip(years, income):
        expired = sum(a for (o, a) in pool if o + n < year)
        pool = [[o, a] for (o, a) in pool if o + n >= year]
        used = generated = 0.0
        if ti < 0:
            generated = -ti
            after = 0.0
            pool.append([year, generated])
        else:
            remaining = ti
            for v in pool:
                take = min(v[1], remaining)
                v[1] -= take
                remaining -= take
                used += take
            pool = [v for v in pool if v[1] > 1e-12]
            after = remaining
        rows.append(dict(expired=expired, used=used, generated=generated, after=after, closing=sum(a for _, a in pool)))
    return rows


def _storage_years():
    from app.project_factories import create_default_bess_project
    tax = create_default_bess_project().tax
    assert tax.loss_carryforward_cap == 1.0
    return tax.loss_carryforward_years


CASES = {
    "expires_after_window": [-100.0, 10.0, 10.0, 10.0, 10.0, 10.0, 50.0, 50.0],
    "two_vintages_fifo": [-60.0, -40.0, 20.0, 0.0, 0.0, 0.0, 0.0, 70.0, 70.0],
    "fully_used_no_expiry": [-30.0, 40.0, 40.0],
    "loss_after_profit": [50.0, -80.0, 0.0, 0.0, 0.0, 0.0, 0.0, 5.0, 100.0],
}


@pytest.mark.parametrize("case", sorted(CASES))
def test_engine_fifo_ledger_matches_independent_vintage_ledger(case):
    n = _storage_years()
    assert n == 5
    income = tuple(CASES[case])
    years = tuple(2030 + i for i in range(len(income)))
    engine = run_annual_fifo_ledger(income, years, (), n)
    oracle = _oracle(income, years, n)
    assert len(engine) == len(oracle)
    for e, o in zip(engine, oracle):
        assert e.loss_expired_keur == pytest.approx(o["expired"], abs=1e-9)
        assert e.loss_used_keur == pytest.approx(o["used"], abs=1e-9)
        assert e.loss_generated_keur == pytest.approx(o["generated"], abs=1e-9)
        assert e.taxable_income_after_lcf_keur == pytest.approx(o["after"], abs=1e-9)
        assert e.closing_loss_keur == pytest.approx(o["closing"], abs=1e-9)
        assert e.opening_loss_pre_expiry_keur + e.loss_generated_keur - e.loss_used_keur - e.loss_expired_keur \
            == pytest.approx(e.closing_loss_keur, abs=1e-9)


def test_five_year_expiry_is_exercised_and_changes_taxable_income():
    n = _storage_years()
    income = tuple(CASES["expires_after_window"])
    years = tuple(2030 + i for i in range(len(income)))
    engine = run_annual_fifo_ledger(income, years, (), n)
    # Loss of 100 in 2030 is usable 2031..2035 (5 x 10 used); the remaining 50 expires at the start of 2036.
    assert [round(e.loss_used_keur, 9) for e in engine[1:6]] == [10.0] * 5
    assert engine[6].tax_year == 2036 and engine[6].loss_expired_keur == pytest.approx(50.0)
    assert engine[6].taxable_income_after_lcf_keur == pytest.approx(50.0)     # without expiry this would be 0
    assert sum(e.loss_expired_keur for e in engine) == pytest.approx(50.0)
    # A window one year longer would have absorbed the 2036 profit: the expiry is what makes 2036 taxable.
    longer = run_annual_fifo_ledger(income, years, (), n + 1)
    assert longer[6].taxable_income_after_lcf_keur == pytest.approx(0.0) and longer[6].loss_expired_keur == 0.0
