"""Calculation methods that are built but not released.

Each switch is a literal ``False`` until the owner releases the method. While a switch is ``False`` the engine receives
no request for the method, so results, input identity and exports are unchanged. A stored Run keeps the method it was made
with and is never recalculated. This module calculates nothing.
"""
from __future__ import annotations

from collections.abc import Mapping
from typing import Any

TERMINAL_CASH_ACTIVATION_ENABLED = False      # cash kept for coming payments
DATED_RETURNS_ACTIVATION_ENABLED = False      # one set of dates for the three IRRs (not built yet)
BESS_CALENDAR_V2_ACTIVATION_ENABLED = False   # full last day of battery operation (not built yet)

_TERMINAL_CASH_TECHNOLOGIES = frozenset({"solar", "wind", "generic solar reference", "generic wind reference"})


def _covers(project_type: Any) -> bool:
    return isinstance(project_type, str) and project_type.strip().lower() in _TERMINAL_CASH_TECHNOLOGIES


def terminal_cash_policy(project_type: Any):
    """The engine request for a wind or solar Run when the method is released, otherwise ``None``."""
    if not TERMINAL_CASH_ACTIVATION_ENABLED or not _covers(project_type):
        return None
    from financial_engine.terminal_cash import TerminalCashPolicy
    return TerminalCashPolicy()


def identity_methods(scalar_snapshot: Mapping[str, Any]) -> dict[str, str]:
    """Method ids that belong to the input identity of a workbook; empty while every method is the present one."""
    policy = terminal_cash_policy(scalar_snapshot.get("project_type"))
    return {} if policy is None else {"cash_for_coming_payments": policy.method_id}


__all__ = ["TERMINAL_CASH_ACTIVATION_ENABLED", "DATED_RETURNS_ACTIVATION_ENABLED", "BESS_CALENDAR_V2_ACTIVATION_ENABLED",
           "identity_methods", "terminal_cash_policy"]
