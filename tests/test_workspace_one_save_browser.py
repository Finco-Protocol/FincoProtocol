"""B2: the one Save of the new workspace, in real Chromium on the full app. Everything that is open travels in one request."""
from __future__ import annotations

import json

import pytest

from tests.model_react_mvp_acceptance import api, runs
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


@pytest.mark.parametrize("wait", [False, True])
@pytest.mark.parametrize("arrived", [True, False])
def test_a_lost_reply_is_checked_once_for_all_parts(opened, live_server, arrived, wait):  # noqa: F811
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
    if wait:                     # a user takes a moment; the project may be read again before the answer is checked
        page.wait_for_timeout(2500)
        page.locator("[data-ppa-editor='empty']").wait_for(state="detached" if arrived else "attached")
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


def test_a_check_that_could_not_read_one_part_goes_on_with_that_part_only(opened, live_server):  # noqa: F811
    _context, page, record = opened(at="inputs/project")
    fill_every_page(page)
    page.route(SAVE_ALL, lambda route: (route.fetch(), route.abort()))
    page.locator("[data-frame-save]").click()
    page.wait_for_selector("[data-check-now]")
    page.unroute(SAVE_ALL)
    tax = "**/v2/model-react/tax/interest*"
    page.route(tax, lambda route: route.abort())
    page.locator("[data-check-now]").click()
    page.wait_for_selector("[data-frame-note='error']:has-text('Not confirmed yet')")
    page.locator("[data-ppa-editor='empty']").wait_for(state="detached")     # the contract was confirmed and the project read again
    page.unroute(tax)
    page.locator("[data-check-now]").click()
    status(page, "Saved. Not run yet")
    nothing_left(page)
    assert json.loads(stored(record)["interest_tax_config_json"])["atad_ebitda_pct"] == 30


@pytest.mark.parametrize("lost", [False, True])
def test_market_and_co2_prices_and_scenario_prices_join(opened, live_server, lost):  # noqa: F811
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
    if lost:                     # stored, the answer is lost, and the user checks a moment later
        page.route(SAVE_ALL, lambda route: (route.fetch(), route.abort()))
    page.locator("[data-frame-save]").click()
    if lost:
        page.wait_for_selector("[data-check-now]")
        page.unroute(SAVE_ALL)
        page.wait_for_timeout(2500)
        page.locator("[data-check-now]").click()
    status(page, "Saved. Not run yet")
    nothing_left(page)
    assert [url for url, _ in seen] == ["workbook/save-all"] + (["workbook/save-all/outcome"] if lost else [])       # the check only asks; it sends nothing again
    assert not lost or json.loads(seen[1][1]) == json.loads(seen[0][1])
    assert {d["key"] for d in json.loads(seen[0][1])["workspace_documents"]} == {"merchant_curve", "co2_curve", "scenarios"}
    from tests.test_workspace_scenarios_browser import stored as scenario
    assert scenario(record, "Low")["tariff_eur_mwh"] == 41


def test_a_saved_part_that_cannot_be_read_back_is_checked_and_never_blocks_the_page(opened, live_server):  # noqa: F811
    context, page, record = opened(at="inputs/project")
    fill_every_page(page)
    go(page, "revenue")
    page.locator("[data-co2-toggle]").click()
    page.locator("[data-co2-enabled-select]").select_option("true")
    page.locator("[data-co2-scalar-input]").fill("3")
    curves = "**/v2/model-react/revenue/curves*"
    cut = []

    def stored_then_cut(route):                          # the server stores everything; the next read of the prices is lost
        reply = route.fetch()
        page.route(curves, lambda r: (cut.append(1), r.abort()))
        route.fulfill(response=reply)
    page.route(SAVE_ALL, stored_then_cut)
    page.locator("[data-frame-save]").click()
    page.wait_for_selector("[data-check-now]")
    assert cut and page.locator("[data-frame-save-run]").is_disabled()
    assert float(stored(record)["rev_co2_price_eur_mwh"]) == 3
    page.unroute(SAVE_ALL); page.unroute(curves)
    page.locator("[data-check-now]").click()
    status(page, "Saved. Not run yet")
    nothing_left(page)


# ── 552-01: how the server saves is known before anything is counted or sent ──

WORKSPACE = "**/v2/model-react/workspace?*"


