"""Synthetic real-browser Financing acceptance; canonical writers and real persistence.

B1: the Financing page has no block Save.  Every edit is staged into the shell store and committed by the ONE header
Save changes -> review -> single confirmation (one atomic /v2/workbook/save-all).  These tests keep the PR3b2 guarantees
(one request, exact cells, Run untouched, CAS refusal keeps the draft, unknown outcome replays the identical request,
bankability draft survives navigation, scenario guard) and assert them through that one Save path."""
import copy
import json
import os
from pathlib import Path
import re
import pytest
from playwright.sync_api import expect
from tests.finco61_support import fin_group, fin_output, open_review, save_via_review  # noqa: F401
from tests.model_react_rcm_financing_acceptance import fin_session, no_page_overflow

__all__=('fin_session','test_pr3b2_atomic_block_and_unchanged_run','test_pr3b2_stale_csrf_and_retry_keep_draft','test_pr3b2_unknown_outcome_replays_identical_request','test_pr3b2_bankability_draft_and_original_paths','test_pr3b2_scenario_guard_keeps_then_discards_only_on_confirmation','test_pr3b2_changed_bankability_keeps_local_draft_until_review','test_pr3b2_investor_discard_keeps_separate_scalar_draft')

def fields(context,base,code):
    return context.request.get(base+'/v2/model-react/fields/debt',params={'project':code}).json()

def open_inputs(page,base,code):
    page.goto(f'{base}/v2/model-react/{code}#financing')
    page.wait_for_selector('[data-financing-editing="true"]',timeout=60000)
    page.wait_for_function("() => document.querySelector('[data-financing-editing]').getAttribute('aria-busy') === 'false'")
    return page.locator('[data-financing-editing]')

def draft(rec):
    from app.persistence.workspace_repository import get_workspace_state
    w=get_workspace_state(rec.user_id,rec.project_id)
    return copy.deepcopy(w.draft_snapshot),w.last_runtime_snapshot_id,copy.deepcopy(w.last_runtime_summary)

SAVED_TOAST="[data-save-all-message='ok']"

def open_advanced(root):
    """B1: the advanced lender terms (bankability) live behind one disclosure on the same page."""
    parent=root.locator("details[data-financing-advanced]")
    parent.wait_for()
    if parent.get_attribute("open") is None:
        parent.locator("> summary").click()
    adv=root.locator('details[data-fin-target="bankability"]')
    if adv.get_attribute('open') is None:adv.locator('> summary').click()
    return root.locator('[data-bankability-editor]')

def no_block_save(root):
    """B1: no Save / Reset button inside the Financing editing section (the header Save changes is the only commit)."""
    assert root.get_by_role('button',name=re.compile(r'^(Save|Reset) ')).count()==0


