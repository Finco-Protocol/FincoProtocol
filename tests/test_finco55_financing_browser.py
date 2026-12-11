"""FINCO55 — Track A real-Chromium verification for Excel-first Financing & Statements (FINCO61: Financing is one normal page).

Synthetic Wind & Solar fixtures only; serves real committed bundles without route mocks for assets.
"""
from __future__ import annotations
from tests.finco61_support import fin_group, fin_output, open_review, save_via_review  # noqa: F401

import pytest

from tests.model_react_rcm_financing_acceptance import fin_session, no_page_overflow  # noqa: F401
from tests.model_react_rcm_support import rcm_react_flag  # noqa: F401
from tests.model_react_wf1_browser_acceptance import run_canonical
from tests.test_workflow_c_browser_v1 import browser, live_server  # noqa: F401


def _wait_fin_ready(page, group: str = "senior"):
    """FINCO61: Financing is one page; wait for it (and optionally one of its groups) instead of a tab."""
    page.wait_for_selector("[data-financing-studio='true'][data-financing-page='single']", timeout=30000)
    page.wait_for_selector(f"[data-fin-group='{group}']", timeout=30000)


def test_finco55_single_page_keyboard_history_and_legacy_urls(live_server, fin_session):  # noqa: F811
    context, page, record, errors = fin_session("finco55-tabs", kind="solar", width=1440, height=900)
    try:
        base = f"{live_server}/v2/model-react/{record.project_code}"
        page.goto(f"{base}#financing")
        _wait_fin_ready(page, "senior")
        page.wait_for_selector("[data-financing-editing='true'][aria-busy='false']", timeout=30000)

        # ONE normal page: no tab strip, no summary rail / split-screen evidence pane; both editor groups are vertical sections.
        assert page.locator("[role='tablist'][aria-label='Financing sections']").count() == 0
        assert page.locator("[data-financing-tab-button]").count() == 0
        assert page.locator(".ux-fin-rail-desktop, .ux-fin-rail-mobile, [data-financing-summary-rail]").count() == 0
        assert page.locator("[data-fin-group='senior']").is_visible() and page.locator("[data-fin-group='equity']").count() == 1
        senior_y = page.locator("[data-fin-group='senior']").bounding_box()["y"]
        equity_y = page.locator("[data-fin-group='equity']").bounding_box()["y"]
        assert equity_y > senior_y, "Equity & SHL must be a later vertical section of the same page"

        # Keyboard: the link to the read-only Debt overview is reachable and Enter opens it; Back returns to the editors.
        link = page.locator("[data-fin-open-debt-overview='true']")
        link.focus()
        page.keyboard.press("Enter")
        page.wait_for_function("() => document.querySelector('#wsv2-navigation [aria-current=\"page\"]')?.getAttribute('data-workspace-destination') === 'debt-metrics'", timeout=30000)
        page.wait_for_selector("[data-debt-metrics='true'], [data-dm-empty]", timeout=30000)
        assert page.locator("[data-financing-editing='true']").count() == 0, "Debt overview is read-only: no financing editor on it"
        page.go_back()
        _wait_fin_ready(page, "senior")
        page.go_forward()
        page.wait_for_selector("[data-debt-metrics='true'], [data-dm-empty]", timeout=30000)

        # Legacy INPUT aliases land on the in-page group/editor (no tab, no redirect to another page).
        for alias, marker in (
            ("workspace", "[data-financing-editing='true']"),
            ("terms", "[data-financing-block='terms']"),
            ("bankability", "[data-bankability-editor='true']"),
            ("facilities", "[data-capital-stack='true']"),
            ("investors", "[data-investors-panel='true']"),
            ("equity-shl", "[data-equity-shl-editor='true']"),
        ):
            page.goto(f"{base}?financing={alias}#financing")
            page.wait_for_selector("[data-financing-studio='true'][data-financing-page='single']", timeout=30000)
            page.wait_for_selector(marker, timeout=30000)
            assert page.locator("[role='tablist'][aria-label='Financing sections']").count() == 0, alias

        # Legacy OUTPUT aliases land on the read-only Debt overview (and open the matching evidence section once).
        for alias, marker in (
            ("overview", "[data-debt-metrics='true'], [data-dm-empty]"),
            ("debt-metrics", "[data-debt-metrics='true'], [data-dm-empty]"),
            ("term-sheet", "[data-dm-section='term-sheet'][open]"),
            ("sources-uses", "[data-dm-section='sources-uses'][open]"),
        ):
            page.goto(f"{base}?financing={alias}#financing")
            page.wait_for_selector(marker, timeout=30000)
            page.wait_for_function("() => window.location.hash === '#debt-metrics'", timeout=30000)
            assert "financing=" not in page.url, f"{alias}: the alias is consumed once"
            assert page.locator("[data-financing-editing='true']").count() == 0, alias
        assert not [e for e in errors if "Failed to load resource" not in e], errors
    finally:
        context.close()


