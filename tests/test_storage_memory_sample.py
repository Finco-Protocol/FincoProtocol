"""Offline memory evidence is a sanity check, never the Storage release decision."""

import ast
from decimal import Decimal
import json
from pathlib import Path
import subprocess
import sys

import pytest

from tools.storage_memory_sample import REQUIRED_BYTES_PER_WORKER, evaluate

ROOT = Path(__file__).resolve().parents[1]
SCRIPT = ROOT / "tools/storage_memory_sample.py"
GIB = 1024**3


def _sample():
    return {
        "candidate_sha": "1" * 40,
        "all_shared_budgets_accounted_for": True,
        "budgets": [
            {
                "label": "budget-host",
                "kind": "host",
                "eligible_web_workers": 2,
                "baseline_mem_available_bytes": 4 * GIB,
                "incremental_non_storage_peak_bytes": 512 * 1024**2,
                "additional_safety_margin_bytes": 128 * 1024**2,
                "overlap_measured": True,
            },
            {
                "label": "budget-service",
                "kind": "cgroup",
                "eligible_web_workers": 2,
                "effective_limit_bytes": 6 * GIB,
                "baseline_current_bytes": 2 * GIB,
                "incremental_non_storage_peak_bytes": 512 * 1024**2,
                "additional_safety_margin_bytes": 128 * 1024**2,
                "overlap_measured": True,
            },
        ],
    }


def test_worker_budget_matches_the_live_source_literal():
    source = (ROOT / "app/workbook/bess_config.py").read_text(encoding="utf-8")
    assignments = [node for node in ast.parse(source).body if isinstance(node, ast.Assign)]
    assignment = next(node for node in assignments if any(
        isinstance(target, ast.Name) and target.id == "STORAGE_REQUIRED_HEADROOM_GB_PER_PROCESS"
        for target in node.targets
    ))
    assert REQUIRED_BYTES_PER_WORKER == int(Decimal(str(ast.literal_eval(assignment.value))) * 10**9)


def test_tighter_shared_ancestor_still_fails_when_host_and_service_fit():
    sample = _sample()
    assert evaluate(sample)["status"] == "SUFFICIENT_IN_SUBMITTED_SAMPLE"
    sample["budgets"].append(dict(
        sample["budgets"][1], label="budget-parent", effective_limit_bytes=3 * GIB + 512 * 1024**2,
    ))
    review = evaluate(sample)
    assert review["status"] == "INSUFFICIENT"
    assert review["budgets"][-1]["required_bytes"] == 1_000_000_000
    assert review["budgets"][-1]["surplus_or_deficit_bytes"] < 0
    assert "NOT_D7_ROLLOUT_APPROVAL" in review["scope"]


def test_apparently_sufficient_host_headroom_is_unknown_without_measured_overlap():
    sample = _sample()
    sample["budgets"][0].update(baseline_mem_available_bytes=1200 * 1024**2, overlap_measured=False)
    assert evaluate(sample)["status"] == "UNVERIFIED"
    sample["budgets"][0]["overlap_measured"] = True
    assert evaluate(sample)["status"] == "INSUFFICIENT"


def test_exact_margin_is_sufficient_and_one_byte_less_is_not():
    sample = _sample()
    row = sample["budgets"][0]
    row["baseline_mem_available_bytes"] = (2 * REQUIRED_BYTES_PER_WORKER
        + row["incremental_non_storage_peak_bytes"] + row["additional_safety_margin_bytes"])
    assert evaluate(sample)["budgets"][0]["surplus_or_deficit_bytes"] == 0
    assert evaluate(sample)["status"] == "SUFFICIENT_IN_SUBMITTED_SAMPLE"
    row["baseline_mem_available_bytes"] -= 1
    assert evaluate(sample)["status"] == "INSUFFICIENT"


@pytest.mark.parametrize("mutate", [
    lambda s: s.update(all_shared_budgets_accounted_for=False),
    lambda s: s.update(candidate_sha="1" * 8),
    lambda s: s["budgets"].pop(0),
    lambda s: s["budgets"][0].update(eligible_web_workers=True),
    lambda s: s["budgets"][0].update(eligible_web_workers=0),
    lambda s: s["budgets"][0].update(additional_safety_margin_bytes=-1),
    lambda s: s["budgets"][0].pop("incremental_non_storage_peak_bytes"),
    lambda s: s["budgets"][1].update(effective_limit_bytes="max"),
    lambda s: s["budgets"][1].update(label=s["budgets"][0]["label"]),
])
def test_bad_or_missing_measurements_are_unverified(mutate):
    sample = _sample()
    mutate(sample)
    assert evaluate(sample)["status"] == "UNVERIFIED"


@pytest.mark.parametrize("status, code", [("SUFFICIENT_IN_SUBMITTED_SAMPLE", 0), ("INSUFFICIENT", 1), ("UNVERIFIED", 2)])
def test_operator_cli_returns_machine_readable_outcome(status, code):
    sample = _sample()
    if code == 1:
        sample["budgets"][0]["eligible_web_workers"] = 8
    if code == 2:
        sample["all_shared_budgets_accounted_for"] = False
    result = subprocess.run([sys.executable, str(SCRIPT)], input=json.dumps(sample),
                            capture_output=True, text=True, check=False)
    assert result.returncode == code
    assert json.loads(result.stdout)["status"] == status


def test_duplicate_json_keys_are_rejected_without_echoing_input():
    result = subprocess.run([sys.executable, str(SCRIPT)], input='{"budgets": "private", "budgets": []}',
                            capture_output=True, text=True, check=False)
    assert result.returncode == 2
    assert json.loads(result.stdout)["status"] == "UNVERIFIED"
    assert "private" not in result.stdout
