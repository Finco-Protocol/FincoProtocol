"""Synthetic projects and an independent cash oracle for the cash-for-coming-payments method."""
from __future__ import annotations

from contextlib import contextmanager
from dataclasses import replace
from datetime import date

from app import project_factories as pf
from financial_engine.financing.generic_product_policy import run_with_generic_financing_policy
from financial_engine.policies.tax import TaxPolicy
from financial_engine.run_scope import engine_run_scope
from financial_engine.shareholder_waterfall import run_project_shareholder_waterfall_model
from financial_engine.terminal_cash import TerminalCashPolicy
from finco_core.engine.date_authority import DATE_AUTHORITY_VERSION
from finco_core.inputs.shl_timing import ShlTimingBasis


def choosing(p):
    """The project with the saved choice "cash kept for later payments, returns on payment dates"."""
    from app.workbook.return_method import VALUE
    return replace(p, return_method=VALUE)


def project(*, cod=date(2032, 7, 14), close=date(2031, 2, 14), months=17, tax=0.25, cost=None, **financing):
    """Generic Wind reference on the dated calendar. ``cost`` = (operating year, kEUR) of one large yearly cost."""
    p = pf.create_generic_wind_reference()
    p = replace(
        p,
        info=replace(p.info, financial_close=close, construction_months=months, cod_date=cod, horizon_years=20,
                     date_authority_version=DATE_AUTHORITY_VERSION),
        tax=replace(p.tax, corporate_rate=tax),
        financing=replace(p.financing, shl_timing_basis=ShlTimingBasis.COD_RELATIVE,
                          shl_principal_eligibility_start_period=None, shl_maturity_period_index=None, **financing),
    )
    if cost is not None:
        p = replace(p, opex=(replace(p.opex[0], annual_overrides=(cost,)),) + p.opex[1:])
    return p


def run(p, policy: TerminalCashPolicy | None = TerminalCashPolicy()):
    methods = {} if policy is None else {"terminal_cash": policy}
    with engine_run_scope():
        return run_with_generic_financing_policy(
            p, lambda applied: run_project_shareholder_waterfall_model(applied, **methods))[0]


@contextmanager
def tax_paid_later(monkeypatch, periods: int):
    """No product input sets a payment lag, so the engine contract is lagged here to reach tax after operation."""
    original = TaxPolicy.__init__

    def lagged(self, *args, **kwargs):
        original(self, *args, **{**kwargs, "cash_tax_payment_lag_periods": periods})
    with monkeypatch.context() as m:
        m.setattr(TaxPolicy, "__init__", lagged)
        yield


def worst_later_total(net, t):
    """Independent of the engine's recursion: the deepest running total of everything after ``t``."""
    total = worst = 0.0
    for amount in net[t + 1:]:
        total += amount
        worst = min(worst, total)
    return -worst


def oracle(rows, locked=()):
    """rows = [(date, net)]. Returns [(payout, closing)] when only the least necessary cash is kept."""
    net, cash, out = [n for _, n in rows], 0.0, []
    for t, (day, amount) in enumerate(rows):
        before = cash + amount
        payout = 0.0 if day in locked else max(0.0, before - worst_later_total(net, t))
        cash = before - payout
        out.append((payout, cash))
    return out


def operating(result):
    return [w for w in result.waterfall_periods if not w.is_construction]
