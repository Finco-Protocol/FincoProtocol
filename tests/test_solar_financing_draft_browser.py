"""Owner-authorized, atomic Solar financing draft; not a new Run authority."""
from __future__ import annotations

from copy import deepcopy
from json import dumps
from uuid import uuid4

import pytest

from tests.finco61_support import open_advanced_lender_settings, open_review
from tests.model_react_wf2_browser_acceptance import history_count
from tests.test_revenue_coverage_visual_browser import _api
from tests.test_solar_layered_review_browser import terms_for
from tests.test_workflow_c_browser_v1 import browser, live_server, Sess  # noqa: F401
from app.workbook.solar_financing_draft import FIELD_ID, RUN_CODE, SCHEMA, SNAPSHOT_KEY


def _last_run(s):
    from app.persistence.workspace_repository import get_workspace_state

    ws = get_workspace_state(s.uid, s.rec.project_id)
    return (ws.last_runtime_snapshot_id, ws.last_runtime_summary, ws.last_financial_statements,
            history_count(s.ctx, s.base, s.rec))


def _form(panel, terms):
    for k, title in (("senior","Senior lender"),("mezzanine","Mezzanine lender"),("shl","Shareholder loan (SHL)")):
        inputs=panel.get_by_role("group",name=title,exact=True)
        for label,field in (
            ("Commitment (kEUR)","commitment_keur"),
            ("Annual cash coupon from COD (%)" if k=="shl" else "Fixed annual rate (%)","rate_pct"),
            ("Construction draw date","draw_date"),
            ("Cash bullet maturity date" if k=="shl" else "Contractual maturity date","maturity_date"),
        ):
            inputs.get_by_label(label).fill(str(terms[k][field]))
        if k != "shl":
            inputs.get_by_label("Repayment").select_option(terms[k]["repayment"])
    panel.get_by_label("Lender day count").select_option(terms["day_count"])
    for label,field in (
        ("Mezzanine construction interest: book life (years)","junior_idc_book_life_years"),
        ("Maximum combined lender gearing (%)","max_lender_gearing_pct"),
        ("Committed additional equity (kEUR)","committed_additional_equity_keur"),
        ("Optional fixed PPA haircut (%)","ppa_haircut_pct"),
    ):
        panel.get_by_label(label).fill(str(terms[field]))


def _save_from_bar(page):
    modal=open_review(page)
    with page.expect_response(lambda r:r.request.method=="POST" and r.url.endswith("/workbook/save-all")) as applied:
        modal.locator("[data-review-confirm='true']").click()
    response=applied.value
    assert response.ok,response.text()
    assert response.json()["ok"] is True
    assert response.json()["model_executed"] is False
    return response.json()


