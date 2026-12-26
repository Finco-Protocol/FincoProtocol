"""B1d: the Battery page of the new workspace in real Chromium (switch on, Storage released as in production).

One buy and one sell price give a visible day that is stored only after it was accepted; 24 own hours stay exactly as typed; the costs
and the tax are confirmed in one step and asked again only when one of them changes; the server stays the authority."""
from __future__ import annotations

import json
import os

import pytest

pytest.importorskip("playwright", reason="playwright not installed in this workflow")
from playwright.sync_api import expect, sync_playwright

from tests.test_finco53_bess_browser import (  # noqa: F401
    USER, create_through_wizard, live, project_code_from, session, shorten_horizon,
)
from tests.test_workspace_frame_browser import axe_violations, frame, go, status  # noqa: F401


@pytest.fixture
def battery(live, frame):  # noqa: F811
    with sync_playwright() as pw:
        browser = pw.chromium.launch()
        context, page, log = session(browser, live)
        # The project is made on the present page for new projects; only its workspace is new.
        create_through_wizard(page, live, name="Battery page")
        code = project_code_from(page)
        shorten_horizon(code)
        page.goto(f"{live}/v2/model-react/{code}#inputs/technical")
        page.reload()
        page.wait_for_selector("[data-battery-way]")
        yield context, page, code
        shots = os.environ.get("FINCO_SHOTS")
        if shots:
            page.screenshot(path=f"{shots}/battery-end.png", full_page=True)
        context.close(); browser.close()


def workspace(code):
    from app.persistence.projects_repository import get_project_by_code
    from app.persistence.workspace_repository import get_workspace_state
    return get_workspace_state(USER, get_project_by_code(USER, code).project_id)


def contract(code):
    raw = (workspace(code).draft_snapshot or {}).get("bess_native_config_json")
    return json.loads(raw) if raw else None


def runs(code):
    from app.persistence.projects_repository import get_project_by_code
    from app.persistence.db import get_connection
    with get_connection() as conn:
        return conn.execute("SELECT COUNT(*) FROM model_run_history WHERE project_id=?", (get_project_by_code(USER, code).project_id,)).fetchone()[0]


def ask(page, key, value):
    page.locator(f"[data-bess-field='ask:{key}']").fill(value)


def save(page):
    page.locator("[data-frame-save]").click()
    status(page, "Saved")


def test_one_price_gives_a_day_that_is_stored_only_after_it_was_accepted(battery):  # noqa: F811
    _, page, code = battery
    ask(page, "cycles", "0.8"); ask(page, "buy", "30"); ask(page, "sell", "125")
    page.locator("[data-battery-ask='chargeFrom']").select_option("1")
    page.locator("[data-battery-ask='sellFrom']").select_option("18")
    expect(page.locator("[data-battery-proposal]")).to_be_visible()
    assert contract(code) is None                                            # a proposal is not stored
    # What was typed is not lost: it counts as not saved, and a Save says what to do instead of saying Saved without it.
    status(page, "1 change not saved")
    page.locator("[data-frame-save]").click()
    page.wait_for_selector("[data-save-report='refused']")
    assert "Use these hours" in page.locator("[data-save-report]").inner_text() and contract(code) is None
    expect(page.locator("[data-bess-field='ask:sell']")).to_have_value("125")
    page.locator("[data-battery-accept]").click()
    page.locator("[data-bess-ack]").check()
    save(page)
    saved = contract(code)["configuration"]
    rows, box = saved["dispatch"], saved["battery"]
    assert [r["utc_hour"] for r in rows] == list(range(24)) and {r["buy_price_eur_mwh"] for r in rows} == {30} and {r["sell_price_eur_mwh"] for r in rows} == {125}
    from decimal import Decimal as D
    stored = sum(D(str(r["charge_mw"])) for r in rows) * D(str(box["charge_efficiency"]))
    assert stored == sum(D(str(r["discharge_mw"])) / D(str(box["discharge_efficiency"])) for r in rows)      # empty at midnight, exactly
    assert abs(stored - D("0.8") * D(str(box["usable_energy_mwh"]))) <= D("0.001")
    assert min(i for i, r in enumerate(rows) if r["charge_mw"]) == 1 and min(i for i, r in enumerate(rows) if r["discharge_mw"]) == 18
    assert runs(code) == 0
    page.reload(); page.wait_for_selector("[data-battery-way]")
    expect(page.locator("[data-bess-field='ask:sell']")).to_have_value("125")
    assert not axe_violations(page)


