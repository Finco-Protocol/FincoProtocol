"""Typed contracts of ``RETURN_DATES_V2``. Amounts in kEUR; no app imports."""
from __future__ import annotations

from dataclasses import dataclass
from datetime import date

from financial_engine.project_returns.contracts import DecisionCompleteReturnSummary

RETURN_DATES_METHOD_ID = "RETURN_DATES_V2"

# Money out and money in, per return. The sign convention is the investor's: out is negative.
HARD_CAPEX = "BUILDING_COSTS"
DEVELOPER_COSTS = "DEVELOPER_COSTS"
OPERATING_CASH = "OPERATING_CASH"
PROJECT_TAX = "PROJECT_TAX"
SHARE_CAPITAL = "SHARE_CAPITAL"
SHARE_PREMIUM = "SHARE_PREMIUM"
OTHER_EQUITY = "OTHER_COMMITTED_EQUITY"
ADDITIONAL_EQUITY = "ADDITIONAL_EQUITY"
DIVIDENDS = "DIVIDENDS"
SHL_PAID_IN = "SHAREHOLDER_LOAN_PAID_IN"
SHL_INTEREST = "SHAREHOLDER_LOAN_INTEREST"
SHL_PRINCIPAL = "SHAREHOLDER_LOAN_REPAYMENT"

# How closely the model knows the dates of the building costs.
MONTHLY_DATES = "MONTHLY"
PERIOD_DATES = "CONSTRUCTION_PERIODS"


class ReturnDatesError(ValueError):
    """Typed refusal of the method. ``code`` is stable; the message starts with it."""

    def __init__(self, code: str, detail: str) -> None:
        self.code = code
        super().__init__(f"{code}: {detail}")


@dataclass(frozen=True)
class ReturnDatesPolicy:
    """Explicit request for the method."""

    method_id: str = RETURN_DATES_METHOD_ID

    def __post_init__(self) -> None:
        if self.method_id != RETURN_DATES_METHOD_ID:
            raise ReturnDatesError("RETURN_DATES_METHOD_UNKNOWN", f"unknown method {self.method_id!r}")


@dataclass(frozen=True)
class DatedMovement:
    """One payment of one kind on one date."""

    cashflow_date: date
    kind: str
    amount_keur: float


@dataclass(frozen=True)
class DatedReturnSeries:
    """The dated list behind one IRR. ``net`` adds the movements of each date and is what the IRR is solved from."""

    movements: tuple[DatedMovement, ...]
    net: tuple[tuple[date, float], ...]
    xirr: float | None
    xirr_status: str
    sign_changes: int                      # more than one: the equation can have more than one solution


@dataclass(frozen=True)
class ConstructionDateRow:
    """One construction period: what is paid and what the owners pay in, both on its first day."""

    period_start: date
    period_end: date | None
    building_costs_keur: float
    developer_costs_keur: float
    equity_paid_in_keur: float
    shareholder_loan_paid_in_keur: float


@dataclass(frozen=True)
class DatedReturnsResult:
    method_id: str
    construction_dates: str                # MONTHLY_DATES or PERIOD_DATES
    construction: tuple[ConstructionDateRow, ...]
    project: DatedReturnSeries
    equity: DatedReturnSeries
    sponsor: DatedReturnSeries
    project_xirr_before: float | None      # the same amounts on the dates of the present method
    first_difference: tuple[date, float, float] | None     # first date on which project and equity differ (date, project, equity)


@dataclass(frozen=True, kw_only=True)
class DatedReturnSummary(DecisionCompleteReturnSummary):
    """The return summary of a run made with the method."""

    dated_returns: DatedReturnsResult
