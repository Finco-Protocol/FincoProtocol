"""FINCO58 Step 3D — Real Chromium E2E across 4 viewports, screenshots & axe-core accessibility."""
from __future__ import annotations

import json
import os
from pathlib import Path

import pytest
from playwright.sync_api import expect

from tests.finco61_support import fin_group, open_review, open_sponsor_valuation
from tests.model_react_rcm_financing_acceptance import fin_session, no_page_overflow, unexpected  # noqa: F401
from tests.model_react_rcm_support import rcm_react_flag  # noqa: F401
from tests.test_workflow_c_browser_v1 import browser, live_server  # noqa: F401

SHOT_DIR = os.environ.get("FINCO58_SCREENSHOT_DIR", "")
EQ_SHL_URL = "**/v2/model-react/financing/equity-shl*"


def _shot(page, name: str) -> None:
    if SHOT_DIR:
        Path(SHOT_DIR).mkdir(parents=True, exist_ok=True)
        page.screenshot(path=str(Path(SHOT_DIR) / f"finco58-{name}.png"), full_page=True)


def _open_equity_shl(page, live_server: str, code: str) -> None:
    page.goto(f"{live_server}/v2/model-react/{code}#financing")
    page.wait_for_selector("[data-financing-studio='true']", timeout=30000)
    fin_group(page, "equity")   # FINCO61: one Financing page; Equity & SHL is a section, not a tab
    page.wait_for_selector("[data-equity-shl-editor='true']", timeout=30000)


