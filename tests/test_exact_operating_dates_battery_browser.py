"""OD-TIME-02/v1 on the battery pages: the dates and the plan that follows them leave in one Save.

Kept apart from the other page tests: the battery fixture opens a browser of its own, and two cannot be open in one module.
"""
from __future__ import annotations

import json

import pytest

pytest.importorskip("playwright", reason="playwright not installed in this workflow")
from playwright.sync_api import expect

from app.workbook import calculation_methods as methods
from tests.test_exact_operating_dates_browser import EXACT, picture, start_on
from tests.test_workspace_battery_browser import battery, contract, live, save, workspace  # noqa: F401
from tests.test_workspace_frame_browser import frame, go, stored  # noqa: F401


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