@pytest.mark.parametrize('width',[1440,390,320])
def test_pr3b2_atomic_block_and_unchanged_run(live_server,fin_session,width):
    from tests.model_react_wf1_browser_acceptance import run_canonical
    context,page,rec,errors=fin_session('pr3b2-save-'+str(width),width=width)
    if width==1440:run_canonical(context,live_server,rec.project_code)
    before=draft(rec);writes=[]
    from app.services.reference_seed_service import create_reference_seeded_project
    other=create_reference_seeded_project(user_id=rec.user_id,template_source='generic_solar_reference',requested_name='PR3b2 isolated other project',capacity_mw=20.)
    other_before=draft(other)
    page.on('request',lambda r:writes.append(json.loads(r.post_data)) if r.method=='POST' and '/workbook/save-all' in r.url else None)
    root=open_inputs(page,live_server,rec.project_code)
    no_block_save(root)
    assert draft(rec)==before
    data=fields(context,live_server,rec.project_code)
    for fid,value in [('debt.senior.gearing_pct','77'),('debt.senior.interest_rate_pct','4.21')]:
        f=next(f for f in data['fields'] if f['field_id']==fid)
        assert f['binding_label']=='bound'
        root.get_by_label(f['label'],exact=True).fill(value)
    assert writes==[] and draft(rec)==before                       # staging writes nothing
    modal=open_review(page)
    assert modal.get_attribute('data-review-count')=='2' and writes==[]
    modal.locator("[data-review-confirm='true']").click()
    page.wait_for_selector("[data-review-modal='true']",state='detached',timeout=60000)
    page.locator(SAVED_TOAST).wait_for(timeout=60000)
    assert len(writes)==1 and len(writes[0]['cells'])==2
    assert {c['field_id'] for c in writes[0]['cells']}=={'debt.senior.gearing_pct','debt.senior.interest_rate_pct'}
    assert writes[0]['contracts_json'] is None and writes[0]['cost_lines']==[] and 'profile_json' not in writes[0]
    assert 'equity_shl' not in writes[0] and 'document_cells' not in writes[0]
    after=draft(rec);assert after[1:]==before[1:]
    fresh=fields(context,live_server,rec.project_code)
    authoritative=context.request.get(live_server+'/v2/model-react/financing/studio',params={'project':rec.project_code}).json()
    open_advanced(root)
    # The committed Save re-reads the page (no reload); the grid then shows exactly the authoritative period rates.
    expected=[float(p['rate_pct']) for p in authoritative['bankability']['periods']]
    page.wait_for_function("""(exp) => exp.every((v, i) => { const el = document.querySelector(`[data-financing-editing] [data-grid-cell="rate-${i}"]`);
        return el && Math.abs(parseFloat(el.value) - v) < 1e-9; })""",arg=expected,timeout=60000)
    intended={'debt.senior.gearing_pct','debt.senior.interest_rate_pct'}
    assert {f['field_id']:f['value'] for f in fresh['fields'] if f['binding_label']=='bound' and f['field_id'] not in intended}=={f['field_id']:f['value'] for f in data['fields'] if f['binding_label']=='bound' and f['field_id'] not in intended}
    assert draft(other)==other_before
    assert float(next(f['value'] for f in fresh['fields'] if f['field_id']=='debt.senior.interest_rate_pct'))==4.21
    assert float(next(f['value'] for f in fresh['fields'] if f['field_id']=='debt.senior.gearing_pct'))==77
    page.reload();root=page.locator('[data-financing-editing]');root.get_by_label('All-in Interest Rate',exact=True).wait_for(timeout=60000)
    assert float(root.get_by_label('All-in Interest Rate',exact=True).input_value())==4.21
    no_page_overflow(page)
    shots=os.environ.get('PR3B2_SCREENSHOT_DIR')
    if shots:Path(shots).mkdir(parents=True,exist_ok=True);page.screenshot(path=str(Path(shots)/f'financing-{width}.png'),full_page=True)
    assert not [e for e in errors if 'Failed to load resource' not in e]

def test_pr3b2_stale_csrf_and_retry_keep_draft(live_server,fin_session):
    context,page,rec,errors=fin_session('pr3b2-refusal')
    root=open_inputs(page,live_server,rec.project_code);field=root.get_by_label('All-in Interest Rate',exact=True)
    field.fill('4.32');before=draft(rec)
    def reject(route):
        body=json.loads(route.request.post_data);body['csrf_token']='forged';route.continue_(post_data=json.dumps(body))
    page.route('**/v2/workbook/save-all',reject)
    modal=open_review(page);modal.locator("[data-review-confirm='true']").click()
    modal.locator("[data-review-issue='true']").wait_for(timeout=60000)
    assert field.input_value()=='4.32' and draft(rec)==before
    modal.locator("[data-review-cancel='true']").click()
    page.unroute('**/v2/workbook/save-all',reject)
    # A real competing canonical Save after the preflight read forces server CAS refusal.
    def race(route):
        body=json.loads(route.request.post_data)
        w=context.request.get(live_server+'/v2/model-react/workspace',params={'project':rec.project_code}).json()
        competing={**body,'request_id':'pr3b2-competitor','content_hash':w['workbook']['composite_hash'],'csrf_token':w['save_all']['csrf_token'],
                   'cells':[{'field_id':'debt.senior.gearing_pct','value':'73'}]}
        assert context.request.post(live_server+'/v2/workbook/save-all',data=competing).status==200
        route.continue_()
    page.route('**/v2/workbook/save-all',race)
    modal=open_review(page)
    with page.expect_response(lambda r:'/workbook/save-all' in r.url and r.status==409):modal.locator("[data-review-confirm='true']").click()
    page.wait_for_selector("[data-review-issue-kind='stale']",timeout=60000)
    assert field.input_value()=='4.32'
    page.unroute('**/v2/workbook/save-all',race)
    modal.locator("[data-review-cancel='true']").click()
    root.get_by_role('button',name='Reload saved values',exact=True).click()
    page.wait_for_function("() => document.querySelector('[data-financing-editing]').getAttribute('aria-busy') === 'false'")
    assert field.input_value()=='4.32'
    save_via_review(page)
    page.locator(SAVED_TOAST).wait_for(timeout=60000)
    saved={f['field_id']:f['value'] for f in fields(context,live_server,rec.project_code)['fields']}
    assert float(saved['debt.senior.gearing_pct'])==73 and float(saved['debt.senior.interest_rate_pct'])==4.32   # the competitor is never overwritten

