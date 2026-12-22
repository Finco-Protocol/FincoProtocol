"""Least cash to keep for coming dated payments, and the dated rows after operation.

    K(last) = 0
    K(t)    = max(0, K(t+1) - N(t+1))
    payout(t) <= max(0, cash before payout(t) - K(t))

``N`` is the net cash of a date after running costs, tax, Senior service and the required DSRA movement. Cash already
held back by a failed loan test is part of the cash before payout, so it is never kept twice.
"""
from __future__ import annotations

import math
from collections.abc import Mapping, Sequence
from datetime import date

from financial_engine.terminal_cash.contracts import (
    AfterOperationBalance,
    DatedTaxPayment,
    TerminalCashError,
    TerminalCashPolicy,
    TerminalCashResult,
    TerminalCashRow,
)

TOLERANCE_KEUR = 1e-6


def required_cash(net: Sequence[float]) -> tuple[float, ...]:
    """Least cash that must remain after each date so that no later date is negative."""
    out = [0.0] * len(net)
    keep = 0.0
    for t in range(len(net) - 1, -1, -1):
        if not math.isfinite(net[t]):
            raise TerminalCashError("TERMINAL_CASH_NON_FINITE", f"net cash of row {t} is {net[t]!r}")
        out[t] = keep
        keep = max(0.0, keep - net[t])
    return tuple(out)


def release_after_keeping(available_keur: float, required_keur: float) -> float:
    """Cash that may leave the account. A deficit pays nothing out and stays in the account until later cash covers it."""
    if abs(available_keur) <= 1e-9:      # float residue of an account that is empty
        return available_keur
    return max(0.0, available_keur - required_keur)


def outside_axis_tax_payments(
    periods: tuple,
    tax_policy: object,
    annual_results: Sequence,
    terminal_unpaid_tax_keur: float,
    policy: TerminalCashPolicy,
) -> tuple[DatedTaxPayment, ...]:
    """Tax year, amount and date of every tax payment after the last operating period.

    Works on the annual results both tax paths publish. The amounts must add up to the engine's own
    ``terminal_unpaid_tax_keur``; an amount without a payment date after operation is a typed failure.
    """
    if terminal_unpaid_tax_keur == 0.0:
        return ()
    from financial_engine.policies.tax import CashTaxTiming
    from financial_engine.tax.tax_year import build_tax_year_bases

    if tax_policy.cash_tax_timing not in (CashTaxTiming.TAX_YEAR_LAST_PERIOD, CashTaxTiming.MODEL_YEAR_PAYMENT_PERIOD):
        raise TerminalCashError("TERMINAL_CASH_TAX_TIMING_UNSUPPORTED", str(tax_policy.cash_tax_timing))
    last_index = max(p.period_index for p in periods)
    last_day = max(p.period_end for p in periods)
    pay_index = {b.tax_year: b.payment_period_index + tax_policy.cash_tax_payment_lag_periods
                 for b in build_tax_year_bases(periods, {}, {}, tax_policy, {})}
    dates = dict(policy.outside_axis_tax_payment_dates)
    payments = []
    for annual in annual_results:
        amount = float(annual.current_tax_liability_keur)
        if not annual.period_indices or pay_index[annual.tax_year] <= last_index or amount == 0.0:
            continue
        paid_on = dates.get(annual.tax_year)
        if paid_on is None:
            raise TerminalCashError(
                "TERMINAL_CASH_PAYMENT_DATE_MISSING",
                f"tax of {annual.tax_year} ({amount:.2f} kEUR) is paid after operation but has no payment date")
        if paid_on <= last_day:
            raise TerminalCashError(
                "TERMINAL_CASH_PAYMENT_DATE_INVALID",
                f"tax of {annual.tax_year} is dated {paid_on}, not after the last day of operation {last_day}")
        payments.append(DatedTaxPayment(annual.tax_year, amount, paid_on))
    if abs(sum(p.amount_keur for p in payments) - terminal_unpaid_tax_keur) > TOLERANCE_KEUR:
        raise TerminalCashError(
            "TERMINAL_CASH_TAX_NOT_RECONCILED",
            f"dated {sum(p.amount_keur for p in payments)!r} against unpaid {terminal_unpaid_tax_keur!r}")
    return tuple(sorted(payments, key=lambda p: (p.payment_date, p.tax_year)))


