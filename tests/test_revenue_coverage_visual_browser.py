"""Exact-date draft chart and unbooked commissioning preview through the live React workspace."""
from __future__ import annotations

from datetime import date, timedelta
from pathlib import Path
import json
import os

import pytest

from tests.model_react_wf2_browser_acceptance import history_count, ppa_panel
from tests.model_react_wf2_lifecycle_acceptance import run_button
from tests.test_workflow_c_browser_v1 import browser, live_server, Sess  # noqa: F401


def _api(session, surface):
    response = session.ctx.request.get(f"{session.base}/v2/model-react/{surface}?project={session.rec.project_code}")
    assert response.ok, response.text()[:400]
    return response.json()


def _set_project_inputs(session, **technical):
    tokens = _api(session, "inputs")["save"]
    result = session.ctx.request.post(session.base + tokens["url"],
        headers={"Origin": session.base, "Referer": session.url("#inputs/revenue")},
        data={**{k: tokens[k] for k in ("csrf_token", "content_hash", "workbook_version", "scenario_id")},
              "project": session.rec.project_code, "cells": [
                  {"field_id": "project_setup.technical."+key, "value": str(value)} for key,value in technical.items()]})
    assert result.ok and result.json()["model_executed"] is False, result.text()


def _shot(target, name):
    if folder := os.environ.get("FINCO_REVENUE_VISUAL_SCREENSHOT_DIR"):
        p = Path(folder)
        p.mkdir(parents=True, exist_ok=True)
        target.screenshot(path=str(p / name), animations="disabled")


