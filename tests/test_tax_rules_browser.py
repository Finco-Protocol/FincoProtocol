"""The user types tax rules by year, saves them with everything else, runs, and sees the steps to the tax. Synthetic rules."""
from __future__ import annotations

import json
import re

import pytest

pytest.importorskip("playwright", reason="playwright not installed in this workflow")
from playwright.sync_api import expect

from app.workbook import calculation_methods as methods
from tests.test_exact_operating_dates_browser import picture
from tests.test_workflow_c_browser_v1 import browser, live_server  # noqa: F401
from tests.test_workspace_frame_browser import axe_violations, frame, go, opened, status, stored  # noqa: F401

PANEL = "[data-tax-rules]"


@pytest.fixture
def switched_on(monkeypatch):
    monkeypatch.setattr(methods, "TAX_RULES_BY_YEAR_ACTIVATION_ENABLED", True)


def _fill(row, **values):
    for name, value in values.items():
        row.locator(f"[data-tax-rule='{name.replace('_', '-')}']").fill(value)


@pytest.mark.parametrize("width", [1280, 390])
def test_typed_saved_run_and_explained(opened, switched_on, width):  # noqa: F811
    _context, page, record = opened("solar", at="inputs/tax")
    page.set_viewport_size({"width": width, "height": 900})
    panel = page.locator(PANEL)
    panel.locator("[data-tax-rules-add]").click()
    row = panel.locator("[data-tax-rule-row='0']")
    expect(panel.locator("[data-tax-rules-problems]")).to_contain_text("where these rules come from")
    row.locator("[data-tax-rule='kind']").select_option("by_profit")
    _fill(row, year="2025", up_0="500", pct_0="9", pct_1="20", losses="5", owner_rate="5", owner_ratio="2", source="Synthetic example, article 1")
    row.locator("[data-tax-rule='limited']").check()
    _fill(row, ebitda="30", floor="500", carry="3")
    expect(panel.locator("[data-tax-rules-problems]")).to_have_count(0)
    panel.locator("[data-tax-rules-add]").click()
    later = panel.locator("[data-tax-rule-row='1']")
    _fill(later, year="2040", pct_1="22", source="Synthetic example, article 2")
    assert not stored(record).get("tax_rules_json")                                   # typed is not saved
    assert axe_violations(page) == []
    assert page.evaluate("document.documentElement.scrollWidth <= document.documentElement.clientWidth")
    picture(page, f"tax-rules-{width}")
    page.set_viewport_size({"width": 1280, "height": 900})
    page.locator("[data-frame-save-run]").click()
    status(page, "Results are up to date", timeout=90_000)
    document = json.loads(stored(record)["tax_rules_json"])
    assert [r["from_year"] for r in document["rows"]] == [2025, 2040] and document["rows"][1]["bands"][1] == {"up_to_keur": None, "pct": 22}
    go(page, "tax")
    page.set_viewport_size({"width": width, "height": 900})
    steps = page.locator("[data-tax-rules-run='CURRENT']")
    expect(steps).to_be_visible(timeout=60_000)
    expect(steps.locator("[data-tax-step='tax_keur']")).to_contain_text(re.compile(r"\d"))
    assert axe_violations(page) == []
    steps.scroll_into_view_if_needed()
    picture(page, f"tax-rules-run-{width}")


def test_undo_returns_the_form_and_closed_nothing_is_shown(opened, switched_on, monkeypatch):  # noqa: F811
    _context, page, record = opened("solar", at="inputs/tax")
    page.locator("[data-tax-rules-add]").click()
    expect(page.locator("[data-tax-rule-row]")).to_have_count(1)
    page.locator("[data-tax-rules-clear]").click()
    expect(page.locator("[data-tax-rule-row]")).to_have_count(0)
    monkeypatch.setattr(methods, "TAX_RULES_BY_YEAR_ACTIVATION_ENABLED", False)
    page.reload()
    page.locator("[data-field-id='tax.assumptions.cit_rate_pct']").wait_for()
    expect(page.locator(PANEL)).to_have_count(0)
