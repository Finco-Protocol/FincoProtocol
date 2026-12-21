"""Committed Sources & Uses stay separate from the current input editor."""
from __future__ import annotations

from tests.finco61_support import save_via_review
from tests.test_revenue_coverage_visual_browser import _api
from tests.test_workflow_c_browser_v1 import Sess, browser, live_server  # noqa: F401


def test_financing_funding_summary_is_bound_to_the_run_and_not_working_terms(live_server, browser):
    from playwright.sync_api import expect

    sess = Sess(live_server, browser, "funding-summary")
    page = sess.page
    try:
        sess.open()
        sess.nav_to("financing")
        summary = page.get_by_role("region", name="Sources and Uses")
        before_run = summary.locator('[data-fin-funding-freshness="UNAVAILABLE"]')
        expect(before_run).to_contain_text("No committed Sources & Uses")
        expect(summary.locator("[data-fin-funding-source]")).to_have_count(0)
        expect(summary.locator("[data-fin-construction-funding]")).to_have_count(0)
        sess.run()

        last_run = summary.locator('[data-fin-funding-freshness="CURRENT"]')
        expect(last_run).to_be_visible()
        evidence = _api(sess, "financing/studio")["sources_uses"]
        assert evidence["view"]["run_kind"] == "LAST_RUN"
        assert evidence["identity_bound"] and not evidence["different_case"] and evidence["run_at"]
        expect(summary.locator("time")).to_have_attribute("datetime", evidence["run_at"])
        source_rows = summary.locator("[data-fin-funding-source]")
        expect(source_rows).to_have_count(4)
        projected_keys = [row["component_key"] for row in evidence["view"]["sources"]]
        assert projected_keys == [
            "senior_debt_keur", "junior_or_other_keur",
            "share_capital_and_other_equity_keur", "shareholder_loan_cash_keur",
        ]
        assert source_rows.evaluate_all("rows => rows.map(row => row.dataset.finFundingSource)") == projected_keys
        snapshot = source_rows.all_inner_texts()
        schedule = summary.locator("[data-fin-construction-funding]")
        expect(schedule).not_to_have_attribute("open", "")
        schedule.locator("summary").click()
        periods = schedule.locator("[data-fin-construction-period]")
        evidence_periods = evidence["view"]["construction_rows"]
        assert evidence_periods and periods.count() == len(evidence_periods)
        expect(periods.first).to_contain_text(evidence_periods[0]["date"])
        for canonical, cell in (
            ("senior_draw_keur", "senior_draw_keur"),
            ("sponsor_shl_cash_contribution_keur", "sponsor_shl_cash_contribution_keur"),
            ("shl_cash_draw_keur", "shl_cash_draw_keur"),
            ("sources_uses_difference_keur", "sources_uses_difference_keur"),
        ):
            value = next(row["value"] for row in evidence_periods[0]["fields"] if row["component_key"] == canonical)
            rendered = periods.first.locator(f"[data-fin-construction-component='{cell}']").inner_text()
            assert abs(float(rendered.replace(",", "")) - value) < 0.006
        original_rows = periods.all_inner_texts()

        field = page.locator('[data-field-id="debt.senior.interest_rate_pct"] input:visible, '
                             'input[data-field-id="debt.senior.interest_rate_pct"]:visible').first
        field.fill(str(float(field.input_value()) + 0.1))
        field.press("Tab")
        stale = summary.locator('[data-fin-funding-freshness="STALE"]')
        expect(stale).to_contain_text("not current for these inputs")
        assert stale.locator("[data-fin-funding-source]").all_inner_texts() == snapshot
        assert _api(sess, "financing/studio")["sources_uses"] == evidence
        assert periods.all_inner_texts() == original_rows
        save_via_review(page)
        expect(summary.locator('[data-fin-funding-freshness="STALE"]')).to_be_visible()
        saved_evidence = _api(sess, "financing/studio")["sources_uses"]
        assert saved_evidence["run_at"] == evidence["run_at"]
        assert saved_evidence["view"]["construction_rows"] == evidence_periods
        assert periods.all_inner_texts() == original_rows
        expect(summary).to_contain_text("Unmatched funding and first gap date are not calculated here")

        page.set_viewport_size({"width": 390, "height": 844})
        assert summary.evaluate("el => el.scrollWidth <= el.clientWidth + 1")
        expect(schedule.get_by_role("region")).to_be_visible()
        assert schedule.get_by_role("region").evaluate("el => el.scrollWidth > el.clientWidth")
        assert page.evaluate("document.documentElement.scrollWidth <= window.innerWidth + 1")
        assert not sess.pageerrors
    finally:
        sess.close()
