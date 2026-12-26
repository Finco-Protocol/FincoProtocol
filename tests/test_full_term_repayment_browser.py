"""Choosing the repayment plan in the workspace, in real Chromium: absent while closed; saved, run and explained when opened."""
from __future__ import annotations

import os

import pytest

from app.workbook import calculation_methods as methods
from tests.model_react_mvp_acceptance import api
from tests.test_workflow_c_browser_v1 import browser, live_server  # noqa: F401
from tests.test_workspace_frame_browser import axe_violations, frame, go, opened, status  # noqa: F401
from tests.test_workspace_results_browser import run_it

CHOICE = "[data-bank='repayment']"


def _open_funding(page):
    go(page, "funding")
    page.wait_for_selector("[data-bank='sizing_mode']", state="attached")
    page.evaluate("document.querySelectorAll('.wsf-page details').forEach((d) => { d.open = true })")


def test_the_choice_is_absent_while_the_method_is_closed(opened, live_server, monkeypatch):  # noqa: F811
    monkeypatch.setattr(methods, "FULL_TERM_REPAYMENT_ACTIVATION_ENABLED", False)
    _context, page, _record = opened("solar")
    _open_funding(page)
    assert page.locator(CHOICE).count() == 0


@pytest.mark.parametrize("kind,width", [("solar", 1440), ("wind", 390)])
def test_chosen_saved_run_and_explained(opened, live_server, monkeypatch, kind, width):  # noqa: F811
    monkeypatch.setattr(methods, "FULL_TERM_REPAYMENT_ACTIVATION_ENABLED", True)
    context, page, record = opened(kind)
    _open_funding(page)
    choice = page.locator(CHOICE)
    assert choice.input_value() == ""
    choice.select_option("same_cover_full_term")
    page.locator("[data-bank='sizing_mode']").select_option("gearing_cap")
    assert "needs DSCR sculpting" in page.locator("[data-bankability-editor='true']").inner_text()
    page.locator("[data-bank='sizing_mode']").select_option("")
    page.set_viewport_size({"width": width, "height": 900})
    assert axe_violations(page) == [], axe_violations(page)
    assert page.evaluate("document.documentElement.scrollWidth <= innerWidth + 1")
    if os.environ.get("FINCO_SHOTS"):
        choice.scroll_into_view_if_needed()
        page.screenshot(path=f"{os.environ['FINCO_SHOTS']}/full-term-choice-{kind}.png")
    page.set_viewport_size({"width": 1440, "height": 900})
    page.set_default_timeout(20000)
    page.locator("[data-frame-save-run]").click()
    status(page, "Results are up to date", 120000)
    go(page, "debt")
    run = api(context, live_server, f"/v2/model-react/analysis/credit-decision?project={record.project_code}")["data"]["runs"][0]
    method = run["capacity"]["repayment_method"]
    page.wait_for_selector(f"[data-lender-review='{run['identity']['history_id']}']")
    row = lambda key, n: page.locator(f"[data-lender-row='{key}'] > *").nth(n).inner_text()   # noqa: E731
    assert row("repayment-method", 1) == "Same cover until the last date"
    assert method["cover_used"]["d"] in row("repayment-method", 2) and method["required_cover"]["d"] in row("repayment-method", 2)
    assert "share of the project" in row("amount", 2) and "End of the contract" in row("repaid", 2)
    page.set_viewport_size({"width": width, "height": 900})
    assert axe_violations(page) == [], axe_violations(page)
    assert page.evaluate("document.documentElement.scrollWidth <= innerWidth + 1")
    if os.environ.get("FINCO_SHOTS"):
        page.screenshot(path=f"{os.environ['FINCO_SHOTS']}/full-term-debt-{kind}.png", full_page=True)
    page.set_viewport_size({"width": 1440, "height": 900})
    _open_funding(page)
    assert page.locator(CHOICE).input_value() == "same_cover_full_term"