def test_energy_returned_and_duration_follow_what_is_entered(battery):  # noqa: F811
    _, page, code = battery
    usable, power = page.locator("[data-bess-field='usable_energy_mwh']"), page.locator("[data-bess-field='discharge_power_mw']")
    page.locator("[data-battery-limits] summary").click()
    page.locator("[data-bess-field='installed_energy_mwh']").fill("90")
    usable.fill("6x")
    expect(usable).to_have_attribute("aria-invalid", "true")
    usable.fill("60")
    expect(page.locator("[data-bess-field='duration_hours']")).to_have_text(f"{60 / float(power.input_value()):g}")
    page.locator("[data-bess-field='round_trip_efficiency']").fill("88")
    expect(page.locator("[data-bess-field='charge_efficiency']")).to_have_value("100")
    expect(page.locator("[data-bess-field='discharge_efficiency']")).to_have_value("88")
    expect(page.locator("[data-battery-problem]").first).to_be_visible()     # the present hours no longer fit
    ask(page, "cycles", "0.7")
    page.locator("[data-battery-accept]").click()
    expect(page.locator("[data-battery-problem]")).to_have_count(0)
    page.locator("[data-bess-ack]").check()
    save(page)
    box = contract(code)["configuration"]["battery"]
    assert (box["charge_efficiency"], box["discharge_efficiency"], box["round_trip_efficiency"]) == (1, 0.88, 0.88)


def test_own_hours_are_stored_as_typed_and_a_wrong_cell_stops_the_save(battery):  # noqa: F811
    _, page, code = battery
    page.locator("[data-battery-way='hours']").check()
    page.locator("[data-bess-cell='20:sell_price_eur_mwh']").fill("")
    page.locator("[data-bess-ack]").check()
    page.locator("[data-frame-save]").click()
    page.wait_for_selector("[data-save-report='refused']")
    assert contract(code) is None and "BESS" not in page.locator("[data-save-report]").inner_text()
    page.locator("[data-bess-cell='20:sell_price_eur_mwh']").fill("111")
    before = [page.locator(f"[data-bess-cell='{h}:charge_mw']").input_value() for h in range(24)]
    save(page)
    rows = contract(code)["configuration"]["dispatch"]
    assert rows[20]["sell_price_eur_mwh"] == 111 and [float(v) for v in before] == [r["charge_mw"] for r in rows]


def press_run(page):
    page.locator("[data-frame-run]").click()


def confirm(page):
    page.locator("[data-battery-check-confirm]").click()
    page.wait_for_function("() => document.querySelector('[data-frame-status]')?.textContent.includes('up to date')", timeout=20000)


def test_costs_and_tax_are_checked_once_and_again_only_after_a_change(battery):  # noqa: F811
    context, page, code = battery
    page.locator("[data-bess-ack]").check()
    save(page)
    press_run(page)
    page.wait_for_selector("[data-battery-check]")
    assert runs(code) == 0
    text = page.locator("[data-battery-check]").inner_text()
    assert "25 %" in text and "5,000 k€" in text and "BESS_" not in text and "digest" not in text.lower()
    assert not axe_violations(page)
    confirm(page)
    assert runs(code) == 1
    # A change that is not a cost or the tax: nothing is asked again.
    page.goto(page.url.split("#")[0] + "#inputs/technical")
    ask(page, "sell", "140"); page.locator("[data-battery-accept]").click()
    page.locator("[data-frame-save-run]").click()
    page.wait_for_function("() => document.querySelector('[data-frame-status]')?.textContent.includes('up to date')", timeout=20000)
    assert runs(code) == 2 and page.locator("[data-battery-check]").count() == 0
    # The tax changed: asked again, and the server refuses a run without it.
    go(page, "tax")
    page.locator("[data-field-id='tax.assumptions.cit_rate_pct'] input, input[data-field-id='tax.assumptions.cit_rate_pct'], [data-ci-field='tax.assumptions.cit_rate_pct'] input").first.fill("18")
    page.keyboard.press("Tab")
    page.locator("[data-frame-save-run]").click()
    page.wait_for_selector("[data-battery-check]", timeout=20000)
    assert runs(code) == 2 and "18 %" in page.locator("[data-battery-check]").inner_text()
    confirm(page)
    assert runs(code) == 3


