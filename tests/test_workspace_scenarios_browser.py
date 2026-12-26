"""N-05: the scenario grid in the new workspace, in real Chromium on the full app."""
from __future__ import annotations

import os

import pytest

from app.persistence.scenarios_repository import list_scenarios
from tests.model_react_mvp_acceptance import runs
from tests.test_workspace_frame_browser import HOURS, add_contract, axe_violations, elsewhere, frame, go, opened, saved_text, set_field, stage_tax_limit, status  # noqa: F401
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


def _grid_posts(page):
    sent = []
    page.on("request", lambda r: sent.append(r.post_data_json) if r.method == "POST" and "/scenario-grid" in r.url else None)
    return sent


def _base(record):
    from app.persistence.workspace_repository import get_workspace_state
    return get_workspace_state(record.user_id, record.project_id).draft_snapshot


def _base_price(page, record, value):
    """The project's own price, saved through the real route from another page."""
    from types import SimpleNamespace
    from app.workbook.mutation_csrf import mutation_token
    base = page.url.split("/v2/")[0]
    cookies = {c["name"]: c["value"] for c in page.context.cookies()}
    workbook = page.request.get(f"{base}/v2/model-react/workspace?project={record.project_code}").json()["workbook"]
    reply = page.request.post(f"{base}/v2/workbook/update", max_redirects=0, form={
        "project": record.project_code, "field_id": "revenue.ppa.base_tariff", "value": str(value),
        "content_hash": workbook["composite_hash"], "workbook_version": str(workbook["version"]),
        "csrf_token": mutation_token(SimpleNamespace(cookies=cookies, state=SimpleNamespace()), record.project_code, "workbook-update")})
    assert reply.status in (200, 303), reply.text()[:300]


def test_a_scenario_typed_over_an_older_project_is_not_saved_until_the_user_has_seen_the_change(opened, live_server):  # noqa: F811
    context, page, record = opened(at="scenarios")
    page.set_default_timeout(20000)
    page.wait_for_selector("[data-scenario-grid='ready']")
    new_scenario(page, "Case")
    new_scenario(page, "Free")
    before, sent = runs(context, live_server, record), _grid_posts(page)
    cell(page, "Case", "co2").fill("3")
    cell(page, "Free", "price").fill("0")
    _base_price(page, record, 77)                                                                     # the price Case inherits
    saved = dict(_base(record))
    page.locator("[data-frame-save]").click()
    page.wait_for_selector("[data-save-report='refused']")
    page.wait_for_selector("[data-scenario-clash]")
    assert "Base, contract price: was " in page.locator("[data-scenario-clash]").inner_text() and "now 77" in page.locator("[data-scenario-clash]").inner_text()
    assert cell(page, "Case", "co2").input_value() == "3" and cell(page, "Free", "price").input_value() == "0"
    assert stored(record, "Case") == stored(record, "Free") == {} and _base(record) == saved and len(sent) == 1
    page.locator("[data-frame-save]").click()                                                         # not looked at yet: nothing is sent again
    page.wait_for_selector("[data-save-report='refused']")
    assert len(sent) == 1 and stored(record, "Case") == {}
    if os.environ.get("FINCO_SHOTS"):
        page.screenshot(path=f"{os.environ['FINCO_SHOTS']}/scenario_moved.png", full_page=True)
    page.locator("[data-scenario-mine]").click()
    page.locator("[data-frame-save]").click()
    status(page, "Saved")
    assert stored(record, "Case")["rev_co2_price_eur_mwh"] == "3.0" and stored(record, "Free") == {"tariff_eur_mwh": 0}
    assert len(sent) == 2 and sent[0]["content_hash"] != sent[1]["content_hash"] and _base(record) == saved
    assert runs(context, live_server, record) == before


