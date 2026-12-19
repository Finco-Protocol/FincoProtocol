"""Authenticated Solar Base financing review never commits or mutates a model."""
from __future__ import annotations

from datetime import timedelta
from decimal import Decimal

import pytest

from tests.finco61_support import open_advanced_lender_settings

from tests.model_react_wf2_browser_acceptance import history_count
from tests.test_revenue_coverage_visual_browser import _api, _shot
from tests.test_workflow_c_browser_v1 import browser, live_server, Sess  # noqa: F401

D = lambda n: Decimal(str(n))
PATH = "/v2/model-react/financing/solar-stack-review"


def terms_for(s):
    """Known explicit terms; give the required equity, as a user would."""
    from app.services.capex_sub_lines_integration import apply_user_sub_lines_replacing_base
    from app.v2.post_run_context import PostRunRequestContext
    from financial_engine.adapters.project_inputs import from_project_inputs
    from financial_engine.orchestrator import run_operating_model

    ctx = PostRunRequestContext.capture(owner_id=s.uid, project_id=s.rec.project_id)
    pi = ctx.draft_inputs.to_projectinputs()
    capex = apply_user_sub_lines_replacing_base(pi.capex, project_id=s.rec.project_id)
    periods = run_operating_model(from_project_inputs(pi)).periods
    construction = [p for p in periods if p.is_construction]
    operations = [p for p in periods if p.is_operation]
    draw = construction[0].period_start+timedelta(days=7)
    exposure = (pi.info.cod_date-draw).days
    instrument = {}
    for tier, amount, coupon, maturity in (("senior", 450, 4.1, 5), ("mezzanine", 210, 7.2, 7), ("shl", 400, 6.1, 9)):
        facility = dict(commitment_keur=amount, rate_pct=coupon, draw_date=draw.isoformat(),
                        maturity_date=operations[maturity].period_end.isoformat())
        if tier != "shl":
            facility["repayment"] = "LEVEL_PRINCIPAL"
        instrument[tier] = facility
    uses = D(capex.hard_capex_keur)+sum(D(instrument[k]["commitment_keur"])*D(instrument[k]["rate_pct"])*D(exposure)/D(36000)
                                      for k in ("senior", "mezzanine"))
    additional = uses-sum(D(f["commitment_keur"]) for f in instrument.values())-D(pi.financing.share_capital_keur)-D(pi.financing.share_premium_keur)
    return dict(**instrument, day_count="act_360", junior_idc_book_life_years=8, max_lender_gearing_pct=89,
                committed_additional_equity_keur=float(additional), ppa_haircut_pct=90), uses


def post(s, payload):
    return s.ctx.request.post(s.base+PATH, headers={"Origin":s.base, "Referer":s.url("#financing")}, data=payload)