def test_funding_with_capital_only_is_one_save_and_cover_does_not_apply(battery):  # noqa: F811
    _, page, code = battery
    page.locator("[data-bess-ack]").check()
    save(page)
    go(page, "funding")
    page.locator("[data-battery-funding-choice='ALL_EQUITY']").check()
    status(page, "2 changes not saved")
    save(page)
    snapshot = workspace(code).draft_snapshot
    assert snapshot["bess_financing_mode"] == "ALL_EQUITY" and float(snapshot["gearing_pct"]) == 0
    assert float(snapshot["interest_rate_pct"]) == 5.5                       # the loan terms stay for later
    page.wait_for_load_state("networkidle")
    expect(page.locator("[data-battery-funding='ALL_EQUITY']")).to_be_visible()
    expect(page.locator("[data-funding-cover='n/a']")).to_contain_text("n/a")            # cover without a loan is not applicable, never 0
    assert "Pays the rest" in page.locator("[data-funding-source='capital']").inner_text() and page.locator("[data-who-pays]").count() == 0
    page.locator("[data-battery-funding-choice='SENIOR_DEBT']").check()
    page.locator("[data-frame-save]").click()
    page.wait_for_selector("[data-save-report='faulty']")
    assert workspace(code).draft_snapshot["bess_financing_mode"] == "ALL_EQUITY"


def test_battery_costs_are_on_the_costs_page_and_the_phone_page_fits(battery):  # noqa: F811
    _, page, _ = battery
    page.set_viewport_size({"width": 390, "height": 844})
    assert page.evaluate("() => document.documentElement.scrollWidth <= innerWidth + 1")
    page.locator("[data-battery-way='hours']").check()
    assert page.evaluate("() => document.documentElement.scrollWidth <= innerWidth + 1") and not axe_violations(page)
    page.locator("[data-page-select]").select_option("costs")
    expect(page.locator("#bess-costs")).to_be_visible()
    assert page.evaluate("() => document.documentElement.scrollWidth <= innerWidth + 1") and not axe_violations(page)
    page.locator("[data-page-select]").select_option("battery")
    expect(page.locator("#bess-costs")).to_be_hidden()


def test_results_without_a_loan_say_none_and_not_applicable(battery):  # noqa: F811
    _, page, code = battery
    page.locator("[data-bess-ack]").check()
    save(page)
    go(page, "funding")
    page.locator("[data-battery-funding-choice='ALL_EQUITY']").check()
    status(page, "2 changes not saved")
    save(page)
    press_run(page)
    page.locator("[data-battery-check-confirm]").wait_for()
    confirm(page)
    go(page, "results")
    page.wait_for_selector("[data-results-facts]")
    fact = lambda name: page.locator(f"[data-fact='{name}'] dd").inner_text()  # noqa: E731
    assert fact("Senior loan") == "None" and fact("Lowest cover (DSCR)") == fact("Senior loan repaid") == "n/a"
    assert page.locator("[data-insight='loan'] dd").inner_text() == "This run has none." and page.locator("[data-insight='weakest'], [data-insight='repaid']").count() == 0
    assert axe_violations(page) == []
    go(page, "debt")
    expect(page.locator("[data-lender-review='none']")).to_contain_text("This run has no senior loan.")
    assert page.locator("[data-lender-clear], [data-lender-row]").count() == 0         # no loan is not a loan that passed


