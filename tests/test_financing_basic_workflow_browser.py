"""Synthetic browser acceptance of the single Financing Inputs workflow."""
from __future__ import annotations

import json

import pytest

from tests.finco61_support import assert_two_card_financing_layout, open_coinvestors, open_review
from tests.test_revenue_coverage_visual_browser import _api
from tests.test_solar_financing_draft_browser import _last_run
from tests.test_workflow_c_browser_v1 import Sess, browser, live_server  # noqa: F401


def _eq(page, key):
    return page.locator(f"[data-equity-shl-editor] [data-eqshl-field='{key}']")


def _assert_split(studio, *, equity_only):
    su = studio["sources_uses"]
    assert su["identity_bound"]
    view = su["view"]
    assert view["freshness"] == "CURRENT" and view["balance_status"] == "BALANCED"
    actual = {row["authority"].rsplit(".", 1)[-1]: row["value"] for row in view["sources"]}
    senior = actual["senior_debt_keur"]
    equity = actual["share_capital_and_other_equity_keur"]
    shl = actual["shareholder_loan_cash_keur"]
    junior = actual["junior_or_other_keur"]
    uses = view["total_uses"]["value"]
    assert senior > 0 and equity > 0 and junior == 0
    if equity_only:
        assert shl == 0
    else:
        assert shl > 0
    # From the external Senior, legal equity and SHL source rows, independently
    # reconcile the displayed Uses. Selecting sponsor equity does not remove Senior.
    assert senior + equity + shl == pytest.approx(uses, abs=1e-8)
    return senior, equity, shl, uses


@pytest.mark.parametrize(("technology", "equity_only"), [("solar", False), ("wind", True)])
def test_basic_financing_one_atomic_review_reopen_then_explicit_run(live_server, browser, technology, equity_only):
    from playwright.sync_api import expect

    sess = Sess(live_server, browser, f"finance-basic-{technology}", template=f"generic_{technology}_reference")
    page = sess.page
    try:
        sess.open("#inputs")
        sess.run()
        prior = _last_run(sess)
        assert prior[3] == 1
        sess.nav_to("financing")
        expect(page.get_by_role("heading", name="Project financing")).to_be_visible()
        basic = page.locator("[data-financing-basic]")
        expect(basic.get_by_role("heading", name="Senior loan")).to_be_visible()
        expect(basic.get_by_role("heading", name="Sponsor funding")).to_be_visible()
        expect(basic.locator("[data-field-id='debt.equity_shl.configuration']")).to_have_count(0)
        expect(basic.get_by_role("button", name="Save terms")).to_have_count(0)
        expect(page.locator("details[data-financing-advanced][open]")).to_have_count(0)
        expect(page.locator("details[data-fin-target='valuation-policy'][open]")).to_have_count(0)
        expect(page.locator("[data-bar-save-all]")).to_have_count(1)
        expect(page.locator("[data-fin-funding-freshness='CURRENT']")).to_be_visible()
        assert_two_card_financing_layout(page, 1440)
        before = _api(sess, "financing/equity-shl")["equity_shl"]["config"]
        original_share_capital = before["share_capital_keur"]
        original_funding = _api(sess, "financing/studio")["sources_uses"]["view"]["total_uses"]

        saving = []
        page.on("request", lambda r: saving.append(r.url) if r.method == "POST" and "/workbook/save" in r.url else None)
        rate = basic.locator("input[data-field-id='debt.senior.interest_rate_pct']")
        expect(rate).to_be_editable()
        new_rate = "6.17"
        assert float(rate.input_value()) != float(new_rate)
        rate.fill(new_rate)
        mode = "EQUITY_ONLY" if equity_only else "SHARE_CAPITAL_THEN_SHL"
        _eq(page, "sponsor_funding_mode").select_option(mode)
        _eq(page, "share_capital_keur").fill("716")
        if equity_only:
            confirm = _eq(page, "confirm_discard_shl_terms")
            if confirm.count():
                confirm.check()
            expect(_eq(page, "annual_coupon_pct")).to_have_count(0)
        else:
            _eq(page, "annual_coupon_pct").fill("8.2")
            shl_detail = basic.locator("details[data-fin-target='shl-detail']")
            assert shl_detail.get_attribute("open") is None
            shl_detail.locator("> summary").click()
            _eq(page, "timing_basis").select_option("COD_RELATIVE")
        expect(basic.locator(f"[data-sponsor-residual-policy='{mode}']")).to_be_visible()
        expect(page.locator("[data-wf-run]")).to_be_disabled()
        expect(page.locator("[data-fin-funding-freshness='STALE']")).to_be_visible()
        assert _api(sess, "financing/equity-shl")["equity_shl"]["config"]["share_capital_keur"] == original_share_capital
        assert _api(sess, "financing/studio")["sources_uses"]["view"]["total_uses"] == original_funding
        # A local recovery read remains available and does not clear either
        # type of staged edit or change the prior Run.
        with page.expect_response(lambda r:r.request.method == "GET" and "/financing/equity-shl" in r.url):
            page.get_by_role("button", name="Reload saved values", exact=True).click()
        expect(rate).to_have_value(new_rate)
        expect(_eq(page, "sponsor_funding_mode")).to_have_value(mode)
        expect(_eq(page, "share_capital_keur")).to_have_value("716")
        modal = open_review(page)
        assert not saving and _last_run(sess) == prior, "reloading or opening review may not Save or Run"
        expect(modal.locator("[data-change-id='financing:debt.senior.interest_rate_pct']")).to_have_count(1)
        with page.expect_response(lambda r:r.request.method == "POST" and r.url.endswith("/workbook/save-all")) as saved:
            modal.locator("[data-review-confirm]").click()
        response = saved.value
        assert response.ok, response.text()
        assert response.json()["model_executed"] is False
        body = json.loads(response.request.post_data)
        assert body["cells"] == [{"field_id":"debt.senior.interest_rate_pct","value":new_rate}]
        sponsor = body["equity_shl"]
        assert sponsor["action"] == "save" and sponsor["base_token"]
        doc = json.loads(sponsor["config_json"])
        assert doc["sponsor_funding_mode"] == mode and doc["share_capital_keur"] == 716
        assert len(saving) == 1 and _last_run(sess) == prior
        expect(page.locator("[data-save-all-message='ok']")).to_be_visible()
        page.reload()
        expect(rate).to_have_value(new_rate)
        expect(_eq(page, "sponsor_funding_mode")).to_have_value(mode)
        expect(_eq(page, "share_capital_keur")).to_have_value("716")
        reloaded = _api(sess, "financing/equity-shl")["equity_shl"]["config"]
        assert reloaded["sponsor_funding_mode"] == mode and reloaded["share_capital_keur"] == 716
        if not equity_only:
            expect(_eq(page, "annual_coupon_pct")).to_have_value("8.2")
        else:
            assert reloaded["shl"] is None
        assert _last_run(sess) == prior

        sess.run()
        expect(page.locator("[data-fin-funding-freshness='CURRENT']")).to_be_visible()
        committed = _last_run(sess)
        assert committed[0] != prior[0] and committed[3] == 2
        _assert_split(_api(sess, "financing/studio"), equity_only=equity_only)
        page.locator("[data-fin-open-debt-overview]").click()
        page.get_by_role("button", name="Edit DSCR terms in Inputs → Financing").click()
        contracts = page.locator("[data-financing-advanced][open] [data-financing-advanced-block='repayment']")
        expect(contracts.get_by_label("Contractual DSCR (covenant)", exact=True)).to_be_visible()
        expect(contracts).to_be_focused()
        assert _last_run(sess)[3] == 2         # review navigation is not a Run
        assert not sess.pageerrors
    finally:
        sess.close()


