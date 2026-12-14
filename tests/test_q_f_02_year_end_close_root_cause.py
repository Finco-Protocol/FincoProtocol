"""Q-F-02 dated root-cause reconciliation (D-6 final closure, evidence only - no economics change, no tolerance change).

A financial close on 31 December with a 12-month construction puts COD on 31 December: the COD tax year has one operating day. Its
corporate income tax liability is paid, under the tax engine's payment-period rule, in the LAST CONSTRUCTION period. Nothing funds it:
construction funding sources equal construction uses exactly, there is no sponsor contribution, no draw and no unrestricted cash.
So the payment settles the CIT liability without any asset being reduced: from the first operating column onward assets exceed
liabilities + equity by exactly that amount (balance_check = assets - (liabilities + equity) = +liability, constant).

This module proves the identity  imbalance == unfunded pre-COD cash tax == COD-tax-year CIT liability  under both 6/6 and 3/3,
dated to the construction column in which the payment falls. It does NOT remove or relax the strict xfail in
test_quarterly_acceptance_statements.py, which is the ONLY exception record for Q-F-02 (tests/known_defects.txt has no Q-F-02 line
and currently no active entries at all): a fix changes tax payment timing (pinned tax engine),
construction funding (pinned financing authority) or sponsor funding of negative construction CFADS - owner decision. When the defect
is fixed upstream this module fails and must be retired together with that xfail, through the owner-approved retirement process.
"""
from __future__ import annotations

from decimal import Decimal

import pytest

import quarterly_acceptance_support as Q
from test_quarterly_acceptance_statements import YEAR_END_FC_IDS

TOL = Decimal("0.000001")


def _d(v):
    return Decimal(str(v))


@pytest.mark.parametrize("frequency", ["S", "Q"])
@pytest.mark.parametrize("sid", YEAR_END_FC_IDS[:1])
def test_year_end_close_imbalance_is_the_unfunded_pre_cod_cash_tax_of_the_cod_tax_year(sid, frequency):
    pi, result = Q.run(Q.scenario(sid), frequency)
    fs = result.financial_statements_result
    fin = result.g2c_result.financing_result
    model = fin.project_model_result
    tax = model.tax_and_cfads
    periods = list(model.periods)
    construction = [p for p in periods if p.is_construction]
    operating = [p for p in periods if not p.is_construction]
    cod = operating[0].period_start
    assert (cod.month, cod.day) == (12, 31) and construction[-1].period_end == cod

    # 1. The COD tax year holds exactly one operating day and produces a positive CIT liability.
    annual = {a.tax_year: a for a in tax.annual_results}
    liability = _d(annual[cod.year].current_tax_liability_keur)
    assert liability > 0 and _d(annual[cod.year].ebitda_keur) > 0
    assert all(_d(annual[y].current_tax_liability_keur) == 0 for y in annual if y < cod.year)

    # 2. That liability is paid in the last construction column (dated), and nowhere else before COD.
    pos = {p.period_index: k for k, p in enumerate(periods)}
    cash_tax = [_d(v) for v in tax.corporate_tax_cash_keur]
    pre_cod = {p.period_index: cash_tax[pos[p.period_index]] for p in construction}
    paid_idx = [i for i, v in pre_cod.items() if v != 0]
    assert paid_idx == [construction[-1].period_index]
    assert abs(pre_cod[paid_idx[0]] - liability) <= TOL
    assert abs(_d(tax.cfads_keur[pos[paid_idx[0]]]) + liability) <= TOL          # negative construction CFADS

    # 3. Nothing funds it: construction sources == uses, no unrestricted cash at COD.
    cfr = fin.construction_funding
    assert abs(_d(cfr.total_audit_residual_keur)) <= TOL
    assert abs(_d(cfr.total_audit_sources_keur) - _d(cfr.total_audit_uses_keur)) <= TOL
    wp = {w.period_index: w for w in result.g2c_result.waterfall_periods}
    assert _d(wp[paid_idx[0]].unrestricted_cash_closing_keur or 0) == 0

    # 4. The balance sheet imbalance is +that amount, constant over every operating column.
    checks = [_d(b.balance_check_keur) for b in fs.balance_sheet_periods
              if b.period_index in {p.period_index for p in operating} and b.balance_check_keur is not None]
    assert checks and max(checks) - min(checks) <= TOL
    # balance_check = assets - (liabilities + equity): the payment settles the CIT payable (liability down) while no
    # asset is reduced (no cash held, none funded), so assets exceed liabilities + equity by exactly the unfunded tax.
    assert abs(checks[0] - liability) <= TOL, (checks[0], liability)


# ── Boundary matrix (evidence; holds before and after any upstream fix) ─────────────────────────────────────────
import dataclasses  # noqa: E402
from datetime import date  # noqa: E402

import rc7c_frequency_reconciliation as recon  # noqa: E402
from test_rc7b_quarterly_funding_statements import canonical_run  # noqa: E402


def _boundary(kind, cod, frequency, cit_zero=False):
    pi = recon.project(recon.Case(kind, cod, ppa=0.0), frequency, Q.V2 if frequency == "Q" else None)
    if cit_zero:
        pi = dataclasses.replace(pi, tax=dataclasses.replace(pi.tax, corporate_rate=0.0, corporate_rate_override=None))
    result = canonical_run(pi, source_id="q_f_02_boundary")
    model = result.g2c_result.financing_result.project_model_result
    periods = list(model.periods)
    construction = [p for p in periods if p.is_construction]
    operating = [p for p in periods if not p.is_construction]
    pos = {p.period_index: k for k, p in enumerate(periods)}
    pre_cod_tax = sum(_d(model.tax_and_cfads.corporate_tax_cash_keur[pos[p.period_index]]) for p in construction)
    checks = [_d(b.balance_check_keur) for b in result.financial_statements_result.balance_sheet_periods
              if b.balance_check_keur is not None and b.period_index in {p.period_index for p in operating}]
    return operating[0].period_start, pre_cod_tax, checks


@pytest.mark.parametrize("frequency", ["S", "Q"])
def test_cod_on_1_january_has_no_pre_cod_cash_tax_and_balances(frequency):
    """One day later the COD tax year is a full operating year: its CIT is paid in an operating period."""
    cod, pre_cod_tax, checks = _boundary("solar", date(2032, 1, 1), frequency)
    assert cod == date(2032, 1, 1)
    assert pre_cod_tax == 0
    assert checks and max(abs(c) for c in checks) <= TOL


def test_cod_rolled_to_31_december_under_six_month_reproduces_the_imbalance():
    """S rolls a 30 Dec COD to 31 Dec (released six-month roll window): same one-day COD tax year, same identity.
    Q refuses that COD (QUARTERLY_COD_ROLL_WINDOW_PENDING_D01), so there is no Q counterpart."""
    cod, pre_cod_tax, checks = _boundary("solar", date(2031, 12, 30), "S")
    assert (cod.month, cod.day) == (12, 31)
    assert pre_cod_tax > 0 and abs(checks[0] - pre_cod_tax) <= TOL


def test_year_end_close_with_zero_cit_rate_has_no_imbalance():
    """The imbalance is exactly the unfunded pre-COD cash tax: with a 0 % CIT rate it is zero."""
    _, pre_cod_tax, checks = _boundary("solar", date(2031, 12, 31), "S", cit_zero=True)
    assert pre_cod_tax == 0
    assert checks and max(abs(c) for c in checks) <= TOL
