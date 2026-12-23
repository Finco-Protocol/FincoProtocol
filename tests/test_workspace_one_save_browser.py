"""B2: the one Save of the new workspace, in real Chromium on the full app. Everything that is open travels in one request."""
from __future__ import annotations

import json

import pytest

from tests.model_react_mvp_acceptance import api, runs
from tests.test_finco53d_cost_browser import _fill_itemized
from tests.test_workspace_battery_browser import battery, contract, live, workspace  # noqa: F401
from tests.test_workspace_frame_browser import (  # noqa: F401
    CAPACITY, HOURS, NAME, SAVE_ALL, add_contract, content_hash, contingency, elsewhere, frame, go, opened, set_field, sheet_value, stage_tax_limit, status, stored,
)
from tests.test_workflow_c_browser_v1 import browser, live_server  # noqa: F401


def writes(page):
    """Every request of the page that changes something (reads by POST are not listed)."""
    seen = []
    page.on("request", lambda r: seen.append((r.url.split("/v2/")[1].split("?")[0], r.post_data)) if r.method == "POST" and "review" not in r.url else None)
    return seen


def nothing_left(page):
    page.wait_for_function("() => document.querySelector('[data-frame-header]').dataset.unsaved === '0'")


def fill_every_page(page):
    """Name, capacity, hours, contract, CO2 price, contingency, a cost by year, tax terms and co-investor terms or a scenario price."""
    set_field(page, NAME, "All together")
    set_field(page, CAPACITY, "61")
    go(page, "production")
    set_field(page, HOURS, "1533")
    page.evaluate("location.hash = 'inputs/opex/years'")
    page.wait_for_selector("[data-cost-years='ready']")
    page.locator("[data-cost-line]").first.locator("[data-cost-cell]").nth(1).locator("input").fill("44")
    stage_tax_limit(page)
    add_contract(page, share="100", price="61")
    contingency(page).fill("6")


def test_every_page_is_saved_in_one_request_and_read_back_without_a_run(opened, live_server):  # noqa: F811
    context, page, record = opened(at="inputs/project")
    seen = writes(page)
    fill_every_page(page)
    page.locator("[data-frame-save]").click()
    status(page, "Saved. Not run yet")
    nothing_left(page)
    assert [url for url, _ in seen if url != "workbook/contracts/review"] == ["workbook/save-all"], [u for u, _ in seen]
    body = json.loads(seen[-1][1])
    assert {d["key"] for d in body["workspace_documents"]} == {"project_name", "capacity", "interest_tax", "contingency_capex"}
    assert body["contracts_json"] and body["opex_annual_exceptions_json"] and [c["field_id"] for c in body["cells"]] == [HOURS]
    draft = stored(record)
    assert float(draft["p50_hours"]) == 1533 and float(draft["capacity_mw"]) == 61
    assert json.loads(draft["interest_tax_config_json"])["atad_ebitda_pct"] == 30
    assert json.loads(draft["opex_annual_exceptions_json"])["overrides"][0]["amount_keur"] == 44
    assert sheet_value(context, live_server, record, NAME) == "All together"
    assert runs(context, live_server, record) == []
    page.reload()
    page.wait_for_selector("[data-frame-header]")
    go(page, "tax")
    assert page.locator("[data-tax-interest='ebitda']").input_value() == "30"
    assert contingency(page).input_value() == "6"


def test_one_refused_part_keeps_everything_and_the_second_save_stores_all(opened, live_server):  # noqa: F811
    context, page, record = opened(at="inputs/project")
    fill_every_page(page)
    before = stored(record)
    other = elsewhere(context, live_server, record, "inputs/tax")                  # someone else saves other tax terms meanwhile
    stage_tax_limit(other)
    other.locator("[data-tax-interest='ebitda']").fill("20")
    other.locator("[data-frame-save]").click()
    status(other, "Saved. Not run yet")
    page.locator("[data-frame-save]").click()
    report = page.locator("[data-save-report='refused']")
    report.wait_for()
    assert report.get_attribute("data-saved") == "" and "Not saved." in report.inner_text() and "Someone else changed the interest tax terms" in report.inner_text()
    assert page.locator("[data-save-link]").evaluate_all("els => els.map(e => e.dataset.saveLink)") == ["tax"]
    after = stored(record)
    assert {k for k in before.keys() | after.keys() if before.get(k) != after.get(k)} == {"interest_tax_config_json"}
    assert page.locator("[data-frame-header]").get_attribute("data-unsaved") != "0"
    page.locator("[data-save-link='tax']").click()
    page.locator("[data-tax-keep]").click()
    page.locator("[data-tax-keep]").wait_for(state="detached")
    page.locator("[data-frame-save]").click()
    status(page, "Saved. Not run yet")
    nothing_left(page)
    draft = stored(record)
    assert json.loads(draft["interest_tax_config_json"])["atad_ebitda_pct"] == 30 and float(draft["capacity_mw"]) == 61 and float(draft["p50_hours"]) == 1533


