#!/usr/bin/env python3
"""Check a sanitized D7 staging witness offline. Never authorize a rollout."""

from __future__ import annotations

import argparse
from datetime import datetime
import json
import re
import sys
from typing import Any

if __package__:
    from .storage_memory_sample import evaluate as memory_evaluate, _unique_pairs
else:
    from storage_memory_sample import evaluate as memory_evaluate, _unique_pairs

SCOPE = "SUBMITTED_STAGING_WITNESS_ONLY_NOT_D7_ROLLOUT_APPROVAL"
SHA = r"[0-9a-f]{40}"
DIGEST = r"[0-9a-f]{64}"
BUSY = "MODEL_EXECUTION_BUSY"
HORIZON_YEARS = 25
MAX_INPUT = 256_000
CHECKS = (
    "same_worker_lane_busy", "refused_run_no_write", "wind_completed", "solar_completed",
    "same_worker_storage_recovered", "recoverable_backup_verified", "rollback_revision_verified",
    "all_workers_rollback_config_match", "storage_history_unchanged",
    "new_storage_create_save_run_refused_no_write", "wind_and_solar_after_rollback",
)
ROOT_KEYS = {
    "source", "authorized_staging", "still_applicable", "candidate_sha", "measured_utc",
    "target_profile_sha256", "staging_profile_sha256", "memory", "execution", "checks",
}
EXEC_KEYS = {
    "mode", "worker_count", "replica_count", "slots_per_worker", "effective_cpu_millicores",
    "timeout_ms", "slowest_storage_ms", "oom_events_delta", "throttled_ms_delta",
    "throttling_within_reviewed_budget", "horizon_years", "simultaneous_storage_workers",
    "concurrent_non_storage_runs", "busy_code", "mixed_peaks",
}