def test_the_lenders_view_of_a_battery_loan_is_the_stored_review(battery, live):  # noqa: F811
    context, page, code = battery
    page.locator("[data-bess-ack]").check()
    save(page); press_run(page); confirm(page)
    stored = json.loads(context.request.get(f"{live}/v2/model-react/analysis/credit-decision?project={code}").text())["data"]["runs"][0]
    go(page, "debt")
    page.wait_for_selector(f"[data-lender-review='{stored['identity']['history_id']}']")
    row = lambda key: page.locator(f"[data-lender-row='{key}'] > *").nth(1).inner_text()  # noqa: E731
    assert float(row("amount").split()[0].replace(",", "")) == pytest.approx(stored["structure"]["commitment"]["v"], abs=0.51)
    assert row("cover") == (stored["capacity"]["min_dscr"] or {}).get("d", "Not in this run")
    assert "BESS_" not in page.locator("[data-lender-review]").inner_text() and axe_violations(page) == []


@pytest.mark.parametrize("half", [0, 10])
def test_twenty_confirmed_saves_and_runs_never_hang(battery, half):  # noqa: F811
    """B-14: the tax changes ten times in each half, so every run asks for the check again; none may stay in Saving or Running."""
    _, page, code = battery
    page.locator("[data-bess-ack]").check()
    save(page)
    rate = "[data-field-id='tax.assumptions.cit_rate_pct'] input, input[data-field-id='tax.assumptions.cit_rate_pct'], [data-ci-field='tax.assumptions.cit_rate_pct'] input"
    for n in range(10):
        value = str(10 + half + n)
        go(page, "tax")
        page.locator(rate).first.fill(value)
        page.keyboard.press("Tab")
        page.locator("[data-frame-save-run]").click()
        page.wait_for_selector("[data-battery-check]", timeout=20000)
        assert f"{value} %" in page.locator("[data-battery-check]").inner_text()
        confirm(page)
        assert runs(code) == n + 1
    assert page.locator("[data-save-report]").count() == 0


def test_the_battery_plan_and_its_cost_lines_are_saved_together_after_the_cost_basis_was_confirmed(battery):  # noqa: F811
    from tests.test_finco53d_cost_browser import _fill_itemized
    _, page, code = battery
    page.locator("[data-bess-ack]").check()
    page.locator("[data-frame-save]").click()
    status(page, "Saved")
    page.wait_for_function("() => document.querySelector('[data-frame-header]').dataset.unsaved === '0'")
    seen = []
    page.on("request", lambda r: seen.append(r.url.split("/v2/")[1]) if r.method == "POST" else None)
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
    page.wait_for_function("() => document.querySelector('[data-frame-header]').dataset.unsaved === '0'")
    assert seen == ["workbook/save-all"] * 2                     # the answer to the question goes with the same documents
    assert json.loads(workspace(code).draft_snapshot["bess_cost_items_json"])["mode"] == "ITEMIZED"
    assert contract(code)["variable_om_eur_per_dc_mwh"] == 0.5
    assert runs(code) == 0


def set_years(code, years):
    """The years stand before the first battery plan, as on a new project."""
    from app.persistence.workspace_repository import save_workspace_state
    from app.persistence.projects_repository import get_project_by_code
    record, snapshot = get_project_by_code(USER, code), dict(workspace(code).draft_snapshot, horizon_years=str(years))
    save_workspace_state(user_id=USER, project_id=record.project_id, project_code=code, draft_snapshot=snapshot, saved_snapshot=snapshot,
                         last_runtime_snapshot={}, last_runtime_summary={}, governance_state={})


YEARS = "project_setup.technical.horizon_years"


def type_years(page, years):
    go(page, "project")
    box = page.locator(f"[data-field-id='{YEARS}']:visible")
    box.fill(str(years)); box.press("Tab")


def stored_years(code):
    return int(float(workspace(code).draft_snapshot["horizon_years"]))


