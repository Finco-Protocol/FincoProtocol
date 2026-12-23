"""Typed contracts of the agreed-loan analysis (``AGREED_LOAN_STRESS_V1``). Amounts in kEUR; no app imports.

The loan of one completed Run is taken as signed: amount, dates, principal, interest and maturity stay the same. Only revenue and
operating cost change. What is due and what is paid are always two different numbers.
"""
from __future__ import annotations

import math
from dataclasses import dataclass, field
from datetime import date
from enum import Enum

AGREED_LOAN_METHOD_ID = "AGREED_LOAN_STRESS_V1"


class AgreedLoanError(ValueError):
    """Typed refusal. ``code`` is stable; the message starts with it."""

    def __init__(self, code: str, detail: str) -> None:
        self.code = code
        super().__init__(f"{code}: {detail}")


@dataclass(frozen=True)
class AgreedLoanPolicy:
    """Explicit request for the method, with the assumptions of this version. None of them can be changed by a caller yet."""

    method_id: str = AGREED_LOAN_METHOD_ID
    default_interest_rate: float = 0.0        # no interest is charged on late amounts; an assumption, not a contract term

    def __post_init__(self) -> None:
        if self.method_id != AGREED_LOAN_METHOD_ID:
            raise AgreedLoanError("AGREED_LOAN_METHOD_UNKNOWN", f"unknown method {self.method_id!r}")
        if self.default_interest_rate != 0.0:
            raise AgreedLoanError("AGREED_LOAN_DEFAULT_INTEREST_NOT_SUPPORTED", "late amounts carry no interest in this version")


@dataclass(frozen=True)
class AgreedFacility:
    """Contracted schedule of one loan on the operating axis. ``rank`` 1 is senior; a higher rank is paid later."""

    facility_id: str
    commitment_keur: float
    period_indices: tuple[int, ...]
    interest_due_keur: tuple[float, ...]
    principal_due_keur: tuple[float, ...]
    rank: int = 1

    def __post_init__(self) -> None:
        n = len(self.period_indices)
        if n == 0 or len(self.interest_due_keur) != n or len(self.principal_due_keur) != n:
            raise AgreedLoanError("AGREED_LOAN_SCHEDULE_INCOMPLETE", f"{self.facility_id}: the schedule has missing periods")
        if any(b <= a for a, b in zip(self.period_indices, self.period_indices[1:])):
            raise AgreedLoanError("AGREED_LOAN_SCHEDULE_INCOMPLETE", f"{self.facility_id}: the periods are not in order")
        amounts = (*self.interest_due_keur, *self.principal_due_keur, self.commitment_keur)
        if any(not math.isfinite(a) or a < 0.0 for a in amounts):
            raise AgreedLoanError("AGREED_LOAN_SCHEDULE_INVALID", f"{self.facility_id}: an amount is negative or not a number")
        if type(self.rank) is not int or self.rank < 1:
            raise AgreedLoanError("AGREED_LOAN_SCHEDULE_INVALID", f"{self.facility_id}: rank must be 1 or more")
        if abs(sum(self.principal_due_keur) - self.commitment_keur) > 1e-6:
            raise AgreedLoanError("AGREED_LOAN_SCHEDULE_INCOMPLETE",
                                  f"{self.facility_id}: contracted principal does not add up to the loan amount")


@dataclass(frozen=True)
class CashPeriod:
    """Cash of one operating period after operating cost and tax, before any loan. It may be negative."""

    period_index: int
    period_end: date
    cfads_keur: float
    reserve_target_keur: float = 0.0


@dataclass(frozen=True)
class FacilityPeriod:
    facility_id: str
    rank: int
    interest_due_keur: float
    principal_due_keur: float
    interest_paid_keur: float
    principal_paid_keur: float
    late_interest_paid_keur: float
    late_principal_paid_keur: float
    overdue_interest_keur: float              # still unpaid at the end of the period
    overdue_principal_keur: float
    not_yet_due_principal_keur: float


@dataclass(frozen=True)
class AgreedLoanPeriod:
    period_index: int
    period_end: date
    cfads_keur: float
    due_keur: float                           # contracted for this period, all ranks
    senior_due_keur: float
    paid_current_keur: float
    paid_late_keur: float
    unpaid_this_period_keur: float
    overdue_closing_keur: float
    senior_overdue_closing_keur: float
    dscr: float | None                        # CFADS / senior due; ``None`` when nothing is due
    reserve_opening_keur: float
    reserve_target_keur: float
    reserve_used_for_loan_keur: float
    reserve_top_up_keur: float
    reserve_released_keur: float
    reserve_closing_keur: float
    operating_shortfall_this_period_keur: float
    operating_shortfall_paid_keur: float
    operating_shortfall_closing_keur: float
    held_opening_keur: float                  # cash that may not be paid out yet
    held_closing_keur: float
    payout_block_reasons: tuple[str, ...]
    available_to_owners_keur: float
    facilities: tuple[FacilityPeriod, ...] = field(default_factory=tuple)


class LoanOutcome(str, Enum):
    NO_LOAN = "NO_LOAN"
    PAID_ON_TIME = "PAID_ON_TIME"
    PAID_WITH_RESERVE = "PAID_WITH_RESERVE"               # on time, but the reserve was needed
    LATE_THEN_SETTLED = "LATE_THEN_SETTLED"               # settled no later than the last contracted date
    SETTLED_AFTER_MATURITY = "SETTLED_AFTER_MATURITY"
    UNPAID = "UNPAID"                                     # something is still owed at the end of the project


BLOCK_OVERDUE, BLOCK_OPERATING, BLOCK_RESERVE, BLOCK_COVER = "LOAN_OVERDUE", "OPERATING_SHORTFALL", "RESERVE_BELOW_TARGET", "COVER_BELOW_LIMIT"

__all__ = ["AGREED_LOAN_METHOD_ID", "AgreedFacility", "AgreedLoanError", "AgreedLoanPeriod", "AgreedLoanPolicy", "BLOCK_COVER",
           "BLOCK_OPERATING", "BLOCK_OVERDUE", "BLOCK_RESERVE", "CashPeriod", "FacilityPeriod", "LoanOutcome"]
