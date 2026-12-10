"""FINCO53C-A - real Chromium: Storage cost/tax confirmation Save safety (switch opened only via the FINCO53 fixture).

Double activation, lost response after commit, malformed 2xx, competing change before commit (precommit refusal),
changed offer resets the acknowledgement, Run blocked while unresolved, Save never Runs, history immutable until Run.
"""
import json

import pytest

pytest.importorskip("playwright", reason="playwright not installed in this workflow")
from playwright.sync_api import sync_playwright, expect

from tests.test_finco53_bess_browser import (  # noqa: F401
    live, session, create_through_wizard, shorten_horizon, project_code_from, open_inputs, freshness, wait_fresh, shot, USER)

CONFIRM = "**/v2/workbook/bess/run-confirmation"


def _ready(page, live, name):
    create_through_wizard(page, live, name=name)
    code = project_code_from(page)
    shorten_horizon(code)
    open_inputs(page, live, code)
    page.locator("[data-bess-ack]").check()
    page.locator("[data-bess-save]").click()
    expect(page.locator("[data-bess-status='ok']")).to_contain_text("Saved")
    page.locator("[data-wf-run='true']").click()
    expect(page.locator("[data-bess-run-confirmation]")).to_be_visible(timeout=60000)
    return code


def _history(code):
    from app.persistence.projects_repository import get_project_by_code
    from app.persistence.run_history_repository import get_run_history
    return len(get_run_history(USER, get_project_by_code(USER, code).project_id))


def _scopes(code):
    from app.persistence.projects_repository import get_project_by_code
    from app.persistence.workspace_repository import get_workspace_state
    from app.workbook import bess_config
    ws = get_workspace_state(USER, get_project_by_code(USER, code).project_id)
    return bess_config.confirmation_map(ws.draft_snapshot.get(bess_config.RUN_CONFIRMATION_KEY))


def test_double_click_sends_one_save_and_lost_response_after_commit_locks_until_verified(live):
    with sync_playwright() as pw:
        browser = pw.chromium.launch()
        context, page, log = session(browser, live)
        code = _ready(page, live, "Confirm lost response")
        posts = []
        def lose_after_commit(route):
            posts.append(route.request.post_data)
            route.fetch()                         # the server commits ...
            route.abort("connectionreset")        # ... but the browser never sees the answer
        page.route(CONFIRM, lose_after_commit)
        page.locator("[data-bess-run-confirm-check='true']").check()
        save = page.locator("[data-bess-run-confirm-save='true']")
        save.dblclick()
        expect(page.locator("[data-bess-run-confirm-note='conflict']")).to_contain_text("UNKNOWN", timeout=30000)
        assert len(posts) == 1, posts                                   # synchronous single-flight
        assert _scopes(code) and _history(code) == 0                    # committed, Save != Run
        expect(page.locator("[data-wf-run='true']")).to_be_disabled()   # Run blocked while unresolved
        expect(page.locator("[data-bess-run-confirm-check='true']")).to_be_disabled()
        shot(page, "53c-confirm-unknown")
        page.unroute(CONFIRM)
        page.locator("[data-bess-run-confirm-verify='true']").click()   # explicit reconciliation by committed read-back
        expect(page.locator("[data-bess-run-confirmation]")).to_have_count(0, timeout=30000)
        expect(page.locator("[data-wf-run='true']")).to_be_enabled(timeout=30000)
        page.locator("[data-wf-run='true']").click()
        wait_fresh(page, "CURRENT")
        assert _history(code) == 1
        assert not log["failed"], log["failed"]
        context.close()
        browser.close()


def test_malformed_2xx_is_unknown_and_verification_shows_nothing_was_saved(live):
    with sync_playwright() as pw:
        browser = pw.chromium.launch()
        context, page, log = session(browser, live)
        code = _ready(page, live, "Confirm malformed")
        page.route(CONFIRM, lambda route: route.fulfill(status=200, content_type="application/json", body="{not json"))
        page.locator("[data-bess-run-confirm-check='true']").check()
        page.locator("[data-bess-run-confirm-save='true']").click()
        expect(page.locator("[data-bess-run-confirm-note='conflict']")).to_contain_text("UNKNOWN", timeout=30000)
        expect(page.locator("[data-wf-run='true']")).to_be_disabled()
        page.unroute(CONFIRM)
        page.locator("[data-bess-run-confirm-verify='true']").click()
        expect(page.locator("[data-bess-run-confirm-note='error']")).to_contain_text("was not saved", timeout=30000)
        expect(page.locator("[data-bess-run-confirm-check='true']")).not_to_be_checked()     # acknowledgement reset
        assert _scopes(code) == {} and _history(code) == 0
        context.close()
        browser.close()


def test_competing_change_before_commit_is_refused_and_a_new_offer_resets_acknowledgement(live):
    with sync_playwright() as pw:
        browser = pw.chromium.launch()
        context, page, log = session(browser, live)
        code = _ready(page, live, "Confirm competing")
        first = page.locator("[data-bess-run-confirmation]").get_attribute("data-bess-run-confirmation")
        expect(page.locator("[data-bess-confirm-cit-source='ENTERED_BY_USER']")).to_contain_text("entered by you")   # D2-M: entered 25 %
        page.locator("[data-bess-run-confirm-check='true']").check()
        # Another editor changes the tax rate after the values were shown (same owner, canonical typed field Save).
        from app.persistence.projects_repository import get_project_by_code
        from app.persistence.workspace_repository import get_workspace_state, save_workspace_state
        record = get_project_by_code(USER, code)
        ws = get_workspace_state(USER, record.project_id)
        snap = dict(ws.draft_snapshot, tax_corporate_rate_pct="0")
        # FINCO53N: each side keeps the rate lineage exactly as stored (draft JSON-encoded by input_set, saved as a dict).
        saved_snap = dict(snap)
        if "_finval_interest_rate_origin" in ws.saved_snapshot:
            saved_snap["_finval_interest_rate_origin"] = ws.saved_snapshot["_finval_interest_rate_origin"]
        save_workspace_state(user_id=USER, project_id=record.project_id, project_code=code, draft_snapshot=snap,
                             saved_snapshot=saved_snap, last_runtime_snapshot={}, last_runtime_summary={}, governance_state={})
        page.locator("[data-bess-run-confirm-save='true']").click()
        expect(page.locator("[data-bess-run-confirm-note='error']")).to_contain_text("changed after these values were shown", timeout=30000)
        assert _scopes(code) == {} and _history(code) == 0                 # the stale values were NOT confirmed
        expect(page.locator("[data-wf-run='true']")).to_be_enabled()
        page.locator("[data-wf-reload='true']").click()                      # reconcile with the changed project
        page.wait_for_timeout(1500)
        expect(page.locator("[data-wf-run='true']")).to_be_enabled(timeout=30000)
        page.locator("[data-wf-run='true']").click()                         # a fresh offer for the CURRENT values
        page.wait_for_function("(f) => { const e = document.querySelector('[data-bess-run-confirmation]');"
                               " return e && e.getAttribute('data-bess-run-confirmation') !== f; }", arg=first, timeout=60000)
        expect(page.locator("[data-bess-confirm-cit='0']")).to_be_visible()
        expect(page.locator("[data-bess-confirm-cit-source='ENTERED_BY_USER']")).to_contain_text("entered by you")   # D2
        expect(page.locator("[data-bess-run-confirm-check='true']")).not_to_be_checked()
        shot(page, "53c-confirm-new-offer-cit0")
        context.close()
        browser.close()
