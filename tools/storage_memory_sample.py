#!/usr/bin/env python3
"""Check an operator's sanitized Storage memory sample, not the D7 rollout gate."""

from __future__ import annotations

import json
import re
import sys
from typing import Any

# Decimal GB, aligned with the released Storage envelope in app/workbook/bess_config.py.
REQUIRED_BYTES_PER_WORKER = 1_610_000_000
_SCOPE = "MEMORY_SAMPLE_ONLY_NOT_D7_ROLLOUT_APPROVAL"


def _integer(row: dict, key: str, *, minimum: int = 0) -> int:
    value = row.get(key)
    if type(value) is not int or value < minimum:
        raise ValueError(f"{key} must be an integer >= {minimum}")
    return value


def evaluate(sample: Any) -> dict:
    """Compare baseline headroom minus additional non-Storage usage and margin."""
    issues: list[str] = []
    results: list[dict] = []
    if not isinstance(sample, dict):
        return {"scope": _SCOPE, "status": "UNVERIFIED", "issues": ["expected a JSON object"], "budgets": []}

    if not isinstance(sample.get("candidate_sha"), str) or not re.fullmatch(r"[a-f0-9]{40}", sample["candidate_sha"]):
        issues.append("candidate_sha must be a full Git SHA")
    if sample.get("all_shared_budgets_accounted_for") is not True:
        issues.append("inventory each host and any finite cgroup limits/ancestors")
    budgets = sample.get("budgets")
    if not isinstance(budgets, list) or not budgets:
        issues.append("provide at least one measured budget")
        budgets = []

    labels: set[str] = set()
    for i, row in enumerate(budgets, start=1):
        try:
            if not isinstance(row, dict):
                raise ValueError("budget must be an object")
            label = row.get("label")
            if not isinstance(label, str) or not re.fullmatch(r"budget-[a-z0-9-]{1,24}", label):
                raise ValueError("use an opaque budget-* label")
            if label in labels:
                raise ValueError("budget labels must be unique")
            labels.add(label)
            workers = _integer(row, "eligible_web_workers", minimum=1)
            overlap = _integer(row, "incremental_non_storage_peak_bytes")
            margin = _integer(row, "additional_safety_margin_bytes")
            if row.get("overlap_measured") is not True:
                raise ValueError("non-Storage overlap is unverified")
            kind = row.get("kind")
            if kind == "host":
                baseline = _integer(row, "baseline_mem_available_bytes")
            elif kind == "cgroup":
                baseline = _integer(row, "effective_limit_bytes", minimum=1) - _integer(row, "baseline_current_bytes")
            else:
                raise ValueError("kind must be host or cgroup")
            remainder = baseline - overlap - margin
            needed = REQUIRED_BYTES_PER_WORKER * workers
            results.append({
                "label": label,
                "kind": kind,
                "eligible_web_workers": workers,
                "baseline_headroom_bytes": baseline,
                "remaining_bytes": remainder,
                "required_bytes": needed,
                "surplus_or_deficit_bytes": remainder - needed,
            })
        except ValueError as exc:
            issues.append(f"budget {i}: {exc}")

    if not any(row["kind"] == "host" for row in results):
        issues.append("provide a usable host budget as well as applicable cgroups")
    if any(row["surplus_or_deficit_bytes"] < 0 for row in results):
        status = "INSUFFICIENT"
    elif issues:
        status = "UNVERIFIED"
    else:
        status = "SUFFICIENT_IN_SUBMITTED_SAMPLE"
    return {"scope": _SCOPE, "status": status, "issues": issues, "budgets": results}


def _unique_pairs(pairs: list[tuple[str, Any]]) -> dict:
    obj = {}
    for key, value in pairs:
        if key in obj:
            raise ValueError("duplicate key")
        obj[key] = value
    return obj


def main() -> int:
    try:
        sample = json.load(sys.stdin, object_pairs_hook=_unique_pairs)
    except (ValueError, RecursionError):
        print(json.dumps({"scope": _SCOPE, "status": "UNVERIFIED", "issues": ["invalid JSON or duplicate keys"], "budgets": []}))
        return 2
    result = evaluate(sample)
    print(json.dumps(result, indent=2))
    return {"SUFFICIENT_IN_SUBMITTED_SAMPLE": 0, "INSUFFICIENT": 1, "UNVERIFIED": 2}[result["status"]]


if __name__ == "__main__":
    raise SystemExit(main())
