"""Unsaved changes tried before a Save in the new workspace (closed by default)."""
from __future__ import annotations

import pytest

pytest.importorskip("playwright", reason="playwright not installed in this workflow")
from playwright.sync_api import expect

from app.workbook import calculation_methods as methods
from tests.test_exact_operating_dates_browser import picture
from tests.test_workflow_c_browser_v1 import browser, live_server  # noqa: F401
from tests.test_workspace_battery_browser import save
from tests.test_workspace_frame_browser import HOURS, axe_violations, content_hash, frame, go, opened, set_field, stage_tax_limit, status, stored  # noqa: F401

TRY, BOX = "[data-frame-try]", "[data-trial]"


@pytest.fixture
def switched_on(monkeypatch):
    monkeypatch.setattr(methods, "TRIAL_BEFORE_SAVE_ACTIVATION_ENABLED", True)


def shown(page):
    page.locator(TRY).click()
    expect(page.locator("[data-trial='shown']")).to_be_visible(timeout=60000)
    row = page.locator("[data-trial-row='project_irr'] td")
    return [row.nth(i).inner_text() for i in range(3)]


@pytest.mark.parametrize("width", [1280, 390])
def test_the_trial_is_compared_kept_out_of_the_project_and_equal_to_save_and_run(opened, live_server, switched_on, width):  # noqa: F811
    context, page, record = opened("solar")
    go(page, "production")
    expect(page.locator(TRY)).to_be_disabled()                               # nothing changed yet
    set_field(page, HOURS, "1605")
    assert shown(page)[0] == "—" and "no Run yet" in page.locator(BOX).inner_text()
    page.locator("[data-trial-close]").click()
    page.locator("[data-frame-save-run]").click()
    status(page, "Results are up to date", timeout=90000)
    version, before = content_hash(context, live_server, record), stored(record)
    stage_tax_limit(page)                                                    # an editor with its own document
    go(page, "production")
    set_field(page, HOURS, "1655")
    unsaved = page.locator("[data-frame-header]").get_attribute("data-unsaved")
    page.set_viewport_size({"width": width, "height": 900})
    last, trial, difference = shown(page)
    assert last != trial and difference.endswith("pp")
    assert axe_violations(page) == []
    assert page.evaluate("document.documentElement.scrollWidth <= document.documentElement.clientWidth")
    picture(page, f"trial-{width}")
    page.set_viewport_size({"width": 1280, "height": 900})
    page.keyboard.press("Escape")
    expect(page.locator(BOX)).to_have_count(0)                               # an answer is never kept beside values that can change
    assert page.locator("[data-frame-header]").get_attribute("data-unsaved") == unsaved
    assert (content_hash(context, live_server, record), stored(record)) == (version, before)
    page.locator("[data-frame-save-run]").click()
    status(page, "Results are up to date", timeout=90000)
    go(page, "production")
    set_field(page, HOURS, "1600")
    assert shown(page)[0] == trial                                           # the Run gave what the trial said


def test_stop_and_a_refusal_keep_every_change(opened, switched_on):  # noqa: F811
    _context, page, _record = opened("solar")
    go(page, "production")
    set_field(page, HOURS, "1605")
    held = []
    page.route("**/v2/model-react/trial", lambda route: held.append(route))  # the model is still working
    page.locator(TRY).click()
    expect(page.locator("[data-trial='running']")).to_be_visible()
    with page.expect_event("requestfailed", lambda request: request.url.endswith("/trial")):
        page.locator("[data-trial-close]").click()
    expect(page.locator(BOX)).to_have_count(0)
    assert len(held) == 1                        # the page no longer waits, so the server stops
    page.unroute("**/v2/model-react/trial")
    page.route("**/v2/model-react/trial", lambda route: route.fulfill(status=422, json={"ok": False, "code": "TRIAL_REFUSED", "message": "The loan does not fit."}))
    page.locator(TRY).click()
    expect(page.locator("[data-trial='refused']")).to_contain_text("The loan does not fit.")
    page.locator("[data-trial-close]").click()
    page.unroute("**/v2/model-react/trial")
    save(page)


def test_closed_there_is_no_button(opened, monkeypatch):  # noqa: F811
    monkeypatch.setattr(methods, "TRIAL_BEFORE_SAVE_ACTIVATION_ENABLED", False)
    _context, page, _record = opened("solar", at="inputs/project")
    page.locator("[data-frame-save]").wait_for()
    expect(page.locator(TRY)).to_have_count(0)