def test_authenticated_solar_financing_review_shows_real_three_tier_cash_without_edit_or_run(live_server, browser):
    from playwright.sync_api import expect

    sess = Sess(live_server, browser, "independent-layered-workspace")
    page = sess.page
    try:
        # A committed normal Run already exists: results and history are the
        # user's actual read surface before and after the candidate calculation.
        sess.open()
        sess.run()
        assert history_count(sess.ctx,live_server,sess.rec)==1
        sess.nav_to("financing")
        studio = _api(sess,"financing/studio")
        original = _api(sess,"statements")["results"]
        terms, expected_uses=terms_for(sess)
        panel = page.locator("[data-solar-stack-review]")
        expect(panel).not_to_be_visible()
        open_advanced_lender_settings(page)
        expect(panel).to_be_visible(timeout=20000)
        expect(panel).not_to_have_attribute("open", "")
        panel.locator("[data-solar-review-open]").click()
        for tier, label in (("senior","Senior lender"),("mezzanine","Mezzanine lender"),("shl","Shareholder loan (SHL)")):
            fieldset=panel.get_by_role("group",name=label,exact=True)
            data=terms[tier]
            fieldset.get_by_label("Commitment (kEUR)").fill(str(data["commitment_keur"]))
            fieldset.get_by_label("Annual cash coupon from COD (%)" if tier=="shl" else "Fixed annual rate (%)").fill(str(data["rate_pct"]))
            fieldset.get_by_label("Construction draw date").fill(data["draw_date"])
            fieldset.get_by_label("Cash bullet maturity date" if tier=="shl" else "Contractual maturity date").fill(data["maturity_date"])
            if tier != "shl":
                fieldset.get_by_label("Repayment").select_option(data["repayment"])
        panel.get_by_label("Lender day count").select_option(terms["day_count"])
        panel.get_by_label("Mezzanine construction interest: book life (years)").fill(str(terms["junior_idc_book_life_years"]))
        panel.get_by_label("Maximum combined lender gearing (%)").fill(str(terms["max_lender_gearing_pct"]))
        panel.get_by_label("Committed additional equity (kEUR)").fill(str(terms["committed_additional_equity_keur"]))
        panel.get_by_label("Optional fixed PPA haircut (%)").fill(str(terms["ppa_haircut_pct"]))
        button=panel.get_by_role("button",name="Calculate preview")
        with page.expect_response(lambda r:r.url.endswith(PATH) and r.request.method=="POST",timeout=30000) as response:
            button.click()
        assert response.value.ok,response.value.text()
        raw=response.value.json()
        assert raw["committed_run"] is False
        candidate, downside=raw["cases"]
        assert candidate["status"]=="RECONCILED"
        assert candidate["summary"]["uses_keur"]==pytest.approx(float(expected_uses), rel=0, abs=1e-8)
        assert [candidate["summary"][key] for key in ("senior_keur","mezzanine_keur","shl_keur")]==[450.,210.,400.]
        assert candidate["summary"]["max_bs_residual_keur"]<1e-6
        assert [candidate["periods"][-1][f"{tier}_close_keur"] for tier in ("senior","mezzanine","shl")]==[0,0,0]
        results=panel.get_by_role("region",name="Preview results")
        expect(results).to_contain_text("Base case · Reconciled preview")
        expect(results).to_contain_text("Fixed PPA downside · Refused")
        assert downside["code"]=="SOLAR_LAYERED_CONTRACTUAL_SERVICE_CASH_SHORTFALL"
        assert downside["shortfall"]["unfunded_keur"]>0
        assert "periods" not in downside and "summary" not in downside and "funding_periods" not in downside
        assert sum(r["uses_keur"] for r in candidate["funding_periods"])==pytest.approx(float(expected_uses))
        for row in candidate["funding_periods"]:
            assert row["sources_keur"]==pytest.approx(row["uses_keur"],rel=0,abs=1e-8)
        expect(results).to_contain_text("No arrears or equity plug")
        _shot(results,"06-solar-three-tier-results.png")
        results.get_by_text("Period cash flows and closing debt",exact=True).click()
        table=results.get_by_role("table")
        expect(table.get_by_role("columnheader",name="SHL deductible interest")).to_be_visible()
        expect(table.get_by_role("columnheader",name="SHL closing")).to_be_visible()
        page.set_viewport_size({"width":390,"height":844})
        box=results.bounding_box()
        assert box and 0<=box["x"] and box["x"]+box["width"]<=391
        # On mobile the wide data table scrolls within this region, not the page.
        scroller=results.get_by_role("region",name="Period cash flows and closing debt")
        assert scroller.evaluate("e => e.scrollWidth > e.clientWidth")
        assert page.evaluate("document.documentElement.scrollWidth <= window.innerWidth + 1")
        results.get_by_text("Period cash flows and closing debt",exact=True).click()
        # Keep the global keyboard skip link from appearing over the captured
        # component if viewport emulation leaves it focused.
        results.get_by_text("Period cash flows and closing debt",exact=True).focus()
        _shot(results,"07-solar-three-tier-phone.png")
        page.reload()
        expect(panel).not_to_be_visible()
        open_advanced_lender_settings(page)
        expect(panel).to_be_visible(timeout=20000)
        expect(panel).not_to_have_attribute("open","")
        expect(panel.get_by_role("region",name="Preview results")).to_have_count(0)
        assert _api(sess,"financing/studio")["identity"]==studio["identity"]
        assert _api(sess,"statements")["results"]==original
        assert history_count(sess.ctx,live_server,sess.rec)==1 and len(sess.runs)==1
        assert not sess.pageerrors
    finally:
        sess.close()


def test_solar_preview_refuses_untrusted_and_out_of_scope_requests(live_server,browser):
    solar=Sess(live_server,browser,"scope-layered-solar")
    wind=Sess(live_server,browser,"scope-layered-wind",template="generic_wind_reference")
    anonymous=browser.new_context()
    try:
        studio=_api(solar,"financing/studio")
        terms, _=terms_for(solar)
        payload=dict(project=solar.rec.project_code,csrf_token=studio["solar_review"]["csrf_token"],
                     content_hash=studio["identity"]["content_hash"], workbook_version=studio["identity"]["workbook_version"],
                     terms=terms)
        assert anonymous.request.post(live_server+PATH,data=payload).status==401
        assert post(wind,{**payload,"project":solar.rec.project_id}).status==404
        assert post(wind,payload).status in (403,404)  # same short code is scoped to the logged-in owner
        assert post(solar,{**payload,"csrf_token":"invalid"}).status==403
        assert post(solar,{**payload,"content_hash":"0"*64}).status==409
        assert post(solar,{**payload,"terms":{**terms,"max_lender_gearing_pct":True}}).status==422
        assert post(solar,{**payload,"terms":{**terms,"unexpected":"x"*9000}}).status==422
        assert "solar_review" not in _api(wind,"financing/studio")
        before=history_count(solar.ctx,live_server,solar.rec)
        mild=post(solar,{**payload,"terms":{**terms,"ppa_haircut_pct":25}})
        assert mild.ok,mild.text()
        baseline,stress=mild.json()["cases"]
        assert baseline["status"]==stress["status"]=="RECONCILED"
        for k in ("senior_keur","mezzanine_keur","shl_keur","uses_keur","sponsor_equity_keur"):
            assert baseline["summary"][k]==stress["summary"][k]
        assert stress["summary"]["min_lender_coverage"]<baseline["summary"]["min_lender_coverage"]
        assert history_count(solar.ctx,live_server,solar.rec)==before==0
    finally:
        anonymous.close()
        solar.close()
        wind.close()