class Held:
    """The page is drawn from the first answer; every later question how the server saves waits until the test lets it through."""

    def __init__(self, page):
        self.page, self.waiting, self.open, self.first = page, [], False, True
        page.route(WORKSPACE, self)

    def __call__(self, route):
        if self.first or self.open:
            self.first = False
            route.fallback()
        else:
            self.waiting.append(route)

    def release(self, answer=lambda route: route.fallback()):
        self.open = True
        for route in self.waiting:
            answer(route)
        self.waiting = []


@pytest.fixture
def early(browser, live_server, frame, request):  # noqa: F811
    """A project on which the answer about saving has not arrived yet."""
    from tests.test_workspace_frame_browser import session
    context, page, record, errors = session(browser, live_server, f"early-{request.node.name}"[:60], "solar")
    held = Held(page)
    page.goto(f"{live_server}/v2/model-react/{record.project_code}#inputs/project")
    page.wait_for_selector("[data-frame-header]", timeout=30000)
    yield context, page, record, held
    page.unroute_all(behavior="ignoreErrors")
    assert [e for e in errors if "Failed to load resource" not in e] == []      # the refusals and lost answers of these tests
    context.close()


def two_editors(page, cells):
    """Two editors that join; with ``cells`` also a changed field."""
    stage_tax_limit(page)
    contingency(page).fill("6")
    if cells:
        go(page, "production")
        set_field(page, HOURS, "1533")
    return {"interest_tax", "contingency_capex"}


def press(page, how):
    if how == "button":
        page.locator("[data-frame-save]").click()
    elif how == "twice":
        page.locator("[data-frame-save]").evaluate("b => { b.click(); b.click(); }")
        page.keyboard.press("Control+s")
    else:
        page.keyboard.press("Control+s")


@pytest.mark.parametrize("cells,how", [(False, "button"), (True, "button"), (False, "keyboard"), (True, "twice")])
def test_a_save_pressed_before_the_server_said_how_waits_and_is_one_request(early, cells, how):  # noqa: F811
    _context, page, record, held = early
    documents = two_editors(page, cells)
    seen, before = writes(page), stored(record)
    press(page, how)
    page.wait_for_timeout(1500)
    assert held.waiting and seen == [] and stored(record) == before
    held.release()
    status(page, "Saved. Not run yet")
    nothing_left(page)
    assert [url for url, _ in seen] == ["workbook/save-all"]
    body = json.loads(seen[0][1])
    assert {d["key"] for d in body["workspace_documents"]} == documents and [c["field_id"] for c in body["cells"]] == ([HOURS] if cells else [])
    assert json.loads(stored(record)["interest_tax_config_json"])["atad_ebitda_pct"] == 30


@pytest.mark.parametrize("cells", [False, True])
def test_a_refusal_after_a_late_answer_leaves_every_part_unsaved(early, live_server, cells):  # noqa: F811
    context, page, record, held = early
    two_editors(page, cells)
    other = elsewhere(context, live_server, record, "inputs/tax")
    stage_tax_limit(other)
    other.locator("[data-tax-interest='ebitda']").fill("20")
    other.locator("[data-frame-save]").click()
    status(other, "Saved. Not run yet")
    seen, before = writes(page), stored(record)
    page.locator("[data-frame-save]").click()
    page.wait_for_timeout(500)
    assert seen == []
    held.release()
    page.locator("[data-save-report='refused'], [data-frame-note='error']").first.wait_for()
    assert [url for url, _ in seen if url != "workbook/save-all"] == [] and len(seen) <= 1, [u for u, _ in seen]
    assert stored(record) == before and page.locator("[data-frame-header]").get_attribute("data-unsaved") != "0"
    assert contingency(page).input_value() == "6"
    if cells:
        go(page, "production")
        assert page.locator(f"[data-field-id='{HOURS}']:visible").input_value() == "1533"


