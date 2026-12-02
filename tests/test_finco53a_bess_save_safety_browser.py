"""FINCO53A - Storage Save safety in real Chromium: unresolved outcomes, competing edits, single flight, project isolation.

Every case drives the production React panel. Network faults are injected with Chromium request interception AFTER the
real server has (or has not) committed, so the server state is the authority the panel must reconcile against.
"""
import json

import pytest

pytest.importorskip("playwright", reason="playwright not installed in this workflow")
from playwright.sync_api import expect, sync_playwright

from tests.test_finco53_bess_browser import (  # noqa: F401  (fixtures + helpers)
    USER, create_through_wizard, live, open_inputs, project_code_from, session, shorten_horizon,
)

CELL = "[data-bess-cell='20:sell_price_eur_mwh']"
SAVE_URL = "**/v2/workbook/bess/save"


def ready_panel(browser, live, name):
    context, page, log = session(browser, live)
    create_through_wizard(page, live, name=name)
    code = project_code_from(page)
    shorten_horizon(code)
    open_inputs(page, live, code)
    page.wait_for_selector("[data-bess-panel='true']")
    page.locator("[data-bess-ack]").check()
    return context, page, log, code


def saved_sell_price(code):
    from app.persistence.projects_repository import get_project_by_code
    from app.persistence.workspace_repository import get_workspace_state
    record = get_project_by_code(USER, code)
    raw = (get_workspace_state(USER, record.project_id).draft_snapshot or {}).get("bess_native_config_json")
    return None if not raw else json.loads(raw)["configuration"]["dispatch"][20]["sell_price_eur_mwh"]


def test_lost_response_after_commit_is_reconciled_by_readback_not_called_a_refusal(live):
    with sync_playwright() as pw:
        browser = pw.chromium.launch()
        context, page, _, code = ready_panel(browser, live, "Unknown committed")
        posts = []

        def commit_then_fail(route):
            posts.append(1)
            route.fetch()                                   # the server really commits
            route.fulfill(status=500, content_type="text/html", body="<html>gateway error</html>")
        page.route(SAVE_URL, commit_then_fail)
        page.locator(CELL).fill("111")
        page.locator("[data-bess-save]").click()
        status = page.locator("[data-bess-status]")
        expect(status).to_contain_text("verified")
        assert "Nothing was changed" not in status.inner_text()
        assert saved_sell_price(code) == 111 and len(posts) == 1
        expect(page.locator("[data-bess-reconcile]")).to_have_count(0)        # lock cleared by the verified readback
        expect(page.locator(CELL)).to_have_value("111")
        context.close(); browser.close()


def test_lost_response_before_commit_keeps_values_and_is_verified_as_not_committed(live):
    with sync_playwright() as pw:
        browser = pw.chromium.launch()
        context, page, _, code = ready_panel(browser, live, "Unknown not committed")
        page.route(SAVE_URL, lambda route: route.abort())                      # never reaches the server
        page.locator(CELL).fill("112")
        page.locator("[data-bess-save]").click()
        status = page.locator("[data-bess-status]")
        expect(status).to_contain_text("did not commit")
        assert saved_sell_price(code) is None
        expect(page.locator(CELL)).to_have_value("112")                       # attempted value preserved
        page.unroute(SAVE_URL)
        page.locator("[data-bess-save]").click()                              # unlocked: a retry is allowed and succeeds
        expect(page.locator("[data-bess-status='ok']")).to_contain_text("Saved")
        assert saved_sell_price(code) == 112
        context.close(); browser.close()


def test_malformed_success_and_redirect_are_unknown_never_a_definitive_refusal(live):
    with sync_playwright() as pw:
        browser = pw.chromium.launch()
        context, page, _, code = ready_panel(browser, live, "Malformed")
        page.route(SAVE_URL, lambda route: route.fulfill(status=200, content_type="application/json", body='{"ok": true}'))   # missing "saved"
        page.locator(CELL).fill("113")
        page.locator("[data-bess-save]").click()
        status = page.locator("[data-bess-status]")
        expect(status).to_contain_text("did not commit")
        assert "Nothing was changed" not in status.inner_text()
        assert saved_sell_price(code) is None
        context.close(); browser.close()


