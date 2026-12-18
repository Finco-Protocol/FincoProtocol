"""Decision-use qualification over native Storage's committed Run evidence only.

This is not a funding or posting policy. The balance-sheet and cash checks
retain their own verdicts, and this projection never changes a ledger figure.
"""
from __future__ import annotations

import math
from typing import Any, Mapping, Sequence, TypedDict

from app.run_integrity.contracts import CheckStatus, IntegrityCheck, TOL_KEUR

STORAGE_EQUITY_AUTHORITY = "BESS_NATIVE_ADDITIONAL_EQUITY_V1"
STORAGE_STATEMENT_USE = "storage_statement_use"


class StorageCashPeriod(TypedDict):
    period_index: int
    period_end: str | None
    cash_before_reserves_keur: float | None
    cash_after_reserves_keur: float | None
    deficit_after_reserves_keur: float | None
    signed_distribution_release_keur: float | None
    cash_entering_shareholder_waterfall_keur: float | None
    opening_unrestricted_cash_keur: float | None
    closing_unrestricted_cash_keur: float | None
    closing_distribution_account_keur: float | None
    closing_dsra_keur: float | None
    reported_balance_residual_keur: float | None


def _indexed(rows: Any, key: str) -> dict[int, Mapping[str, Any]]:
    if not isinstance(rows, list):
        return {}
    found = {}
    for row in rows:
        if not isinstance(row, Mapping) or type(row.get(key)) is not int or row[key] in found:
            return {}  # never select an ambiguous source row
        found[row[key]] = row
    return found


def storage_operating_periods(evidence: Mapping[str, Any]) -> dict[int, Mapping[str, Any]]:
    sponsor = evidence.get("sponsor")
    rows = sponsor.get("periods") if isinstance(sponsor, Mapping) else None
    if not isinstance(rows, list) or not all(isinstance(row, Mapping) and type(row.get("is_construction")) is bool for row in rows):
        return {}
    # Sponsor contributions and operating rows use different date roles and can share an index at COD.
    return _indexed([row for row in rows if not row["is_construction"]], "period")


def _num(row: Mapping[str, Any], key: str) -> float | None:
    value = row.get(key)
    if not isinstance(value, (int, float)) or isinstance(value, bool):
        return None
    try:
        return float(value) if math.isfinite(value) else None
    except OverflowError:
        return None


def _periods(evidence: Mapping[str, Any]) -> list[StorageCashPeriod]:
    cash = _indexed(evidence.get("cash"), "period_index")
    balance = _indexed(evidence.get("balance_sheet"), "period_index")
    periods: list[StorageCashPeriod] = []
    for i, op in sorted(storage_operating_periods(evidence).items()):
        row, bs = cash.get(i, {}), balance.get(i, {})
        movement, handoff = row.get("reserve_funding"), row.get("storage_cash_handoff")
        before = _num(row, "cash_after_senior_before_reserves")
        after = _num(movement, "cash_after") if isinstance(movement, Mapping) else None
        # Older Runs without a trace must not be retroactively treated as fully covered or fully unfunded.
        if not isinstance(handoff, Mapping):
            handoff = {}
        released = _num(handoff, "signed_distribution_release_keur")
        closing_cash = _num(bs, "unrestricted_cash")
        closing_da = _num(bs, "distribution_account")
        closing_dsra = _num(bs, "dsra_balance")
        residual = _num(bs, "reported_balance_check")
        if not (any(v is not None and v < -TOL_KEUR for v in (before, after, released, closing_cash, closing_da, closing_dsra))
                or (residual is not None and abs(residual) > TOL_KEUR)):
            continue
        periods.append({
            "period_index": i,
            "period_end": op["date"] if isinstance(op.get("date"), str) else None,
            "cash_before_reserves_keur": before,
            "cash_after_reserves_keur": after,
            "deficit_after_reserves_keur": max(0.0, -after) if after is not None else None,
            "signed_distribution_release_keur": released,
            "cash_entering_shareholder_waterfall_keur": _num(handoff, "cash_entering_shareholder_waterfall_keur"),
            "opening_unrestricted_cash_keur": _num(handoff, "opening_unrestricted_cash_keur"),
            "closing_unrestricted_cash_keur": closing_cash,
            "closing_distribution_account_keur": closing_da,
            "closing_dsra_keur": closing_dsra,
            "reported_balance_residual_keur": residual,
        })
    return periods


def storage_statement_use(evidence: Mapping[str, Any], checks: Sequence[IntegrityCheck]) -> dict | None:
    if evidence.get("accounting_equity_authority") != STORAGE_EQUITY_AUTHORITY:
        return None
    relevant = [c for c in checks if c.check_id in ("EVIDENCE_DIGEST", "BALANCE_SHEET_BALANCES", "NO_UNFUNDED_CASH_DEFICIT")]
    failed = [c for c in relevant if c.status is CheckStatus.FAIL]
    incomplete = [c for c in relevant if c.status is CheckStatus.UNAVAILABLE]
    if not failed and not incomplete:
        return None  # absence of this warning is not lender readiness
    digest_ok = any(c.check_id == "EVIDENCE_DIGEST" and c.status is CheckStatus.PASS for c in relevant)
    return {
        "status": "DIAGNOSTIC_ONLY" if failed else "EVIDENCE_UNAVAILABLE",
        "reason_codes": [c.reason_code for c in (*failed, *incomplete) if c.reason_code],
        "message": (
            "Diagnostic figures only. Do not use this Storage Run for financing or investment decisions. "
            "Review the balance and operating cash evidence in Model checks."
            if failed else
            "Use this Storage Run for diagnosis only. Evidence needed to confirm its balance or operating cash is unavailable."
        ),
        "tolerance_keur": TOL_KEUR,
        "periods": _periods(evidence) if digest_ok else [],
    }