@pytest.mark.parametrize("answer", ["no answer", "error", "not understood"])
def test_when_the_server_cannot_say_how_it_saves_nothing_is_sent(early, answer):  # noqa: F811
    _context, page, record, held = early
    two_editors(page, False)
    seen, before = writes(page), stored(record)

    def broken(route):
        if answer == "no answer":
            route.abort()
        elif answer == "error":
            route.fulfill(status=500, content_type="application/json", body='{"ok": false, "code": "INTERNAL"}')
        else:
            reply = route.fetch()
            body = reply.json()
            body["save_all"]["workspace_documents"] = "all"
            route.fulfill(response=reply, body=json.dumps(body))
    page.route(WORKSPACE, broken)
    held.release(broken)
    page.locator("[data-frame-save]").click()
    page.locator("[data-frame-note='error']").wait_for()
    assert "Not saved. The server did not say how this project is saved. Your changes are kept." in page.locator("[data-frame-note='error']").inner_text()
    assert seen == [] and stored(record) == before
    page.unroute(WORKSPACE, broken)
    page.locator("[data-frame-save]").click()                      # the next press asks again
    status(page, "Saved. Not run yet")
    nothing_left(page)
    assert [url for url, _ in seen] == ["workbook/save-all"]


def test_an_older_server_says_before_the_save_that_the_pages_are_saved_one_after_the_other(opened, live_server):  # noqa: F811
    _context, page, record = opened(at="inputs/project", older_server=True)
    stage_tax_limit(page)
    assert page.locator("[data-save-plan]").count() == 0                # one part is one request
    contingency(page).fill("6")
    notice = page.locator("[data-save-plan]")
    notice.wait_for()
    assert notice.inner_text() == "These changes cannot be saved in one step. One after the other: Tax, Costs. If one is refused, the ones before it stay saved."
    seen = writes(page)
    page.locator("[data-frame-save]").click()
    status(page, "Saved. Not run yet")
    nothing_left(page)
    assert len(seen) == 2 and all("save-all" not in url for url, _ in seen)
    notice.wait_for(state="detached")


def test_an_older_server_found_out_only_by_the_save_is_told_before_anything_is_sent(early):  # noqa: F811
    from tests.test_workspace_frame_browser import without_joint_save
    _context, page, record, held = early
    two_editors(page, False)
    seen, before = writes(page), stored(record)
    page.locator("[data-frame-save]").click()
    page.route(WORKSPACE, without_joint_save)
    held.release(without_joint_save)
    page.locator("[data-save-plan]").wait_for()
    assert "Press Save again" in page.locator("[data-frame-note='error']").inner_text().replace("press", "Press")
    assert seen == [] and stored(record) == before
    page.locator("[data-frame-save]").click()
    status(page, "Saved. Not run yet")
    nothing_left(page)
    assert len(seen) == 2


def test_the_late_answer_of_another_project_does_not_decide_how_this_one_is_saved(early, live_server):  # noqa: F811
    from app.services.reference_seed_service import create_reference_seeded_project
    from tests.test_workspace_frame_browser import without_joint_save
    context, page, record, held = early
    second = create_reference_seeded_project(user_id=record.user_id, requested_name="The second one", template_source="generic_solar_reference", capacity_mw=20)
    page.wait_for_timeout(300)
    late, held.waiting, held.open = held.waiting, [], True
    assert late
    page.locator("[data-nav-my-projects]").first.click()
    page.locator(f"[data-open-project='{second.project_code}']").click()
    page.wait_for_function("name => document.querySelector('[data-bar-project]')?.textContent === name", arg=second.project_name)
    before = stored(record)
    for route in late:
        without_joint_save(route)                                  # the first project was on an older server
    documents, seen = two_editors(page, False), writes(page)
    assert page.locator("[data-save-plan]").count() == 0
    page.locator("[data-frame-save]").click()
    status(page, "Saved. Not run yet")
    nothing_left(page)
    assert [url for url, _ in seen] == ["workbook/save-all"]
    body = json.loads(seen[0][1])
    assert body["project"] == second.project_code and {d["key"] for d in body["workspace_documents"]} == documents
    assert stored(record) == before


# ── 552-02: the payment plan by month ──

def stage_plan(page, shape="FRONT_LOADED"):
    """A plan for every cost, on the Costs page."""
    page.evaluate("location.hash = 'inputs/capex/monthly'")
    bulk = page.locator("[data-capex-bulk-shape]")
    bulk.wait_for()
    bulk.select_option(shape)
    page.locator("[data-capex-bulk-apply]").click()