def test_add_save_reload_hard_fail_and_clear_real_solar_run(live_server,browser):
    from playwright.sync_api import expect

    sess=Sess(live_server,browser,"solar-draft-browser")
    page=sess.page
    try:
        sess.open()
        sess.run()
        original=_last_run(sess)
        assert original[0] and original[3]==1
        sess.nav_to("financing")
        studio=_api(sess,"financing/studio")
        assert studio["solar_review"]["saved_draft"]["status"]=="NOT_SET"
        panel=page.locator("[data-solar-stack-review]")
        expect(panel).not_to_be_visible()
        open_advanced_lender_settings(page)
        panel.locator("[data-solar-review-open]").click()
        terms, uses=terms_for(sess)
        _form(panel,terms)
        panel.get_by_role("button",name="Stage financing draft").click()
        expect(panel.locator('[data-solar-draft-status="staged"]')).to_contain_text("Use Save changes")
        assert _api(sess,"financing/studio")["solar_review"]["saved_draft"]["status"]=="NOT_SET"
        assert _last_run(sess)==original
        _save_from_bar(page)
        saved=_api(sess,"financing/studio")
        assert saved["identity"]["content_hash"]!=studio["identity"]["content_hash"]
        assert saved["solar_review"]["saved_draft"]["terms"]==terms
        assert _last_run(sess)==original

        page.reload()
        expect(page.locator("[data-wf-run]")).to_be_disabled()
        expect(page.locator(f'[data-financing-run-gate="{RUN_CODE}"]')).to_contain_text("Run is blocked")
        page.get_by_role("button", name="Review or remove Solar draft").click()
        expect(panel.locator('[data-solar-draft-status="saved"]')).to_contain_text("Run not released")
        expect(panel.get_by_role("group",name="Mezzanine lender").get_by_label("Commitment (kEUR)")).to_have_value("210")
        expect(panel.get_by_role("group",name="Shareholder loan (SHL)").get_by_label("Cash bullet maturity date")).to_have_value(terms["shl"]["maturity_date"])
        with page.expect_response(lambda r:r.request.method=="POST" and r.url.endswith("/solar-stack-review")) as preview:
            panel.get_by_role("button",name="Calculate preview").click()
        assert preview.value.ok,preview.value.text()
        base,downside=preview.value.json()["cases"]
        assert base["summary"]["uses_keur"]==pytest.approx(float(uses),abs=1e-8)
        row=base["periods"][0]
        assert "dividend_keur" not in row
        assert row["residual_cash_after_service_keur"]==pytest.approx(
            row["cfads_keur"]-row["senior_service_keur"]-row["mezzanine_service_keur"]-row["shl_service_keur"],abs=1e-8)
        assert downside["status"]=="REFUSED" and "periods" not in downside

        # The UI disables this transaction with the exact server reason, so a
        # direct signed call also verifies the unchanged authoritative refusal.
        assert len(sess.runs)==1
        ws=_api(sess,"workspace")
        assert ws["financing_run_block"]["code"]==RUN_CODE
        contract=_api(sess,"runs")["run_contract"]
        execution=sess.ctx.request.post(sess.base+contract["url"], headers={"Accept":"application/json"}, form={
            "project":sess.rec.project_code, "csrf_token":contract["csrf_token"],
            "workbook_version":ws["workbook"]["version"], "content_hash":ws["workbook"]["composite_hash"],
        })
        assert execution.status==409,execution.text()
        refusal=execution.json()
        assert refusal["outcome"]=="REFUSED" and refusal["error_code"]==RUN_CODE
        assert _last_run(sess)==original
        assert _api(sess,"financing/studio")["solar_review"]["saved_draft"]["terms"]==terms

        # A refusal does not execute or remove the candidate. A separate
        # explicit, atomic clear is required before the existing financing runs.
        expect(panel).to_be_visible(timeout=20000)
        if panel.get_attribute("open") is None:
            panel.locator("[data-solar-review-open]").click()
        panel.get_by_role("button",name="Stage removal").click()
        expect(panel.locator('[data-solar-draft-status="staged"]')).to_contain_text("Removal staged")
        assert _api(sess,"financing/studio")["solar_review"]["saved_draft"]["status"]=="SAVED_DRAFT"
        _save_from_bar(page)
        assert _api(sess,"financing/studio")["solar_review"]["saved_draft"]["status"]=="NOT_SET"
        # Clearing restores the same model content; the bar can already show
        # CURRENT for the original Run. Wait for the new request to commit,
        # not for that pre-existing label.
        with page.expect_response(lambda r:r.request.method=="POST" and r.url.endswith("/v2/workbook/run")) as reopened:
            sess.run()
        assert reopened.value.ok,reopened.value.text()
        accepted=reopened.value.json()
        latest=_last_run(sess)
        assert accepted["outcome"]=="COMMITTED" and accepted["runtime_snapshot_id"]==latest[0]
        assert latest[0]!=original[0] and latest[3]==2
        assert not sess.pageerrors
    finally:
        sess.close()


def _body(s,docs,**changes):
    workspace=_api(s,"workspace")
    cap=workspace["save_all"]
    wb=workspace["workbook"]
    return dict(project=s.rec.project_code, csrf_token=cap["csrf_token"], content_hash=wb["composite_hash"],
                workbook_version=wb["version"], scenario_id=wb["scenario_id"],request_id=uuid4().hex,
                document_cells=docs,**changes)


def _post(s,body):
    return s.ctx.request.post(s.base+"/v2/workbook/save-all",
                              headers={"Origin":s.base,"Referer":s.url("#financing")},data=body)