def test_four_ppa_chart_is_live_from_first_draft_and_round_trips_on_real_model(live_server, browser):
    from playwright.sync_api import expect

    sess = Sess(live_server, browser, "coverage-visual-browser")
    page = sess.page
    try:
        _set_project_inputs(sess,p50_hours=2500)
        book = _api(sess, "revenue")["contracts"]
        assert book["date_authority_version"] == "OD-TIME-01/v1"
        cod = book["project_cod"]
        eol = (date.fromisoformat(book["operating_window"]["end"])+timedelta(days=1)).isoformat()
        cod_day = date.fromisoformat(cod)
        assert eol == cod_day.replace(year=cod_day.year+25).isoformat()
        y6, y16 = (cod_day.replace(year=cod_day.year+years).isoformat() for years in (5,15))
        assert cod == book["operating_window"]["start"]

        sess.open("#inputs/revenue")
        panel = ppa_panel(page)
        panel.get_by_role("button", name="Define a PPA contract").click()
        chart = panel.locator("[data-coverage-chart]")
        expect(chart).to_be_visible()
        expect(chart).to_have_attribute("data-chart-start", cod)
        expect(chart).to_have_attribute("data-chart-end", eol)
        expect(chart).to_contain_text("100 GWh/year · indicative gross P50 annual reference")
        expect(chart).to_contain_text("Incomplete physical draft")
        panel.get_by_text("Open exact dates and coverage table", exact=True).click()
        expect(panel.locator("[data-coverage-start]").first).to_contain_text("PPA not yet resolved")
        panel.get_by_text("Open exact dates and coverage table", exact=True).click()
        assert not _api(sess, "revenue")["contracts"]["active"]

        def field(i, key):
            return panel.locator(f"#ppa-{i}-{key}")

        def leg(i, start, end, pct, price):
            for key, value in (("start", start), ("end", end), ("share", pct), ("price", price)):
                field(i, key).fill(value)

        leg(0,cod,y6,"50","73")
        for i, start, end, pct, price in [(1,cod,y6,"40","77"),(2,cod,y6,"10","81"),(3,y6,y16,"100","66")]:
            panel.locator("[data-ppa-add]").click()
            leg(i,start,end,pct,price)

        first = chart.locator(f'[data-chart-window="{cod}"]')
        fourth = chart.locator(f'[data-chart-window="{y6}"]')
        last = chart.locator(f'[data-chart-window="{y16}"]')
        for label in ("50 GWh/year","40 GWh/year","10 GWh/year"):
            expect(chart.locator(".wf-coverage-breakdown")).to_contain_text(label)
        assert [float(v) for v in first.locator("[data-contract-share]").evaluate_all("spans => spans.map(v=>v.dataset.contractShare)")] == [.5,.4,.1]
        assert first.locator("[data-coverage-paint=uncovered]").count() == 0
        assert last.locator("[data-coverage-paint=uncovered]").count() == 1
        assert fourth.locator("[data-contract-share]").count() == 1
        chart.get_by_role("combobox", name="Delivery window").select_option(cod)
        page.mouse.move(0,0)
        _shot(chart,"01-four-ppa-desktop.png")

        # An actually sub-year hole keeps its exact edges, not an entire an operating year.
        gap_end = (date.fromisoformat(y6) + timedelta(days=17)).isoformat()
        field(3,"start").fill(gap_end)
        expect(fourth).to_have_attribute("data-window-end", gap_end)
        width = fourth.evaluate("e => parseFloat(e.style.width)")
        assert width == pytest.approx(100*17/(date.fromisoformat(eol)-cod_day).days,abs=1e-6)
        assert fourth.locator("[data-coverage-paint=uncovered]").count() == 1
        chart.get_by_role("combobox", name="Delivery window").select_option(y6)
        expect(chart.locator("[data-coverage-selected]")).to_contain_text("100% uncovered")
        field(3,"start").fill(y6)

        field(2,"share").fill("15")
        expect(panel.locator("[data-coverage-overlap]")).to_contain_text("105%")
        assert first.locator("[data-coverage-paint=excess]").count() == 1
        first.hover()
        expect(chart.locator("[data-coverage-selected]")).to_contain_text("Over-allocated by 5%")
        _shot(panel.locator("[data-revenue-coverage]"),"02-overlap-desktop.png")
        panel.locator("[data-ppa-save]").click()
        expect(panel.locator("[data-wf-status=error]")).to_contain_text("105%")
        assert not _api(sess, "revenue")["contracts"]["active"]
        assert history_count(sess.ctx,live_server,sess.rec)==0

        field(2,"share").fill("10")
        page.mouse.move(0,0)
        first.focus()
        page.keyboard.press("Tab")
        expect(fourth).to_be_focused()
        page.keyboard.press("Enter")
        expect(chart.locator("[data-coverage-selected]")).to_have_attribute("data-coverage-selected",y6)
        expect(chart.locator(".wf-coverage-breakdown")).to_contain_text("100 GWh/year")
        panel.get_by_text("Open exact dates and coverage table", exact=True).click()
        expect(panel.get_by_role("table", name="Contract coverage by delivery window. End dates are exclusive.")).to_be_visible()

        panel.locator("[data-ppa-save]").click()
        expect(page.locator("[data-ppa-editor=guided]")).to_be_visible(timeout=30000)
        page.reload()
        panel = ppa_panel(page)
        expect(panel.locator("[data-coverage-chart]")).to_be_visible()
        assert [s["volume_share"] for s in json.loads(_api(sess,"revenue")["contracts"]["raw"])["streams"]] == [.5,.4,.1,1]
        assert history_count(sess.ctx,live_server,sess.rec)==0

        # The same saved chart on a genuinely touch-enabled narrow viewport.
        mobile = browser.new_context(viewport={"width":390,"height":844},has_touch=True,is_mobile=True)
        try:
            mobile.add_cookies(sess.ctx.cookies())
            touch = mobile.new_page()
            touch.goto(sess.url("#inputs/revenue"))
            plot = touch.locator("[data-coverage-chart]")
            last = plot.locator(f'[data-chart-window="{y16}"]')
            last.tap()
            expect(plot.locator("[data-coverage-selected]")).to_contain_text("100% uncovered")
            touch.get_by_role("combobox",name="Delivery window").select_option(cod)
            expect(plot.locator("[data-coverage-selected]")).to_have_attribute("data-coverage-selected",cod)
            box=plot.bounding_box()
            assert box and 0<=box["x"] and box["x"]+box["width"]<=391
            _shot(plot,"03-four-ppa-phone.png")
        finally:
            mobile.close()

        if axe_path := os.environ.get("FINCO_AXE_CORE_PATH"):
            page.add_script_tag(path=axe_path)
            violations = page.evaluate("""async () => (await axe.run(document.querySelector('[data-revenue-coverage]'),
                {runOnly:['wcag2a','wcag2aa','wcag21a','wcag21aa']})).violations
                .filter(v => v.impact === 'serious' || v.impact === 'critical')
                .map(v => ({id:v.id, nodes:v.nodes.map(n => n.target)}))""")
            assert not violations, violations
        _set_project_inputs(sess,p50_hours=2250)
        page.reload()
        panel=ppa_panel(page)
        chart=panel.locator("[data-coverage-chart]")
        expect(chart).to_contain_text("90 GWh/year · indicative gross P50 annual reference")
        chart.get_by_role("combobox",name="Delivery window").select_option(cod)
        for label in ("45 GWh/year","36 GWh/year","9 GWh/year"):
            expect(chart.locator(".wf-coverage-breakdown")).to_contain_text(label)
        expect(chart.locator("[data-coverage-selected]")).to_contain_text("100% allocated")
        # Give the tail a real buyer before testing the funded Run. Leaving it
        # uncovered is a different case and can fail the debt/SHL repayment tests.
        panel.locator("[data-add-merchant]").click()
        field(4,"start").fill(y16)
        field(4,"end").fill(eol)
        field(4,"allocation").select_option("residual")
        field(4,"price").fill("104")
        panel.locator("[data-ppa-save]").click()
        expect(panel.locator("[data-wf-status=ok]")).to_contain_text("verified",timeout=30000)
        page.reload()
        assert _api(sess,"revenue")["contracts"]["rows"][-1]["type"]=="merchant"
        assert history_count(sess.ctx,live_server,sess.rec)==0
        with page.expect_response(lambda r:r.request.method=="POST" and r.url.endswith("/v2/workbook/run")) as execution:
            run_button(page).click()
        assert execution.value.ok, execution.value.text()[:300]
        expect(page.locator("[data-workflow-bar]")).to_have_attribute("data-bar-freshness","CURRENT",timeout=30000)
        assert history_count(sess.ctx,live_server,sess.rec)==1
        assert not sess.pageerrors
    finally:
        sess.ctx.close()


