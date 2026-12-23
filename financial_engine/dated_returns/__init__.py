"""One set of dates for the three IRRs (``RETURN_DATES_V2``). Off unless a caller passes a :class:`ReturnDatesPolicy`."""
from financial_engine.dated_returns.contracts import (
    MONTHLY_DATES, PERIOD_DATES, RETURN_DATES_METHOD_ID, ConstructionDateRow, DatedMovement, DatedReturnSeries, DatedReturnsResult,
    DatedReturnSummary, ReturnDatesError, ReturnDatesPolicy,
)
from financial_engine.dated_returns.model import with_return_dates

__all__ = ["MONTHLY_DATES", "PERIOD_DATES", "RETURN_DATES_METHOD_ID", "ConstructionDateRow", "DatedMovement", "DatedReturnSeries",
           "DatedReturnsResult", "DatedReturnSummary", "ReturnDatesError", "ReturnDatesPolicy", "with_return_dates"]
