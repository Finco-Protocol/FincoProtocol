"""FINCO56 Track B — real-Chromium verification for OPEX B.13 / CAPEX C.13 contingency UI, fault injection, and Statements."""
from __future__ import annotations

import pytest
from tests.finco61_support import assert_review_cannot_save
from playwright.sync_api import expect

from tests.model_react_rcm_financing_acceptance import fin_session, no_page_overflow  # noqa: F401
from tests.model_react_rcm_support import rcm_react_flag  # noqa: F401
from tests.model_react_wf1_browser_acceptance import run_canonical
from tests.test_workflow_c_browser_v1 import browser, live_server  # noqa: F401

CONT_URL = "**/v2/model-react/costlines/contingency"


def _saved_contingency_pct(project_id: str, kind: str) -> float | None:
    from app.contingency_authority import read_authority
    from app.persistence.projects_repository import get_project_by_id

    rec = get_project_by_id(project_id)
    assert rec is not None
    return read_authority(rec.replay_metadata, kind)


@pytest.mark.parametrize("width,height", [(1440, 900), (768, 1024), (390, 844)])
def test_finco56_contingency_controls_responsive_and_save_not_run(live_server, fin_session, width, height):  # noqa: F811
    context, page, record, errors = fin_session(f"finco56-cont-{width}", kind="wind", width=width, height=height)
    try:
        base = f"{live_server}/v2/model-react/{record.project_code}"
        page.goto(f"{base}#opex")
        page.wait_for_selector("[data-contingency-editor='opex']", timeout=30000)
        page.wait_for_selector("[data-cost-grid='opex']", timeout=30000)
        no_page_overflow(page)

        if width == 1440:
            inp = page.locator("[data-contingency-input='opex']")
            # Explicit 0% saves as project=0.0 (distinct from Clear)
            inp.fill("0")
            page.locator("[data-contingency-save='opex']").click()
            page.wait_for_selector("[data-contingency-editor='opex'][data-contingency-source='project']", timeout=15000)
            assert _saved_contingency_pct(record.project_id, "opex") == 0.0

            inp.fill("7.5")
            page.locator("[data-contingency-save='opex']").click()
            expect(page.locator("[data-contingency-status='ok']")).to_contain_text("7.5%")
            expect(page.locator("[data-contingency-input='opex']")).to_have_value("7.5")
            assert _saved_contingency_pct(record.project_id, "opex") == pytest.approx(7.5)

            # Reload persists B.13 authority and did not trigger a Run
            page.reload()
            page.wait_for_selector("[data-contingency-editor='opex'][data-contingency-source='project']", timeout=30000)
            assert page.locator("[data-contingency-input='opex']").input_value() == "7.5"

            # Clear restores reference_amount
            page.locator("[data-contingency-clear='opex']").click()
            page.wait_for_selector("[data-contingency-editor='opex'][data-contingency-source='reference_amount']", timeout=15000)
            assert _saved_contingency_pct(record.project_id, "opex") is None

        page.goto(f"{base}#capex")
        page.wait_for_selector("[data-contingency-editor='capex']", timeout=30000)
        page.wait_for_selector("[data-cost-grid='capex']", timeout=30000)
        no_page_overflow(page)
        assert not [e for e in errors if "Failed to load resource" not in e], errors
    finally:
        context.close()


