"""FINCO53D - real Chromium: Storage cost lines editor (switch opened only via the FINCO53 ``live`` fixture).

Authenticated create -> cost edit -> Save -> conversion preview + acknowledgment -> Run refusal -> confirm itemized values ->
real Run -> reload shows the Last Run's own cost record. Lost response after commit locks until verified; Save never Runs;
3 viewports without page-level overflow; keyboard editing of the cost table.
"""
import pytest

pytest.importorskip("playwright", reason="playwright not installed in this workflow")
from playwright.sync_api import sync_playwright, expect

from tests.test_finco53_bess_browser import (  # noqa: F401
    live, session, create_through_wizard, shorten_horizon, project_code_from, open_inputs, wait_fresh, shot, USER)

COSTS = "**/v2/workbook/bess/costs"


def _saved_contract(page, live, name, *, width=1440, height=1000):
    create_through_wizard(page, live, name=name)
    code = project_code_from(page)
    shorten_horizon(code)
    open_inputs(page, live, code)
    page.locator("[data-bess-ack]").check()
    page.locator("[data-bess-save]").click()
    expect(page.locator("[data-bess-status='ok']")).to_contain_text("Saved")
    expect(page.locator("[data-bess-costs]")).to_be_visible(timeout=30000)
    return code


def _fill_itemized(page):
    page.locator("[data-bess-cost-mode='ITEMIZED']").check()
    periods = page.locator("[data-bess-cost-profile^='battery:']").count()
    assert periods >= 1
    page.fill("[data-bess-cost-amount='battery']", "800")
    page.select_option("[data-bess-cost-treatment='battery']", "DEPRECIABLE")
    page.select_option("[data-bess-cost-class='battery']", "bess_cells")
    page.fill("[data-bess-cost-life='battery']", "10")
    for k in range(periods):
        page.fill(f"[data-bess-cost-profile='battery:{k}']", "100" if k == 0 else "0")
    for rid in ("pcs", "bop_grid", "civil", "epc", "development"):
        page.fill(f"[data-bess-cost-amount='{rid}']", "0")
    page.fill("[data-bess-cost-opex='fixed_om']", "1")
    page.fill("[data-bess-cost-index='fixed_om']", "2")
    for rid in ("insurance", "lease_site", "grid_fixed", "other_fixed"):
        page.fill(f"[data-bess-cost-opex='{rid}']", "0")


def _history(code):
    from app.persistence.projects_repository import get_project_by_code
    from app.persistence.run_history_repository import get_run_history
    return len(get_run_history(USER, get_project_by_code(USER, code).project_id))


def _stored(code):
    from app.persistence.projects_repository import get_project_by_code
    from app.persistence.workspace_repository import get_workspace_state
    ws = get_workspace_state(USER, get_project_by_code(USER, code).project_id)
    return (ws.draft_snapshot or {}).get("bess_cost_items_json")


