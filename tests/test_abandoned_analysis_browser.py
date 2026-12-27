"""Real browser and real calculations with ONE slot: a comparison that was cancelled does not keep other work waiting."""
from __future__ import annotations

import time

import pytest
from playwright.sync_api import expect

from app.runtime import model_execution as me
from tests.test_workflow_c_browser_v1 import browser, live_server  # noqa: F401
from tests.test_workspace_frame_browser import frame, go, opened, status  # noqa: F401


@pytest.fixture
def one_slot(live_server):  # noqa: F811
    made = me.ModelExecutor(me.ModelExecutionConfig(1, "process", 180))
    me.reset_model_executor_for_tests(made)
    yield made
    me.reset_model_executor_for_tests(None)


@pytest.mark.parametrize("leave", ["cancel", "other page"])
def test_a_cancelled_comparison_lets_a_run_and_the_lender_view_go_on(opened, one_slot, leave):  # noqa: F811
    _context, page, _record = opened()
    page.set_default_timeout(20000)
    page.locator("[data-frame-run]").click()
    status(page, "Results are up to date", 60000)
    go(page, "results")
    page.locator("[data-tornado-run]").click()
    expect(page.locator("[data-tornado-progress]")).to_be_visible()
    end = time.monotonic() + 20
    while not one_slot.stats()["active"] and time.monotonic() < end:
        page.wait_for_timeout(100)
    assert one_slot.stats()["active"] == 1
    if leave == "cancel":
        page.locator("[data-tornado-cancel]").click()
    else:
        go(page, "overview")
    left = time.monotonic()
    while one_slot.stats()["active"] and time.monotonic() < left + 15:
        page.wait_for_timeout(100)
    freed = time.monotonic() - left
    assert one_slot.stats()["active"] == 0 and one_slot.stats()["abandoned"] == 1, one_slot.stats()
    print(f"slot free after {freed:.1f} s")
    go(page, "debt")
    expect(page.locator("[data-lender-review]").first).to_be_visible()
    before = one_slot.stats()["completed"]
    page.locator("[data-frame-run]").click()                                  # the only slot serves a new Run at once
    page.wait_for_function("() => !document.querySelector('[data-frame-run]').disabled")
    while one_slot.stats()["completed"] == before and time.monotonic() < left + 60:
        page.wait_for_timeout(100)
    assert one_slot.stats()["completed"] > before


def test_a_long_comparison_shows_its_progress_waits_for_its_turn_and_can_be_stopped(opened, one_slot, monkeypatch):  # noqa: F811
    """As if every case took all the time one request has: each part is a request of its own, and a busy server in between loses nothing."""
    from app.v2 import analysis_pieces
    monkeypatch.setattr(analysis_pieces, "BUDGET_SECONDS", 0.0)
    _context, page, _record = opened()
    page.set_default_timeout(20000)
    page.locator("[data-frame-run]").click()
    status(page, "Results are up to date", 60000)
    go(page, "results")
    asked, busy = [], []

    def through(route):
        asked.append(route.request.method)
        if len(asked) == 3 and not busy:
            busy.append(route)
            route.fulfill(status=429, content_type="application/json", body='{"ok": false, "code": "MODEL_BUSY", "message": "Busy."}')
        else:
            route.continue_()
    page.route("**/sensitivity/tornado?*", through)
    page.locator("[data-tornado-run]").click()
    expect(page.locator("[data-tornado-progress]")).to_contain_text("of 15 cases done")
    page.wait_for_selector("[data-tornado-result='project_irr']", timeout=90000)
    assert asked == ["GET"] + ["POST"] * 15 and busy and page.locator("[data-tornado-driver]").count() == 7
    assert "15 model runs" in page.locator("[data-tornado-footer]").inner_text()

    asked.clear()
    page.locator("[data-tornado-run]").click()
    expect(page.locator("[data-tornado-progress]")).to_contain_text("of 15 cases done")
    page.locator("[data-tornado-cancel]").click()
    page.wait_for_selector("[data-tornado-error='CANCELLED']")
    page.wait_for_timeout(300)
    count = len(asked)
    page.wait_for_timeout(4000)
    assert len(asked) == count and one_slot.stats()["active"] == 0                       # nothing is asked after a stop