def test_finco56_contingency_fault_injection_and_mixed_guards(live_server, fin_session):  # noqa: F811
    context, page, record, errors = fin_session("finco56-cont-fault", kind="wind", width=1440, height=900)
    try:
        base = f"{live_server}/v2/model-react/{record.project_code}"
        page.goto(f"{base}#opex")
        page.wait_for_selector("[data-contingency-editor='opex']", timeout=30000)

        # 1) Mixed staged line edits + contingency refuses safely with 0 POSTs
        posts_mixed = []
        page.route(CONT_URL, lambda route: (posts_mixed.append(1), route.continue_()))
        amt_cell = page.locator("[data-cost-grid='opex'] tr[data-line] input[data-c='1']").first
        orig_amt = amt_cell.input_value()
        amt_cell.fill("999")
        expect(page.locator("[data-contingency-save='opex']")).to_be_disabled()
        inp = page.locator("[data-contingency-input='opex']")
        inp.fill("6.5")
        inp.press("Enter")
        expect(page.locator("[data-contingency-status]")).to_contain_text("staged")
        assert len(posts_mixed) == 0 and _saved_contingency_pct(record.project_id, "opex") is None
        page.locator("[data-cost-grid='opex'] button:has-text('Discard staged edits')").click()
        assert amt_cell.input_value() == orig_amt
        page.locator("[data-contingency-discard='opex']").click()
        expect(inp).to_have_value("")
        page.unroute(CONT_URL)

        # 2) Double-click single flight -> 1 POST
        posts_df = []
        page.route(CONT_URL, lambda route: (posts_df.append(1), route.continue_()))
        inp.fill("5.5")
        page.locator("[data-contingency-save='opex']").dblclick()
        expect(page.locator("[data-contingency-status='ok']")).to_contain_text("5.5%")
        assert len(posts_df) == 1 and _saved_contingency_pct(record.project_id, "opex") == pytest.approx(5.5)
        page.unroute(CONT_URL)

        # 3) Lost response AFTER commit -> verified by readback, not claimed unchanged
        def commit_then_500(route):
            route.fetch()
            route.fulfill(status=500, content_type="text/html", body="<html>500</html>")

        page.route(CONT_URL, commit_then_500)
        inp.fill("7.25")
        page.locator("[data-contingency-save='opex']").click()
        expect(page.locator("[data-contingency-status='ok']")).to_contain_text("Verified on server")
        assert _saved_contingency_pct(record.project_id, "opex") == pytest.approx(7.25)
        expect(page.locator("[data-contingency-reconcile='opex']")).to_have_count(0)
        page.unroute(CONT_URL)

        # 4) Lost response BEFORE commit -> locked, Run & Save All disabled, Recheck keeps lock, Unlock retries with CAS
        page.route(CONT_URL, lambda route: route.abort())
        inp.fill("8.0")
        page.locator("[data-contingency-save='opex']").click()
        expect(page.locator("[data-contingency-status='conflict']")).to_contain_text("No change has been observed")
        expect(page.locator("[data-contingency-reconcile='opex']")).to_be_visible()
        expect(page.locator("[data-contingency-save='opex']")).to_be_disabled()
        expect(page.locator("[data-wf-run='true']")).to_be_disabled()
        assert_review_cannot_save(page)
        assert inp.input_value() == "8.0"
        assert _saved_contingency_pct(record.project_id, "opex") == pytest.approx(7.25)
        page.locator("[data-contingency-recheck='opex']").click()
        expect(page.locator("[data-contingency-reconcile='opex']")).to_be_visible()
        page.unroute(CONT_URL)
        page.locator("[data-contingency-unlock='opex']").click()
        page.locator("[data-contingency-save='opex']").click()
        expect(page.locator("[data-contingency-status='ok']")).to_contain_text("8%")
        assert _saved_contingency_pct(record.project_id, "opex") == pytest.approx(8.0)

        # 5) Malformed 200 success payload -> UNKNOWN lock (never blindly trusts incomplete JSON)
        page.route(CONT_URL, lambda route: route.fulfill(status=200, content_type="application/json", body='{"ok": true}'))
        inp.fill("9.0")
        page.locator("[data-contingency-save='opex']").click()
        expect(page.locator("[data-contingency-reconcile='opex']")).to_be_visible()
        page.unroute(CONT_URL)
        page.locator("[data-contingency-discard='opex']").click()
        expect(inp).to_have_value("8")

        # 6) Competing edit from another tab -> preserves typed draft & requires Discard
        other = context.new_page()
        other.goto(f"{base}#opex")
        other.wait_for_selector("[data-contingency-editor='opex']", timeout=30000)
        other.locator("[data-contingency-input='opex']").fill("6.0")
        other.locator("[data-contingency-save='opex']").click()
        expect(other.locator("[data-contingency-status='ok']")).to_contain_text("6%")
        other.close()

        inp.fill("11.0")
        page.locator("[data-contingency-save='opex']").click()
        expect(page.locator("[data-contingency-status='error']")).to_be_visible()
        expect(page.locator("[data-contingency-reconcile='opex']")).to_be_visible()
        expect(inp).to_have_value("11.0")
        page.locator("[data-contingency-discard='opex']").click()
        expect(inp).to_have_value("6")

        # 7) Leave guard protects unsaved contingency draft on CAPEX/OPEX navigation switch
        inp.fill("4.2")
        page.locator("[data-workspace-destination='inputs/capex']").first.click()
        dialog = page.locator("[data-wf-dialog='true']")
        expect(dialog).to_be_visible()
        page.locator("[data-wf-dialog='true'] button:has-text('Stay')").click()
        expect(inp).to_have_value("4.2")
        assert not [e for e in errors if "Failed to load resource" not in e], errors
    finally:
        context.close()


def test_finco56_statements_balance_sheet_complete_and_no_overflow(live_server, fin_session):  # noqa: F811
    context, page, record, errors = fin_session("finco56-stmts", kind="solar", width=1440, height=900)
    try:
        run_canonical(context, live_server, record.project_code)
        page.goto(f"{live_server}/v2/model-react/{record.project_code}#statements")
        page.wait_for_selector("[role='tablist'][aria-label='Financial statement sheets']", timeout=30000)

        page.get_by_role("tab", name="Balance Sheet", exact=True).click()
        body_text = page.locator("#fm-sw-sheet").inner_text()
        for expected in ("Total Assets", "Total Liabilities + Equity", "Distribution Account", "Legal Reserve", "Net CIT Payable"):
            assert expected in body_text, f"Missing BS row {expected!r} in {body_text[:400]}"
        no_page_overflow(page)
        assert not [e for e in errors if "Failed to load resource" not in e], errors
    finally:
        context.close()
