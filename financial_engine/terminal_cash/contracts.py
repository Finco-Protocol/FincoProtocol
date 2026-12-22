"""Typed contracts of the cash-for-coming-payments method. Amounts in kEUR; no app imports."""
from __future__ import annotations

from dataclasses import dataclass
from datetime import date, datetime

TERMINAL_CASH_METHOD_ID = "TERMINAL_CASH_V1"


class TerminalCashError(ValueError):
    """Typed refusal of the method. ``code`` is stable; the message starts with it."""

    def __init__(self, code: str, detail: str) -> None:
        self.code = code
        super().__init__(f"{code}: {detail}")


@dataclass(frozen=True)
class TerminalCashPolicy:
    """Explicit request for the method.

    ``outside_axis_tax_payment_dates`` gives the payment date of each tax year whose tax falls after the last operating
    period. The engine never guesses such a date: an amount without one is a typed failure.
    """

    method_id: str = TERMINAL_CASH_METHOD_ID
    outside_axis_tax_payment_dates: tuple[tuple[int, date], ...] = ()

    def __post_init__(self) -> None:
        if self.method_id != TERMINAL_CASH_METHOD_ID:
            raise TerminalCashError("TERMINAL_CASH_METHOD_UNKNOWN", f"unknown method {self.method_id!r}")
        seen: set[int] = set()
        for item in self.outside_axis_tax_payment_dates:
            if not (isinstance(item, tuple) and len(item) == 2 and type(item[0]) is int
                    and isinstance(item[1], date) and not isinstance(item[1], datetime)):
                raise TerminalCashError("TERMINAL_CASH_PAYMENT_DATE_INVALID", f"expected (tax year, date), got {item!r}")
            if item[0] in seen:
                raise TerminalCashError("TERMINAL_CASH_PAYMENT_DATE_INVALID", f"tax year {item[0]} has two payment dates")
            seen.add(item[0])


@dataclass(frozen=True)
class DatedTaxPayment:
    """Corporate tax of one tax year that is paid after the last operating period."""

    tax_year: int
    amount_keur: float
    payment_date: date


@dataclass(frozen=True)
class TerminalCashRow:
    """One date of the cash account. ``period_index`` is ``None`` after operation (no revenue, cost or depreciation)."""

    period_index: int | None
    cash_date: date
    opening_keur: float
    net_before_payout_keur: float      # after running costs, tax, Senior and required DSRA movement
    required_keur: float               # least cash that must remain for later dates
    kept_keur: float                   # part of the closing cash held for later dates
    released_keur: float               # cash passed on to shareholder loan service and dividends
    payment_keur: float                # net payment of this date that the account had to meet
    closing_keur: float
    shortfall_keur: float

    @property
    def after_operation(self) -> bool:
        return self.period_index is None


@dataclass(frozen=True)
class TerminalCashResult:
    method_id: str
    rows: tuple[TerminalCashRow, ...]
    tax_payments_after_operation: tuple[DatedTaxPayment, ...]
    first_shortfall_date: date | None
    first_shortfall_keur: float | None

    @property
    def rows_after_operation(self) -> tuple[TerminalCashRow, ...]:
        return tuple(r for r in self.rows if r.after_operation)

    @property
    def funded(self) -> bool:
        return self.first_shortfall_date is None

    @property
    def closing_cash_keur(self) -> float:
        return self.rows[-1].closing_keur if self.rows else 0.0


@dataclass(frozen=True)
class AfterOperationBalance:
    """Balance sheet movement on one date after operation: only cash and tax payable change."""

    balance_date: date
    cash_keur: float
    tax_payable_keur: float
    balance_check_keur: float
