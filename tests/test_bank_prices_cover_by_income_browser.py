"""Entering the bank's prices and the two covers in the workspace, in real Chromium: absent while closed; saved, run and shown when opened."""
from __future__ import annotations

import os

import pytest

from app.workbook import calculation_methods as methods
from tests.model_react_mvp_acceptance import api
from tests.test_full_term_repayment_browser import _open_funding
from tests.test_workflow_c_browser_v1 import browser, live_server  # noqa: F401
from tests.test_workspace_frame_browser import axe_violations, frame, go, opened, status  # noqa: F401
from tests.test_workspace_results_browser import run_it

PRICES, TARGET = "[data-bank='bank_prices']", "[data-bank='targets_mode']"


def _fits(page, width, name):
    page.set_viewport_size({"width": width, "height": 900})
    assert axe_violations(page) == [], axe_violations(page)
    assert page.evaluate("document.documentElement.scrollWidth <= innerWidth + 1")
    if os.environ.get("FINCO_SHOTS"):
        page.screenshot(path=f"{os.environ['FINCO_SHOTS']}/{name}-{width}.png", full_page=True)
    page.set_viewport_size({"width": 1440, "height": 900})


def test_the_choices_are_absent_while_closed(opened, live_server):  # noqa: F811
    _context, page, _record = opened("solar")
    _open_funding(page)
    assert page.locator(PRICES).count() == 0 and page.locator(f"{TARGET} option[value='income']").count() == 0


@pytest.mark.parametrize("kind,width", [("solar", 1440), ("wind", 390)])
def test_entered_saved_run_and_shown(opened, live_server, monkeypatch, kind, width):  # noqa: F811
    monkeypatch.setattr(methods, "BANK_PRICES_ACTIVATION_ENABLED", True)
    monkeypatch.setattr(methods, "COVER_BY_INCOME_ACTIVATION_ENABLED", True)
    context, page, record = opened(kind)
    _open_funding(page)
    editor = page.locator("[data-bankability-editor='true']")
    page.locator(PRICES).select_option("own")
    assert "enter a number" in editor.inner_text()                                # an empty price is not zero
    page.locator("[data-bank='bank_price_share']").fill("80")
    page.locator("[data-bank-fill='prices']").click()
    row = page.locator("[data-bank-prices='table'] tbody tr").first
    own, bank = float(row.locator("td").first.inner_text()), float(row.locator("input").input_value())
    assert bank == pytest.approx(own * .8, abs=.01)
    page.locator(TARGET).select_option("income")
    page.locator("[data-bank='cover_contract']").fill("1.15")
    page.locator("[data-bank='cover_market']").fill("1.8")
    assert "enter a number" not in editor.inner_text()
    _fits(page, width, f"bank-prices-{kind}")
    page.set_default_timeout(20000)
    page.locator("[data-frame-save-run]").click()
    status(page, "Results are up to date", 120000)
    go(page, "debt")
    run = api(context, live_server, f"/v2/model-react/analysis/credit-decision?project={record.project_code}")["data"]["runs"][0]
    page.wait_for_selector(f"[data-lender-review='{run['identity']['history_id']}']")
    text = page.locator("[data-lender-review]").first.inner_text()
    assert "on contract income and 1.80x on market income" in text and "Market prices of the bank" in text
    assert page.locator("[data-lender-row='cover-by-income']").count() == 1
    _fits(page, width, f"bank-prices-debt-{kind}")
    _open_funding(page)
    assert page.locator(PRICES).input_value() == "own" and page.locator("[data-bank='cover_market']").input_value() == "1.8"
