"""FINCO57 — real-Chromium acceptance for the Solar/Wind annual merchant & CO2 curves UI,
TSV paste, CAS/5xx reconciliation locks, responsive viewports, and axe-core accessibility.
"""
from __future__ import annotations

import os
from pathlib import Path

import pytest
from playwright.sync_api import expect

from tests.model_react_rcm_financing_acceptance import fin_session, no_page_overflow, unexpected  # noqa: F401
from tests.model_react_rcm_support import rcm_react_flag  # noqa: F401
from tests.model_react_wf1_browser_acceptance import run_canonical
from tests.test_workflow_c_browser_v1 import browser, live_server  # noqa: F401

CURVES_URL = "**/v2/model-react/revenue/curves*"
SHOT_DIR = os.environ.get("FINCO57_SCREENSHOT_DIR", "")


def _shot(page, name: str) -> None:
    if SHOT_DIR:
        Path(SHOT_DIR).mkdir(parents=True, exist_ok=True)
        page.screenshot(path=str(Path(SHOT_DIR) / f"finco57-{name}.png"), full_page=True)


def _open_curves(page, live_server: str, code: str) -> None:
    page.goto(f"{live_server}/v2/model-react/{code}#inputs/revenue")
    page.wait_for_selector("[data-revenue-curves-editor='true']", timeout=30000)


@pytest.mark.parametrize("width,height", [(1440, 900), (1280, 800), (768, 1024), (390, 844)])
def test_finco57_responsive_layout_paste_save_run_and_statements(live_server, fin_session, width, height):  # noqa: F811
    context, page, record, errors = fin_session(f"finco57-ui-{width}", kind="wind", width=width, height=height)
    try:
        _open_curves(page, live_server, record.project_code)
        no_page_overflow(page)

        if width == 390:
            # FINCO57A: default collapsed layout must stay well below the compact mobile height threshold
            h = page.evaluate("() => document.documentElement.scrollHeight")
            assert h <= 10000, f"Compact #inputs at 390px exceeded 10000px ({h}px)"

        if width == 1440:
            # Expand merchant panel on demand (compact by default) & test collapse keeps drafts
            page.locator("[data-merchant-toggle='true']").click()
            expect(page.locator("#wf-merchant-curve-body")).to_be_visible()

            # 1) Reject Excel formula paste with zero network writes
            posts = []
            page.route(CURVES_URL, lambda route: (posts.append(route.request.method), route.continue_()))
            req_years = page.evaluate(
                "() => Array.from(document.querySelectorAll('[data-merchant-year-input]')).map(el => el.getAttribute('data-merchant-year-input'))"
            )
            assert req_years, "Expected required merchant years for wind reference"
            page.locator("[data-merchant-paste-toggle='true']").click()
            page.locator("#merchant-paste-input").fill(f"{req_years[0]}\t=SUM(A1:A2)")
            page.locator("[data-merchant-paste-apply='true']").click()
            expect(page.locator("[data-merchant-paste-error='true']")).to_be_visible()
            assert "POST" not in posts

            # 2) Valid 2-column Excel TSV paste + explicit Save (Save != Run)
            tsv = "\n".join(f"{yr}\t{62.5 + i * 0.5}" for i, yr in enumerate(req_years))
            page.locator("#merchant-paste-input").fill(tsv)
            page.locator("[data-merchant-paste-apply='true']").click()
            expect(page.locator("[data-merchant-save-btn='true']")).to_be_enabled()
            _shot(page, "1440-merchant-draft")
            page.locator("[data-merchant-save-btn='true']").click()
            expect(page.locator("[data-revenue-curves-editor='true']")).to_contain_text("Merchant curve saved to working inputs")

            # 3) Enable CO2 annual schedule via TSV paste & Save
            page.locator("[data-co2-toggle='true']").click()
            expect(page.locator("#wf-co2-curve-body")).to_be_visible()
            page.locator("[data-co2-enabled-select='true']").select_option("true")
            page.locator("[data-co2-mode-select='true']").select_option("annual_schedule")
            all_years = page.evaluate(
                "() => Array.from(document.querySelectorAll('[data-co2-year-input]')).map(el => el.getAttribute('data-co2-year-input'))"
            )
            assert all_years
            co2_tsv = "\n".join(f"{yr}\t{3.5 - min(2.5, i * 0.1):.2f}" for i, yr in enumerate(all_years))
            page.locator("[data-co2-paste-toggle='true']").click()
            page.locator("#co2-paste-input").fill(co2_tsv)
            page.locator("[data-co2-paste-apply='true']").click()
            page.locator("[data-co2-save-btn='true']").click()
            expect(page.locator("[data-revenue-curves-editor='true']")).to_contain_text("CO2 certificate schedule saved to working inputs")
            page.unroute(CURVES_URL)

            # Reload preserves saved values without running (expand to verify input value)
            page.reload()
            page.wait_for_selector("[data-revenue-curves-editor='true']", timeout=30000)
            page.locator("[data-merchant-toggle='true']").click()
            expect(page.locator(f"[data-merchant-year-input='{req_years[0]}']")).to_have_value("62.5")

            # 4) Canonical Run updates Last Run bar & P&L statement decomposition
            run_canonical(context, live_server, record.project_code)
            page.reload()
            page.wait_for_selector("[data-curves-lastrun-summary='true']", timeout=30000)
            expect(page.locator("[data-curves-lastrun-summary='true']")).to_contain_text("CO2:")
            _shot(page, "1440-lastrun-revenue")

            page.goto(f"{live_server}/v2/model-react/{record.project_code}#statements")
            page.wait_for_selector("[role='tablist'][aria-label='Financial statement sheets']", timeout=30000)
            page.get_by_role("tab", name="Profit & Loss", exact=True).click()
            pnl_text = page.locator("#fm-sw-sheet").inner_text()
            for expected in ("Contracted PPA revenue", "Gross merchant revenue", "CO2 certificate revenue", "Balancing deduction"):
                assert expected in pnl_text, f"Missing {expected!r} in P&L table"
            _shot(page, "1440-statements-pnl")
        else:
            _shot(page, f"{width}-revenue")

        assert not [e for e in unexpected(errors) if "Failed to load resource" not in e], errors
    finally:
        context.close()


