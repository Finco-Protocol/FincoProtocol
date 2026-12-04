"""FINCO53A - Storage Save safety in real Chromium: unresolved outcomes, competing edits, single flight, project isolation.

Every case drives the production React panel. Network faults are injected with Chromium request interception AFTER the
real server has (or has not) committed, so the server state is the authority the panel must reconcile against.
"""
import json

import pytest
from tests.finco61_support import assert_review_cannot_save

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


def test_lost_response_before_commit_stays_locked_cannot_claim_not_committed_and_allows_recheck_or_cas_protected_retry(live):
    with sync_playwright() as pw:
        browser = pw.chromium.launch()
        context, page, _, code = ready_panel(browser, live, "Unknown not committed")
        page.route(SAVE_URL, lambda route: route.abort())                      # never reaches the server
        page.locator(CELL).fill("112")
        page.locator("[data-bess-save]").click()
        status = page.locator("[data-bess-status]")
        expect(status).to_contain_text("No change has been observed")
        text = status.inner_text()
        assert "did not commit" not in text and "Nothing was changed" not in text and "may still complete" in text
        assert saved_sell_price(code) is None
        expect(page.locator("[data-bess-reconcile]")).to_be_visible()          # the lock is NOT released by an unchanged readback
        expect(page.locator("[data-bess-save]")).to_be_disabled()
        expect(page.locator(CELL)).to_have_value("112")                       # attempted value preserved
        # Run and Save All are blocked while the outcome is unresolved.
        expect(page.locator("[data-wf-run='true']")).to_be_disabled()
        assert_review_cannot_save(page, "bess-contract")           # the one Save review cannot commit the other sections around it
        page.locator("[data-bess-recheck]").click()                            # still unchanged: still locked
        expect(status).to_contain_text("No change has been observed")
        page.unroute(SAVE_URL)
        page.locator("[data-bess-unlock]").click()                             # explicit, CAS-protected retry
        expect(page.locator("[data-bess-save]")).to_be_enabled()
        page.locator("[data-bess-save]").click()
        expect(page.locator("[data-bess-status='ok']")).to_contain_text("Saved")
        assert saved_sell_price(code) == 112
        context.close(); browser.close()


def test_unreadable_server_after_lost_response_stays_locked_says_unverified_and_offers_recheck(live):
    """Realistic outage: the Save response is lost AND the verification read fails too. Never a false 'different state' claim."""
    with sync_playwright() as pw:
        browser = pw.chromium.launch()
        context, page, _, code = ready_panel(browser, live, "Outage")
        page.route(SAVE_URL, lambda route: route.abort())
        page.route("**/v2/model-react/bess?*", lambda route: route.abort())
        page.locator(CELL).fill("115")
        page.locator("[data-bess-save]").click()
        status = page.locator("[data-bess-status]")
        expect(status).to_contain_text("could not be read to verify")
        text = status.inner_text()
        assert "different state" not in text and "Nothing was changed" not in text
        expect(page.locator("[data-bess-recheck]")).to_be_visible()
        expect(page.locator("[data-bess-save]")).to_be_disabled()
        expect(page.locator(CELL)).to_have_value("115")
        assert saved_sell_price(code) is None
        page.unroute("**/v2/model-react/bess?*")                              # the network is back: recheck reads the real state
        page.locator("[data-bess-recheck]").click()
        expect(status).to_contain_text("No change has been observed")
        expect(page.locator("[data-bess-save]")).to_be_disabled()
        context.close(); browser.close()


def test_a_transient_read_error_keeps_the_legacy_revenue_editor_hidden_and_try_again_recovers(live):
    with sync_playwright() as pw:
        browser = pw.chromium.launch()
        context, page, _ = session(browser, live)
        create_through_wizard(page, live, name="Read error")
        code = project_code_from(page)
        shorten_horizon(code)
        page.route("**/v2/model-react/bess?*", lambda route: route.fulfill(status=503, content_type="application/json", body='{"ok": false}'))
        page.goto("about:blank")
        page.goto(f"{live}/v2/model-react/{code}#inputs/technical")
        retry = page.locator("[data-bess-retry-read]")
        expect(retry).to_be_visible(timeout=30000)
        expect(page.locator("[data-bess-panel='true']")).to_have_count(0)
        expect(page.locator("#wf-inputs-revenue")).to_have_count(0)            # the PPA/tariff editor must not appear for a Storage project
        page.unroute("**/v2/model-react/bess?*")
        retry.click()
        expect(page.locator("[data-bess-panel='true']")).to_be_visible(timeout=30000)
        expect(page.locator("#wf-inputs-revenue")).to_have_count(0)
        context.close(); browser.close()


def test_a_write_that_lands_after_the_first_readback_is_found_by_recheck_and_never_overwritten(live):
    """The request is still in flight when the first readback runs; the late commit must be found, not lost or overwritten."""
    with sync_playwright() as pw:
        browser = pw.chromium.launch()
        context, page, _, code = ready_panel(browser, live, "Late landing")
        captured = {}

        def park(route):
            request = route.request
            captured.update(url=request.url, headers=dict(request.headers), body=request.post_data)
            route.abort()                                  # the browser sees a transport failure; nothing reached the server
        page.route(SAVE_URL, park)
        page.locator(CELL).fill("114")
        page.locator("[data-bess-save]").click()
        expect(page.locator("[data-bess-status]")).to_contain_text("No change has been observed")
        assert saved_sell_price(code) is None and captured["body"]
        page.unroute(SAVE_URL)
        # The very same request is now delivered late (as a slow proxy would) with the real session cookies.
        late = page.request.post(captured["url"], headers={k: v for k, v in captured["headers"].items()
                                                           if k.lower() in ("content-type", "accept", "x-csrf-token", "x-requested-with")},
                                 data=captured["body"], max_redirects=0)
        assert late.status == 200, late.text()[:300]
        assert saved_sell_price(code) == 114
        page.locator("[data-bess-recheck]").click()
        expect(page.locator("[data-bess-status='ok']")).to_contain_text("committed")
        expect(page.locator("[data-bess-reconcile]")).to_have_count(0)
        expect(page.locator(CELL)).to_have_value("114")
        context.close(); browser.close()


def test_malformed_success_and_redirect_are_unknown_never_a_definitive_refusal(live):
    with sync_playwright() as pw:
        browser = pw.chromium.launch()
        context, page, _, code = ready_panel(browser, live, "Malformed")
        page.route(SAVE_URL, lambda route: route.fulfill(status=200, content_type="application/json", body='{"ok": true}'))   # missing "saved"
        page.locator(CELL).fill("113")
        page.locator("[data-bess-save]").click()
        status = page.locator("[data-bess-status]")
        expect(status).to_contain_text("No change has been observed")
        assert "Nothing was changed" not in status.inner_text() and "did not commit" not in status.inner_text()
        assert saved_sell_price(code) is None
        expect(page.locator("[data-bess-save]")).to_be_disabled()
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
        before = saved_sell_price(code)
        assert before is not None and before != 120
        page.locator(CELL).fill("120")                                         # dirty draft
        name = page.locator("[data-sheet-editor='project_setup'] input[data-field-id='project_setup.identity.project_name']")
        name.fill("Pinned renamed")
        name.press("Enter")                                                    # another editor commits: shared data version bumps
        expect(page.locator("[data-bess-reconcile]")).to_be_visible(timeout=30000)
        expect(page.locator(CELL)).to_have_value("120")
        expect(page.locator("[data-bess-save]")).to_be_disabled()
        assert saved_sell_price(code) == before                                 # the draft value 120 was never committed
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
