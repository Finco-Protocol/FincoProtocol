"""Synthetic local tests only; none of these figures represent a staging host."""
import json
from pathlib import Path
import subprocess
import sys

import pytest

from tools.storage_d7_witness import CHECKS, evaluate

COMMIT = "a" * 40


def sample():
    # Simulated *shape* of an authorized measurement solely for the evaluator's unit tests.
    shared = dict(eligible_web_workers=2, overlap_measured=True,
                  incremental_non_storage_peak_bytes=500_000_000, additional_safety_margin_bytes=150_000_000)
    return {
        "source": "STAGING_MEASURED", "authorized_staging": True, "still_applicable": True,
        "candidate_sha": COMMIT, "measured_utc": "2026-01-09T12:00:00Z",
        "target_profile_sha256": "b" * 64, "staging_profile_sha256": "b" * 64,
        "memory": {"candidate_sha": COMMIT, "all_shared_budgets_accounted_for": True, "budgets": [
            dict(shared, kind="host", label="budget-1", baseline_mem_available_bytes=4_000_000_000),
            dict(shared, kind="cgroup", label="budget-2", baseline_current_bytes=1_000_000_000,
                 effective_limit_bytes=5_000_000_000),
        ]},
        "execution": {
            "mode": "process", "worker_count": 2, "replica_count": 1, "slots_per_worker": 2,
            "effective_cpu_millicores": 2000, "timeout_ms": 180_000, "slowest_storage_ms": 7_000,
            "oom_events_delta": 0, "throttled_ms_delta": 0, "throttling_within_reviewed_budget": None,
            "horizon_years": 25, "simultaneous_storage_workers": 2, "concurrent_non_storage_runs": 2,
            "busy_code": "MODEL_EXECUTION_BUSY",
            "mixed_peaks": {"budget-1": {"remaining_bytes": 320_000_000}, "budget-2": {"remaining_bytes": 200_000_000}},
        },
        "checks": dict.fromkeys(CHECKS, True),
    }


@pytest.mark.parametrize(("section","key","value","expected"), [
    (None, "source", "SYNTHETIC", "UNVERIFIED"),
    (None, "authorized_staging", False, "UNVERIFIED"),
    (None, "still_applicable", None, "UNVERIFIED"),
    (None, "staging_profile_sha256", "d" * 64, "UNVERIFIED"),
    ("execution", "simultaneous_storage_workers", 1, "UNVERIFIED"),
    ("execution", "worker_count", True, "UNVERIFIED"),
    ("execution", "effective_cpu_millicores", 0, "UNVERIFIED"),
    ("execution", "concurrent_non_storage_runs", 1, "UNVERIFIED"),
    ("execution", "oom_events_delta", 1, "FAILED_STAGING_WITNESS"),
    ("execution", "slowest_storage_ms", 180_000, "FAILED_STAGING_WITNESS"),
    ("execution", "throttled_ms_delta", 5, "UNVERIFIED"),
    ("execution", "mixed_peaks", {"budget-1": {"remaining_bytes": 180_000_000}}, "UNVERIFIED"),
    ("checks", "same_worker_storage_recovered", False, "FAILED_STAGING_WITNESS"),
    ("checks", "refused_run_no_write", False, "FAILED_STAGING_WITNESS"),
    ("checks", "all_workers_rollback_config_match", False, "FAILED_STAGING_WITNESS"),
    ("checks", "storage_history_unchanged", None, "UNVERIFIED"),
])
def test_incomplete_or_failed_staging_is_never_reconciled(section, key, value, expected):
    witness = sample()
    (witness if section is None else witness[section])[key] = value
    assert evaluate(witness, COMMIT)["status"] == expected


def test_restrictive_ancestor_or_observed_peak_fails_even_when_other_measurements_are_positive():
    witness = sample()
    witness["memory"]["budgets"][1]["effective_limit_bytes"] -= 150_000_000
    assert evaluate(witness, COMMIT)["status"] == "FAILED_STAGING_WITNESS"
    witness = sample()
    witness["execution"]["mixed_peaks"]["budget-2"]["remaining_bytes"] = 149_999_999
    assert evaluate(witness, COMMIT)["status"] == "FAILED_STAGING_WITNESS"


def test_invalid_duplicate_budget_cannot_crash_comparison_or_claim_readiness():
    witness = sample()
    witness["memory"]["budgets"].append(dict(witness["memory"]["budgets"][0], additional_safety_margin_bytes="invalid"))
    assert evaluate(witness, COMMIT)["status"] == "UNVERIFIED"


@pytest.mark.parametrize(("variant", "code", "status"), [
    ("complete", 0, "STAGING_WITNESS_RECONCILED"),
    ("oom", 1, "FAILED_STAGING_WITNESS"),
    ("different_sha", 2, "UNVERIFIED"),
    ("unknown", 2, "UNVERIFIED"),
    ("duplicate", 2, "UNVERIFIED"),
    ("nonfinite", 2, "UNVERIFIED"),
])
def test_cli_exit_status_and_no_rollout_authority(variant, code, status):
    payload = sample()
    sha = COMMIT
    if variant == "oom":
        payload["execution"]["oom_events_delta"] = 1
    if variant == "different_sha":
        sha = "0" * 40
    if variant == "unknown":
        payload["source"] = "SYNTHETIC"
    raw = {"duplicate": '{"source":"x","source":"y"}', "nonfinite": '{"source":Infinity}'}.get(variant, json.dumps(payload))
    script = Path(__file__).resolve().parents[1] / "tools/storage_d7_witness.py"
    result = subprocess.run([sys.executable, "-B", str(script), "--expected-candidate", sha],
                            input=raw, text=True, capture_output=True, check=False)
    assert result.returncode == code, result.stderr
    body = json.loads(result.stdout)
    assert body["status"] == status
    assert body["scope"] == "SUBMITTED_STAGING_WITNESS_ONLY_NOT_D7_ROLLOUT_APPROVAL"
    assert payload["staging_profile_sha256"] not in result.stdout