def evaluate(sample: Any, expected_candidate: str) -> dict:
    unknown: list[str] = []
    failed: list[str] = []
    if not isinstance(sample, dict):
        sample = {}
    if set(sample) != ROOT_KEYS:
        unknown.append("witness: incomplete or unexpected fields")
    if not re.fullmatch(SHA, expected_candidate) or sample.get("candidate_sha") != expected_candidate:
        unknown.append("candidate revision is missing or does not match")
    if sample.get("source") != "STAGING_MEASURED" or sample.get("authorized_staging") is not True:
        unknown.append("authorized staging measurements required")
    if sample.get("still_applicable") is not True:
        unknown.append("operator must verify the sample still applies to the change")
    stamps = [sample.get(key) for key in ("target_profile_sha256", "staging_profile_sha256")]
    if not all(isinstance(value, str) and re.fullmatch(DIGEST, value) for value in stamps) or stamps[0] != stamps[1]:
        unknown.append("target and staging resource profiles are not proven equivalent")
    try:
        stamp = sample.get("measured_utc")
        if not isinstance(stamp, str) or datetime.strptime(stamp, "%Y-%m-%dT%H:%M:%SZ").strftime("%Y-%m-%dT%H:%M:%SZ") != stamp:
            raise ValueError()
    except ValueError:
        unknown.append("measurement time must be UTC with second precision")
    relevant = not unknown

    memory = sample.get("memory")
    if not isinstance(memory, dict) or memory.get("candidate_sha") != expected_candidate:
        unknown.append("memory sample was not bound to the reviewed candidate")
        memory = {}
    result = memory_evaluate(memory)
    if result["status"] == "INSUFFICIENT":
        failed.append("at least one memory budget misses reserved headroom")
    if result["issues"]:
        unknown.append("memory budget evidence incomplete; run the memory-only checker for details")

    execution = sample.get("execution")
    if not isinstance(execution, dict):
        execution = {}
    if set(execution) != EXEC_KEYS:
        unknown.append("execution: incomplete or unexpected fields")

    def integer(row: dict, key: str, minimum: int | None = 0) -> int | None:
        value = row.get(key)
        if type(value) is not int or (minimum is not None and value < minimum):
            unknown.append(f"{key}: measured integer required")
            return None
        return value

    workers = integer(execution, "worker_count", 1)
    replicas = integer(execution, "replica_count", 1)
    slots = integer(execution, "slots_per_worker", 1)
    integer(execution, "effective_cpu_millicores", 1)
    timeout = integer(execution, "timeout_ms", 1)
    elapsed = integer(execution, "slowest_storage_ms", 1)
    oom = integer(execution, "oom_events_delta")
    throttle = integer(execution, "throttled_ms_delta")
    storage = integer(execution, "simultaneous_storage_workers", 1)
    overlap = integer(execution, "concurrent_non_storage_runs")
    if execution.get("mode") not in ("process", "thread"):
        unknown.append("observed executor mode required")
    if workers is not None and replicas is not None and replicas > workers:
        unknown.append("replica count exceeds eligible worker count")
    if workers is not None and sum(b["eligible_web_workers"] for b in result["budgets"] if b["kind"] == "host") != workers:
        unknown.append("host budget worker counts do not reconcile to observed workers")
    if execution.get("horizon_years") != HORIZON_YEARS or storage != workers or storage is None:
        unknown.append("one simultaneous 25-year Storage run per eligible worker not witnessed")
    if workers is not None and slots is not None and overlap != workers * (slots - 1):
        unknown.append("the mixed peak did not exercise the remaining shared executor slots")
    if timeout is not None and elapsed is not None and elapsed >= timeout:
        failed.append("measured Storage duration reaches or exceeds executor timeout")
    if oom:
        failed.append("OOM event observed under staging load")
    if throttle:
        if execution.get("throttling_within_reviewed_budget") is False:
            failed.append("CPU throttling exceeded the reviewed budget")
        elif execution.get("throttling_within_reviewed_budget") is not True:
            unknown.append("measured CPU throttling needs operator assessment")
    if execution.get("busy_code") != BUSY:
        unknown.append("expected typed busy refusal was not documented")

    # Mixed headroom is a directly measured separate check, not an input to the
    # design allowance calculation. Its margins come from that same budget row.
    original_budgets = memory.get("budgets")
    margins = {row.get("label"): row.get("additional_safety_margin_bytes")
               for row in original_budgets if isinstance(row, dict) and isinstance(row.get("label"), str)} if isinstance(original_budgets, list) else {}
    expected_labels = {row["label"] for row in result["budgets"]}
    peaks = execution.get("mixed_peaks")
    if not isinstance(peaks, dict) or set(peaks) != expected_labels or not expected_labels:
        unknown.append("every mapped host and finite cgroup needs a measured mixed peak")
    else:
        for label in sorted(expected_labels):
            headroom = integer(peaks[label], "remaining_bytes", None) if isinstance(peaks[label], dict) and set(peaks[label]) == {"remaining_bytes"} else None
            if headroom is None:
                unknown.append("mixed headroom missing or invalid for a mapped budget")
            elif type(margins.get(label)) is not int or margins[label] < 0:
                unknown.append("mixed headroom cannot be compared to an invalid safety margin")
            elif headroom < margins[label]:
                failed.append("measured mixed-load headroom misses a budget's safety margin")

    checks = sample.get("checks")
    if not isinstance(checks, dict) or set(checks) != set(CHECKS):
        unknown.append("admission, recovery and rollback checks are incomplete")
        checks = {}
    for key in CHECKS:
        if checks.get(key) is False:
            failed.append(f"{key}: failed staging check")
        elif checks.get(key) is not True:
            unknown.append(f"{key}: not witnessed")

    # No positive or negative *target* inference from synthetic or unmatched data.
    status = "STAGING_WITNESS_RECONCILED" if not unknown and not failed else (
        "FAILED_STAGING_WITNESS" if relevant and failed else "UNVERIFIED")
    return {"scope": SCOPE, "status": status, "unknown": unknown, "failed_checks_in_sample": failed}


def _invalid_constant(_: str) -> None:
    raise ValueError("nonfinite JSON value")


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--expected-candidate", required=True, help="full reviewed Git commit SHA")
    args = parser.parse_args()
    try:
        payload = sys.stdin.read(MAX_INPUT + 1)
        if len(payload) > MAX_INPUT:
            raise ValueError("input too large")
        sample = json.loads(payload, object_pairs_hook=_unique_pairs, parse_constant=_invalid_constant)
        result = evaluate(sample, args.expected_candidate)
    except (ValueError, RecursionError):
        result = {"scope": SCOPE, "status": "UNVERIFIED", "unknown": ["invalid, duplicate or oversized JSON"], "failed_checks_in_sample": []}
    print(json.dumps(result, indent=2))
    return {"STAGING_WITNESS_RECONCILED": 0, "FAILED_STAGING_WITNESS": 1, "UNVERIFIED": 2}[result["status"]]


if __name__ == "__main__":
    raise SystemExit(main())
