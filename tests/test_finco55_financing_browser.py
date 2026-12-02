"""FINCO55 — Track A real-Chromium verification for Excel-first Financing (4 tabs) & Statements.

Synthetic Wind & Solar fixtures only; serves real committed bundles without route mocks for assets.
"""
from __future__ import annotations

import pytest

from tests.model_react_rcm_financing_acceptance import fin_session, no_page_overflow  # noqa: F401
from tests.model_react_rcm_support import rcm_react_flag  # noqa: F401
from tests.model_react_wf1_browser_acceptance import run_canonical
from tests.test_workflow_c_browser_v1 import browser, live_server  # noqa: F401


def _wait_fin_ready(page, tab: str = "debt-bankability"):
    page.wait_for_selector(f"[data-financing-studio='true'][data-financing-tab='{tab}']", timeout=30000)


def test_finco55_four_tabs_keyboard_history_and_legacy_urls(live_server, fin_session):  # noqa: F811
    context, page, record, errors = fin_session("finco55-tabs", kind="solar", width=1440, height=900)
    try:
        base = f"{live_server}/v2/model-react/{record.project_code}"
        page.goto(f"{base}#financing")
        _wait_fin_ready(page, "debt-bankability")
        page.wait_for_selector("[data-financing-editing='true'][aria-busy='false']", timeout=30000)

        tablist = page.locator("[role='tablist'][aria-label='Financing sections']")
        assert tablist.count() == 1
        tabs = tablist.locator("[role='tab']")
        assert [t.inner_text().strip() for t in tabs.all()] == [
            "Debt & Bankability",
            "Equity & SHL",
            "Sources & Uses",
            "Term Sheet & Run Compare",
        ]
        assert tabs.nth(0).get_attribute("aria-selected") == "true"

        # Keyboard Left/Right/Home/End navigation across role="tablist"
        tabs.nth(0).focus()
        page.keyboard.press("ArrowRight")
        _wait_fin_ready(page, "equity-shl")
        assert page.evaluate("document.activeElement?.dataset.financingTabButton") == "equity-shl"

        tabs.nth(1).press("End")
        try:
            _wait_fin_ready(page, "term-sheet")
        except Exception as exc:
            diag = page.evaluate("""() => ({
                tab: document.querySelector('[data-financing-studio]')?.dataset.financingTab,
                active: document.activeElement?.outerHTML,
                statuses: Array.from(document.querySelectorAll('[role="status"], [role="dialog"]')).map(el => el.textContent),
            })""")
            raise AssertionError(f"End key failed: {diag}; errors={errors}") from exc
        assert page.evaluate("document.activeElement?.dataset.financingTabButton") == "term-sheet"

        tabs.nth(3).press("ArrowLeft")
        _wait_fin_ready(page, "sources-uses")

        tabs.nth(2).press("Home")
        _wait_fin_ready(page, "debt-bankability")

        # Click tab -> Back/Forward history (popstate)
        tabs.nth(1).click()
        _wait_fin_ready(page, "equity-shl")
        assert "financing=equity-shl" in page.url
        tabs.nth(2).click()
        _wait_fin_ready(page, "sources-uses")
        assert "financing=sources-uses" in page.url

        page.go_back()
        _wait_fin_ready(page, "equity-shl")
        page.go_forward()
        _wait_fin_ready(page, "sources-uses")

        # Preserved legacy bookmarks
        for alias, marker in (
            ("workspace", "[data-financing-editing='true']"),
            ("investors", "[data-investors-panel='true']"),
            ("terms", "[data-sheet-editor='debt']"),
            ("overview", "[data-financing-overview='true']"),
            ("bankability", "[data-bankability-editor='true']"),
            ("facilities", "[data-capital-stack='true']"),
            ("debt-metrics", "[data-debt-metrics='true'], [data-dm-empty]"),
        ):
            page.goto(f"{base}?financing={alias}#financing")
            page.wait_for_selector(marker, timeout=30000)
        assert not [e for e in errors if "Failed to load resource" not in e], errors
    finally:
        context.close()