def test_new_years_and_the_battery_plan_are_checked_accepted_and_saved_as_one(battery):  # noqa: F811
    _, page, code = battery
    page.locator("[data-bess-ack]").check()
    save(page)
    before = contract(code)["configuration"]
    sent = []
    page.on("request", lambda r: sent.append(r.url) if r.method == "POST" and "/v2/" in r.url else None)
    type_years(page, 3)
    expect(page.locator("[data-battery-dates-note]")).to_be_visible()
    page.locator("[data-frame-save]").click()                                # not accepted: nothing is sent, not even the years
    page.wait_for_function("() => document.body.innerText.includes('check what that means for the plan')")
    assert sent == [] and contract(code)["configuration"] == before and stored_years(code) == 2
    page.locator("[data-battery-dates-note] a").click()
    panel = page.locator("[data-battery-dates]:visible")
    expect(panel).to_have_attribute("data-battery-dates", "open")
    expect(panel.locator("[data-dates-added]")).to_contain_text("Your 24 hours and prices repeat on the new days")
    expect(panel.locator("[data-dates-row='present']")).to_contain_text("2029")
    expect(panel.locator("[data-dates-row='required']")).to_contain_text("2030")
    expect(panel.locator("[data-dates-life]")).to_be_visible()               # the life of the battery is the user's own number
    assert not axe_violations(page)
    shots = os.environ.get("FINCO_SHOTS")
    if shots:
        page.screenshot(path=f"{shots}/battery-dates.png", full_page=True)
        page.set_viewport_size({"width": 390, "height": 844}); page.screenshot(path=f"{shots}/battery-dates-390.png", full_page=True)
        page.set_viewport_size({"width": 1440, "height": 900})
    page.locator("[data-dates-accept]:visible").click()
    page.locator("[data-dates-undo]:visible").click()                        # taken back: the saved plan is as it was
    expect(page.locator("[data-dates-accept]:visible")).to_be_visible()
    page.locator("[data-dates-accept]:visible").click()
    page.locator("[data-battery-limits] summary").click()
    page.locator("[data-bess-field='useful_life_years']").fill("3")
    assert contract(code)["configuration"] == before and sent == []
    save(page)
    after = contract(code)["configuration"]
    assert len(sent) == 1 and sent[0].endswith("/save-all") and stored_years(code) == 3 and runs(code) == 0
    assert after["dispatch"] == before["dispatch"] and after["start"] == before["start"] and after["end"][:4] > before["end"][:4]
    expect(page.locator("[data-battery-dates]:visible")).to_have_count(0)
    press_run(page); confirm(page)                                           # the plan covers the new years: the model runs
    assert runs(code) == 1


def test_undoing_the_years_or_another_editor_leaves_the_saved_battery_plan(battery):  # noqa: F811
    from app.persistence.projects_repository import get_project_by_code
    from app.persistence.workspace_repository import save_workspace_state

    _, page, code = battery
    page.locator("[data-bess-ack]").check()
    save(page)
    before = contract(code)
    type_years(page, 3)
    go(page, "battery")
    page.locator("[data-dates-accept]:visible").click()
    type_years(page, 2)                                                      # the saved number again: the plan for three years goes with it
    page.wait_for_function("() => !document.querySelector('[data-frame-status]').textContent.includes('not saved')")
    go(page, "battery")
    expect(page.locator("[data-battery-dates]:visible")).to_have_count(0)
    type_years(page, 3)
    go(page, "battery")
    page.locator("[data-dates-accept]:visible").click()
    record, ws = get_project_by_code(USER, code), workspace(code)
    theirs = dict(ws.draft_snapshot, opex_y1_keur="2")
    save_workspace_state(user_id=USER, project_id=record.project_id, project_code=code, draft_snapshot=theirs, saved_snapshot=theirs,
                         last_runtime_snapshot={}, last_runtime_summary={}, governance_state={})
    page.locator("[data-frame-save]").click()
    page.wait_for_function("() => /changed (elsewhere|by someone else)|someone else changed/i.test(document.body.innerText)", timeout=30000)
    assert contract(code) == before and stored_years(code) == 2 and runs(code) == 0


