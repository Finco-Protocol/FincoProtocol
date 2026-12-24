"""Days until collection and payment on the construction plan (closed by default)."""
from __future__ import annotations

import pytest

pytest.importorskip("playwright", reason="playwright not installed in this workflow")
from playwright.sync_api import expect

from app.workbook import calculation_methods as methods
from tests.test_exact_operating_dates_browser import picture
from tests.test_workflow_c_browser_v1 import browser, live_server  # noqa: F401
from tests.test_workspace_battery_browser import save
from tests.test_workspace_frame_browser import axe_violations, frame, go, opened, status, stored  # noqa: F401


@pytest.mark.parametrize("width", [1280, 390])
def test_the_days_leave_with_the_one_save(opened, monkeypatch, width):  # noqa: F811
    monkeypatch.setattr(methods, "PAYMENT_DAYS_ACTIVATION_ENABLED", True)
    _context, page, record = opened("solar", at="inputs/project")
    page.set_viewport_size({"width": width, "height": 900})
    days, use = page.locator("[data-payment-days='offered']"), page.locator("[data-days-use]")
    expect(use).to_be_disabled()
    days.locator("[data-days-collect]").fill("400")
    expect(days.locator("[data-days-invalid]")).to_contain_text("0 to 365")
    expect(use).to_be_disabled()
    days.locator("[data-days-collect]").fill("45")
    days.locator("[data-days-pay]").fill("30")
    use.click()
    expect(page.locator("[data-days-staged]")).to_be_visible()
    page.locator("[data-frame-undo]").click()                                  # the form follows Undo and Redo
    expect(days.locator("[data-days-collect]")).to_have_value("0")
    expect(page.locator("[data-days-staged]")).to_have_count(0)
    days.locator("[data-days-collect]").fill("45")
    days.locator("[data-days-pay]").fill("30")
    use.click()
    days.locator("[data-days-collect]").fill("0")
    days.locator("[data-days-pay]").fill("0")
    use.click()                                                                # the saved days again: nothing is left to save
    expect(page.locator("[data-days-staged]")).to_have_count(0)
    days.locator("[data-days-collect]").fill("45")
    days.locator("[data-days-pay]").fill("30")
    use.click()
    assert "payment_days" not in stored(record)                               # used on the page is not saved
    assert axe_violations(page) == []
    assert page.evaluate("document.documentElement.scrollWidth <= document.documentElement.clientWidth")
    picture(page, f"payment-days-{width}")
    save(page)
    assert stored(record)["payment_days"] == "45/30"
    expect(days.locator("[data-days-collect]")).to_have_value("45")


def test_closed_nothing_is_shown(opened):  # noqa: F811
    _context, page, _record = opened("solar", at="inputs/project")
    page.locator("[data-timing-use]").wait_for()
    expect(page.locator("[data-payment-days]")).to_have_count(0)
