"""Cash kept for later payments and one set of dates for the three returns: a choice of each project.

Both parts are chosen together. The first (``TERMINAL_CASH_V1``) keeps cash for tax and costs that are paid later; it applies to Solar and
Wind. The second (``RETURN_DATES_V2``) puts the project, equity and sponsor IRR on the same payment dates; it applies to every technology.
A project that did not choose them is calculated as before. While a switch is ``False`` the choice is neither offered nor accepted, and
a project that carries it is not run. This module calculates no money.
"""
from __future__ import annotations

from typing import Any, Mapping

FIELD_ID = "project_setup.calendar.return_method"
SNAPSHOT_KEY = "return_method"
VALUE = "KEPT_CASH_AND_PAYMENT_DATES_V1"
#: What the calculation of a technology without kept cash carries: the choice is one, its first part does not apply there.
DATES_ONLY = "PAYMENT_DATES_V1"
CLOSED = "RETURN_METHOD_CLOSED"
CLOSED_MESSAGE = ("Cash kept for later payments and payment dates for the returns are not available now. "
                  "Choose the earlier method on the construction plan, save, and run again.")
UNKNOWN = "RETURN_METHOD_UNKNOWN"
UNKNOWN_MESSAGE = ("The project names a method for its returns that this version does not know, or one that does not belong to its technology. "
                   "It was not calculated with another method. Choose the method on the construction plan, save, and run again.")
_TYPES = frozenset({"solar", "wind", "data center", "ev charging", "storage", "generic solar reference", "generic wind reference"})


def _type(project_type: Any) -> str:
    return str(project_type or "").strip().lower().replace("_", " ")


def released() -> bool:
    from app.workbook import calculation_methods
    return calculation_methods.TERMINAL_CASH_ACTIVATION_ENABLED is True and calculation_methods.DATED_RETURNS_ACTIVATION_ENABLED is True


def available(project_type: Any) -> bool:
    return released() and _type(project_type) in _TYPES


def parse(text: Any) -> str | None:
    value = str(text or "").strip()
    if value not in ("", VALUE):
        raise ValueError("RETURN_METHOD_INVALID: this method for the returns is not known")
    return value or None


def chosen_in(snapshot: Mapping[str, Any]) -> bool:
    return parse(snapshot.get(SNAPSHOT_KEY)) is not None


def chosen_by(project_inputs: Any) -> bool:
    return project_inputs.return_method in (VALUE, DATES_ONLY)


def known(project_inputs: Any, project_type: Any) -> bool:
    """No choice, or exactly a method of this version. The dates alone are never the choice of a project that also keeps cash."""
    from app.workbook.calculation_methods import covers_kept_cash
    method = project_inputs.return_method
    return method is None or method == VALUE or (method == DATES_ONLY and not covers_kept_cash(project_type))


def keeps_cash(project_inputs: Any, project_type: Any) -> bool:
    """Whether this calculation keeps cash. The inputs say it, so an export or report that does not name the technology gets the same."""
    from app.workbook.calculation_methods import covers_kept_cash
    return project_inputs.return_method == VALUE and (not str(project_type or "").strip() or covers_kept_cash(project_type))


def apply(project_inputs: Any, snapshot: Mapping[str, Any], *, project_type: Any) -> Any:
    import dataclasses

    from app.workbook.calculation_methods import covers_kept_cash
    method = parse(snapshot.get(SNAPSHOT_KEY))
    if method is None:
        return project_inputs
    return dataclasses.replace(project_inputs, return_method=method if covers_kept_cash(project_type) else DATES_ONLY)


def choice(snapshot: Mapping[str, Any], *, project_type: Any) -> dict[str, Any] | None:
    """What the construction plan shows; ``None`` while closed for a project that does not carry the choice."""
    used = chosen_in(snapshot)
    if not available(project_type) and not used:
        return None
    from app.workbook.calculation_methods import covers_kept_cash
    return {"available": available(project_type), "used": used, "keeps_cash": covers_kept_cash(project_type), "field_id": FIELD_ID, "value": VALUE,
            "saved": str(snapshot.get(SNAPSHOT_KEY) or "")}


__all__ = ["CLOSED", "CLOSED_MESSAGE", "UNKNOWN", "UNKNOWN_MESSAGE", "FIELD_ID", "SNAPSHOT_KEY", "VALUE", "DATES_ONLY", "apply", "available", "choice", "chosen_by", "chosen_in", "keeps_cash", "known", "parse", "released"]