def test_solar_draft_document_and_composite_cas_share_one_no_write_failure(live_server,browser):
    s=Sess(live_server,browser,"solar-draft-fences")
    other=Sess(live_server,browser,"solar-draft-wind",template="generic_wind_reference")
    try:
        terms,_=terms_for(s)
        doc=dict(field_id=FIELD_ID,base="",value=dumps({"schema":SCHEMA,"terms":terms}))
        request=_body(s,[doc])
        before_workspace=_api(s,"workspace")["workbook"]
        assert _post(s,{**request,"csrf_token":"invalid"}).status==403
        assert _post(s,{**request,"content_hash":"0"*64}).status==409
        assert _post(s,_body(s,[doc,doc])).status==422
        assert _post(s,_body(s,[{"field_id":FIELD_ID,"base":""}])).status==422
        assert _post(s,_body(s,[],cells=[{"field_id":FIELD_ID,"value":doc["value"]}])).status==422
        assert _post(s,_body(s,[{**doc,"base":"changed elsewhere"}])).json()["code"]=="SOLAR_DRAFT_BASE_STALE"
        bad=deepcopy(terms)
        bad["shl"]["maturity_date"]=terms["senior"]["maturity_date"]
        failed = _post(s,_body(s,[{**doc,"value":dumps({"schema":SCHEMA,"terms":bad})}],
                    cells=[{"field_id":"project_setup.technical.p50_hours","value":"2345"}]))
        assert failed.status==422 and failed.json()["code"]=="SOLAR_DRAFT_SHL_MATURITY_AFTER_LENDERS"
        assert _api(s,"workspace")["workbook"]["composite_hash"]==before_workspace["composite_hash"]
        assert _api(s,"financing/studio")["solar_review"]["saved_draft"]["status"]=="NOT_SET"
        assert _post(other,_body(other,[doc])).json()["code"]=="SOLAR_DRAFT_SCOPE_CLOSED"
        assert "solar_review" not in _api(other,"financing/studio")

        applied = _post(s,request)
        assert applied.ok,applied.text()
        replay = _post(s,request)
        assert replay.ok and replay.json()["replayed"] is True
        assert replay.json()["content_hash"]==applied.json()["content_hash"]
        from app.persistence.workspace_repository import get_workspace_state
        state=get_workspace_state(s.uid,s.rec.project_id)
        assert SNAPSHOT_KEY in state.draft_snapshot
        assert SNAPSHOT_KEY not in (state.saved_snapshot or {})
        assert _last_run(s)[3]==0
    finally:
        s.close()
        other.close()


def test_saved_base_draft_does_not_inherit_into_a_legitimate_named_solar_run(live_server,browser):
    s=Sess(live_server,browser,"solar-draft-named-scope")
    try:
        terms,_=terms_for(s)
        raw=dumps({"schema":SCHEMA,"terms":terms})
        doc={"field_id":FIELD_ID,"base":"","value":raw}
        assert _post(s,_body(s,[doc])).ok
        stored=_api(s,"financing/studio")["solar_review"]["saved_draft"]["stored"]
        create=_api(s,"scenarios")["mutations"]["create"]
        result=s.ctx.request.post(s.base+create["url"],form={
            "project":s.rec.project_code,"csrf_token":create["csrf_token"],"scenario_name":"Lender sensitivity"},
            max_redirects=0)
        assert result.status==303,result.text()
        scenarios=_api(s,"scenarios")
        active=next(r for r in scenarios["scenarios"] if r["active"])
        assert active["name"]=="Lender sensitivity" and not active["is_base_case"]
        assert "solar_review" not in _api(s,"financing/studio")
        assert _api(s,"workspace")["financing_run_block"] is None
        deny=_post(s,_body(s,[{**doc,"base":stored,"value":""}]))
        assert deny.status==422 and deny.json()["code"]=="SOLAR_DRAFT_SCOPE_CLOSED"
        s.open()
        s.run()
        assert _last_run(s)[3]==1
        from app.persistence.workspace_repository import get_workspace_state
        state=get_workspace_state(s.uid,s.rec.project_id)
        assert state.last_runtime_scenario_id==active["scenario_id"]
        assert state.draft_snapshot[SNAPSHOT_KEY]==stored
    finally:
        s.close()