def test_finco55_save_vs_inplace_run_shl_promoted_and_guards(live_server, fin_session):  # noqa: F811
    context, page, record, errors = fin_session("finco55-run-shl", kind="wind", width=1440, height=900)
    try:
        base = f"{live_server}/v2/model-react/{record.project_code}"
        page.goto(f"{base}#financing")
        _wait_fin_ready(page, "debt-bankability")
        page.wait_for_selector("[data-financing-summary-rail='true'] [data-fin-rail-freshness='NOT_RUN']", timeout=30000)

        # Navigate to Equity & SHL: SHL policy editor is directly visible (NOT collapsed <details>)
        page.locator("[data-financing-tab-button='equity-shl']").click()
        _wait_fin_ready(page, "equity-shl")
        editor = page.locator("[data-shl-policy-editor='true']")
        editor.wait_for(timeout=15000)
        assert editor.evaluate("el => el.tagName") == "SECTION"
        assert editor.locator("[data-shl-project-rate='true']").is_visible()

        # Save SHL policy -> 0 Runs, survives reload
        page.locator("[data-shl-timing-basis='true']").select_option("COD_RELATIVE")
        page.locator("[data-shl-authority='true']").fill("FINANCIAL_OWNER:FINCO55 browser")
        page.locator("[data-shl-project-rate='true']").fill("8.0")
        page.locator("[data-shl-policy-save='true']").click()
        page.wait_for_selector("[data-shl-policy-status='ok']", timeout=30000)
        runs0 = context.request.get(f"{live_server}/v2/model-react/runs", params={"project": record.project_code}).json()["runs"]
        assert len(runs0) == 0, "Saving SHL policy must not execute the model"

        # In-place Run from #financing keeps active tab & #financing hash (does NOT bounce to #results)
        page.evaluate("window.scrollTo(0, 120)")
        page.locator("[data-wf-run='true']").click()
        page.wait_for_selector("[data-bar-freshness='CURRENT']", timeout=60000)
        assert "#financing" in page.url
        assert "financing=equity-shl" in page.url
        assert page.locator("[data-financing-studio='true']").get_attribute("data-financing-tab") == "equity-shl"

        runs1 = context.request.get(f"{live_server}/v2/model-react/runs", params={"project": record.project_code}).json()["runs"]
        assert len(runs1) == 1

        # Save scalar debt rate without Running -> Last Run rail marks STALE visibly, still 1 Run
        page.locator("[data-financing-tab-button='debt-bankability']").click()
        _wait_fin_ready(page, "debt-bankability")
        page.wait_for_selector("[data-fin-rail-freshness='CURRENT']", timeout=30000)
        page.get_by_label("All-in Interest Rate", exact=True).fill("4.85")
        page.get_by_role("button", name="Save Structure & Terms", exact=True).click()
        page.wait_for_selector(".ux-fin-rail-desktop [data-fin-rail-freshness='STALE']", timeout=30000)
        assert page.locator(".ux-fin-rail-desktop [data-fin-rail-stale='true']").is_visible()
        runs_after_save = context.request.get(f"{live_server}/v2/model-react/runs", params={"project": record.project_code}).json()["runs"]
        assert len(runs_after_save) == 1

        # Dirty SHL policy leave-guard blocks silent tab discard
        page.locator("[data-financing-tab-button='equity-shl']").click()
        _wait_fin_ready(page, "equity-shl")
        page.locator("[data-shl-project-rate='true']").fill("9.5")
        page.locator("[data-financing-tab-button='sources-uses']").click()
        page.get_by_role("button", name="Stay and keep editing", exact=True).click()
        assert page.locator("[data-shl-project-rate='true']").input_value() == "9.5"
        page.locator("[data-financing-tab-button='sources-uses']").click()
        page.get_by_role("button", name="Discard document and continue", exact=True).click()
        _wait_fin_ready(page, "sources-uses")

        # Non-Financing Run from #inputs preserves existing navigation to #results
        page.goto(f"{base}#inputs")
        page.wait_for_selector("[data-wf-run='true']", timeout=30000)
        page.locator("[data-wf-run='true']").click()
        page.wait_for_function("() => window.location.hash === '#results'", timeout=60000)
        assert not [e for e in errors if "Failed to load resource" not in e], errors
    finally:
        context.close()