def net_after_operation(payments: Sequence[DatedTaxPayment]) -> tuple[tuple[date, float], ...]:
    """One net amount per payment date, in date order."""
    by_date: dict[date, float] = {}
    for p in payments:
        by_date[p.payment_date] = by_date.get(p.payment_date, 0.0) - p.amount_keur
    return tuple(sorted(by_date.items()))


def required_by_period(
    operating_net: Mapping[int, float], payments: Sequence[DatedTaxPayment],
) -> dict[int, float]:
    """``K`` for each operating period; the dates after operation follow the last period."""
    indices = sorted(operating_net)
    later = [amount for _, amount in net_after_operation(payments)]
    keep = required_cash([operating_net[i] for i in indices] + later)
    return dict(zip(indices, keep))


def build_terminal_cash_result(
    *,
    policy: TerminalCashPolicy,
    operating_rows: Sequence,             # waterfall periods (operating), in order
    required: Mapping[int, float],
    payments: Sequence[DatedTaxPayment],
) -> TerminalCashResult:
    """Dated evidence of the converged state, including the rows after operation."""
    rows: list[TerminalCashRow] = []
    for wp in operating_rows:
        available = wp.distribution_account_available_keur
        closing = wp.distribution_account_closing_keur
        need = required[wp.period_index]
        rows.append(TerminalCashRow(
            period_index=wp.period_index,
            cash_date=wp.cashflow_date,
            opening_keur=wp.distribution_account_opening_keur,
            net_before_payout_keur=wp.distribution_account_inflow_keur,
            required_keur=need,
            kept_keur=min(need, max(0.0, closing)),
            released_keur=max(0.0, wp.distribution_account_release_keur),
            payment_keur=max(0.0, -wp.distribution_account_inflow_keur),
            closing_keur=closing,
            shortfall_keur=max(0.0, -available),
        ))
    later = net_after_operation(payments)
    later_need = required_cash([amount for _, amount in later])
    cash = rows[-1].closing_keur if rows else 0.0
    for (day, net), need in zip(later, later_need):
        opening, cash = cash, cash + net
        rows.append(TerminalCashRow(
            period_index=None, cash_date=day, opening_keur=opening, net_before_payout_keur=net, required_keur=need,
            kept_keur=min(need, max(0.0, cash)), released_keur=0.0, payment_keur=-net, closing_keur=cash,
            shortfall_keur=max(0.0, -cash),
        ))
    first = next((r for r in rows if r.shortfall_keur > TOLERANCE_KEUR), None)
    return TerminalCashResult(
        method_id=policy.method_id, rows=tuple(rows), tax_payments_after_operation=tuple(payments),
        first_shortfall_date=first.cash_date if first else None,
        first_shortfall_keur=first.shortfall_keur if first else None,
    )


def after_operation_balances(
    result: TerminalCashResult, *, closing_cash_keur: float, closing_tax_payable_keur: float, closing_balance_check_keur: float,
) -> tuple[AfterOperationBalance, ...]:
    """Balance sheet movement after operation, from the balance sheet of the last operating date.

    Paying the tax lowers cash and tax payable by the same amount; nothing else moves. An unfunded payment leaves
    negative cash, exactly as in the cash rows, so it cannot be read as paid from money that does not exist.
    """
    out = []
    cash, payable = closing_cash_keur, closing_tax_payable_keur
    for row in result.rows_after_operation:
        cash_after, payable_after = cash - row.payment_keur, payable - row.payment_keur
        check = closing_balance_check_keur + (cash_after - closing_cash_keur) - (payable_after - closing_tax_payable_keur)
        cash, payable = cash_after, payable_after
        out.append(AfterOperationBalance(row.cash_date, cash, payable, check))
    return tuple(out)
