"""The Funding page of a solar project the owners pay alone (closed by default)."""
from __future__ import annotations

import pytest
from playwright.sync_api import expect

from app.workbook import calculation_methods as methods
from tests.test_workflow_c_browser_v1 import browser, live_server  # noqa: F401
from tests.test_workspace_frame_browser import axe_violations, frame, opened, status  # noqa: F401
from tests.test_workspace_funding_browser import ROW, amount, funding, owners, save, shot, term


@pytest.mark.parametrize("width", [1280, 390])
def test_the_owners_pay_alone(opened, monkeypatch, width):  # noqa: F811
    monkeypatch.setattr(methods, "NO_SENIOR_LOAN_ACTIVATION_ENABLED", True)
    _context, page, record = opened()
    page.set_default_timeout(20000)
    funding(page)
    page.set_viewport_size({"width": width, "height": 900})
    page.locator("[data-senior-loan='NO']").check()
    expect(page.locator("[data-eqshl-problems]")).to_be_visible()                 # the limit is never assumed
    term(page, "owner_limit_keur").fill("1000")
    expect(page.locator("[data-loan-unused]")).to_be_visible()
    save(page)
    assert (owners(record)["senior_facility"], owners(record)["owner_limit_keur"]) == ("NONE", 1000.0)
    assert owners(record)["shl"]["timing_basis"] == "COD_RELATIVE"                 # no lender to wait for
    page.locator("[data-frame-run]").click()
    expect(page.get_by_text("is missing").first).to_be_visible(timeout=60000)      # nothing is added for the owners

    term(page, "owner_limit_keur").fill("40000")
    save(page)
    page.locator("[data-frame-run]").click()
    status(page, "Results are up to date", 90000)
    page.set_viewport_size({"width": 1280, "height": 900})                          # the menu of a phone is another control
    funding(page)
    page.set_viewport_size({"width": width, "height": 900})
    expect(page.locator(ROW % "need" + " td.num")).not_to_have_text("—", timeout=20000)
    assert amount(page, "senior") == 0 and abs(amount(page, "need") - amount(page, "total")) < 0.2
    expect(page.locator("[data-funding-cover='n/a']")).to_be_visible()
    assert axe_violations(page) == []
    assert page.evaluate("document.documentElement.scrollWidth <= document.documentElement.clientWidth")
    shot(page, f"owners-alone-{width}")


def test_closed_shows_no_question(opened, monkeypatch):  # noqa: F811
    monkeypatch.setattr(methods, "NO_SENIOR_LOAN_ACTIVATION_ENABLED", False)
    _context, page, _record = opened()
    funding(page)
    expect(page.locator("[data-senior-loan]")).to_have_count(0)
