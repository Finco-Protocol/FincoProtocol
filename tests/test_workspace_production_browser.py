"""B1b: the Production page of the new workspace in real Chromium. Every MWh on it is the server's or the last run's."""
from __future__ import annotations

import os

import pytest

from tests.test_workspace_frame_browser import axe_violations, frame, go, opened, search, status, stored  # noqa: F401
from tests.test_workflow_c_browser_v1 import browser, live_server  # noqa: F401
from tests.model_react_mvp_acceptance import api

T = "project_setup.technical."


def number(text):
    return float(text.replace(",", "").split()[0])


@pytest.mark.parametrize("kind", ["solar", "wind"])
def test_included_losses_are_answered_once_and_the_sum_is_the_servers(opened, live_server, kind):  # noqa: F811
    context, page, record = opened(kind)
    page.set_default_timeout(20000)
    go(page, "production")
    page.locator("[data-production-sum='READY']").wait_for()
    step = lambda name: page.locator(f"[data-production-step='{name}']")  # noqa: E731
    total = lambda: number(step("Total").locator("td").first.inner_text())  # noqa: E731
    def settled(value):
        page.wait_for_function("v => Math.abs(parseFloat((document.querySelector(\"[data-production-step='Total'] td\")?.textContent ?? '').replace(/,/g, '')) - v) < 0.51", arg=value)

    fields = lambda: api(context, live_server, f"/v2/model-react/fields/project_setup?project={record.project_code}")  # noqa: E731
    assert page.locator("[data-yield-unanswered]").count() == 1 and page.locator("[data-production-no-run]").count() == 1
    before = fields()["production_basis"]
    assert total() == pytest.approx(before["after_availability_mwh"], abs=0.51)
    assert before["after_availability_mwh"] == pytest.approx(before["capacity_mw"] * before["p50_hours"] * before["plant_assumption"] * before["grid_assumption"])

    page.locator(f"[data-field-id='{T}p50_hours']").fill("2000")
    page.locator(f"[data-field-id='{T}p90_10y_hours']").fill("1400")
    page.locator(f"[data-field-id='{T}plant_availability_pct']").fill("90")
    page.locator(f"[data-field-id='{T}grid_availability_pct']").fill("95")
    page.locator("[data-yield-basis='GROSS_BEFORE_AVAILABILITY']").check()
    assert page.locator("[data-production-unsaved]").count() == 1 and total() == pytest.approx(before["after_availability_mwh"], abs=0.51)
    page.locator("[data-frame-save]").click()
    status(page, "Not run yet")
    page.wait_for_function("() => !document.querySelector('[data-production-unsaved]')")
    mw = before["capacity_mw"]
    settled(mw * 2000 * 0.90 * 0.95)

    for basis, some, expected in (("NET_OF_PLANT_AND_GRID_AVAILABILITY", None, 1.0), ("NET_OF_PLANT_AVAILABILITY", "NET_OF_GRID_AVAILABILITY", 0.90)):
        page.locator(f"[data-yield-basis='{basis}']").check()
        if some:
            page.locator("[data-yield-some]").select_option(some)
        page.locator("[data-frame-save-run]").click()
        status(page, "Results are up to date", 90000)
        go(page, "production")
        assert stored(record)["yield_loss_basis"] == (some or basis)
        settled(mw * 2000 * expected)
        # The run used the same losses: its first full calendar year is the full year less ageing at most.
        run = next(y for y in fields()["last_run_production"] if y["complete"])
        shown = page.locator(f"[data-production-run-year='{run['year']}']")
        shown.wait_for()
        assert number(shown.inner_text()) == pytest.approx(run["mwh"], abs=0.51)
        assert mw * 2000 * expected * 0.98 < run["mwh"] <= mw * 2000 * expected * 1.003
    if os.environ.get("FINCO_SHOTS"):
        page.screenshot(path=f"{os.environ['FINCO_SHOTS']}/production-{kind}.png", full_page=True)
    assert axe_violations(page) == []
    page.set_viewport_size({"width": 390, "height": 844})
    assert page.evaluate("document.documentElement.scrollWidth <= innerWidth + 1")


def test_a_wrong_or_empty_value_is_never_zero(opened):  # noqa: F811
    _, page, record = opened()
    go(page, "production")
    box = page.locator(f"[data-field-id='{T}plant_availability_pct']")
    box.wait_for()
    assert box.input_value() == "" and "from the template" in page.locator("label").filter(has=box).inner_text()
    box.fill("abc")
    assert page.locator("label").filter(has=box).locator("[role=alert]").count() == 1
    box.fill("0")
    page.locator("[data-frame-save]").click()
    status(page, "Not run yet")
    assert float(stored(record)["plant_availability_pct"]) == 0
    page.wait_for_function("() => /^0 MWh/.test(document.querySelector(\"[data-production-step='Total'] td\").textContent)")
