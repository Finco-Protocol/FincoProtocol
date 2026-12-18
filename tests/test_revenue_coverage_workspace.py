"""One real working-copy sequence; its preview, save and explicit Run must stay separate."""
import json

from playwright.sync_api import expect
from tests.model_react_wf1_browser_acceptance import make_session
from tests.model_react_wf2_browser_acceptance import goto_section, history_count, open_workspace, ppa_panel
from tests.model_react_wf2_lifecycle_acceptance import run_button
from tests.test_workflow_c_browser_v1 import live_server, browser  # noqa: F401


def test_serial_ppa_merchant_and_backed_cfd_complete_through_react(live_server,browser):
    ctx,page,rec,errors=make_session(browser,live_server,"coverage-stack-browser")
    try:
        def saved():
            r=ctx.request.get(f"{live_server}/v2/model-react/revenue?project={rec.project_code}")
            assert r.ok
            return r.json()["contracts"]
        def field(i,key):
            return page.locator(f"#ppa-{i}-{key}")
        open_workspace(page,live_server,rec,"inputs")
        panel=ppa_panel(page)
        panel.get_by_role("button",name="Define a PPA contract").click()
        years=saved()["operating_years"]
        assert len(years)>=20
        y1,y6,y11=years[0]["start"],years[5]["start"],years[10]["start"]
        end=years[19]["end"]
        field(0,"end").fill(y6); field(0,"share").fill("100"); field(0,"price").fill("71")
        panel.locator("[data-ppa-add]").click()
        field(1,"start").fill(y6); field(1,"end").fill(y11); field(1,"price").fill("84");field(1,"share").fill("100")
        panel.locator("[data-add-merchant]").click()
        field(2,"start").fill(y11);field(2,"end").fill(end);field(2,"price").fill("64");field(2,"share").fill("100")
        expect(panel.locator(f'[data-coverage-start="{y6}"]')).to_contain_text("ppa-2")
        expect(panel.locator(f'[data-coverage-start="{y11}"]')).to_contain_text("Merchant 100%")
        assert history_count(ctx,live_server,rec)==0
        # A double-sale is refused without replacing the draft or committing a Run.
        field(1,"start").fill(y1)
        expect(panel.locator("[data-revenue-coverage]")).to_contain_text("200%")
        panel.locator("[data-ppa-save]").click()
        expect(panel.locator("[data-wf-status=error]")).to_contain_text("200%")
        assert not saved()["active"]
        field(1,"start").fill(y6)
        panel.locator("[data-ppa-save]").click()
        page.locator("[data-ppa-editor=guided]").wait_for(timeout=20000)
        page.reload();panel=ppa_panel(page)
        assert [r["type"] for r in json.loads(saved()["raw"])["streams"]]==["ppa","ppa","merchant"]
        expect(field(2,"share")).to_have_value("100")
        assert history_count(ctx,live_server,rec)==0
        # Explicitly switching to residual must clear the now-inapplicable invalid share.
        field(2,"share").fill("bad")
        field(2,"allocation").select_option("residual")
        expect(field(2,"share")).to_be_disabled()
        panel.locator("[data-ppa-save]").click()
        expect(panel.locator("[data-wf-status=ok]")).to_contain_text("verified",timeout=20000)
        assert json.loads(saved()["raw"])["streams"][2]["volume_share"] is None
        # A signed overlay uses the selected physical sale, not a second allocation of MWh.
        panel.locator("[data-add-cfd]").click();field(3,"reference").select_option("merchant")
        field(3,"start").fill(y11);field(3,"end").fill(end);field(3,"price").fill("68");field(3,"share").fill("35")
        expect(panel.locator(f'[data-coverage-start="{y11}"]')).to_contain_text("cfd · 35%")
        # Navigation must not promote the previous 35% after invalid entry, nor lock a new CfD reference.
        field(3,"share").fill("invalid")
        page.locator('[data-workspace-destination="financing"]').click()
        # Cross-section transitions deliberately prompt; do not discard edits to get around that guard.
        page.get_by_role("button",name="Stay and keep editing").click()
        page.locator('[data-workspace-destination="inputs/opex"]').click()
        expect(page.locator("[data-cost-workbench-host=visible]")).to_be_visible(timeout=30000)
        page.locator('[data-workspace-destination="inputs/revenue"]').click(); panel=ppa_panel(page)
        expect(field(3,"share")).to_have_value("invalid")
        expect(field(3,"reference")).to_be_enabled()
        field(3,"price").fill("69")
        panel.locator("[data-ppa-save]").click()
        expect(panel.locator("[data-wf-status=error]")).to_contain_text("Nothing was saved")
        assert len(json.loads(saved()["raw"])["streams"])==3
        field(3,"share").fill("35")
        panel.locator("[data-ppa-save]").click()
        expect(panel.locator("[data-wf-status=ok]")).to_contain_text("verified",timeout=20000)
        page.reload(); panel=ppa_panel(page)
        book=json.loads(saved()["raw"]); assert book["streams"][3]["reference_stream_id"]=="merchant"
        assert book["streams"][3]["indexation_rate"]==0 and history_count(ctx,live_server,rec)==0
        run_button(page).click()
        page.wait_for_selector("[data-workflow-bar][data-bar-freshness=CURRENT]",timeout=120000)
        assert history_count(ctx,live_server,rec)==1
        base=f"{live_server}/v2/model-react/{rec.project_code}"
        page.goto(base+"#financing")
        expect(page.locator("[data-capital-structure-summary]")).to_contain_text("Sponsor equity")
        page.goto(base+"#debt-metrics")
        expect(page.locator("[data-weakest-period]")).to_contain_text("scheduled Senior service",timeout=30000)
        page.locator("[data-weakest-period] summary").click()
        expect(page.locator("[data-weakest-period]")).to_contain_text("Raw recorded ratio")
        assert history_count(ctx,live_server,rec)==1
        # Deleting an invalid row cannot leak its raw input into an adjacent row with the same prior share.
        goto_section(page,"inputs");panel=ppa_panel(page)
        field(0,"share").fill("not-a-percent")
        panel.get_by_role("button",name="Remove contract ppa",exact=True).click()
        page.get_by_role("button",name="Remove from draft",exact=True).click()
        expect(field(0,"share")).to_have_value("100")
        assert len(json.loads(saved()["raw"])["streams"])==4
        assert not [e for e in errors if "Failed to load resource" not in e], errors
    finally:
        ctx.close()