def test_finco55_save_vs_inplace_run_shl_promoted_and_guards(live_server, fin_session):  # noqa: F811
    context, page, record, errors = fin_session("finco55-run-shl", kind="wind", width=1440, height=900)
    try:
        base = f"{live_server}/v2/model-react/{record.project_code}"
        page.goto(f"{base}#financing")
        _wait_fin_ready(page, "senior")
        page.wait_for_selector("[data-bar-freshness='NOT_RUN']", timeout=30000)

        # Navigate to Equity & SHL: SHL policy editor is directly visible (NOT collapsed <details>)
        fin_group(page, "equity")
        editor = page.locator("[data-shl-policy-editor='true']")
        editor.wait_for(timeout=15000)
        assert editor.evaluate("el => el.tagName") == "SECTION"
        assert editor.locator("[data-shl-project-rate='true']").is_visible()

        # Save SHL policy -> 0 Runs, survives reload
        page.locator("[data-shl-timing-basis='true']").select_option("COD_RELATIVE")
        page.locator("[data-shl-authority='true']").fill("FINANCIAL_OWNER:FINCO55 browser")
        page.locator("[data-shl-project-rate='true']").fill("8.0")
        # B1: the policy is staged (no own Save); the ONE header Save changes -> review -> confirmation writes it.
        modal = open_review(page)
        assert modal.locator("[data-change-id='financing:debt.valuation.configuration']").count() == 1
        modal.locator("[data-review-confirm='true']").click()
        page.wait_for_selector("[data-review-modal='true']", state="detached", timeout=60000)
        page.wait_for_selector("[data-save-all-message='ok']", timeout=30000)
        stored = next(f for f in context.request.get(f"{live_server}/v2/model-react/fields/project_setup",
                      params={"project": record.project_code}).json()["fields"] if f["field_id"] == "debt.valuation.configuration")
        assert '"COD_RELATIVE"' in str(stored.get("value") or "")
        runs0 = context.request.get(f"{live_server}/v2/model-react/runs", params={"project": record.project_code}).json()["runs"]
        assert len(runs0) == 0, "Saving SHL policy must not execute the model"

        # In-place Run from #financing keeps the page & #financing hash (does NOT bounce to #results)
        page.evaluate("window.scrollTo(0, 120)")
        page.locator("[data-wf-run='true']").click()
        page.wait_for_selector("[data-bar-freshness='CURRENT']", timeout=60000)
        assert "#financing" in page.url
        assert page.locator("[data-financing-studio='true'][data-financing-page='single']").is_visible()
        assert float(page.locator("[data-shl-project-rate='true']").input_value()) == 8.0

        runs1 = context.request.get(f"{live_server}/v2/model-react/runs", params={"project": record.project_code}).json()["runs"]
        assert len(runs1) == 1

        # Save scalar debt rate without Running -> Last Run rail marks STALE visibly, still 1 Run
        fin_group(page, "senior")
        page.wait_for_selector("[data-bar-freshness='CURRENT']", timeout=30000)
        page.get_by_label("All-in Interest Rate", exact=True).fill("4.85")
        save_via_review(page)
        page.wait_for_selector("[data-bar-freshness='STALE']", timeout=30000)
        runs_after_save = context.request.get(f"{live_server}/v2/model-react/runs", params={"project": record.project_code}).json()["runs"]
        assert len(runs_after_save) == 1

        # Dirty SHL policy leave-guard blocks silently leaving the editors for the Debt overview
        fin_group(page, "equity")
        page.locator("[data-shl-project-rate='true']").fill("9.5")
        page.evaluate("() => { location.hash = '#debt-metrics'; }")
        page.get_by_role("button", name="Stay and keep editing", exact=True).click()
        assert page.locator("[data-shl-project-rate='true']").input_value() == "9.5"
        assert "#financing" in page.url
        page.evaluate("() => { location.hash = '#debt-metrics'; }")
        page.get_by_role("button", name="Discard changes and continue", exact=True).click()
        page.wait_for_selector("[data-debt-metrics='true'], [data-dm-empty]", timeout=30000)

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
        _wait_fin_ready(page, "senior")
        page.wait_for_selector("[data-financing-editing='true'][aria-busy='false']", timeout=30000)

        no_page_overflow(page)
        # Top nav items including API & Verification must never truncate or overlap horizontally
        clip = page.evaluate("""() => Array.from(document.querySelectorAll('nav[data-react-shell-nav] a, [data-financing-studio] .fin-head a'))
            .map(el => ({ text: el.textContent.trim(), clipped: el.scrollWidth > el.clientWidth + 2 }))
            .filter(x => x.clipped)""")
        assert clip == [], f"Truncated nav/tab labels at {width}x{height}: {clip}"

        # One vertical page at every width: no rail / split pane, both groups stack, and the page never scrolls sideways.
        assert page.locator(".ux-fin-rail-desktop, .ux-fin-rail-mobile, [data-financing-summary-rail]").count() == 0
        senior_box = page.locator("[data-fin-group='senior']").bounding_box()
        equity_box = page.locator("[data-fin-group='equity']").bounding_box()
        assert equity_box["y"] >= senior_box["y"] + senior_box["height"] - 2, "groups must stack vertically, not sit side by side"
        assert senior_box["x"] + senior_box["width"] <= width + 1 and equity_box["x"] + equity_box["width"] <= width + 1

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