def test_pr3b2_unknown_outcome_replays_identical_request(live_server,fin_session):
    context,page,rec,errors=fin_session('pr3b2-unknown')
    root=open_inputs(page,live_server,rec.project_code);root.get_by_label('All-in Interest Rate',exact=True).fill('4.43');bodies=[]
    def lose(route):
        bodies.append(route.request.post_data);response=route.fetch();assert response.status==200;route.abort()
    page.route('**/v2/workbook/save-all',lose)
    modal=open_review(page);modal.locator("[data-review-confirm='true']").click()
    page.wait_for_selector("[data-review-issue-kind='unknown']",timeout=60000)
    assert modal.locator("[data-review-confirm='true']").inner_text().startswith('Retry save')
    page.unroute('**/v2/workbook/save-all',lose)
    page.on('request',lambda r:bodies.append(r.post_data) if r.method=='POST' and '/workbook/save-all' in r.url else None)
    modal.locator("[data-review-confirm='true']").click()
    page.wait_for_selector("[data-review-modal='true']",state='detached',timeout=60000)
    page.locator(SAVED_TOAST).wait_for(timeout=60000)
    assert len(bodies)==2 and bodies[0]==bodies[1]
    assert float(next(f['value'] for f in fields(context,live_server,rec.project_code)['fields'] if f['field_id']=='debt.senior.interest_rate_pct'))==4.43