@pytest.mark.parametrize("width,height", [(1440, 900), (1280, 800), (768, 1024), (390, 844)])
def test_finco58_responsive_equity_shl_save_run_debt_metrics_and_results(
    live_server, fin_session, width, height  # noqa: F811
):
    context, page, record, errors = fin_session(f"finco58-ui-{width}", kind="solar", width=width, height=height)
    try:
        _open_equity_shl(page, live_server, record.project_code)
        no_page_overflow(page)
        _shot(page, f"equity-shl-{width}")

        if width == 1440:
            # 1) Invalid blank/negative input refused client-side with zero POSTs (B1: the global Save is blocked, nothing leaves)
            posts: list[str] = []
            page.on("request", lambda r: posts.append(r.url) if r.method == "POST" and ("/financing/equity-shl" in r.url or "/workbook/save-all" in r.url) else None)
            sc_input = page.locator("[data-eqshl-field='share_capital_keur']")
            sc_input.fill("")
            expect(page.locator("[data-equity-shl-editor='true'] [data-eqshl-problems='true']")).to_be_visible()
            modal = open_review(page)
            expect(modal.locator("[data-review-confirm='true']")).to_be_disabled()
            modal.locator("[data-review-cancel='true']").click()
            assert posts == []

            # 2) Stage valid Equity & SHL terms (explicit Share Capital, Share Premium, 6% SHL, Construction PIK ON)
            sc_input.fill("600")
            page.locator("[data-eqshl-field='share_premium_keur']").fill("400")
            page.locator("[data-eqshl-field='other_equity_before_shl_keur']").fill("100")
            page.locator("[data-eqshl-field='annual_coupon_pct']").fill("6")
            page.locator("details[data-fin-target='shl-detail'] > summary").click()
            page.locator("[data-eqshl-field='construction_pik_enabled']").select_option("ON")
            expect(page.locator("[data-equity-shl-editor='true'] [data-eqshl-problems='true']")).to_have_count(0)

            # 3) Disclose advanced valuation and stage Credit Coverage Policy plus Sponsor rate; one Save for both.
            open_sponsor_valuation(page)
            page.locator("[data-shl-sponsor-authority='true']").fill("FINANCIAL_OWNER:BrowserE2E")
            page.locator("[data-shl-sponsor-rate='true']").fill("12")
            page.locator("[data-shl-coverage-case='true']").select_option("BASE")
            page.locator("[data-shl-coverage-rate='true']").fill("5.5")
            page.locator("[data-shl-coverage-convention='true']").select_option("ACT_365_FIXED")
            page.locator("[data-shl-coverage-loan-life='true']").select_option("CONTRACTUAL_MATURITY")
            page.locator("[data-shl-coverage-authority='true']").fill("FINANCIAL_OWNER:BrowserE2E")
            assert posts == []
            modal = open_review(page)
            with page.expect_request(lambda r: r.method == "POST" and "/workbook/save-all" in r.url, timeout=20000) as sent:
                modal.locator("[data-review-confirm='true']").click()
            body = json.loads(sent.value.post_data)
            assert body["equity_shl"]["action"] == "save" and body["equity_shl"]["base_token"]
            assert [c["field_id"] for c in body["document_cells"]] == ["debt.valuation.configuration"]
            page.wait_for_selector("[data-review-modal='true']", state="detached", timeout=60000)
            expect(page.locator("[data-save-all-message='ok']")).to_be_visible(timeout=20000)
            assert len(posts) == 1 and "/workbook/save-all" in posts[0], posts       # one atomic request, no separate writer

            # 4) Reload preserves saved values before Run
            page.reload()
            _open_equity_shl(page, live_server, record.project_code)
            expect(page.locator("[data-eqshl-field='share_capital_keur']")).to_have_value("600")
            expect(page.locator("[data-eqshl-field='share_premium_keur']")).to_have_value("400")
            expect(page.locator("[data-eqshl-field='annual_coupon_pct']")).to_have_value("6")
            expect(page.locator("[data-shl-coverage-case='true']")).to_have_value("BASE")

            # 5) Run stays on Financing -> Equity & SHL tab and reaches CURRENT
            page.locator("[data-wf-run='true']").click()
            page.wait_for_selector("[data-workflow-bar='true'][data-bar-freshness='CURRENT']", timeout=90000)
            expect(page.locator("[data-equity-shl-editor='true']")).to_be_visible()
            page.locator("[data-eqshl-lastrun-details='true'] > summary").click()
            expect(page.locator("[data-eqshl-lastrun='true']")).to_be_visible()
            _shot(page, "equity-shl-after-run-1440")

            # 6) Debt Metrics displays LLCR & PLCR KPIs and curves without overflow
            page.goto(f"{live_server}/v2/model-react/{record.project_code}#debt-metrics")
            page.wait_for_selector("[data-dm-kpis='true']", timeout=30000)
            no_page_overflow(page)
            expect(page.locator("[data-dm-kpi='llcr']")).to_have_attribute("data-available", "true")
            expect(page.locator("[data-dm-kpi='plcr']")).to_have_attribute("data-available", "true")
            expect(page.locator("[data-dm-series='llcr']")).to_be_visible()
            expect(page.locator("[data-dm-series='plcr']")).to_be_visible()
            _shot(page, "debt-metrics-1440")

            # 7) Results displays Pure Equity NPV & Total Sponsor NPV
            page.goto(f"{live_server}/v2/model-react/{record.project_code}#results")
            page.wait_for_selector("[data-lender-metrics='true']", timeout=30000)
            no_page_overflow(page)
            expect(page.locator("[data-lender-metric='pure_equity_npv_keur']")).to_have_attribute("data-lender-metric-available", "true")
            expect(page.locator("[data-lender-metric='sponsor_npv_keur']")).to_have_attribute("data-lender-metric-available", "true")
            _shot(page, "results-1440")

        assert not [e for e in unexpected(errors) if "Failed to load resource" not in e], errors
    finally:
        try:
            page.unroute_all(behavior="ignoreErrors")
        except Exception:
            pass
        context.close()


def test_finco58_axe_core_wcag_aa_no_serious_or_critical_violations(live_server, fin_session):  # noqa: F811
    axe_path = os.environ.get("FINCO_AXE_CORE_PATH", "")
    if not axe_path or not Path(axe_path).is_file():
        pytest.skip("axe-core not available: set FINCO_AXE_CORE_PATH")

    context, page, record, errors = fin_session("finco58-axe", kind="wind", width=1440, height=900)
    try:
        _open_equity_shl(page, live_server, record.project_code)
        page.add_script_tag(path=axe_path)
        violations = page.evaluate(
            "async () => (await axe.run(document.querySelector('[data-investors-panel]'), "
            "{runOnly: ['wcag2a', 'wcag2aa', 'wcag21a', 'wcag21aa']})).violations"
            ".filter(v => v.impact === 'serious' || v.impact === 'critical')"
            ".map(v => ({id: v.id, impact: v.impact, n: v.nodes.length}))"
        )
        assert not violations, f"axe-core violations: {violations}"
        assert not [e for e in unexpected(errors) if "Failed to load resource" not in e], errors
    finally:
        context.close()
