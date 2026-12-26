"""Cash kept for later payments and payment dates for the returns, chosen on the construction plan, in real Chromium."""
from __future__ import annotations

import pytest
from playwright.sync_api import expect

from app.workbook import calculation_methods as methods
from app.workbook.return_method import VALUE
from tests.test_exact_operating_dates_browser import picture, save, stored
from tests.test_workflow_c_browser_v1 import browser, live_server  # noqa: F401
from tests.test_workspace_frame_browser import axe_violations, frame, opened, status  # noqa: F401


@pytest.mark.parametrize("kind,width", [("wind", 1280), ("data_center", 390)])
def test_the_choice_is_saved_run_and_taken_back(opened, kind, width):  # noqa: F811
    _context, page, record = opened(kind, at="inputs/project")
    page.set_viewport_size({"width": width, "height": 900})
    offer = page.locator("[data-return-method='offered']")
    expect(offer).to_contain_text("same payment dates")
    assert ("Cash is kept" in offer.inner_text()) is (kind == "wind")                 # the cash part is for Solar and Wind
    assert axe_violations(page) == []
    assert page.evaluate("document.documentElement.scrollWidth <= document.documentElement.clientWidth")
    picture(page, f"return-method-{width}")
    page.locator("[data-method-use='later']").click()
    expect(page.locator("[data-method-staged]")).to_be_visible()
    assert not stored(record).get("return_method")                                    # chosen on the page is not saved
    save(page)
    expect(page.locator("[data-return-method='used']")).to_contain_text("This project uses it.")
    assert stored(record)["return_method"] == VALUE
    page.set_viewport_size({"width": 1280, "height": 900})
    page.locator("[data-frame-run]").click()
    status(page, "Results are up to date", 90000)
    from app.persistence.workspace_repository import get_workspace_state
    sheet = get_workspace_state(record.user_id, record.project_id).last_financial_statements
    assert sheet["return_dates"]["method"] == "RETURN_DATES_V2" and ("terminal_cash" in sheet) is (kind == "wind")
    page.goto(page.url.split("#")[0] + "#inputs/project")
    page.locator("[data-method-use='earlier']").click()
    save(page)
    expect(page.locator("[data-return-method='offered']")).to_be_visible()
    assert not stored(record).get("return_method")


def test_closed_the_choice_is_not_shown(opened, monkeypatch):  # noqa: F811
    monkeypatch.setattr(methods, "DATED_RETURNS_ACTIVATION_ENABLED", False)
    _context, page, _record = opened("solar", at="inputs/project")
    page.locator("[data-timing-use]").wait_for()
    expect(page.locator("[data-return-method]")).to_have_count(0)
