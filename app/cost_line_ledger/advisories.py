"""Read-only scope advisories over SAVED cost-line group totals (presentation guidance only).

An advisory never changes, zeroes, rescales, merges or substitutes an amount and is not a Run result. It exists because the generic
Solar/Wind taxonomy lists equipment-like children under C.01 and contract-like children under C.02 / C.05; a user who enters the same
scope in more than one of them double counts it. The percentages are the plain shares of the saved ACTIVE group totals the grid already shows.
"""
from __future__ import annotations

import math
from typing import Any, Iterable, Mapping

SCOPE_GROUPS = ("C.01", "C.02", "C.05")
_NAMES = {"C.01": "Production Units", "C.02": "EPC Contract", "C.05": "Other EPC Costs"}


def capex_scope_advisories(groups: Iterable[Mapping[str, Any]]) -> list[dict[str, Any]]:
    """``groups`` are the projection's group rows (``code``, ``saved_total_keur``, ``counts_toward_sheet_total``)."""
    rows = list(groups)
    total = math.fsum(float(g["saved_total_keur"]) for g in rows if g.get("counts_toward_sheet_total") and g.get("saved_total_keur") is not None)
    by = {g["code"]: float(g["saved_total_keur"]) for g in rows if g.get("code") in SCOPE_GROUPS and g.get("saved_total_keur") is not None}
    positive = [c for c in SCOPE_GROUPS if by.get(c, 0.0) > 0.0]
    if total <= 0.0 or len(positive) < 2 or not ({"C.02", "C.05"} & set(positive)):
        return []
    parts = ", ".join(f"{c} {_NAMES[c]} {100.0 * by[c] / total:.1f}%" for c in positive)
    return [{
        "code": "CAPEX_SCOPE_OVERLAP_POSSIBLE",
        "severity": "info",
        "groups": positive,
        "message": (f"Scope check: {parts} of the saved CAPEX. An EPC contract (C.02) or other EPC costs (C.05) may already include equipment "
                    "supplied under Production Units (C.01). Confirm the contract scopes so nothing is counted twice. FINCO has not changed, "
                    "merged or rescaled any amount."),
    }]