def test_a_change_of_the_project_that_the_scenarios_do_not_show_is_refused_once_and_then_saved(opened, live_server):  # noqa: F811
    context, page, record = opened(at="scenarios")
    page.set_default_timeout(20000)
    page.wait_for_selector("[data-scenario-grid='ready']")
    new_scenario(page, "Case")
    cell(page, "Case", "price").fill("40")
    other = elsewhere(context, live_server, record, "inputs/technical")
    set_field(other, HOURS, "1525")
    other.locator("[data-frame-save]").click()
    status(other, "Saved")
    page.locator("[data-frame-save]").click()
    page.wait_for_selector("[data-save-report='refused']")
    assert "changed elsewhere" in page.locator("[data-save-report]").inner_text() and stored(record, "Case") == {}
    assert cell(page, "Case", "price").input_value() == "40" and page.locator("[data-scenario-clash]").count() == 0
    page.locator("[data-frame-save]").click()
    status(page, "Saved")
    assert stored(record, "Case") == {"tariff_eur_mwh": 40} and saved_text(context, live_server, record) == "1525"


def test_a_project_change_and_a_scenario_typed_here_are_saved_by_one_press(opened, live_server):  # noqa: F811
    context, page, record = opened(at="scenarios")
    page.set_default_timeout(20000)
    page.wait_for_selector("[data-scenario-grid='ready']")
    new_scenario(page, "Case")
    go(page, "production")
    set_field(page, HOURS, "1530")
    go(page, "scenarios")
    page.wait_for_selector("[data-scenario-grid='ready']")
    cell(page, "Case", "price").fill("40")
    page.locator("[data-frame-save]").click()
    status(page, "Saved")
    assert stored(record, "Case") == {"tariff_eur_mwh": 40} and saved_text(context, live_server, record) == "1530"
    assert page.locator("[data-scenario-clash]").count() == 0


def test_a_scenario_changed_elsewhere_between_two_steps_of_one_save_is_not_overwritten(opened, live_server):  # noqa: F811
    """The first step of this Save makes a new version of the project. That is ours; the change of the scenario is not."""
    from app.persistence.scenarios_repository import update_scenario_overrides
    context, page, record = opened(at="scenarios")
    page.set_default_timeout(20000)
    page.wait_for_selector("[data-scenario-grid='ready']")
    new_scenario(page, "Case")
    new_scenario(page, "In use")
    go(page, "production")
    set_field(page, HOURS, "1530")
    go(page, "scenarios")
    page.wait_for_selector("[data-scenario-grid='ready']")
    cell(page, "Case", "price").fill("40")
    scenario = next(s for s in list_scenarios(record.user_id, record.project_id) if s.scenario_name == "Case")
    theirs = {"rev_co2_enabled": "true", "rev_co2_price_eur_mwh": "9.0"}
    update_scenario_overrides(record.user_id, scenario.scenario_id, theirs)
    page.locator("[data-frame-save]").click()
    page.wait_for_selector("[data-scenario-clash]")
    page.wait_for_selector("[data-save-report='refused']")
    assert "Case: co2 certificate price changed" in page.locator("[data-scenario-clash]").inner_text()
    assert stored(record, "Case") == theirs and cell(page, "Case", "price").input_value() == "40"


def test_a_save_made_here_does_not_hide_what_someone_else_changed_before_it(opened, live_server):  # noqa: F811
    """The newest version of the project is ours, but it was made on theirs. The table still says what they changed."""
    context, page, record = opened(at="scenarios")
    page.set_default_timeout(20000)
    page.wait_for_selector("[data-scenario-grid='ready']")
    new_scenario(page, "Case")
    stage_tax_limit(page)
    go(page, "scenarios")
    cell(page, "Case", "co2").fill("3")
    _base_price(page, record, 77)
    page.locator("[data-frame-save]").click()
    page.wait_for_selector("[data-save-report='refused']")
    if page.locator("[data-scenario-clash]").count() == 0:
        page.locator("[data-frame-save]").click()                                                     # the tax terms are stored now, on top of the new price
    page.wait_for_selector("[data-scenario-clash]")
    assert "Base, contract price: was " in page.locator("[data-scenario-clash]").inner_text() and "now 77" in page.locator("[data-scenario-clash]").inner_text()
    assert "rev_co2_price_eur_mwh" not in stored(record, "Case") and cell(page, "Case", "co2").input_value() == "3"
    page.wait_for_function("() => !document.querySelector('[data-frame-save]').disabled")
    page.locator("[data-scenario-mine]").click()
    page.locator("[data-frame-save]").click()
    page.wait_for_function("() => document.querySelector('[data-frame-header]').dataset.unsaved === '0'")
    assert stored(record, "Case")["rev_co2_price_eur_mwh"] == "3.0"


