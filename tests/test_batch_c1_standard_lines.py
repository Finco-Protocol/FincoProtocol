"""Batch C1 — "Standard lines": pure client helpers + real-Chromium bodies (preview first, explicit confirm, separate from the staged Save)."""
from __future__ import annotations

import os
import subprocess
from pathlib import Path

import pytest

from tests.model_react_rcm_support import rcm_react_flag  # noqa: F401
from tests.test_workflow_c_browser_v1 import live_server, browser  # noqa: F401

ROOT = Path(__file__).resolve().parents[1]


def test_standard_lines_helpers_group_select_and_verify_without_guessing():
    proc = subprocess.run(["node", "--test", str(ROOT / "frontend/src/app/editing/__tests__/standardLines.test.mjs")], cwd=ROOT / "frontend",
                          capture_output=True, text=True, timeout=180)
    assert proc.returncode == 0, proc.stdout[-3000:] + proc.stderr[-2000:]


@pytest.mark.parametrize("kind", ["solar", "wind"])
def test_standard_lines_preview_confirm_add_and_staged_edit_survives(live_server, browser, rcm_react_flag, kind):
    from tests.model_react_c1_standard_lines_acceptance import check_standard_lines_preview_confirm_add_and_staged_edit_survives
    check_standard_lines_preview_confirm_add_and_staged_edit_survives(browser, live_server, kind)


@pytest.mark.parametrize("kind", ["solar", "wind"])
def test_standard_lines_capex_has_nothing_to_add(live_server, browser, rcm_react_flag, kind):
    from tests.model_react_c1_standard_lines_acceptance import check_standard_lines_capex_has_nothing_to_add
    check_standard_lines_capex_has_nothing_to_add(browser, live_server, kind)


@pytest.mark.parametrize("kind", ["solar", "wind"])
def test_c1_c2_add_zero_lines_then_paste_exact_amounts(live_server, browser, rcm_react_flag, kind):
    from tests.model_react_c1_standard_lines_acceptance import check_c1_c2_interaction_add_zero_lines_then_paste_exact_amounts
    check_c1_c2_interaction_add_zero_lines_then_paste_exact_amounts(browser, live_server, kind)


@pytest.mark.parametrize("sheet", ["capex", "opex"])
def test_standard_lines_panel_axe_no_serious_or_critical(live_server, browser, rcm_react_flag, sheet):
    axe = os.environ.get("FINCO_AXE_CORE_PATH")
    if not axe:
        pytest.skip("set FINCO_AXE_CORE_PATH to a local axe-core build to run the accessibility audit")   # CI strict-skips turns this into a failure
    from tests.model_react_c1_standard_lines_acceptance import check_standard_lines_axe
    check_standard_lines_axe(browser, live_server, axe, "solar", sheet)