def test_itemized_costs_lifecycle_preview_confirm_run_and_reload(live):
    with sync_playwright() as pw:
        browser = pw.chromium.launch()
        context, page, log = session(browser, live)
        code = _saved_contract(page, live, "Cost lines lifecycle")
        expect(page.locator("[data-bess-costs-mode='TOTAL_ONLY']")).to_be_visible()
        _fill_itemized(page)
        page.locator("[data-bess-cost-save='true']").click()
        ack = page.locator("[data-bess-cost-ack='true']")
        expect(ack).to_contain_text("TOTAL_ONLY → ITEMIZED", timeout=30000)
        expect(ack).to_contain_text("800")
        assert _stored(code) is None                                         # preview only: nothing saved yet
        shot(page, "53d-cost-conversion-preview")
        page.locator("[data-bess-cost-ack-check='true']").check()
        page.locator("[data-bess-cost-ack-save='true']").click()
        expect(page.locator("[data-bess-costs-mode='ITEMIZED']")).to_be_visible(timeout=30000)
        assert '"mode":"ITEMIZED"' in _stored(code) and _history(code) == 0  # Save != Run
        page.locator("[data-wf-run='true']").click()
        expect(page.locator("[data-bess-run-confirmation]")).to_be_visible(timeout=60000)
        expect(page.locator("[data-bess-confirm-cost-mode='ITEMIZED']")).to_contain_text("Itemized Storage cost lines")
        expect(page.locator("[data-bess-confirm-capex='800']")).to_be_visible()
        page.locator("[data-bess-run-confirm-check='true']").check()
        page.locator("[data-bess-run-confirm-save='true']").click()
        expect(page.locator("[data-bess-run-confirmation]")).to_have_count(0, timeout=30000)
        page.locator("[data-wf-run='true']").click()
        wait_fresh(page, "CURRENT")
        assert _history(code) == 1
        open_inputs(page, live, code)                                         # refresh / remount keeps the saved scope
        expect(page.locator("[data-bess-cost-last-run='ITEMIZED']")).to_be_attached(timeout=30000)
        expect(page.locator("[data-bess-cost-amount='battery']")).to_have_value("800")
        shot(page, "53d-cost-after-run")
        assert not log["failed"], log["failed"]
        context.close()
        browser.close()


def test_lost_response_after_commit_locks_run_until_verified(live):
    with sync_playwright() as pw:
        browser = pw.chromium.launch()
        context, page, log = session(browser, live)
        code = _saved_contract(page, live, "Cost lines lost response")
        _fill_itemized(page)
        page.locator("[data-bess-cost-save='true']").click()
        page.locator("[data-bess-cost-ack-check='true']").check()
        posts = []

        def lose_after_commit(route):
            posts.append(route.request.post_data)
            route.fetch()                         # the server commits ...
            route.abort("connectionreset")        # ... but the browser never sees the answer
        page.route(COSTS, lose_after_commit)
        page.locator("[data-bess-cost-ack-save='true']").dblclick()
        expect(page.locator("[data-bess-cost-note='conflict']")).to_contain_text("UNKNOWN", timeout=30000)
        assert len(posts) == 1, posts                                         # synchronous single-flight
        assert _stored(code) and _history(code) == 0
        expect(page.locator("[data-wf-run='true']")).to_be_disabled()         # Run blocked while unresolved
        page.unroute(COSTS)
        page.locator("[data-bess-cost-verify='true']").click()                # committed read-back
        expect(page.locator("[data-bess-costs-mode='ITEMIZED']")).to_be_visible(timeout=30000)
        expect(page.locator("[data-wf-run='true']")).to_be_enabled(timeout=30000)
        context.close()
        browser.close()


@pytest.mark.parametrize("width,height", [(1440, 1000), (768, 1024), (390, 844)])
def test_cost_tables_scroll_inside_their_container_and_keyboard_editing(live, width, height):
    with sync_playwright() as pw:
        browser = pw.chromium.launch()
        context, page, log = session(browser, live, width=width, height=height)
        _saved_contract(page, live, f"Cost layout {width}")
        page.locator("[data-bess-cost-mode='ITEMIZED']").check()
        shot(page, f"53d-cost-layout-{width}")
        assert page.evaluate("document.documentElement.scrollWidth - document.documentElement.clientWidth") <= 1
        amount = page.locator("[data-bess-cost-amount='battery']")
        amount.focus()
        page.keyboard.type("123.5")
        page.keyboard.press("Tab")
        assert page.evaluate("document.activeElement.getAttribute('data-bess-cost-treatment')") == "battery"
        expect(amount).to_have_value("123.5")
        unnamed = page.locator("[data-bess-costs] input, [data-bess-costs] select").evaluate_all(
            "els => els.filter(e => !(e.getAttribute('aria-label') || (e.labels && e.labels.length))).length")
        assert unnamed == 0
        assert not [e for e in log["errors"] if "status of 4" not in e], (log["errors"], log["failed"])
        context.close()
        browser.close()
