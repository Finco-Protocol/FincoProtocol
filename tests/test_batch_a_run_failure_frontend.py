"""Batch A / PR A — React presentation of allow-listed Run refusals (``frontend/src/app/__tests__/batchARunFailure.test.mjs``).

Runs the real TypeScript sources (``RunFailureNotice.tsx`` classification, ``api.ts`` locator validation) under node. CI test groups
install the frontend toolchain (``npm ci`` in ``frontend/``); there is deliberately no skip path.
"""
from __future__ import annotations

import subprocess
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent


def test_run_failure_reason_and_locator_presentation_suite():
    proc = subprocess.run(["node", "--test", str(ROOT / "frontend/src/app/__tests__/batchARunFailure.test.mjs")], cwd=ROOT / "frontend",
                          capture_output=True, text=True, timeout=180)
    assert proc.returncode == 0, proc.stdout[-3000:] + proc.stderr[-2000:]