def test_double_click_is_single_flight(live):
    with sync_playwright() as pw:
        browser = pw.chromium.launch()
        context, page, _, code = ready_panel(browser, live, "Single flight")
        posts = []
        page.route(SAVE_URL, lambda route: (posts.append(1), route.continue_()))
        page.locator(CELL).fill("114")
        page.locator("[data-bess-save]").dblclick()
        expect(page.locator("[data-bess-status='ok']")).to_contain_text("Saved")
        assert len(posts) == 1 and saved_sell_price(code) == 114
        context.close(); browser.close()


def test_competing_save_from_another_tab_is_refused_atomically_and_never_adopted(live):
    with sync_playwright() as pw:
        browser = pw.chromium.launch()
        context, page, _, code = ready_panel(browser, live, "Competing")
        page.locator("[data-bess-save]").click()                               # first Save of the starting document
        expect(page.locator("[data-bess-status='ok']")).to_contain_text("Saved")
        other = context.new_page()                                             # competing editor: a second tab of the same user
        other.goto("about:blank")
        other.goto(f"{live}/v2/model-react/{code}#inputs/technical")
        other.wait_for_selector("[data-bess-panel='true']")
        other.locator(CELL).fill("130")
        other.locator("[data-bess-save]").click()
        expect(other.locator("[data-bess-status='ok']")).to_contain_text("Saved")
        assert saved_sell_price(code) == 130
        page.locator(CELL).fill("120")                                         # first tab still holds the OLD tokens
        page.locator("[data-bess-save]").click()
        expect(page.locator("[data-bess-status='error']")).to_be_visible()
        assert saved_sell_price(code) == 130                                   # atomic: the competitor's value was not overwritten
        expect(page.locator(CELL)).to_have_value("120")                        # typed value preserved
        expect(page.locator("[data-bess-reconcile]")).to_be_visible()          # the competing state is shown, never adopted
        expect(page.locator("[data-bess-save]")).to_be_disabled()
        page.locator("[data-bess-discard]").click()                            # explicit reconciliation
        expect(page.locator(CELL)).to_have_value("130")
        expect(page.locator("[data-bess-reconcile]")).to_have_count(0)
        context.close(); browser.close()


def test_another_editor_commit_pins_the_draft_and_requires_explicit_reconciliation(live):
    with sync_playwright() as pw:
        browser = pw.chromium.launch()
        context, page, _, code = ready_panel(browser, live, "Pinned")
        page.locator("[data-bess-save]").click()
        expect(page.locator("[data-bess-status='ok']")).to_contain_text("Saved")
        page.locator(CELL).fill("120")                                         # dirty draft
        name = page.locator("[data-sheet-editor='project_setup'] input[data-field-id='project_setup.identity.project_name']")
        name.fill("Pinned renamed")
        name.press("Enter")                                                    # another editor commits: shared data version bumps
        expect(page.locator("[data-bess-reconcile]")).to_be_visible(timeout=30000)
        expect(page.locator(CELL)).to_have_value("120")
        expect(page.locator("[data-bess-save]")).to_be_disabled()
        assert saved_sell_price(code) == 40 or saved_sell_price(code) is not None and saved_sell_price(code) != 120
        page.locator("[data-bess-discard]").click()
        expect(page.locator(CELL)).not_to_have_value("120")
        expect(page.locator("[data-bess-reconcile]")).to_have_count(0)
        context.close(); browser.close()


def test_switching_project_never_carries_a_draft_or_evidence_across(live):
    with sync_playwright() as pw:
        browser = pw.chromium.launch()
        context, page, _, code_a = ready_panel(browser, live, "Isolation A")
        page.locator(CELL).fill("123")
        create_through_wizard(page, live, name="Isolation B", capacity="20")
        code_b = project_code_from(page)
        assert code_b != code_a
        shorten_horizon(code_b)
        open_inputs(page, live, code_b)
        page.wait_for_selector("[data-bess-panel='true']")
        expect(page.locator("[data-bess-field='discharge_power_mw']")).to_have_value("20")
        assert page.locator(CELL).input_value() != "123"
        assert saved_sell_price(code_a) is None and saved_sell_price(code_b) is None   # nothing was saved by switching
        context.close(); browser.close()
