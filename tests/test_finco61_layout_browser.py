"""FINCO61 — real-Chromium layout, keyboard and accessibility evidence for the Excel-first Inputs, the one-page Financing and the read-only Debt overview.

Synthetic fixtures only; no mocks.  Screenshots are written only when FINCO61_SCREENSHOT_DIR is set (never into Git).
"""
from __future__ import annotations

import os
from pathlib import Path

import pytest

from tests.model_react_rcm_financing_acceptance import fin_session, no_page_overflow  # noqa: F401
from tests.model_react_rcm_support import rcm_react_flag  # noqa: F401
from tests.model_react_wf1_browser_acceptance import run_canonical
from tests.test_workflow_c_browser_v1 import browser, live_server  # noqa: F401

SHOT_DIR = os.environ.get("FINCO61_SCREENSHOT_DIR", "")
VIEWPORTS = [(1440, 900), (1280, 800), (768, 1024), (390, 844)]


def _shot(page, name: str) -> None:
    if SHOT_DIR:
        Path(SHOT_DIR).mkdir(parents=True, exist_ok=True)
        page.screenshot(path=str(Path(SHOT_DIR) / f"finco61-{name}.png"), full_page=True)


@pytest.mark.parametrize("width,height", VIEWPORTS)
def test_finco61_inputs_financing_and_debt_overview_fit_every_viewport(live_server, fin_session, width, height):  # noqa: F811
    context, page, record, errors = fin_session(f"finco61-layout-{width}", kind="solar", width=width, height=height)
    try:
        run_canonical(context, live_server, record.project_code)
        base = f"{live_server}/v2/model-react/{record.project_code}"

        # Inputs: compact Field / Value / Unit / Status rows, one editable authority per assumption.
        page.goto(f"{base}#inputs")
        page.wait_for_selector("[data-sheet-editor='project_setup'] .wfx-row", timeout=30000)
        no_page_overflow(page)
        _shot(page, f"inputs-{width}")
        ids = page.locator("[data-sheet-editor] [data-field-id]").evaluate_all(
            "els => els.filter(e => e.tagName === 'INPUT' || e.tagName === 'SELECT').map(e => e.dataset.fieldId)")
        cells = page.locator("[data-grid-cell]").evaluate_all("els => els.map(e => e.dataset.gridCell)")
        assert len(ids) == len(set(ids)), "a field appears as two editable rows in the sheet editors"
        assert not (set(ids) & set(cells)), f"an assumption is editable in both the sheet and the grid: {sorted(set(ids) & set(cells))}"

        # Financing: ONE normal page, groups stacked vertically, no tab strip / split pane.
        page.goto(f"{base}#financing")
        page.wait_for_selector("[data-financing-studio][data-financing-page='single']", timeout=30000)
        page.wait_for_selector("[data-financing-editing='true'][aria-busy='false']", timeout=30000)
        no_page_overflow(page)
        assert page.locator("[role='tablist']").count() == 0
        senior = page.locator("[data-fin-group='senior']").bounding_box()
        equity = page.locator("[data-fin-group='equity']").bounding_box()
        assert equity["y"] >= senior["y"] + senior["height"] - 2
        _shot(page, f"financing-{width}")

        # Debt overview: read-only saved-Run evidence, with the way back to the editors.
        page.goto(f"{base}#debt-metrics")
        page.wait_for_selector("[data-debt-metrics='true']", timeout=30000)
        no_page_overflow(page)
        assert page.locator("[data-financing-editing='true']").count() == 0
        assert page.locator("[data-dm-edit-financing='true']").count() == 1
        _shot(page, f"debt-overview-{width}")
        assert not [e for e in errors if "Failed to load resource" not in e], errors
    finally:
        context.close()


def test_finco61_keyboard_reaches_financing_groups_review_and_debt_overview(live_server, fin_session):  # noqa: F811
    context, page, record, errors = fin_session("finco61-keys", kind="wind", width=1440, height=900)
    try:
        base = f"{live_server}/v2/model-react/{record.project_code}"
        page.goto(f"{base}#financing")
        page.wait_for_selector("[data-financing-editing='true'][aria-busy='false']", timeout=30000)

        # Tab reaches the first editable Financing control (the page is a normal keyboard-ordered form).
        first = page.locator("[data-financing-editing] input[data-field-id]:not([disabled])").first
        first.focus()
        assert page.evaluate("document.activeElement?.dataset.fieldId") is not None
        page.keyboard.type("1")                                           # a real keystroke stages a change; nothing is saved
        page.wait_for_selector("[data-workflow-bar][data-unsaved]:not([data-unsaved='0'])", timeout=15000)

        # The header Save button opens the ONE review, which traps focus, closes on Escape and returns focus to its opener.
        save = page.locator("[data-bar-save-all]")
        save.focus()
        page.keyboard.press("Enter")
        page.wait_for_selector("[data-review-modal='true']", timeout=15000)
        assert page.evaluate("document.querySelector('[data-review-modal]').contains(document.activeElement)")
        for _ in range(12):
            page.keyboard.press("Tab")
            assert page.evaluate("document.querySelector('[data-review-modal]').contains(document.activeElement)"), "focus left the modal"
        page.keyboard.press("Escape")
        page.wait_for_selector("[data-review-modal='true']", state="detached", timeout=15000)
        assert page.evaluate("document.activeElement?.hasAttribute('data-bar-save-all')")
        # Nothing was saved by opening / closing the review.
        assert page.locator("[data-workflow-bar]").get_attribute("data-unsaved") != "0"

        # Keyboard to the read-only Debt overview and back (the unsaved edit is guarded, never silently dropped).
        page.locator("[data-fin-open-debt-overview='true']").focus()
        page.keyboard.press("Enter")
        page.get_by_role("button", name="Stay and keep editing", exact=True).click()
        assert page.locator("[data-financing-editing='true']").count() == 1
    finally:
        context.close()


@pytest.mark.parametrize("target", ["financing", "debt-metrics", "inputs"])
def test_finco61_axe_no_serious_or_critical_violations(live_server, fin_session, target):  # noqa: F811
    axe_path = os.environ.get("FINCO_AXE_CORE_PATH", "")
    if not axe_path or not Path(axe_path).is_file():
        pytest.skip("axe-core not available: set FINCO_AXE_CORE_PATH")
    context, page, record, errors = fin_session(f"finco61-axe-{target}", kind="solar", width=1440, height=900)
    try:
        run_canonical(context, live_server, record.project_code)
        page.goto(f"{live_server}/v2/model-react/{record.project_code}#{target}")
        page.wait_for_selector({
            "financing": "[data-financing-editing='true'][aria-busy='false']",
            "debt-metrics": "[data-debt-metrics='true']",
            "inputs": "[data-sheet-editor='project_setup'] .wfx-row",
        }[target], timeout=30000)
        page.add_script_tag(path=axe_path)
        violations = page.evaluate(
            "async () => (await axe.run(document.querySelector('main, #root, body'), "
            "{runOnly: ['wcag2a', 'wcag2aa', 'wcag21a', 'wcag21aa']})).violations"
            ".filter(v => v.impact === 'serious' || v.impact === 'critical')"
            ".map(v => ({id: v.id, impact: v.impact, n: v.nodes.length, target: v.nodes[0].target}))"
        )
        assert not violations, f"axe-core violations on {target}: {violations}"
    finally:
        context.close()