def test_the_payment_plan_is_saved_in_the_one_request(opened, live_server):  # noqa: F811
    context, page, record = opened(at="inputs/project")
    stage_tax_limit(page)
    stage_plan(page)
    seen = writes(page)
    assert page.locator("[data-save-plan]").count() == 0
    page.locator("[data-frame-save]").click()
    status(page, "Saved. Not run yet")
    nothing_left(page)
    assert [url for url, _ in seen] == ["workbook/save-all"]
    body = json.loads(seen[0][1])
    assert body["profile_json"] and body["profile_base_token"] and [d["key"] for d in body["workspace_documents"]] == ["interest_tax"]
    rows = api(context, live_server, f"/v2/model-react/capex/profiles?project={record.project_code}")["saved"]["rows"]
    assert rows and {r["shape"] for r in rows.values()} == {"FRONT_LOADED"}


@pytest.mark.parametrize("slow", ["none", "first", "later"])
def test_a_refusal_of_another_part_keeps_the_payment_plan_and_the_next_save_stores_it(opened, live_server, slow):  # noqa: F811
    context, page, record = opened(at="inputs/project")
    stage_tax_limit(page)
    stage_plan(page)
    other = elsewhere(context, live_server, record, "inputs/tax")
    stage_tax_limit(other)
    other.locator("[data-tax-interest='ebitda']").fill("20")
    other.locator("[data-frame-save]").click()
    status(other, "Saved. Not run yet")
    seen, reads = writes(page), []

    def late(route):                                                           # the plan is read more than once at the same time
        reads.append(route)
        if slow == "first" and len(reads) == 1 or slow == "later" and len(reads) > 1:
            page.wait_for_timeout(900)
        route.continue_()
    page.route("**/v2/model-react/capex/profiles?*", late)
    page.locator("[data-frame-save]").click()
    page.locator("[data-save-report='refused']").wait_for()
    assert [url for url, _ in seen] == ["workbook/save-all"]
    plan = f"/v2/model-react/capex/profiles?project={record.project_code}"
    assert api(context, live_server, plan)["saved"]["rows"] == {}
    go(page, "tax")
    page.locator("[data-tax-keep]").click()
    page.locator("[data-tax-keep]").wait_for(state="detached")
    page.locator("[data-frame-save]").click()
    status(page, "Saved. Not run yet")
    nothing_left(page)
    assert api(context, live_server, plan)["saved"]["rows"] and json.loads(stored(record)["interest_tax_config_json"])["atad_ebitda_pct"] == 30


def test_an_older_answer_never_replaces_a_newer_version_of_the_payment_plan(opened, live_server):  # noqa: F811
    """After a refusal the plan is read twice at the same time. One answer is held; meanwhile someone else stores another plan and the
    page reads that. The held, older answer must not clear the note that the plan was changed."""
    context, page, record = opened(at="inputs/project")
    stage_tax_limit(page)
    stage_plan(page)
    other = elsewhere(context, live_server, record, "inputs/tax")
    stage_tax_limit(other)
    other.locator("[data-tax-interest='ebitda']").fill("20")
    other.locator("[data-frame-save]").click()
    status(other, "Saved. Not run yet")
    held, going = [], []
    page.route("**/v2/model-react/capex/profiles?*", lambda route: route.continue_() if going else held.append(route))
    page.locator("[data-frame-save]").click()
    page.wait_for_timeout(2000)
    assert len(held) > 1
    older = held[0].fetch()                                                    # the state between the two changes
    stage_plan(other, "BACK_LOADED")
    status(other, "not saved")
    other.locator("[data-frame-save]").click()
    status(other, "Saved. Not run yet")
    going.append(True)
    for route in held[1:]:
        route.continue_()
    page.wait_for_timeout(1000)
    held[0].fulfill(response=older)
    page.locator("[data-save-report='refused']").wait_for()
    page.evaluate("location.hash = 'inputs/capex/monthly'")
    page.locator("[data-pr2b-stale]:visible").wait_for()
    plan = f"/v2/model-react/capex/profiles?project={record.project_code}"
    assert {r["shape"] for r in api(context, live_server, plan)["saved"]["rows"].values()} == {"BACK_LOADED"}


@pytest.mark.parametrize("arrived", [True, False])
def test_a_lost_answer_about_the_payment_plan_is_settled(opened, live_server, arrived):  # noqa: F811
    context, page, record = opened(at="inputs/project")
    stage_tax_limit(page)
    stage_plan(page)
    page.route(SAVE_ALL, lambda route: (route.fetch() if arrived else None, route.abort()))
    page.locator("[data-frame-save]").click()
    page.wait_for_selector("[data-check-now]")
    page.unroute(SAVE_ALL)
    page.locator("[data-check-now]").click()
    page.wait_for_selector(f"[data-frame-note='{'ok' if arrived else 'error'}']")
    rows = f"/v2/model-react/capex/profiles?project={record.project_code}"
    if not arrived:
        assert api(context, live_server, rows)["saved"]["rows"] == {}
        page.locator("[data-frame-save]").click()
        status(page, "Saved. Not run yet")
    nothing_left(page)
    assert api(context, live_server, rows)["saved"]["rows"]


