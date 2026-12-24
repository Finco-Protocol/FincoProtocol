"""Days until revenue is collected and operating cost is paid: how a project keeps them and who may use them.

One saved text, ``"45/30"``, holds both numbers. While ``PAYMENT_DAYS_ACTIVATION_ENABLED`` is ``False`` they are neither offered nor
accepted, and a project that carries them is not run. This module calculates no money.
"""
from __future__ import annotations

import re
from typing import Any, Mapping

from finco_core.inputs.payment_days import MAX_DAYS, PaymentDays

FIELD_ID = "project_setup.calendar.payment_days"
SNAPSHOT_KEY = "payment_days"
CLOSED = "PAYMENT_DAYS_CLOSED"
CLOSED_MESSAGE = ("Days until revenue is collected and costs are paid are not available now. "
                  "Set both to 0 on the construction plan, save, and run again.")
_TYPES = frozenset({"solar", "wind", "data center", "ev charging", "generic solar reference", "generic wind reference"})


def available(project_type: Any) -> bool:
    from app.workbook import calculation_methods
    return calculation_methods.PAYMENT_DAYS_ACTIVATION_ENABLED is True and covers(project_type)


def covers(project_type: Any) -> bool:
    return str(project_type or "").strip().lower().replace("_", " ") in _TYPES


def parse(text: Any) -> PaymentDays | None:
    """``None`` for a project that collects and pays in the period itself (nothing saved, or both zero)."""
    value = str(text or "").strip()
    if not value:
        return None
    match = re.fullmatch(r"(\d{1,3})/(\d{1,3})", value)
    if match is None:
        raise ValueError(f"PAYMENT_DAYS_INVALID: enter two whole numbers of days from 0 to {MAX_DAYS}")
    days = PaymentDays(*(int(v) for v in match.groups()))
    return days if days.collect or days.pay else None


def apply(project_inputs: Any, snapshot: Mapping[str, Any], *, project_type: Any) -> Any:
    import dataclasses
    days = parse(snapshot.get(SNAPSHOT_KEY))
    if days is None:
        return project_inputs
    if not covers(project_type):
        raise ValueError("PAYMENT_DAYS_TECHNOLOGY: days until collection and payment are not available for a battery project")
    return dataclasses.replace(project_inputs, payment_days=days)


def choice(snapshot: Mapping[str, Any], *, project_type: Any) -> dict[str, Any] | None:
    """What the construction plan shows; ``None`` while closed for a project that does not carry the days."""
    days = parse(snapshot.get(SNAPSHOT_KEY))
    if not available(project_type) and days is None:
        return None
    return {"available": available(project_type), "collect": days.collect if days else 0, "pay": days.pay if days else 0,
            "max": MAX_DAYS, "field_id": FIELD_ID, "saved": str(snapshot.get(SNAPSHOT_KEY) or "")}


__all__ = ["CLOSED", "CLOSED_MESSAGE", "FIELD_ID", "SNAPSHOT_KEY", "apply", "available", "choice", "covers", "parse"]