def test_26_years_are_refused_in_plain_words(battery):  # noqa: F811
    """B-15 on the page; the server rules themselves are in test_finco53g_bess_activation."""
    _, page, code = battery
    set_years(code, 26)
    page.reload()
    page.locator("[data-bess-ack]").check()
    save(page)
    press_run(page)
    page.wait_for_function("() => document.body.innerText.includes('25 years')", timeout=20000)
    shown = page.evaluate("() => document.body.innerText")
    assert "BESS_" not in shown and "envelope" not in shown.lower() and runs(code) == 0


def test_a_second_battery_run_at_the_same_time_is_refused_in_plain_words(battery):  # noqa: F811
    from app.workbook.bess_config import storage_run_lane

    _, page, code = battery
    page.locator("[data-bess-ack]").check()
    save(page)
    lane = storage_run_lane()
    lane.acquire()                                                           # another battery run is under way in this server
    try:
        press_run(page)
        page.wait_for_selector("[data-battery-check]")
        page.locator("[data-battery-check-confirm]").click()
        page.wait_for_function("() => /busy/i.test(document.body.innerText)", timeout=20000)
        shown = page.evaluate("() => document.body.innerText")
        assert "BUSY" not in shown and "ADMISSION" not in shown and runs(code) == 0
    finally:
        lane.release()
    press_run(page)                                                          # afterwards the same press runs the model
    page.wait_for_function("() => document.querySelector('[data-frame-status]')?.textContent.includes('up to date')", timeout=20000)
    assert runs(code) == 1


def test_the_example_plan_given_up_before_its_dates_were_accepted_never_blocks_a_save(battery):  # noqa: F811
    """The question about new dates belongs to a plan that is being made. Once the example is not taken, there is nothing left to ask."""
    _, page, code = battery
    page.locator("[data-bess-ack]").check()
    type_years(page, 3)
    expect(page.locator("[data-battery-dates-note]")).to_be_visible()
    go(page, "battery")
    expect(page.locator("[data-battery-dates='open']:visible")).to_have_count(1)
    go(page, "costs"); go(page, "battery")                                    # looking at other pages answers nothing
    expect(page.locator("[data-battery-dates='open']:visible")).to_have_count(1)
    page.locator("[data-frame-save]").click()
    page.wait_for_function("() => document.body.innerText.includes('check what that means for the plan')")
    assert contract(code) is None and stored_years(code) == 2
    page.locator("[data-bess-ack]").uncheck()
    expect(page.locator("[data-battery-dates]:visible")).to_have_count(0)
    go(page, "project")
    expect(page.locator("[data-battery-dates-note]")).to_have_count(0)
    save(page)                                                                # the years alone are saved
    assert stored_years(code) == 3 and contract(code) is None and runs(code) == 0
    go(page, "battery")
    page.locator("[data-bess-ack]").check()                                   # the example now takes the saved years
    expect(page.locator("[data-battery-dates]:visible")).to_have_count(0)
    save(page)
    assert contract(code)["configuration"]["end"][:4] == "2030"


