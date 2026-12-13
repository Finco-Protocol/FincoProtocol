"""Synthetic contract tests for the shared annual tax-loss ledger placement (no engine run).

Independent expectations are written out by hand from dated periods: zero and positive losses, generated / used /
expired FIFO vintages, two loss years with identical amounts, a leap year, a straddling period, partial first and
last tax years, and an unplaceable year (named unavailable, never a zero-filled fallback).
"""
from __future__ import annotations

from datetime import date
from types import SimpleNamespace as NS

from financial_engine.tax.loss_ledger_placement import (
    REASON_NOT_PLACEABLE,
    RULE,
    place_annual_loss_ledger,
)


def _p(i, s, e):
    return NS(period_index=i, period_start=date(*s), period_end=date(*e))


def _y(year, idx, o=0.0, e=0.0, u=0.0, g=0.0):
    return NS(tax_year=year, period_indices=tuple(idx), loss_opening_keur=o, loss_expired_keur=e,
              loss_used_keur=u, loss_generated_keur=g, loss_closing_keur=o - e - u + g)


# Mid-year axis: P1 straddles 2030/2031, P4 holds one day of 2031 (31 Dec) then 2032.
MIDYEAR = [_p(0, (2030, 5, 1), (2030, 11, 1)), _p(1, (2030, 11, 1), (2031, 5, 1)), _p(2, (2031, 5, 1), (2031, 7, 1)),
           _p(3, (2031, 7, 1), (2031, 12, 31)), _p(4, (2031, 12, 31), (2032, 6, 30)), _p(5, (2032, 6, 30), (2032, 12, 31)),
           _p(6, (2032, 12, 31), (2033, 6, 30))]


def test_partial_final_tax_year_and_expected_rows():
    years = [_y(2030, [0, 1]), _y(2031, [1, 2, 3, 4], g=197.0), _y(2032, [4, 5, 6], o=197.0, u=197.0),
             _y(2033, [6])]
    pl = place_annual_loss_ledger(years, MIDYEAR)
    assert pl.available
    assert [(y.tax_year, y.period_index) for y in pl.years] == [(2030, 0), (2031, 3), (2032, 5), (2033, 6)]
    assert pl.per_period == {
        0: (0.0, 0.0, 0.0),
        1: (0.0, 0.0, 0.0), 2: (0.0, 0.0, 0.0), 3: (0.0, 0.0, 197.0),
        4: (197.0, 0.0, 197.0), 5: (197.0, 197.0, 0.0),
        6: (0.0, 0.0, 0.0),
    }


def test_fifo_generated_used_expired_and_identical_amounts_each_shown_once():
    axis = [_p(i, (2030 + i // 2, 1 + 6 * (i % 2), 1), (2030 + (i + 1) // 2, 1 + 6 * ((i + 1) % 2), 1))
            for i in range(8)]                                   # H1/H2 from 2030 to 2033, half-open
    years = [_y(2030, [0, 1], g=50.0), _y(2031, [2, 3], o=50.0, g=50.0),       # identical 50 losses
             _y(2032, [4, 5], o=100.0, e=50.0, u=30.0), _y(2033, [6, 7], o=20.0, u=20.0)]
    pl = place_annual_loss_ledger(years, axis)
    assert [(y.tax_year, y.period_index) for y in pl.years] == [(2030, 1), (2031, 3), (2032, 5), (2033, 7)]
    assert pl.per_period[1] == (0.0, 0.0, 50.0) and pl.per_period[3] == (50.0, 0.0, 100.0)
    assert pl.per_period[4] == (100.0, 0.0, 100.0)               # stock carried before the 2032 expiry/use
    assert pl.per_period[5] == (100.0, 30.0, 20.0)               # opening, used; closing after 50 expired
    assert pl.per_period[7] == (20.0, 20.0, 0.0)
    assert sum(v[1] for v in pl.per_period.values()) == 50.0     # used flow counted once per year


def test_leap_year_and_partial_first_year_follow_the_tax_engine_payment_rule():
    axis = [_p(0, (2027, 9, 1), (2028, 3, 1)), _p(1, (2028, 3, 1), (2028, 9, 1)), _p(2, (2028, 9, 1), (2029, 3, 1))]
    years = [_y(2027, [0]), _y(2028, [0, 1, 2], g=10.0), _y(2029, [2], o=10.0, u=10.0)]
    pl = place_annual_loss_ledger(years, axis)
    # P0's last day is 2028-02-29 (leap) -> it ends in 2028; partial first year 2027 has no period ending inside it
    # -> the tax engine's fallback: the period carrying the largest share of 2027 (P0, 121 of 182 days).
    assert pl.available
    assert [(y.tax_year, y.period_index) for y in pl.years] == [(2027, 0), (2028, 1), (2029, 2)]
    assert pl.per_period == {0: (0.0, 0.0, 0.0), 1: (0.0, 0.0, 10.0), 2: (10.0, 10.0, 0.0)}


def test_two_years_competing_for_one_slot_are_unplaceable_not_overwritten():
    axis = [_p(0, (2030, 1, 1), (2031, 1, 1)), _p(1, (2031, 1, 1), (2032, 1, 1))]
    years = [_y(2030, [0]), _y(2031, [1]), _y(2032, [1], g=5.0)]   # 2032 has no period ending inside it
    pl = place_annual_loss_ledger(years, axis)
    assert pl.unplaceable_years == (2032,) and not pl.available


def test_zero_losses_are_known_zero_not_missing():
    axis = [_p(0, (2030, 1, 1), (2030, 7, 1)), _p(1, (2030, 7, 1), (2031, 1, 1))]
    pl = place_annual_loss_ledger([_y(2030, [0, 1])], axis)
    assert pl.available and pl.per_period == {0: (0.0, 0.0, 0.0), 1: (0.0, 0.0, 0.0)}