def test_every_refused_part_is_listed_with_its_page(opened, live_server):  # noqa: F811
    _context, page, record = opened(at="inputs/project")
    fill_every_page(page)
    before = stored(record)
    problems = [{"document": "interest_tax", "page": "Tax", "code": "X_LIMIT", "message": "The limit is not possible.", "reload": False},
                {"document": "contingency_capex", "page": "Costs", "code": "X_PCT", "message": "The percentage is not possible.", "reload": False}]
    page.route(SAVE_ALL, lambda r: r.fulfill(status=422, content_type="application/json",
                                             body=json.dumps({"ok": False, "code": "X_LIMIT", "message": "The limit is not possible.", "problems": problems})))
    page.locator("[data-frame-save]").click()
    page.locator("[data-save-problems]").wait_for()
    assert [t.split("\n")[0] for t in page.locator("[data-save-problems] li").all_inner_texts()] == ["Tax: The limit is not possible.", "Costs: The percentage is not possible."]
    assert page.locator("[data-save-link]").evaluate_all("els => els.map(e => e.dataset.saveLink)") == ["costs", "tax"]
    assert stored(record) == before
    page.unroute(SAVE_ALL)
    page.locator("[data-frame-save]").click()
    status(page, "Saved. Not run yet")
    nothing_left(page)


@pytest.mark.parametrize("arrived", [True, False])
def test_a_lost_reply_is_checked_once_for_all_parts(opened, live_server, arrived):  # noqa: F811
    context, page, record = opened(at="inputs/project")
    fill_every_page(page)
    before = content_hash(context, live_server, record)

    def lose(route):
        if arrived:
            route.fetch()
        route.abort()
    page.route(SAVE_ALL, lose)
    page.locator("[data-frame-save]").click()
    page.wait_for_selector("[data-check-now]")
    assert page.locator("[data-frame-save-run]").is_disabled()
    page.unroute(SAVE_ALL)
    page.locator("[data-check-now]").click()
    if arrived:
        status(page, "Saved. Not run yet")
        nothing_left(page)
        assert content_hash(context, live_server, record) != before
    else:
        page.wait_for_selector("[data-frame-note='error']")
        assert content_hash(context, live_server, record) == before
        page.locator("[data-frame-save]").click()
        status(page, "Saved. Not run yet")
        nothing_left(page)
    draft = stored(record)
    assert float(draft["capacity_mw"]) == 61 and json.loads(draft["interest_tax_config_json"])["atad_ebitda_pct"] == 30


def test_market_and_co2_prices_and_scenario_prices_join(opened, live_server):  # noqa: F811
    context, page, record = opened()
    from tests.test_workspace_scenarios_browser import cell, new_scenario
    go(page, "scenarios")
    new_scenario(page, "Low")
    cell(page, "Low", "price").fill("41")
    status(page, "1 change not saved")
    go(page, "revenue")
    page.locator("[data-merchant-toggle]").click()
    years = page.locator("[data-merchant-year-input]")
    years.first.wait_for()
    for i in range(years.count()):
        years.nth(i).fill("77")
    page.locator("[data-co2-toggle]").click()
    page.locator("[data-co2-enabled-select]").select_option("true")
    page.locator("[data-co2-scalar-input]").fill("3")
    seen = writes(page)
    page.locator("[data-frame-save]").click()
    status(page, "Saved. Not run yet")
    nothing_left(page)
    assert [url for url, _ in seen] == ["workbook/save-all"]
    assert {d["key"] for d in json.loads(seen[0][1])["workspace_documents"]} == {"merchant_curve", "co2_curve", "scenarios"}
    from tests.test_workspace_scenarios_browser import stored as scenario
    assert scenario(record, "Low")["tariff_eur_mwh"] == 41


def test_the_battery_plan_and_its_cost_lines_are_saved_together_after_the_cost_basis_was_confirmed(battery):  # noqa: F811
    _, page, code = battery
    page.locator("[data-bess-ack]").check()
    page.locator("[data-frame-save]").click()
    status(page, "Saved")
    nothing_left(page)
    seen = writes(page)
    page.evaluate("document.querySelectorAll('.wsf-page details').forEach((d) => { d.open = true })")
    page.locator("[data-bess-field='variable_om']").fill("0.5")
    go(page, "costs")
    _fill_itemized(page)
    page.locator("[data-frame-save]").click()
    confirm = page.locator("[data-bess-cost-ack='true']")
    confirm.wait_for()
    assert contract(code)["variable_om_eur_per_dc_mwh"] == 0 and not workspace(code).draft_snapshot.get("bess_cost_items_json")   # nothing is stored yet
    page.locator("[data-bess-cost-ack-check='true']").check()
    page.locator("[data-bess-cost-ack-save='true']").click()
    page.wait_for_selector("[data-bess-cost-agreed]")
    page.locator("[data-frame-save]").click()
    status(page, "Saved")
    nothing_left(page)
    assert [u for u, _ in seen] == ["workbook/save-all"] * 2                     # the answer to the question goes with the same documents
    assert json.loads(workspace(code).draft_snapshot["bess_cost_items_json"])["mode"] == "ITEMIZED"
    assert contract(code)["variable_om_eur_per_dc_mwh"] == 0.5
    from tests.test_workspace_battery_browser import runs as battery_runs
    assert battery_runs(code) == 0
