"""B1c: the Tax page of the new workspace in real Chromium; the server and the last run are the only sources of numbers."""
from __future__ import annotations

import os

import pytest

from tests.test_workspace_frame_browser import axe_violations, frame, go, opened, status, stored  # noqa: F401
from tests.test_workflow_c_browser_v1 import browser, live_server  # noqa: F401
from tests.model_react_mvp_acceptance import api

RATE = "[data-field-id='tax.assumptions.cit_rate_pct']"


def shown(page, key):
    cells = page.locator(f"[data-tax-line='{key}'] td").all_inner_texts()
    return [None if c.strip() == "—" else float(c.replace(",", "")) for c in cells]


def test_values_for_the_next_run_are_named_and_the_years_come_from_the_last_run(opened, live_server):  # noqa: F811
    context, page, record = opened()
    page.set_default_timeout(20000)
    go(page, "tax")
    page.locator(RATE).wait_for()
    before = api(context, live_server, f"/v2/model-react/tax/interest?project={record.project_code}")
    typed = page.locator(RATE).input_value()
    if typed == "":                                                             # empty is not 0: the page names the value a run takes
        assert f"{before['rates']['cit_rate_pct']:g} %" in page.locator("[data-tax-instead='tax.assumptions.cit_rate_pct']").inner_text()
    else:
        assert float(typed) == before["rates"]["cit_rate_pct"]
    assert page.locator("[data-tax-no-run]").count() == 1 and page.locator("[data-tax-line]").count() == 0
    assert page.get_by_text("Rules of a country are not built in").count() == 1

    page.locator(RATE).fill("101")
    assert "above 100" in page.locator("label:has([data-field-id='tax.assumptions.cit_rate_pct']) [role=alert]").inner_text()
    page.locator(RATE).fill("18")
    page.locator("[data-tax-interest='limit']").check()
    page.locator("[data-tax-interest='ebitda']").fill("30")
    page.locator("[data-tax-interest='threshold']").fill("100")
    page.locator("[data-frame-save-run]").click()
    status(page, "Results are up to date", 90000)
    assert float(stored(record)["tax_corporate_rate_pct"]) == 18
    go(page, "tax")
    page.wait_for_selector("[data-profit-to-tax='CURRENT']")

    years = api(context, live_server, f"/v2/model-react/tax/interest?project={record.project_code}")["run"]["evidence"]["interest"]["tax_years"]
    assert len(shown(page, "cit_accrued_keur")) == len(years) > 10
    for key in ("ebitda_keur", "other_deductions_keur", "taxable_income_before_losses_keur", "taxable_profit_after_losses_keur", "cit_accrued_keur", "loss_closing_keur"):
        assert shown(page, key) == [pytest.approx(row[key], abs=0.51) for row in years], key
    for row in years:                                                           # every step on the page adds up in the run itself
        assert row["ebitda_keur"] - row["allowed_aggregate_interest_keur"] - row["other_deductions_keur"] == pytest.approx(row["taxable_income_before_losses_keur"])
        assert row["other_deductions_keur"] >= -1e-6
        assert row["cit_accrued_keur"] == pytest.approx(max(row["taxable_profit_after_losses_keur"], 0) * 0.18, abs=1e-6)
    assert any(row["cit_accrued_keur"] > 0 for row in years) and any(row["disallowed_aggregate_interest_keur"] > 0 for row in years)
    if os.environ.get("FINCO_SHOTS"):
        page.screenshot(path=f"{os.environ['FINCO_SHOTS']}/tax.png", full_page=True)

    page.locator(RATE).fill("20")                                               # a change does not touch the numbers of the run
    page.wait_for_selector("[data-frame-save]:enabled")
    page.locator("[data-frame-save]").click()
    status(page, "Results are out of date")
    page.wait_for_selector("[data-profit-to-tax='OLD']")
    assert shown(page, "cit_accrued_keur") == [pytest.approx(row["cit_accrued_keur"], abs=0.51) for row in years]
    assert axe_violations(page) == []
    page.set_viewport_size({"width": 390, "height": 844})
    assert page.evaluate("document.documentElement.scrollWidth <= innerWidth + 1")