@pytest.mark.parametrize("why", ["contract", "removed"])
def test_a_typed_price_whose_box_is_gone_stays_visible_until_the_user_lets_it_go(opened, live_server, why):  # noqa: F811
    from app.persistence.scenarios_repository import archive_scenario
    context, page, record = opened(at="scenarios")
    page.set_default_timeout(20000)
    page.wait_for_selector("[data-scenario-grid='ready']")
    new_scenario(page, "Case")
    if why == "removed":
        new_scenario(page, "In use")
    cell(page, "Case", "price").fill("40")
    if why == "contract":
        other = elsewhere(context, live_server, record, "inputs/revenue")
        add_contract(other, share="100", price="61")
        other.locator("[data-frame-save]").click()
        status(other, "Saved")
    else:
        archive_scenario(record.user_id, next(s for s in list_scenarios(record.user_id, record.project_id) if s.scenario_name == "Case").scenario_id)
    page.locator("[data-frame-save]").click()
    left = page.locator("[data-scenario-homeless]")
    left.wait_for()
    assert "Case, contract price: yours 40" in left.inner_text()
    assert all("tariff_eur_mwh" not in (s.overrides or {}) for s in list_scenarios(record.user_id, record.project_id))
    page.wait_for_selector("[data-save-report='refused']")
    assert page.locator("[data-frame-header]").get_attribute("data-unsaved") == "1"
    page.locator("[data-frame-save]").click()                                                         # it is not forgotten by another press
    page.wait_for_function("() => document.querySelector('[data-save-report]')?.textContent.includes('no box in the table')")
    page.locator("[data-scenario-leave]").click()
    left.wait_for(state="detached")
    page.wait_for_function("() => document.querySelector('[data-frame-header]').dataset.unsaved === '0'")


def test_a_scenario_goes_back_to_the_projects_own_tax_and_a_removed_one_stays_listed(opened, live_server):  # noqa: F811
    context, page, record = opened(at="scenarios")
    page.set_default_timeout(20000)
    page.wait_for_selector("[data-scenario-grid='ready']")
    new_scenario(page, "Own tax")
    stage_tax_limit(page)
    page.locator("[data-frame-save]").click()
    status(page, "Saved")
    assert "interest_tax_config_json" in stored(record, "Own tax")
    go(page, "scenarios")
    before = runs(context, live_server, record)
    page.locator("[data-scenario-reset='Own tax|interest']").click()
    status(page, "1 change not saved")
    page.locator("button[aria-label='Keep interest that lowers the tax of Own tax']").click()                # taken back: nothing to save
    page.wait_for_function("() => document.querySelector('[data-frame-save]').disabled")
    page.locator("[data-scenario-reset='Own tax|interest']").click()
    assert "Same as base after Save" in page.locator("[data-scenario-let-go]").inner_text()
    page.locator("[data-frame-save]").click()
    status(page, "Saved")
    page.wait_for_selector("[data-scenario-reset]", state="detached")
    assert stored(record, "Own tax") == {} and runs(context, live_server, record) == before
    page.locator("button[aria-label='Remove scenario Own tax']").click()
    page.locator("dialog button, [role='dialog'] button", has_text="Remove scenario").click()
    page.wait_for_selector("[data-removed-scenarios]")
    page.locator("[data-removed-scenarios] summary").click()
    assert "Own tax" in page.locator("[data-removed-scenarios]").inner_text()
    page.wait_for_selector("[data-scenario-column='Own tax']", state="detached")                             # the table is a read of its own and may arrive later
    assert axe_violations(page) == []