def test_pr3b2_bankability_draft_and_original_paths(live_server,fin_session):
    context,page,rec,errors=fin_session('pr3b2-bank')
    writes=[]
    page.on('request',lambda r:writes.append(json.loads(r.post_data)) if r.method=='POST' and '/workbook/save-all' in r.url else None)
    root=open_inputs(page,live_server,rec.project_code)
    bank=open_advanced(root);bank.locator('[data-bank="sizing_mode"]').select_option('gearing_cap')
    root.get_by_label('All-in Interest Rate',exact=True).fill('4.21')
    # B1: the scalar and the bankability document are reviewed together and committed by ONE atomic request.
    save_via_review(page)
    page.locator(SAVED_TOAST).wait_for(timeout=60000)
    assert len(writes)==1
    assert [c['field_id'] for c in writes[0]['cells']]==['debt.senior.interest_rate_pct']
    assert [c['field_id'] for c in writes[0]['document_cells']]==['debt.bankability.configuration']
    expect(bank.locator('[data-bank="sizing_mode"]')).to_have_value('gearing_cap',timeout=60000)
    expect(bank.locator('[data-bank-dirty="false"]')).to_have_count(1,timeout=60000)
    page.wait_for_function("() => document.querySelector('[data-financing-editing]').getAttribute('aria-busy') === 'false'")
    current=context.request.get(live_server+'/v2/model-react/financing/studio',params={'project':rec.project_code}).json()
    assert float(bank.locator('[data-grid-cell="rate-0"]').input_value())==float(current['bankability']['periods'][0]['rate_pct'])
    stored=next(f['value'] for f in fields(context,live_server,rec.project_code)['fields'] if f['field_id']=='debt.bankability.configuration')
    assert json.loads(stored)['sizing_mode']=='gearing_cap'
    # A new bankability draft: FINCO61 Senior and Equity are two groups of ONE mounted page, so moving between them is not leaving.
    bank.locator('[data-bank="day_count"]').select_option('act_360')
    expect(bank.locator('[data-bank-dirty="true"]')).to_have_count(1)
    fin_group(page, "equity")
    assert page.get_by_role('button',name='Stay and keep editing').count()==0 and page.get_by_role('alertdialog').count()==0
    assert bank.locator('[data-bank="day_count"]').input_value()=='act_360'
    # A TRUE leave (another workspace section) still asks: Stay keeps the exact draft, nothing is discarded or written.
    page.evaluate("location.hash='#scenarios'")
    page.get_by_role('button',name='Stay and keep editing').click()
    assert bank.locator('[data-bank="day_count"]').input_value()=='act_360' and len(writes)==1
    save_via_review(page)
    page.locator(SAVED_TOAST).wait_for(timeout=60000)
    assert len(writes)==2 and 'cells' in writes[1] and writes[1]['cells']==[]
    stored=json.loads(next(f['value'] for f in fields(context,live_server,rec.project_code)['fields'] if f['field_id']=='debt.bankability.configuration'))
    assert stored['sizing_mode']=='gearing_cap' and stored['day_count']=='act_360'
    for view,marker in [('terms','[data-financing-block="terms"]'),('overview','[data-debt-metrics],[data-dm-empty]'),('debt-metrics','[data-debt-metrics],[data-dm-empty]'),('bankability','[data-bankability-editor]'),('facilities','[data-capital-stack]'),('sources-uses','[data-sources-uses]'),('equity-shl','[data-investors-panel]'),('investors','[data-investors-panel]')]:
        page.goto(f'{live_server}/v2/model-react/{rec.project_code}?financing={view}#financing');page.wait_for_selector(marker,state='attached',timeout=60000)

def test_pr3b2_scenario_guard_keeps_then_discards_only_on_confirmation(live_server,fin_session):
    context,page,rec,errors=fin_session('pr3b2-scenario')
    root=open_inputs(page,live_server,rec.project_code);original=root.get_by_label('All-in Interest Rate',exact=True).input_value()
    financing_writes=[]
    page.on('request',lambda r:financing_writes.append(r.url) if r.method=='POST' and any(p in r.url for p in ('/workbook/save-all','/workbook/update','/workbook/investor/')) else None)
    before=draft(rec);root.get_by_label('All-in Interest Rate',exact=True).fill('4.54')
    page.evaluate("location.hash='#scenarios'")
    page.get_by_role('button',name='Stay and keep editing').click()
    assert root.get_by_label('All-in Interest Rate',exact=True).input_value()=='4.54'
    page.evaluate("location.hash='#scenarios'")
    page.get_by_role('button',name='Discard changes and continue').click()
    page.get_by_label('New scenario name').fill('PR3b2 isolated scenario')
    page.get_by_role('button',name='Create scenario',exact=True).click()
    page.wait_for_function("() => document.querySelector('[data-active-scenario-banner]').innerText.includes('PR3b2 isolated scenario')")
    page.evaluate("location.hash='#financing'")
    page.wait_for_selector('[data-financing-editing]',timeout=60000)
    assert root.get_by_label('All-in Interest Rate',exact=True).input_value()==original
    after=draft(rec)
    # The unchanged scenario redirect has separate Revenue normalization (baseline
    # replay retained privately). Pin every Financing input and every Run record.
    from app.workbook.registry import WORKBOOK
    keys={v for k,v in WORKBOOK.field_id_to_snapshot_key().items() if k.startswith('debt.')}
    assert {k:after[0].get(k) for k in keys}=={k:before[0].get(k) for k in keys}
    assert not financing_writes
    assert after[1:]==before[1:]