def test_a_plan_of_a_cost_no_longer_used_is_removed_by_the_one_save_after_the_user_agreed(opened, live_server):  # noqa: F811
    from app.persistence.db import get_cursor
    from app.persistence.capex_sub_lines import create_sub_line, soft_delete_sub_line
    context, page, record = opened(at="inputs/project")
    with get_cursor() as cur:
        gone = [create_sub_line(cur, project_id=record.project_id, parent_category_code="C.02", label=label, amount_keur=50.0) for label in ("Stays", "Goes")][1]
    page.reload()
    page.wait_for_selector("[data-frame-header]")
    stage_plan(page)
    page.locator("[data-frame-save]").click()
    status(page, "Saved. Not run yet")
    nothing_left(page)
    assert "The plan is saved" in page.locator("[data-capex-status]").inner_text() and "Save at the top" in page.locator("[data-pr2b-draft-state]").inner_text()
    plan = f"/v2/model-react/capex/profiles?project={record.project_code}"
    rows = api(context, live_server, plan)["saved"]["rows"]
    assert any(gone.sub_line_id in k or gone.business_code in k for k in rows), rows
    with get_cursor() as cur:
        assert soft_delete_sub_line(cur, project_id=record.project_id, sub_line_id=gone.sub_line_id)
    page.reload()
    page.wait_for_selector("[data-frame-header]")
    stage_tax_limit(page)
    stage_plan(page, "BACK_LOADED")
    seen, before = writes(page), stored(record)
    page.locator("[data-frame-save]").click()
    page.locator("[data-wf-dialog]").wait_for()
    assert "no longer used" in page.locator("[data-wf-dialog]").inner_text() and seen == [] and stored(record) == before
    page.get_by_role("button", name="Remove with the next Save").click()
    assert seen == []                                                          # agreeing stores nothing by itself
    stage_plan(page, "FRONT_LOADED")                                           # the plan is taken back: the agreement goes with it
    page.wait_for_function("() => document.querySelector('[data-frame-header]').dataset.unsaved === '1'")
    stage_plan(page, "BACK_LOADED")
    page.wait_for_function("() => document.querySelector('[data-frame-header]').dataset.unsaved !== '1'")
    page.locator("[data-frame-save]").click()
    page.locator("[data-wf-dialog]").wait_for()
    assert seen == [] and stored(record) == before
    page.get_by_role("button", name="Remove with the next Save").click()
    page.locator("[data-frame-save]").click()
    status(page, "Saved. Not run yet")
    nothing_left(page)
    rows = api(context, live_server, plan)["saved"]["rows"]
    assert [url for url, _ in seen] == ["workbook/save-all"] and not any(gone.sub_line_id in k or gone.business_code in k for k in rows) and {r["shape"] for r in rows.values()} == {"BACK_LOADED"}


def test_a_question_that_hangs_is_asked_again_by_the_next_press(early):  # noqa: F811
    _context, page, record, held = early
    two_editors(page, False)
    seen, before = writes(page), stored(record)
    page.locator("[data-frame-save]").click()
    page.locator("[data-frame-note='error']").wait_for()
    assert "did not say how this project is saved" in page.locator("[data-frame-note='error']").inner_text() and seen == [] and stored(record) == before
    held.open = True                                                          # the first question is still without an answer
    stuck = held.waiting
    page.locator("[data-frame-save]").click()
    page.wait_for_timeout(300)
    page.wait_for_function("() => !document.querySelector('[data-frame-save]')?.disabled || document.querySelector('[data-frame-header]').dataset.unsaved === '0'", timeout=20000)
    page.locator("[data-frame-header][data-unsaved='0']").wait_for() if page.locator("[data-frame-header][data-unsaved='0']").count() else page.locator("[data-frame-save]").click()
    status(page, "Saved. Not run yet")
    nothing_left(page)
    assert stuck and [url for url, _ in seen] == ["workbook/save-all"]


