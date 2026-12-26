"""OD-TIME-02/v1 on the pages of the workspace: the choice, its Save and the battery plan that moves with it (closed by default)."""
from __future__ import annotations

import os

import pytest

pytest.importorskip("playwright", reason="playwright not installed in this workflow")
from playwright.sync_api import expect

from app.workbook import calculation_methods as methods
from tests.test_workflow_c_browser_v1 import browser, live_server  # noqa: F401
from tests.test_workspace_battery_browser import save
from tests.test_workspace_frame_browser import axe_violations, frame, go, opened, status, stored  # noqa: F401

EXACT = "OD-TIME-02/v1"


def picture(page, name):
    if os.environ.get("FINCO_SHOTS"):
        page.screenshot(path=f"{os.environ['FINCO_SHOTS']}/{name}.png", full_page=True)


def start_on(page, first_day_of_building):
    page.locator("[data-timing-start]:visible").fill(first_day_of_building)
    page.locator("[data-timing-use]:visible").click()


@pytest.mark.parametrize("width", [1280, 390])
def test_the_user_moves_a_project_to_exact_dates_with_the_one_save(opened, monkeypatch, width):  # noqa: F811
    monkeypatch.setattr(methods, "EXACT_DATES_ACTIVATION_ENABLED", True)
    _context, page, record = opened("data_center", at="inputs/project")
    page.set_viewport_size({"width": width, "height": 900})
    start = page.locator("[data-timing-derived]").inner_text()
    start_on(page, f"{start[:4]}-06-24")
    save(page)
    offer = page.locator("[data-exact-dates='offered']")
    expect(offer.locator("[data-exact-row='present']")).to_contain_text("-06-30")
    expect(offer.locator("[data-exact-row='exact']")).to_contain_text("-06-24")
    assert axe_violations(page) == []
    assert page.evaluate("document.documentElement.scrollWidth <= document.documentElement.clientWidth")
    picture(page, f"exact-dates-{width}")
    page.locator("[data-exact-use]").click()
    expect(page.locator("[data-exact-staged]")).to_be_visible()
    assert "date_authority_version" not in stored(record)                     # used on the page is not saved
    save(page)
    expect(page.locator("[data-exact-dates='used']")).to_contain_text("06-24")
    assert stored(record)["date_authority_version"] == EXACT


def test_closed_dates_show_nothing(opened, monkeypatch):  # noqa: F811
    monkeypatch.setattr(methods, "EXACT_DATES_ACTIVATION_ENABLED", False)
    _context, page, _record = opened("solar", at="inputs/project")
    page.locator("[data-timing-use]").wait_for()
    expect(page.locator("[data-exact-dates]")).to_have_count(0)