def test_pr3b2_changed_bankability_keeps_local_draft_until_review(live_server,fin_session):
    context,page,rec,errors=fin_session('pr3b2-bank-race')
    root=open_inputs(page,live_server,rec.project_code)
    bank=open_advanced(root);bank.locator('[data-bank="sizing_mode"]').select_option('gearing_cap')
    other=context.new_page();other.goto(f'{live_server}/v2/model-react/{rec.project_code}#financing')
    other.wait_for_selector('[data-financing-editing="true"]',timeout=60000)
    other.wait_for_function("() => document.querySelector('[data-financing-editing]').getAttribute('aria-busy') === 'false'")
    obank=open_advanced(other.locator('[data-financing-editing]'))
    obank.locator('[data-bank="day_count"]').select_option('act_360')
    save_via_review(other)
    other.locator(SAVED_TOAST).wait_for(timeout=60000)
    before=draft(rec)
    # This page's Save is refused by the composite CAS: nothing written, the draft is kept.
    modal=open_review(page)
    with page.expect_response(lambda r:'/workbook/save-all' in r.url and r.status==409):modal.locator("[data-review-confirm='true']").click()
    page.wait_for_selector("[data-review-issue-kind='stale']",timeout=60000)
    assert bank.locator('[data-bank="sizing_mode"]').input_value()=='gearing_cap' and draft(rec)==before
    modal.locator("[data-review-cancel='true']").click()
    root.get_by_role('button',name='Reload saved values',exact=True).click()
    page.wait_for_function("() => document.querySelector('[data-financing-editing]').getAttribute('aria-busy') === 'false'")
    # The refreshed configuration moved underneath the staged document: FLAGGED, never silently rebased or saved over.
    bank.locator('[data-bank-conflict="true"]').wait_for(timeout=60000)
    assert bank.locator('[data-bank="sizing_mode"]').input_value()=='gearing_cap'
    modal=open_review(page)
    expect(modal.locator('[data-change-id="financing:debt.bankability.configuration"][data-conflict="CHANGED_ELSEWHERE"]')).to_have_count(1)
    expect(modal.locator("[data-review-confirm='true']")).to_be_disabled()
    modal.locator("[data-review-cancel='true']").click()
    bank.locator('[data-bank-discard="true"]').click()
    expect(bank.locator('[data-bank="day_count"]')).to_have_value('act_360')
    assert draft(rec)==before
    other.close()

def test_pr3b2_investor_discard_keeps_separate_scalar_draft(live_server,fin_session):
    context,page,rec,errors=fin_session('pr3b2-investor-guard')
    root=open_inputs(page,live_server,rec.project_code);before=draft(rec)
    root.get_by_label('All-in Interest Rate',exact=True).fill('4.64')
    fin_group(page, "equity")
    inv=page.locator('details[data-fin-target="investors"]')
    if inv.get_attribute('open') is None:inv.locator('> summary').click()
    page.locator('[data-inv="agreement_id"]').fill('PR3B2-UNSAVED')
    # FINCO61: same-page navigation between the two groups needs no dialog and loses nothing.
    fin_group(page, "senior")
    assert page.get_by_role('button',name='Stay and keep editing',exact=True).count()==0
    assert page.locator('[data-inv="agreement_id"]').input_value()=='PR3B2-UNSAVED'
    # A true leave asks once; Stay keeps BOTH drafts.
    page.evaluate("location.hash='#scenarios'")
    page.get_by_role('button',name='Stay and keep editing',exact=True).click()
    assert page.locator('[data-inv="agreement_id"]').input_value()=='PR3B2-UNSAVED'
    assert root.get_by_label('All-in Interest Rate',exact=True).input_value()=='4.64'
    # Discarding the investor document is its own explicit action and leaves the separate scalar draft alone.
    page.locator('[data-inv-discard="true"]').click()
    assert page.locator('[data-inv="agreement_id"]').input_value()!='PR3B2-UNSAVED'
    assert root.get_by_label('All-in Interest Rate',exact=True).input_value()=='4.64'
    assert draft(rec)==before
    # The staged scalar is undone in the one review; nothing was ever written.
    modal=open_review(page)
    modal.get_by_role('button',name='Undo all Financing changes').click()
    expect(page.locator("[data-review-modal='true']")).to_have_count(0)
    assert root.get_by_label('All-in Interest Rate',exact=True).input_value()!='4.64'
    assert draft(rec)==before