def test_only_the_answer_for_the_dates_and_the_plan_on_the_page_is_shown(battery):  # noqa: F811
    """The first question is answered last, and the page could not take it back. Then an answer about another saved plan."""
    _, page, code = battery
    page.locator("[data-bess-ack]").check()
    save(page)
    type_years(page, 3)
    go(page, "tax")
    losses = page.locator("[data-field-id='tax.assumptions.loss_carryforward_years']:visible")
    losses.fill("4"); losses.press("Tab")                                     # another field in between: the years after it are a step of their own
    type_years(page, 4)
    page.evaluate("""() => { const real = window.fetch; window.lateAnswers = [];
      window.fetch = (url, init) => !String(url).includes('/bess/plan-dates') ? real(url, init)
        : new Promise((give) => { real(url, { ...init, signal: undefined }).then((r) => window.lateAnswers.push({ url: String(url), give: () => give(r) })); }); }""")
    of = "(a) => a.url.includes('horizon_years=' + years)"
    asked = lambda years: page.wait_for_function(f"(years) => window.lateAnswers.some({of})", arg=years)  # noqa: E731
    give = lambda years: page.evaluate(f"(years) => window.lateAnswers.filter({of}).forEach((a) => a.give())", years)  # noqa: E731
    go(page, "battery"); asked(4)
    page.locator("[data-frame-undo]").click(); asked(3)
    required = page.locator("[data-dates-row='required']:visible")
    give(3)
    expect(required).to_contain_text("2030")
    give(4)
    page.wait_for_timeout(300)
    expect(required).to_contain_text("2030")                                # still the years that are typed
    expect(page.locator("[data-dates-accept]:visible")).to_be_enabled()
    page.unroute_all(behavior="ignoreErrors")
    page.on("dialog", lambda d: d.accept())
    page.reload(); page.wait_for_selector("[data-battery-limits]")

    def other_plan(route):
        reply = route.fetch()
        route.fulfill(response=reply, json={**reply.json(), "contract_sha256": "0" * 64})
    page.route("**/bess/plan-dates?*", other_plan)
    type_years(page, 3)
    go(page, "battery")
    expect(page.locator("[data-battery-dates='problem']:visible")).to_contain_text("changed elsewhere")
    expect(page.locator("[data-dates-accept]:visible")).to_have_count(0)


def test_an_answer_about_dates_that_comes_after_the_example_was_given_up_changes_nothing(battery):  # noqa: F811
    _, page, code = battery
    held = []
    page.route("**/bess/plan-dates?*", lambda route: held.append(route))
    page.locator("[data-bess-ack]").check()
    type_years(page, 3)
    page.wait_for_function("() => document.querySelector('[data-battery-dates-note]')")
    page.wait_for_timeout(500)
    assert held
    go(page, "battery")
    page.locator("[data-bess-ack]").uncheck()
    for route in held:
        try:
            route.continue_()
        except Exception:                                                     # the page took the question back itself
            pass
    page.unroute("**/bess/plan-dates?*")
    page.locator("[data-bess-ack]").check()                                   # its dates accepted, and then not taken after all
    page.locator("[data-dates-accept]:visible").click()
    expect(page.locator("[data-dates-undo]:visible")).to_be_visible()
    page.locator("[data-bess-ack]").uncheck()
    expect(page.locator("[data-battery-dates]:visible")).to_have_count(0)
    save(page)
    assert stored_years(code) == 3 and contract(code) is None
    page.locator("[data-bess-ack]").check()                                   # taken again, with yet other years: asked again, and taken back
    type_years(page, 4)
    go(page, "battery")
    page.locator("[data-dates-accept]:visible").click()
    expect(page.locator("[data-dates-undo]:visible")).to_be_visible()
    page.locator("[data-dates-undo]:visible").click()
    page.locator("[data-frame-save]").click()
    page.wait_for_function("() => document.body.innerText.includes('check what that means for the plan')")
    page.locator("[data-dates-accept]:visible").click()
    save(page)
    assert stored_years(code) == 4 and contract(code)["configuration"]["end"][:4] == "2031"


def test_an_empty_hour_never_takes_the_page_down_when_the_years_or_the_tick_change(battery):  # noqa: F811
    _, page, code = battery
    errors = []
    page.on("pageerror", lambda e: errors.append(str(e)))
    page.locator("[data-bess-ack]").check()
    type_years(page, 3)
    go(page, "battery")
    page.locator("[data-dates-accept]:visible").click()
    page.locator("[data-battery-way='hours']").check()
    price = page.locator("[data-bess-cell='20:sell_price_eur_mwh']")
    price.fill("")
    type_years(page, 4)                                                       # the dates accepted for three years go, everything typed stays
    expect(page.locator("[data-battery-dates-note]")).to_be_visible()
    go(page, "battery")
    expect(price).to_have_value("")
    page.locator("[data-dates-accept]:visible").click()
    page.locator("[data-bess-ack]").uncheck()
    expect(page.locator("[data-dates-accept]:visible")).to_be_visible()
    page.locator("[data-bess-ack]").check()
    page.locator("[data-dates-accept]:visible").click()
    page.locator("[data-frame-save]").click()
    page.wait_for_selector("[data-save-report='refused']")
    assert contract(code) is None and stored_years(code) == 2 and errors == []
    price.fill("111")
    save(page)
    assert stored_years(code) == 4 and contract(code)["configuration"]["dispatch"][20]["sell_price_eur_mwh"] == 111 and errors == []


