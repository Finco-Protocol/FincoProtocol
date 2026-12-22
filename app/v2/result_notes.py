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


def senior_repaid_on(statements: Mapping[str, Any]) -> str | None:
    """The date of the last senior principal payment, when nothing is owed at the end."""
    paid = [row.get("date") for row in _periods(statements, "pf_cash_waterfall") if (_number(row.get("senior_principal_keur")) or 0) > 0]
    balances = [_number(row.get("senior_balance_keur")) for row in _periods(statements, "balance_sheet")]
    if not paid or not balances or balances[-1] is None or abs(balances[-1]) > 0.01:
        return None
    return paid[-1]


def result_notes(runtime_result: Any) -> dict[str, Any]:
    from app.workbook.runtime_projection import thaw_runtime_payload

    statements = thaw_runtime_payload(getattr(runtime_result, "financial_statements", None) or {}) or {}
    if not isinstance(statements, Mapping):
        statements = {}
    return {"negative_retained_earnings": dividends_with_negative_retained_earnings(statements),
            "building_cost_dates": building_cost_dates(statements), "senior_repaid_on": senior_repaid_on(statements)}


__all__ = ["building_cost_dates", "dividends_with_negative_retained_earnings", "result_notes", "senior_repaid_on"]