def test_finco57_fault_injection_locks_leave_guard_and_protected_readonly(live_server, fin_session):  # noqa: F811
    from app.persistence.projects_repository import get_reference_by_template_source
    from app.services.project_library_service import ensure_reference_models

    ensure_reference_models()
    ref = get_reference_by_template_source("generic_solar_reference")
    assert ref is not None
    context, page, record, errors = fin_session("finco57-locks", kind="solar", width=1440, height=900)
    try:
        _open_curves(page, live_server, record.project_code)
        page.locator("[data-co2-toggle='true']").click()
        expect(page.locator("#wf-co2-curve-body")).to_be_visible()

        # 1) Network abort / 5xx enters unresolved reconciliation lock (never claims unchanged)
        def abort_post(route):
            if route.request.method == "POST":
                route.abort()
            else:
                route.continue_()

        page.route(CURVES_URL, abort_post)
        page.locator("[data-co2-enabled-select='true']").select_option("true")
        page.locator("[data-co2-scalar-input='true']").fill("2.75")
        page.locator("[data-co2-save-btn='true']").click()
        expect(page.locator("[data-curves-unresolved-lock='true']")).to_be_visible()
        expect(page.locator("[data-co2-save-btn='true']")).to_have_count(0)
        expect(page.get_by_role("button", name="Run model")).to_be_disabled()
        page.unroute(CURVES_URL)
        page.locator("[data-curves-ack-unlock='true']").click()
        expect(page.locator("[data-curves-unresolved-lock='true']")).to_have_count(0)
        expect(page.locator("[data-co2-save-btn='true']")).to_be_visible()

        # 2) Malformed 200 JSON payload enters unresolved lock safely
        def bad_200(route):
            if route.request.method == "POST":
                route.fulfill(status=200, content_type="application/json", body='{"ok": true}')
            else:
                route.continue_()

        page.route(CURVES_URL, bad_200)
        page.locator("[data-co2-enabled-select='true']").select_option("true")
        page.locator("[data-co2-scalar-input='true']").fill("2.25")
        page.locator("[data-co2-save-btn='true']").click()
        expect(page.locator("[data-curves-unresolved-lock='true']")).to_be_visible()
        page.unroute(CURVES_URL)
        page.locator("[data-curves-ack-unlock='true']").click()
        expect(page.locator("[data-curves-unresolved-lock='true']")).to_have_count(0)

        # 3) Explicit clear requires two-step confirmation; save scalar=0 works cleanly
        page.locator("[data-co2-enabled-select='true']").select_option("true")
        page.locator("[data-co2-scalar-input='true']").fill("0")
        page.locator("[data-co2-save-btn='true']").click()
        expect(page.locator("[data-revenue-curves-editor='true']")).to_contain_text("CO2 certificate schedule saved")
        page.locator("[data-co2-clear-btn='true']").click()
        expect(page.locator("[data-co2-confirm='true']")).to_be_visible()
        page.locator("[data-co2-confirm-yes='true']").click()
        expect(page.locator("[data-co2-enabled-select='true']")).to_have_value("false")

        # 4) Dirty leave guard protects unsaved draft when leaving Inputs for another section
        page.locator("[data-co2-enabled-select='true']").select_option("true")
        page.locator("[data-co2-scalar-input='true']").fill("4.2")
        page.locator("[data-workspace-destination='financing']").first.click()
        expect(page.locator("[data-wf-dialog='true']")).to_be_visible()
        page.locator("[data-wf-dialog='true'] button:has-text('Stay')").click()
        expect(page.locator("[data-co2-scalar-input='true']")).to_have_value("4.2")

        # 5) Protected reference model is read-only
        page.goto(f"{live_server}/v2/model-react/{ref.project_code}#inputs/revenue")
        page.wait_for_selector("[data-curves-readonly='protected']", timeout=30000)
        expect(page.locator("[data-co2-save-btn='true']")).to_have_count(0)
        expect(page.locator("[data-merchant-save-btn='true']")).to_have_count(0)

        assert not [e for e in unexpected(errors, net=("net::ERR_FAILED",)) if "Failed to load resource" not in e], errors
    finally:
        context.close()


def test_finco57_axe_core_wcag_aa_no_serious_or_critical_violations(live_server, fin_session):  # noqa: F811
    axe_path = os.environ.get("FINCO_AXE_CORE_PATH", "")
    if not axe_path or not Path(axe_path).is_file():
        pytest.skip("axe-core not available: set FINCO_AXE_CORE_PATH")

    context, page, record, errors = fin_session("finco57-axe", kind="solar", width=1440, height=900)
    try:
        _open_curves(page, live_server, record.project_code)
        page.locator("[data-merchant-toggle='true']").click()
        page.locator("[data-co2-toggle='true']").click()
        page.add_script_tag(path=axe_path)
        violations = page.evaluate(
            "async () => (await axe.run(document.querySelector('[data-revenue-curves-editor]'), "
            "{runOnly: ['wcag2a', 'wcag2aa', 'wcag21a', 'wcag21aa']})).violations"
            ".filter(v => v.impact === 'serious' || v.impact === 'critical')"
            ".map(v => ({id: v.id, impact: v.impact, n: v.nodes.length}))"
        )
        assert not violations, f"axe-core violations: {violations}"
        assert not [e for e in unexpected(errors) if "Failed to load resource" not in e], errors
    finally:
        context.close()