def test_with_the_plan_switched_off_on_the_server_its_own_request_is_announced_first(opened, live_server, monkeypatch):  # noqa: F811
    monkeypatch.setenv("FINCO_SAVE_ALL_PROFILE_ENABLED", "0")
    context, page, record = opened(at="inputs/project")
    set_field(page, NAME, "Two requests")
    stage_tax_limit(page)
    stage_plan(page)
    page.locator("[data-save-plan]").wait_for()
    assert page.locator("[data-save-plan]").inner_text() == ("These changes cannot be saved in one step. First Project, Tax together, then one after the other: "
                                                            "Costs (payment plan by month). If one is refused, the ones before it stay saved.")
    seen = writes(page)
    page.locator("[data-frame-save]").click()
    status(page, "Saved. Not run yet")
    nothing_left(page)
    assert [url for url, _ in seen][0] == "workbook/save-all" and len(seen) == 2 and "profile_json" not in json.loads(seen[0][1])
    assert api(context, live_server, f"/v2/model-react/capex/profiles?project={record.project_code}")["saved"]["rows"]


@pytest.mark.parametrize("released", ["1", "0"])
def test_an_unfinished_plan_stops_the_save_before_anything_is_sent(opened, live_server, monkeypatch, released):  # noqa: F811
    monkeypatch.setenv("FINCO_SAVE_ALL_PROFILE_ENABLED", released)
    _context, page, record = opened(at="inputs/project")
    stage_tax_limit(page)
    page.evaluate("location.hash = 'inputs/capex/monthly'")
    page.locator("[data-capex-shape]").first.select_option("EXPLICIT")       # percentages by month are still empty
    seen, before = writes(page), stored(record)
    if released == "0":
        page.locator("[data-save-plan]").wait_for()
    page.locator("[data-frame-save]").click()
    page.locator("[data-save-report='refused']").wait_for()
    assert seen == [] and stored(record) == before
    assert page.locator("[data-save-link='costs']").count() == 1


# ── 552-03: a lost answer is settled from the record of the server ──

@pytest.mark.parametrize("arrived", [True, False])
def test_a_lost_answer_about_a_scenario_not_in_use_is_told_as_it_was(opened, live_server, arrived):  # noqa: F811
    """Such a change leaves the version of the project as it is, so only the record of the server can tell."""
    from tests.test_n05_scenario_grid import select
    from tests.test_workspace_scenarios_browser import cell, new_scenario, stored as scenario
    from app.persistence.scenarios_repository import list_scenarios
    context, page, record = opened()
    go(page, "scenarios")
    new_scenario(page, "Low")
    new_scenario(page, "High")
    cell(page, "Low", "price").fill("41")
    version = content_hash(context, live_server, record)
    go(page, "costs")
    page.route(SAVE_ALL, lambda route: (route.fetch() if arrived else None, route.abort()))
    contingency(page).fill("6")
    page.locator("[data-frame-save]").click()
    page.wait_for_selector("[data-check-now]")
    page.unroute(SAVE_ALL)
    seen = writes(page)
    page.locator("[data-check-now]").click()
    if arrived:
        page.wait_for_selector("[data-frame-note='ok']")
        nothing_left(page)
        assert scenario(record, "Low")["tariff_eur_mwh"] == 41
    else:
        page.wait_for_selector("[data-frame-note='error']:has-text('not saved and is kept')")
        assert content_hash(context, live_server, record) == version and "tariff_eur_mwh" not in (scenario(record, "Low") or {})
    assert [url for url, _ in seen] == ["workbook/save-all/outcome"]


