"""Chromium acceptance for FINCO59 Tax navigation, save, run and history."""
from __future__ import annotations

import os
from pathlib import Path

import pytest
from playwright.sync_api import expect

from tests.model_react_rcm_financing_acceptance import fin_session, no_page_overflow, unexpected  # noqa: F401
from tests.model_react_rcm_support import rcm_react_flag  # noqa: F401
from tests.test_workflow_c_browser_v1 import browser, live_server  # noqa: F401


def _capture(page, name):
    destination = os.environ.get("FINCO59_SCREENSHOT_DIR")
    if destination:
        page.screenshot(path=str(Path(destination) / f"{name}.png"))


@pytest.mark.parametrize("width,height", [(1440, 900), (1280, 800), (768, 1024), (390, 844)])
def test_interest_tax_in_real_browser(live_server, fin_session, width, height):
    context, page, project, errors = fin_session(f"finco59-ui-{width}", kind="solar", width=width, height=height)
    url = f"{live_server}/v2/model-react/{project.project_code}"
    try:
        page.goto(url + "#inputs/tax")
        editor = page.get_by_role("region", name="Interest tax assumptions")
        mode = editor.get_by_label("SHL tax deduction")
        expect(mode).to_be_visible(timeout=20_000)
        mode.select_option("custom_deductible_percentage")
        editor.get_by_label("Deductible share (%)").fill("25")
        editor.get_by_label("Annual interest limit (ATAD-style)").check()
        editor.get_by_label("Annual EBITDA share (%)").fill("0")
        editor.get_by_label("Annual threshold (kEUR)").fill("10")
        page.goto(url + "#inputs/technical")
        expect(editor).to_be_hidden()
        expect(page.locator("[data-wf-run='true']")).to_be_disabled()
        page.go_back()
        expect(editor.get_by_label("Annual threshold (kEUR)")).to_have_value("10")
        expect(editor.get_by_label("Deductible share (%)")).to_have_value("25")
        no_page_overflow(page)
        _capture(page, f"interest-tax-{width}")
        if width != 1440:
            return

        axe_path = os.environ.get("FINCO_AXE_CORE_PATH", "")
        assert Path(axe_path).is_file(), "Set FINCO_AXE_CORE_PATH to the pinned axe-core script."
        page.add_script_tag(path=axe_path)
        violations = page.evaluate("""
          async () => (await axe.run(document.querySelector('[data-interest-tax-editor]'),
            {runOnly: ['wcag2a', 'wcag2aa', 'wcag21a', 'wcag21aa']})).violations
            .filter(rule => ['serious', 'critical'].includes(rule.impact)).map(rule => rule.id)
        """)
        assert violations == []
        save = editor.get_by_role("button", name="Save interest tax")
        save.focus()
        page.keyboard.press("Enter")
        expect(editor.get_by_text("Interest tax assumptions saved.", exact=False)).to_be_visible(timeout=20_000)
        page.reload()
        expect(editor.get_by_label("Annual EBITDA share (%)")).to_have_value("0", timeout=20_000)
        expect(editor.get_by_label("Annual threshold (kEUR)")).to_have_value("10")
        run = page.locator("[data-wf-run='true']")
        expect(run).to_be_enabled()
        run.click()
        page.wait_for_selector("[data-workflow-bar='true'][data-bar-freshness='CURRENT']", timeout=90_000)
        page.goto(url + "#inputs/tax")
        editor.get_by_text("Last Run · interest tax, VAT and reserve").click()
        expect(editor.get_by_text("Higher of 0% of tax EBITDA or 10 kEUR")).to_be_visible()
        _capture(page, "interest-tax-committed")
        page.goto(url + "#results")
        page.get_by_role("button", name="View evidence").first.click(timeout=20_000)
        expect(page.get_by_text("Higher of 0% of tax EBITDA or 10 kEUR")).to_be_visible()
        _capture(page, "interest-tax-historical")
        assert not [error for error in unexpected(errors) if "Failed to load resource" not in error], errors
    finally:
        context.close()
