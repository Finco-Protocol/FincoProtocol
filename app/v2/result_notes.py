"""Plain facts for the Results page, read from the statements a Run stored. Nothing is calculated again and nothing is changed."""
from __future__ import annotations

from datetime import date
from typing import Any, Mapping


def _periods(statements: Mapping[str, Any], section: str) -> list[Mapping[str, Any]]:
    block = statements.get(section)
    rows = block.get("periods") if isinstance(block, Mapping) else None
    return [row for row in rows or () if isinstance(row, Mapping)]


def _number(value: Any) -> float | None:
    return float(value) if isinstance(value, (int, float)) and not isinstance(value, bool) else None


def dividends_with_negative_retained_earnings(statements: Mapping[str, Any]) -> dict[str, Any] | None:
    """The first period that pays a dividend and closes with negative retained earnings. ``None`` also when the Run has no such rows."""
    hits = []
    for row in _periods(statements, "pnl"):
        paid, kept = _number(row.get("net_dividends_keur")), _number(row.get("retained_earnings_keur"))
        if paid is not None and kept is not None and paid > 0 and kept < 0:
            hits.append({"date": row.get("date"), "retained_earnings_keur": kept, "dividends_keur": paid})
    return {**hits[0], "periods": len(hits)} if hits else None


def building_cost_dates(statements: Mapping[str, Any]) -> dict[str, Any] | None:
    """On how many dates the Run knows the building costs, and whether they follow a monthly plan."""
    dated = statements.get("return_dates")
    if isinstance(dated, Mapping):
        count = len(dated.get("construction") or [])
        return {"count": count, "monthly": dated.get("construction_dates") == "MONTHLY"} if count else None
    rows = [row for row in _periods(statements, "construction_bridge") if _number(row.get("hard_capex_uses_keur"))]
    if not rows:
        return None
    try:
        longest = max((date.fromisoformat(row["period_end"]) - date.fromisoformat(row["period_start"])).days for row in rows)
    except (KeyError, TypeError, ValueError):
        return None
    return {"count": len(rows), "monthly": longest <= 31}


def _senior_status(runtime_result: Any) -> str | None:
    """What the Run itself says of the senior loan at the end of its contract; ``None`` when it did not store it."""
    from app.workbook.runtime_projection import thaw_runtime_payload
    found: Any = thaw_runtime_payload(getattr(runtime_result, "sponsor_schedule", None) or {})
    for key in ("summary", "terminal_financial_state", "senior"):
        found = found.get(key) if isinstance(found, Mapping) else None
    return str(found["status"]) if isinstance(found, Mapping) and found.get("status") else None


def senior_repaid_on(statements: Mapping[str, Any], status: str | None) -> str | None:
    """The date of the last senior principal payment, when the Run says the loan is repaid. A small remainder is still a remainder."""
    if status != "REPAID":
        return None
    paid = [row.get("date") for row in _periods(statements, "pf_cash_waterfall") if (_number(row.get("senior_principal_keur")) or 0) > 0]
    return paid[-1] if paid else None


def result_notes(runtime_result: Any) -> dict[str, Any]:
    from app.workbook.runtime_projection import thaw_runtime_payload

    statements = thaw_runtime_payload(getattr(runtime_result, "financial_statements", None) or {}) or {}
    if not isinstance(statements, Mapping):
        statements = {}
    status = _senior_status(runtime_result)
    return {"negative_retained_earnings": dividends_with_negative_retained_earnings(statements),
            "building_cost_dates": building_cost_dates(statements), "senior_repaid_on": senior_repaid_on(statements, status),
            "senior_outstanding": status == "OUTSTANDING_AT_MATURITY"}


__all__ = ["building_cost_dates", "dividends_with_negative_retained_earnings", "result_notes", "senior_repaid_on"]