def test_basic_financing_narrow_alias_and_read_only_evidence(live_server, browser):
    from playwright.sync_api import expect

    sess = Sess(live_server, browser, "finance-basic-narrow", viewport={"width":390, "height":844})
    try:
        sess.open("#inputs/financing")
        page = sess.page
        expect(page.locator("[data-financing-basic]")).to_be_visible()
        expect(page.locator("[data-fin-funding-freshness='UNAVAILABLE']")).to_be_visible()
        expect(page.get_by_text("Unmatched funding and first gap date are not calculated here.", exact=False)).to_be_visible()
        expect(page.locator("[data-fin-funding-source]")).to_have_count(0)
        expect(page.locator("details[data-financing-advanced][open]")).to_have_count(0)
        assert_two_card_financing_layout(page, 390)
        assert page.evaluate("document.documentElement.scrollWidth <= innerWidth + 1")
        page.locator("[data-fin-open-debt-overview]").click()
        expect(page.locator("[data-debt-metrics], [data-dm-empty]")).to_be_visible()
        expect(page.locator("[data-financing-basic]")).to_have_count(0)
        assert _last_run(sess)[3] == 0
        assert not sess.pageerrors
    finally:
        sess.close()


def test_local_financing_reload_does_not_reload_separate_agreement_draft(live_server, browser):
    from playwright.sync_api import expect

    sess = Sess(live_server, browser, "finance-reload-local-agreement")
    page = sess.page
    try:
        sess.open("#financing")
        open_coinvestors(page)
        agreement = page.locator("[data-inv='agreement_id']")
        expect(agreement).to_be_editable()
        agreement.fill("SYNTHETIC-WORKING-DRAFT")
        expect(page.locator("[data-wf-run]")).to_be_disabled()
        agreement_reads, writes = [], []

        def observe(request):
            if request.method == "GET" and "/model-react/investors/agreement" in request.url:
                agreement_reads.append(request.url)
            elif request.method == "POST":
                writes.append(request.url)

        page.on("request", observe)
        with page.expect_response(lambda r:r.request.method == "GET" and "/financing/equity-shl" in r.url) as read:
            page.get_by_role("button", name="Reload saved values", exact=True).click()
        assert read.value.ok
        expect(page.locator("[data-financing-editing]")).to_have_attribute("aria-busy", "false")
        expect(agreement).to_have_value("SYNTHETIC-WORKING-DRAFT")
        expect(page.locator("[data-wf-run]")).to_be_disabled()
        assert agreement_reads == [] and writes == []
        assert _last_run(sess)[3] == 0
    finally:
        sess.close()