def test_commissioning_calculator_is_off_and_never_touches_a_saved_run(live_server, browser):
    from playwright.sync_api import expect

    sess = Sess(live_server,browser,"commissioning-visual-browser",template="generic_wind_reference")
    page = sess.page
    try:
        sess.open("#inputs/revenue")
        expect(page.locator("[data-ppa-editor]")).to_be_visible()
        run_button(page).click()
        expect(page.locator("[data-workflow-bar]")).to_have_attribute("data-bar-freshness","CURRENT",timeout=120000)
        sess.open("#inputs/revenue")
        before=_api(sess,"revenue")
        statement=_api(sess,"statements")
        assert history_count(sess.ctx,live_server,sess.rec)==1
        req_count=len(sess.runs)
        posts=[]
        page.on("request", lambda r: posts.append(r.url) if r.method=="POST" else None)
        widget=page.get_by_role("region", name="Pre-COD test generation preview")
        toggle=widget.get_by_role("checkbox",name="Preview a pre-COD test sale")
        expect(toggle).not_to_be_checked()
        toggle.check()
        date_in=widget.get_by_label("Metered delivery date")
        expected_timing=_api(sess,"construction-timing")["saved"]
        cod=expected_timing["cod_date"]
        assert expected_timing["engine_reproducible"]
        date_in.fill(cod)
        widget.get_by_label("Electricity sold (MWh)").fill("12.5")
        widget.get_by_label("Realized sale price (EUR/MWh)").fill("61.2")
        widget.get_by_label("Related cost of electricity sold (EUR)").fill("141")
        expect(widget).to_contain_text("strictly before COD")
        assert widget.locator("[data-commissioning-result]").count()==0
        date_in.fill((date.fromisoformat(cod)-timedelta(days=1)).isoformat())
        expect(widget.locator("[data-commissioning-result]")).to_contain_text("€765.00")
        expect(widget.locator("[data-commissioning-result]")).to_contain_text("€141.00")
        expect(widget.locator("[data-commissioning-result]")).to_contain_text("€624.00")
        expect(widget).to_contain_text("never change a Run")
        _shot(widget,"04-unbooked-test-sale.png")
        assert len(posts)==0 and len(sess.runs)==req_count
        assert _api(sess,"revenue")["save"]["content_hash"]==before["save"]["content_hash"]
        assert _api(sess,"revenue")["contracts"]==before["contracts"]
        assert _api(sess,"statements")["results"]==statement["results"]
        assert history_count(sess.ctx,live_server,sess.rec)==1
        toggle.uncheck()
        def with_different_construction_duration(route):
            response=route.fetch()
            payload=response.json()
            payload["saved"]["construction_months"] += 1
            route.fulfill(response=response, json=payload)
        pattern="**/v2/model-react/construction-timing?*"
        page.route(pattern,with_different_construction_duration)
        toggle.check()
        expect(widget).to_contain_text("could not be verified")
        assert date_in.count()==0
        page.unroute(pattern,with_different_construction_duration)
        page.reload()
        expect(toggle).not_to_be_checked()
        assert widget.locator("[data-commissioning-result]").count()==0
        assert not sess.pageerrors
    finally:
        sess.ctx.close()


