"""N-05: the scenario grid in the new workspace, in real Chromium on the full app."""
from __future__ import annotations

import os

from app.persistence.scenarios_repository import list_scenarios
from tests.model_react_mvp_acceptance import runs
from tests.test_workspace_frame_browser import axe_violations, frame, go, opened, status  # noqa: F401
from tests.test_workflow_c_browser_v1 import browser, live_server  # noqa: F401


def new_scenario(page, name):
    page.locator("#wf-new-scenario").fill(name)
    page.locator("button[aria-label='Create scenario']").click()
    page.wait_for_selector(f"[data-scenario-column='{name}']")


def cell(page, name, row):
    return page.locator(f"input[data-scenario-cell='{name}|{row}']")


def stored(record, name):
    return next(s for s in list_scenarios(record.user_id, record.project_id) if s.scenario_name == name).overrides


def ready_for_save(page):
    page.wait_for_function("() => document.querySelector('[data-frame-save]')?.disabled === false")


def test_two_scenarios_are_typed_saved_together_reloaded_and_run(opened, live_server):  # noqa: F811
    context, page, record = opened(at="scenarios")
    page.set_default_timeout(20000)
    page.wait_for_selector("[data-scenario-grid='ready']")
    new_scenario(page, "Low price")
    new_scenario(page, "No certificates")
    before = runs(context, live_server, record)
    assert cell(page, "Low price", "price").input_value() == "" and cell(page, "Low price", "price").get_attribute("placeholder") == "Same as base"

    cell(page, "Low price", "price").fill("abc")
    page.locator("[data-frame-save]").click()
    page.wait_for_selector("[data-save-report='refused']")
    assert "Low price, contract price: enter a number" in page.locator("[data-save-report]").inner_text() and stored(record, "Low price") == {}
    cell(page, "Low price", "price").fill("41,5")
    cell(page, "No certificates", "co2").fill("0")
    status(page, "2 changes not saved")
    page.locator("[data-frame-save]").click()
    status(page, "Saved")
    assert stored(record, "Low price") == {"tariff_eur_mwh": 41.5} and stored(record, "No certificates")["rev_co2_enabled"] == "false"
    assert runs(context, live_server, record) == before                                               # Save is not Run
    page.reload()
    page.wait_for_selector("[data-scenario-grid='ready']")
    assert cell(page, "Low price", "price").input_value() == "41.5" and cell(page, "No certificates", "co2").input_value() == "0"
    assert cell(page, "No certificates", "price").input_value() == ""

    page.locator("button[aria-label='Use scenario Low price']").click()
    page.wait_for_function("() => document.querySelector(\"[data-scenario-column='Low price']\")?.textContent.includes('in use')")
    page.locator("[data-frame-run]").click()
    status(page, "Results are up to date", 90000)
    go(page, "scenarios")
    page.wait_for_selector("[data-scenario-result='Low price|CURRENT']")
    assert "%" in page.locator("[data-scenario-metric='project_irr'] td").nth(1).inner_text()
    assert page.locator("[data-scenario-result='No certificates|NOT_RUN']").count() == 1
    assert axe_violations(page) == []
    if os.environ.get("FINCO_SHOTS"):
        page.screenshot(path=f"{os.environ['FINCO_SHOTS']}/scenarios.png", full_page=True)
    page.set_viewport_size({"width": 390, "height": 844})
    assert page.evaluate("document.documentElement.scrollWidth <= innerWidth + 1")


def test_a_scenario_changed_elsewhere_and_a_lost_answer_keep_the_typed_value(opened, live_server):  # noqa: F811
    from app.persistence.scenarios_repository import update_scenario_overrides

    context, page, record = opened(at="scenarios")
    page.set_default_timeout(20000)
    page.wait_for_selector("[data-scenario-grid='ready']")
    new_scenario(page, "Case")
    scenario = next(s for s in list_scenarios(record.user_id, record.project_id) if s.scenario_name == "Case")
    cell(page, "Case", "price").fill("40")
    update_scenario_overrides(record.user_id, scenario.scenario_id, {"tariff_eur_mwh": 60.0})
    page.locator("[data-frame-save]").click()
    page.wait_for_selector("[data-scenario-clash]")
    assert cell(page, "Case", "price").input_value() == "40" and stored(record, "Case") == {"tariff_eur_mwh": 60.0}
    assert "saved now 60, yours 40" in page.locator("[data-scenario-clash]").inner_text()
    page.locator("[data-scenario-theirs]").click()
    assert cell(page, "Case", "price").input_value() == "60"

    cell(page, "Case", "price").fill("65,12345")                                                       # every digit is kept and read back

    def lose(route):
        if route.request.method == "POST":
            route.fetch()                                                                             # the server stores it, the answer never comes
            route.abort()
        else:
            route.continue_()
    page.route("**/v2/model-react/scenario-grid*", lose)
    page.locator("[data-frame-save]").click()
    page.wait_for_selector("[data-save-report='unknown']")
    page.unroute("**/v2/model-react/scenario-grid*")
    page.locator("[data-check-now]").click()
    status(page, "Saved")
    assert stored(record, "Case") == {"tariff_eur_mwh": 65.12345} and cell(page, "Case", "price").input_value() == "65.12345"
