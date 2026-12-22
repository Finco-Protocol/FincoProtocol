"""B1e: results in the new workspace, in real Chromium on the full app."""
from __future__ import annotations

import os

import pytest

from tests.test_workspace_frame_browser import axe_violations, frame, go, opened, status  # noqa: F401
from tests.test_workflow_c_browser_v1 import browser, live_server  # noqa: F401
from tests.model_react_mvp_acceptance import api


def run_it(page):
    page.set_default_timeout(20000)
    page.locator("[data-frame-run]").click()
    status(page, "Results are up to date", 90000)
    go(page, "results")
    page.wait_for_selector("[data-results-facts]")


def statements(context, base, record):
    return api(context, base, f"/v2/model-react/statements?project={record.project_code}")


def fact(page, name):
    return page.locator(f"[data-fact='{name}'] dd").inner_text()


@pytest.mark.parametrize("kind", ["solar", "wind"])
def test_results_are_the_saved_runs_and_a_dividend_with_negative_earnings_is_named(opened, live_server, kind):  # noqa: F811
    context, page, record = opened(kind)
    go(page, "results")
    assert page.locator("[data-financial-state='NOT_RUN']").count() == 1 and page.locator("[data-metric-label]").count() == 0    # no run: no number at all
    run_it(page)
    body = statements(context, live_server, record)
    notes, metrics = body["results"]["notes"], {m["label"]: m["display"] for m in body["results"]["metrics"]}
    shown = page.locator(".wsf-returns strong").all_inner_texts()
    assert shown == [metrics["Project IRR"], metrics["Pure Equity IRR"], metrics["Total Sponsor IRR"]]
    assert float(fact(page, "To fund").split()[0].replace(",", "")) == pytest.approx(notes["to_fund_keur"], abs=0.51)
    assert float(fact(page, "Senior loan").split()[0].replace(",", "")) == pytest.approx(body["results"]["senior_debt"]["value_keur"], abs=0.51)
    assert fact(page, "Checks") == "All passed" and page.locator("[data-results-failed]").count() == 0
    assert page.locator("[data-building-dates='2'] a").get_attribute("href") == "#inputs/capex/monthly"
    # The warning names the first date of the run's own rows; the dividends of the run are what they were.
    pnl = body["snapshot"]["sheets"][0]
    warning = page.locator("[data-negative-retained]").inner_text()
    amount = f"{abs(notes['negative_retained_earnings']['retained_earnings_keur']):,.2f}"
    assert amount in warning and "Check with your adviser" in warning
    assert page.locator("[data-negative-retained]").get_attribute("data-negative-retained") == notes["negative_retained_earnings"]["date"]
    assert any(notes["negative_retained_earnings"]["retained_earnings_keur"] == v for r in pnl["rows"] + body["snapshot"]["sheets"][1]["rows"]
               if "retained" in r["id"] for v in r["model_v"])
    assert axe_violations(page) == []
    if os.environ.get("FINCO_SHOTS"):
        page.screenshot(path=f"{os.environ['FINCO_SHOTS']}/results-{kind}.png", full_page=True)
    page.set_viewport_size({"width": 390, "height": 844})
    assert page.evaluate("document.documentElement.scrollWidth <= innerWidth + 1")
    page.set_viewport_size({"width": 1440, "height": 900})

    go(page, "production")                                                       # changed inputs: the same numbers, named as older
    page.locator("[data-field-id='project_setup.technical.plant_availability_pct']").fill("90")
    page.locator("[data-frame-save]").click()
    status(page, "Results are out of date")
    go(page, "results")
    page.wait_for_selector("[data-stale-banner]")
    assert page.locator(".wsf-returns strong").all_inner_texts() == shown


def test_a_failed_check_comes_first_and_an_old_run_shows_no_invented_value(opened, live_server):  # noqa: F811
    context, page, record = opened()
    run_it(page)
    body = statements(context, live_server, record)
    failed = {**body, "integrity": {**body["integrity"], "status": "FAIL", "failures": [{"id": "cash", "title": "No unfunded cash", "reason": None}],
                                    "first_unfunded_cash": {"period_index": 53, "period_end": "2055-12-31", "amount_keur": 311.4, "periods": 1}}}
    old = {**body, "results": {k: v for k, v in body["results"].items() if k not in ("notes", "senior_debt")}, "integrity": None}
    reply = {"body": failed}
    page.route("**/v2/model-react/statements?*", lambda route: route.fulfill(json=reply["body"]))
    page.reload()
    box = page.locator("[data-results-failed]")
    box.wait_for()
    text = box.inner_text()
    assert "311.40 k€" in text and "31 Dec 2055" in text and "Do not use these results for a decision" in text
    assert box.locator("a").first.get_attribute("href") == "#financing"
    assert page.evaluate("document.querySelector('.wsf-results').firstElementChild.dataset.resultsFailed") == "true" and fact(page, "Checks") == "1 failed"
    reply["body"] = old
    page.reload()
    page.wait_for_selector("[data-results-facts]")
    assert fact(page, "To fund") == fact(page, "Senior loan") == "Not in this run" and fact(page, "Checks") == "Not complete"
    assert page.locator("[data-negative-retained], [data-building-dates], [data-results-failed]").count() == 0
