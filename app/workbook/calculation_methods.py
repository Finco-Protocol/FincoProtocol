"""Calculation methods that are built but not released.

Each switch is a literal ``False`` until the owner releases the method. While a switch is ``False`` the engine receives
no request for the method, so results, input identity and exports are unchanged. A stored Run keeps the method it was made
with and is never recalculated. This module calculates nothing.
"""
from __future__ import annotations

from collections.abc import Mapping
from typing import Any

TERMINAL_CASH_ACTIVATION_ENABLED = False      # cash kept for coming payments
DATED_RETURNS_ACTIVATION_ENABLED = False      # one set of dates for the three IRRs
BESS_CALENDAR_V2_ACTIVATION_ENABLED = False   # full last day of battery operation
BESS_CALENDAR_V2_FOR_NEW_PROJECTS = False     # starting value of a new battery plan; a separate decision, needs the one above
BESS_HOURLY_PLAN_ACTIVATION_ENABLED = False   # a battery plan with its own values for every hour, written by column
FULL_TERM_REPAYMENT_ACTIVATION_ENABLED = False      # a loan limited by gearing is repaid with one cover until its last date
EXACT_DATES_ACTIVATION_ENABLED = False        # operation from the actual start to the contractual end, for every technology
EXACT_DATES_FOR_NEW_PROJECTS = False          # starting value of a new project; a separate decision, needs the one above
NO_SENIOR_LOAN_ACTIVATION_ENABLED = False     # solar and wind paid by the owners alone, with or without a shareholder loan
BANK_PRICES_ACTIVATION_ENABLED = False        # the bank's own market prices size the loan; the expected prices pay it
COVER_BY_INCOME_ACTIVATION_ENABLED = False    # one cover for contract income and another for market income
PAYMENT_DAYS_ACTIVATION_ENABLED = False       # revenue is collected and cost is paid some days later
TAX_RULES_BY_YEAR_ACTIVATION_ENABLED = False   # the user's own tax rules for each year; FINCO confirms no country's rules
TRIAL_BEFORE_SAVE_ACTIVATION_ENABLED = False   # unsaved changes are calculated and compared with the last Run; nothing is stored
AGREED_LOAN_STRESS_ACTIVATION_ENABLED = False # the loan of a saved Run under other prices or costs; an analysis, never part of a Run

_TERMINAL_CASH_TECHNOLOGIES = frozenset({"solar", "wind", "generic solar reference", "generic wind reference"})


def _covers(project_type: Any) -> bool:
    return isinstance(project_type, str) and project_type.strip().lower() in _TERMINAL_CASH_TECHNOLOGIES


def terminal_cash_policy(project_type: Any):
    """The engine request for a wind or solar Run when the method is released, otherwise ``None``."""
    if not TERMINAL_CASH_ACTIVATION_ENABLED or not _covers(project_type):
        return None
    from financial_engine.terminal_cash import TerminalCashPolicy
    return TerminalCashPolicy()


def return_dates_policy():
    """The engine request for one set of IRR dates when the method is released, otherwise ``None``."""
    if not DATED_RETURNS_ACTIVATION_ENABLED:
        return None
    from financial_engine.dated_returns import ReturnDatesPolicy
    return ReturnDatesPolicy()


def full_term_repayment_available(project_type: Any) -> bool:
    """True when a wind or solar project may choose the same cover until the last date of its loan."""
    return bool(FULL_TERM_REPAYMENT_ACTIVATION_ENABLED) and _covers(project_type)


def bank_prices_available(project_type: Any) -> bool:
    """True when a wind or solar project may keep market prices of its own for the bank."""
    return bool(BANK_PRICES_ACTIVATION_ENABLED) and _covers(project_type)


def cover_by_income_available(project_type: Any) -> bool:
    """True when a wind or solar project may enter one cover for contract income and another for market income."""
    return bool(COVER_BY_INCOME_ACTIVATION_ENABLED) and _covers(project_type)


def agreed_loan_stress_available(project_type: Any) -> bool:
    """Whether the agreed-loan analysis is offered for this project. It changes no Run, so it is not part of any identity."""
    return AGREED_LOAN_STRESS_ACTIVATION_ENABLED and _covers(project_type)


def identity_methods(scalar_snapshot: Mapping[str, Any]) -> dict[str, str]:
    """Method ids that belong to the input identity of a workbook; empty while every method is the present one."""
    policy = terminal_cash_policy(scalar_snapshot.get("project_type"))
    methods = {} if policy is None else {"cash_for_coming_payments": policy.method_id}
    dates = return_dates_policy()
    if dates is not None:
        methods["return_dates"] = dates.method_id
    return methods


__all__ = ["TERMINAL_CASH_ACTIVATION_ENABLED", "DATED_RETURNS_ACTIVATION_ENABLED", "BESS_CALENDAR_V2_ACTIVATION_ENABLED", "BESS_HOURLY_PLAN_ACTIVATION_ENABLED",
           "BESS_CALENDAR_V2_FOR_NEW_PROJECTS", "FULL_TERM_REPAYMENT_ACTIVATION_ENABLED", "full_term_repayment_available",
           "EXACT_DATES_ACTIVATION_ENABLED", "EXACT_DATES_FOR_NEW_PROJECTS",
           "BANK_PRICES_ACTIVATION_ENABLED", "bank_prices_available", "COVER_BY_INCOME_ACTIVATION_ENABLED", "cover_by_income_available",
           "PAYMENT_DAYS_ACTIVATION_ENABLED", "TRIAL_BEFORE_SAVE_ACTIVATION_ENABLED", "TAX_RULES_BY_YEAR_ACTIVATION_ENABLED",
           "AGREED_LOAN_STRESS_ACTIVATION_ENABLED", "agreed_loan_stress_available",
           "identity_methods", "return_dates_policy", "terminal_cash_policy"]