@pytest.mark.parametrize("stored_first", [True, False])
def test_a_fault_that_answers_in_words_is_not_taken_for_a_refusal(opened, live_server, stored_first):  # noqa: F811
    """A fault can come after the commit. Its text never decides; the record of the server does."""
    context, page, record = opened(at="inputs/project")
    stage_tax_limit(page)
    contingency(page).fill("6")

    def fault(route):
        if stored_first:
            route.fetch()
        route.fulfill(status=500, content_type="application/json", body=json.dumps({"ok": False, "code": "INTERNAL", "message": "Nothing was saved."}))
    page.route(SAVE_ALL, fault)
    seen, before = writes(page), stored(record)
    page.locator("[data-frame-save]").click()
    page.wait_for_selector("[data-check-now]")
    assert page.locator("[data-frame-run]").count() == 0 or page.locator("[data-frame-run]").is_disabled()
    page.unroute(SAVE_ALL)
    page.locator("[data-check-now]").click()
    if stored_first:
        page.wait_for_selector("[data-frame-note='ok']")
        nothing_left(page)
        assert stored(record) != before
        assert [url for url, _ in seen] == ["workbook/save-all", "workbook/save-all/outcome"]
    else:
        page.wait_for_selector("[data-frame-note='error']:has-text('not saved and is kept')")
        assert stored(record) == before
        page.locator("[data-frame-save]").click()
        nothing_left(page)
        sent = [json.loads(b) for url, b in seen if url == "workbook/save-all"]
        assert len(sent) == 2 and sent[0]["request_id"] == sent[1]["request_id"]     # the same request, not a second one


@pytest.mark.parametrize("status_code, answer", [(404, {"ok": False, "code": "PROJECT_NOT_FOUND", "message": "Nothing was saved."}), (429, {"ok": False, "code": "RATE_LIMITED", "message": "Nothing was saved."}), (404, None)])
def test_a_refusal_at_the_door_after_a_lost_answer_is_not_called_not_saved(opened, live_server, status_code, answer):  # noqa: F811
    """The Save was stored and its answer lost. The same request, refused before the server looks for it, proves nothing; later the record does."""
    context, page, record = opened(at="inputs/project")
    stage_tax_limit(page)
    contingency(page).fill("6")
    before = stored(record)
    page.route(SAVE_ALL, lambda route: (route.fetch(), route.abort()))
    page.locator("[data-frame-save]").click()
    page.wait_for_selector("[data-check-now]")
    after = stored(record)
    assert after != before
    page.unroute(SAVE_ALL)
    door = {"status": status_code, "content_type": "application/json" if answer else "text/html", "body": json.dumps(answer) if answer else "<html>gone</html>"}
    page.route("**/v2/workbook/save-all**", lambda route: route.fulfill(**door))
    seen = writes(page)
    page.locator("[data-check-now]").click()
    page.wait_for_function("() => !document.querySelector('[data-check-now]')?.disabled")
    assert page.locator("[data-check-now]").count() == 1 and "Nothing was saved" not in page.evaluate("document.body.innerText")
    page.unroute("**/v2/workbook/save-all**")
    page.locator("[data-check-now]").click()
    page.wait_for_selector("[data-frame-note='ok']")
    nothing_left(page)
    assert stored(record) == after and {json.loads(b)["request_id"] for _, b in seen} and len({json.loads(b)["request_id"] for _, b in seen}) == 1


@pytest.mark.parametrize("same_part", [True, False])
def test_a_stored_save_that_someone_changed_afterwards_is_never_called_not_saved(opened, live_server, same_part):  # noqa: F811
    context, page, record = opened(at="inputs/project")
    stage_tax_limit(page)
    contingency(page).fill("6")
    page.route(SAVE_ALL, lambda route: (route.fetch(), route.abort()))
    page.locator("[data-frame-save]").click()
    page.wait_for_selector("[data-check-now]")
    page.unroute(SAVE_ALL)
    other = elsewhere(context, live_server, record, "inputs/tax")
    if same_part:
        go(other, "tax")
        other.locator("[data-tax-interest='ebitda']").fill("20")
    else:
        go(other, "production")
        set_field(other, HOURS, "1601")
    other.locator("[data-frame-save]").click()
    status(other, "Saved. Not run yet")
    after, seen = stored(record), writes(page)
    page.locator("[data-check-now]").click()
    note = page.locator("[data-frame-note='ok']")
    note.wait_for()
    assert "The changes were saved. After that," in note.inner_text() and "not saved" not in note.inner_text()
    assert [url for url, _ in seen] == ["workbook/save-all/outcome"] and stored(record) == after
    if same_part:                                                  # mine is still on the page, theirs is stored, and the user chooses
        assert "Look at: Tax." in note.inner_text()
        go(page, "tax")
        assert page.locator("[data-tax-interest='ebitda']").input_value() == "30"
        assert page.locator("[data-tax-keep]").count() == 1
    else:
        nothing_left(page)
        go(page, "production")
        assert page.locator(f"[data-field-id='{HOURS}']:visible").input_value() == "1601"