def test_aligned_fixed_quantities_compare_to_server_p50_not_to_gross_reference(live_server,browser):
    from playwright.sync_api import expect

    sess=Sess(live_server,browser,"fixed-quantity-visual-browser")
    page=sess.page
    try:
        # Generic Solar seed: 40 MW, plant and grid each at 99%. First full
        # operating calendar year has no degradation, so independently solve for 90 GWh net.
        _set_project_inputs(sess,p50_hours=format(90000/(40*.99*.99),".12f"),cod_date="2031-01-01")
        sess.open("#inputs/revenue")
        panel=ppa_panel(page)
        panel.get_by_role("button",name="Define a PPA contract").click()
        chart=panel.locator("[data-coverage-chart]")
        for i, qty in enumerate(("50","40","10")):
            if i:
                panel.locator("[data-ppa-add]").click()
            def field(key):
                return panel.locator(f"#ppa-{i}-{key}")
            field("end").fill("2032-01-01")
            field("qmode").select_option("annual")
            field("unit").select_option("GWh")
            field("qty").fill(qty)
            field("price").fill("67")
        expect(panel.locator("[data-r04-state=blocked]")).to_contain_text("committed 100,000.000 MWh",timeout=15000)
        expect(chart.locator("[data-coverage-reviewed-volume]")).to_contain_text("100 GWh fixed commitments · 90 GWh reviewed P50 · 10 GWh excess commitment")
        expect(chart.locator("[data-coverage-selected]")).to_contain_text("111.1% committed against reviewed P50")
        assert chart.locator("[data-chart-window='2031-01-01'] [data-coverage-paint=excess]").count()==1
        expect(chart).not_to_contain_text("100 GWh/year · indicative gross P50 annual reference")
        _shot(chart,"05-fixed-cap-overlap.png")

        # Comparison is invalidated immediately on a partial-year edit, not after the new reply.
        panel.locator("#ppa-2-end").fill("2031-12-29")
        assert chart.locator("[data-coverage-reviewed-volume]").count()==0
        expect(chart.locator("[data-coverage-selected]")).to_contain_text("Needs physical MWh check")
        assert not _api(sess,"revenue")["contracts"]["active"]
        assert history_count(sess.ctx,live_server,sess.rec)==0
        assert not sess.pageerrors
    finally:
        sess.ctx.close()
