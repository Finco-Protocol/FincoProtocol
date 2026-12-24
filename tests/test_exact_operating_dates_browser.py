"""OD-TIME-02/v1 on the pages of the workspace: the choice, its Save and the battery plan that moves with it (closed by default)."""
from __future__ import annotations

import json
import os

import pytest

pytest.importorskip("playwright", reason="playwright not installed in this workflow")
from playwright.sync_api import expect

from app.workbook import calculation_methods as methods
from tests.test_workflow_c_browser_v1 import browser, live_server  # noqa: F401
from tests.test_workspace_battery_browser import battery, contract, live, save, workspace  # noqa: F401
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


def test_closed_dates_show_nothing(opened):  # noqa: F811
    _context, page, _record = opened("solar", at="inputs/project")
    page.locator("[data-timing-use]").wait_for()
    expect(page.locator("[data-exact-dates]")).to_have_count(0)


def test_the_battery_plan_and_exact_dates_leave_in_one_save(battery, monkeypatch):  # noqa: F811
    _, page, code = battery
    page.locator("[data-bess-ack]").check()
    save(page)
    before = contract(code)["configuration"]
    monkeypatch.setattr(methods, "EXACT_DATES_ACTIVATION_ENABLED", True)
    monkeypatch.setattr(methods, "BESS_CALENDAR_V2_ACTIVATION_ENABLED", True)
    page.reload()
    go(page, "project")
    page.locator("[data-exact-use]").click()
    page.locator("[data-battery-dates-note] a").click()
    page.locator("[data-dates-accept]:visible").click()
    save(page)
    after = contract(code)["configuration"]
    assert workspace(code).draft_snapshot["date_authority_version"] == EXACT
    assert before["settlement_policy"] == "CANONICAL_FINANCIAL_PERIOD_END" and after["settlement_policy"] == "FINANCIAL_PERIOD_END_DAY_INCLUDED"
    assert after["end"][11:] == "00:00:00Z" and after["end"] > before["end"] and after["start"] == before["start"]
    assert json.dumps(after["dispatch"]) == json.dumps(before["dispatch"])      # the 24 hours stay as typed