def test_own_prices_for_every_hour_from_a_file(battery, monkeypatch, tmp_path):  # noqa: F811
    """The file with all hours is taken, changed, read back, saved, run and shown again; a file with a missing hour is not used."""
    from decimal import Decimal as D
    from app.workbook import calculation_methods as methods
    _, page, code = battery
    assert page.locator("[data-battery-way='every']").count() == 0                       # not offered while it is closed
    monkeypatch.setattr(methods, "BESS_HOURLY_PLAN_ACTIVATION_ENABLED", True)
    page.reload()
    page.locator("[data-battery-way='every']").check()
    with page.expect_download() as got:
        page.locator("[data-hours-download]").click()
    lines = open(got.value.path(), encoding="utf-8", newline="").read().split("\r\n")[:-1]
    head, rows = lines[0], [line.split(",") for line in lines[1:]]
    assert len(rows) > 17_000 and rows[0][0].endswith(" 00:00") and {len(r) for r in rows} == {9}
    for i, row in enumerate(rows):
        row[5] = str(150 + i % 997 / 4)                                                  # another selling price in every hour
    broken, whole = tmp_path / "broken.csv", tmp_path / "hours.csv"
    broken.write_text("\n".join([head, *(",".join(r) for i, r in enumerate(rows) if i != 5)]))
    whole.write_text("\n".join([head, *(",".join(r) for r in rows)]))
    page.locator("[data-hours-file]").set_input_files(str(broken))
    expect(page.locator("[data-hours-problem]")).to_contain_text("05:00 UTC is missing")
    assert page.locator("[data-hours-use]").count() == 0
    page.locator("[data-hours-file]").set_input_files(str(whole))
    expect(page.locator("[data-hours-check]")).to_contain_text(f"{len(rows):,} hours")
    assert contract(code) is None and not axe_violations(page)
    page.locator("[data-hours-use]").click()
    page.wait_for_selector("[data-battery-hours='used']")
    page.locator("[data-bess-ack]").check()
    save(page)
    saved = contract(code)["configuration"]
    assert saved["dispatch_mode"] == "EXPLICIT_HOURLY" and saved["dispatch"]["hours"] == len(rows) and runs(code) == 0
    page.reload(); page.wait_for_selector("[data-battery-hours='used']")
    expect(page.locator("[data-hours-summary]").first).to_contain_text("399")
    assert not axe_violations(page)
    if os.environ.get("FINCO_SHOTS"):
        page.screenshot(path=f"{os.environ['FINCO_SHOTS']}/battery-every-hour.png", full_page=True)
    press_run(page); confirm(page)
    audit = workspace(code).last_runtime_summary["bess_operating_audit"]
    assert sum(r["hours"] for r in audit) == len(rows)
    assert sum(D(r["gross_sale_revenue_keur"]) for r in audit) == sum(D(r[2]) * D(r[5]) for r in rows) / 1000
    # back to one day that repeats: shown for editing first, stored only by Save
    page.goto(page.url.split("#")[0] + "#inputs/technical")
    page.locator("[data-hours-back]").click()
    expect(page.locator("[data-bess-cell='0:sell_price_eur_mwh']")).to_have_value("150")
    save(page)
    assert contract(code)["configuration"]["dispatch_mode"] == "FIXED_DAILY_PLAN" and len(contract(code)["configuration"]["dispatch"]) == 24
    assert runs(code) == 1
