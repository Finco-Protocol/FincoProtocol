"""Batch C2 — "Paste rows" for the CAPEX / OPEX cost grid.

* the pure planner (``frontend/src/app/editing/costPaste.ts``) never guesses a unit or decimal mark, never reads a blank as 0, never stages while a row is
  blocking and never stages an unmatched row (``frontend/src/app/editing/__tests__/costPaste.test.mjs``);
* the real-Chromium bodies prove: preview sends nothing, staging writes nothing, one global review/Save writes the matched amounts atomically and creates no line.
"""
from __future__ import annotations

import subprocess
from pathlib import Path

import pytest

from tests.model_react_rcm_support import rcm_react_flag  # noqa: F401
from tests.test_workflow_c_browser_v1 import live_server, browser  # noqa: F401

ROOT = Path(__file__).resolve().parents[1]


def test_paste_planner_is_deterministic_bounded_and_never_guesses():
    proc = subprocess.run(["node", "--test", str(ROOT / "frontend/src/app/editing/__tests__/costPaste.test.mjs")], cwd=ROOT / "frontend",
                          capture_output=True, text=True, timeout=180)
    assert proc.returncode == 0, proc.stdout[-3000:] + proc.stderr[-2000:]


@pytest.mark.parametrize("kind", ["solar", "wind"])
@pytest.mark.parametrize("sheet", ["capex", "opex"])
def test_paste_rows_preview_stage_and_one_global_save(live_server, browser, rcm_react_flag, kind, sheet):
    from tests.model_react_c2_paste_acceptance import check_paste_rows_preview_stage_and_one_global_save
    check_paste_rows_preview_stage_and_one_global_save(browser, live_server, kind, sheet)


@pytest.mark.parametrize("kind", ["solar", "wind"])
def test_paste_rows_blocks_invalid_blank_duplicate_and_unknown_group(live_server, browser, rcm_react_flag, kind):
    from tests.model_react_c2_paste_acceptance import check_paste_rows_blocks_invalid_blank_duplicate_and_unknown_group
    check_paste_rows_blocks_invalid_blank_duplicate_and_unknown_group(browser, live_server, kind)


@pytest.mark.parametrize("kind", ["solar", "wind"])
@pytest.mark.parametrize("sheet", ["capex", "opex"])
def test_paste_currency_unit_guard_blocks_then_corrected_paste_saves_exact_keur(live_server, browser, rcm_react_flag, kind, sheet):
    from tests.model_react_c2_paste_acceptance import check_paste_rows_currency_unit_guard_blocks_then_corrected_paste_saves_exact_keur
    check_paste_rows_currency_unit_guard_blocks_then_corrected_paste_saves_exact_keur(browser, live_server, kind, sheet)


@pytest.mark.parametrize("sheet", ["capex", "opex"])
def test_paste_panel_axe_no_serious_or_critical(live_server, browser, rcm_react_flag, sheet):
    import os
    axe = os.environ.get("FINCO_AXE_CORE_PATH")
    if not axe:
        pytest.skip("set FINCO_AXE_CORE_PATH to a local axe-core build to run the accessibility audit")
    from tests.model_react_c2_paste_acceptance import check_paste_panel_has_no_serious_or_critical_axe_violations
    check_paste_panel_has_no_serious_or_critical_axe_violations(browser, live_server, axe, "solar", sheet)