def test_finco55_statements_cashflow_senior_opening_and_equity_shl(live_server, fin_session):  # noqa: F811
    context, page, record, errors = fin_session("finco55-stmt", kind="wind", width=1440, height=900)
    try:
        run_canonical(context, live_server, record.project_code)
        page.goto(f"{live_server}/v2/model-react/{record.project_code}#statements")
        page.wait_for_selector("[role='tablist'][aria-label='Financial statement sheets']", timeout=30000)

        # Upgraded Equity & SHL tab replaces Distributions label
        page.get_by_role("tab", name="Equity & SHL", exact=True).wait_for(timeout=15000)

        # Cash Flow (PF waterfall) shows expanded sections, Senior Int/Prin split, Closing Cash & Memos
        page.get_by_role("tab", name="Cash Flow (PF waterfall)", exact=True).click()
        cf_text_lower = page.locator("#fm-sw-sheet").inner_text().lower()
        for expected_line in (
            "Operating Cash Flow & CFADS",
            "Senior Debt Service & Reserves",
            "Senior Interest",
            "Senior Principal",
            "Closing Unrestricted Cash",
            "Non-Cash Memo",
            "Sponsor Perspective Memo",
        ):
            assert expected_line.lower() in cf_text_lower, f"Missing {expected_line!r} in Cash Flow table"
        assert page.locator("tr.fm-sw-section button").count() == 0
        assert page.locator("button[data-statement-row^='sec_']").count() == 0
        assert page.locator("tr.fm-sw-section th[scope='colgroup']").count() >= 5

        # Switch to Annual view and verify accessible section headings remain grouped properly
        page.select_option("#fm-sw-view", "annual")
        assert page.locator("tr.fm-sw-section th[scope='colgroup']").count() >= 5
        assert page.locator("button[data-statement-row^='sec_']").count() == 0
        page.select_option("#fm-sw-view", "model")

        # Balance Sheet displays Total Assets and Total Liabilities + Equity rows (honest — for unpersisted Track B periods)
        page.get_by_role("tab", name="Balance Sheet", exact=True).click()
        bs_text = page.locator("#fm-sw-sheet").inner_text()
        assert "Total Assets" in bs_text and "Total Liabilities + Equity" in bs_text

        # Debt sheet shows Opening balance
        page.get_by_role("tab", name="Debt", exact=True).click()
        assert "Opening balance" in page.locator("#fm-sw-sheet").inner_text()

        # Equity & SHL sheet shows distribution waterfall + SHL roll-forward rows & accessible section headings
        page.get_by_role("tab", name="Equity & SHL", exact=True).click()
        assert page.locator("tr.fm-sw-section th[scope='colgroup']").count() == 3
        assert page.locator("button[data-statement-row^='sec_']").count() == 0
        eq_text_lower = page.locator("#fm-sw-sheet").inner_text().lower()
        for expected_line in ("SHL Opening Balance", "SHL PIK Capitalization (Non-Cash +)", "SHL Closing Balance", "Legal equity dividends"):
            assert expected_line.lower() in eq_text_lower, f"Missing {expected_line!r} in Equity & SHL sheet"
        assert not errors, errors
    finally:
        context.close()


@pytest.mark.parametrize("width,height", [(1920, 1080), (1440, 900), (768, 1024), (390, 844)])
def test_finco55_responsive_viewports_zero_clipping_and_rail_collapse(live_server, fin_session, width, height):  # noqa: F811
    context, page, record, errors = fin_session(f"finco55-vp-{width}", kind="solar", width=width, height=height)
    try:
        run_canonical(context, live_server, record.project_code)
        page.goto(f"{live_server}/v2/model-react/{record.project_code}#financing")
        _wait_fin_ready(page, "debt-bankability")
        page.wait_for_selector("[data-financing-editing='true'][aria-busy='false']", timeout=30000)

        no_page_overflow(page)
        # Top nav items including API & Verification must never truncate or overlap horizontally
        clip = page.evaluate("""() => Array.from(document.querySelectorAll('nav[data-react-shell-nav] a, [role="tablist"][aria-label="Financing sections"] button'))
            .map(el => ({ text: el.textContent.trim(), clipped: el.scrollWidth > el.clientWidth + 2 }))
            .filter(x => x.clipped)""")
        assert clip == [], f"Truncated nav/tab labels at {width}x{height}: {clip}"

        # Verify Last Run rail is open card on desktop (>=1100px) and collapsible summary on tablet/mobile (<1100px)
        if width >= 1100:
            assert page.locator(".ux-fin-rail-desktop").is_visible()
            assert not page.locator(".ux-fin-rail-mobile").is_visible()
        else:
            assert not page.locator(".ux-fin-rail-desktop").is_visible()
            assert page.locator(".ux-fin-rail-mobile > summary").is_visible()

        # Verify real navigation to Statements and accessible section headings across breakpoints
        menu_btn = page.locator("button.wsv2-menu")
        if menu_btn.is_visible():
            menu_btn.click()
        page.locator("a[data-workspace-destination='statements']").click()
        page.wait_for_selector("[role='tablist'][aria-label='Financial statement sheets']", timeout=30000)
        no_page_overflow(page)
        page.get_by_role("tab", name="Cash Flow (PF waterfall)", exact=True).click()
        assert page.locator("tr.fm-sw-section th[scope='colgroup']").count() >= 5
        assert page.locator("button[data-statement-row^='sec_']").count() == 0
        assert not errors, errors
    finally:
        context.close()
