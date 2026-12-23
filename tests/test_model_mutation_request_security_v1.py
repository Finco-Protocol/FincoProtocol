"""Independent mutation authority: real private reference fixtures and complete logical DB snapshots."""
import hashlib
import json
from types import SimpleNamespace

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from app import auth
from app.persistence import db
from app.workbook.mutation_csrf import mutation_token, validate_mutation_token, OPERATIONS
from tests.test_model_react_ux040506_v1 import env as run_env


def snapshot():
    """All tables, all columns, schema and row counts; no timestamps are ignored."""
    with db.get_connection() as connection:
        schema=[tuple(r) for r in connection.execute("SELECT type,name,tbl_name,sql FROM sqlite_master ORDER BY type,name")]
        tables={}
        for row in connection.execute("SELECT name FROM sqlite_master WHERE type='table' ORDER BY name"):
            name=row[0]
            values=[tuple(r) for r in connection.execute('SELECT * FROM "'+name.replace('"','""')+'"')]
            tables[name]=sorted(values,key=lambda r:json.dumps(r,default=str))
    return hashlib.sha256(json.dumps([schema,tables],sort_keys=True,default=str).encode()).hexdigest()


@pytest.fixture
def secured(tmp_path,monkeypatch):
    monkeypatch.setenv('FINCO_WORKBOOK_V2','1')
    monkeypatch.setenv('FINCO_MODEL_REACT_V1','1')
    monkeypatch.setenv('FINCO_WORKSPACE_B1','1')
    monkeypatch.setattr(db,'DB_PATH',str(tmp_path/'mutation.db'));db.init_db()
    from app.services.project_library_service import ensure_reference_models,create_working_copy
    from app.persistence.projects_repository import get_reference_by_template_source
    from app.v2.router import router
    from app.v2.capex_router import capex_router
    from app.v2.opex_router import opex_router
    from app.v2.grid_router import router as grid_router
    from app.v2.react_workspace_router import router as workspace_router
    from app.library.router import router as library_router
    def no_engine(*a,**kw):pytest.fail('scenario/request-security path executed the financial engine')
    monkeypatch.setattr('app.api.project_runner.run_project',no_engine)
    monkeypatch.setattr('app.services.production_financial_authority.run_clean_production',no_engine)
    ensure_reference_models()
    app=FastAPI();app.include_router(router,prefix='/v2');app.include_router(capex_router,prefix='/v2/capex');app.include_router(opex_router,prefix='/v2/opex')
    app.include_router(grid_router,prefix='/v2');app.include_router(workspace_router,prefix='/v2');app.include_router(library_router)
    owner='mutation-security-owner';cookie=auth.create_session_token(user_id=owner,username='ordinary-local-fixture')
    with TestClient(app) as client:
        client.cookies.set(auth.COOKIE_NAME,cookie)
        def token(project,operation,*,session=None):
            return mutation_token(SimpleNamespace(cookies={auth.COOKIE_NAME:session or cookie},state=SimpleNamespace()),project,operation)
        def create(kind='solar',actor=owner):
            ref=get_reference_by_template_source('generic_'+kind+'_reference')
            return create_working_copy(actor,ref.project_id,requested_name='Mutation '+kind)
        yield SimpleNamespace(client=client,owner=owner,cookie=cookie,token=token,create=create,ref=get_reference_by_template_source)


def identity(record,owner):
    from app.workbook.registry import WORKBOOK
    from app.workbook.workbook_identity import assemble_consistent_for_get
    return {'project':record.project_code,'content_hash':assemble_consistent_for_get(owner,record.project_id,WORKBOOK.version).composite_hash,'workbook_version':WORKBOOK.version}


def child(record,owner):
    from app.persistence.scenarios_repository import get_base_case_scenario,add_scenario
    base=get_base_case_scenario(owner,record.project_id)
    return add_scenario(user_id=owner,project_id=record.project_id,project_code=record.project_code,scenario_name='Owned child',parent_scenario_id=base.scenario_id,base_input_set=base.base_input_set,overrides={})


@pytest.mark.parametrize('kind',['solar','wind'])
@pytest.mark.parametrize('op',['create','select','rename','archive','update-overrides','remove-override'])
def test_real_reference_mutations_refused_with_complete_snapshot(secured,kind,op):
    from app.persistence.scenarios_repository import get_base_case_scenario
    from app.services.project_library_service import is_protected_reference
    ref=secured.ref('generic_'+kind+'_reference');base=get_base_case_scenario(ref.user_id,ref.project_id)
    assert ref.user_id=='__reference__' and is_protected_reference(ref) and base.is_base_case
    projection=secured.client.get('/v2/model-react/scenarios',params={'project':ref.project_code}).json()
    assert any(s['scenario_id']==base.scenario_id for s in projection['scenarios'])
    data={'project':ref.project_code,'scenario_id':base.scenario_id,'scenario_name':'Denied','new_name':'Denied','tariff_eur_mwh':'95','field':'tariff_eur_mwh','csrf_token':secured.token(ref.project_code,'scenario-'+op)}
    before=snapshot();response=secured.client.post('/v2/workbook/scenarios/'+op,data=data,follow_redirects=False)
    assert response.status_code==409 and snapshot()==before


@pytest.mark.parametrize('kind',['solar','wind'])
def test_owned_workflow_and_foreign_archive_base_denials(secured,kind):
    from app.persistence.scenarios_repository import list_scenarios,get_base_case_scenario,get_scenario
    record=secured.create(kind);p=record.project_code
    def post(op,**values):return secured.client.post('/v2/workbook/scenarios/'+op,data={'project':p,'csrf_token':secured.token(p,'scenario-'+op),**values},follow_redirects=False)
    assert post('create',scenario_name='Child').status_code==303
    sc=next(s for s in list_scenarios(secured.owner,record.project_id) if s.scenario_name=='Child')
    assert post('rename',scenario_id=sc.scenario_id,new_name='Renamed').status_code==303
    assert get_scenario(sc.scenario_id,secured.owner).scenario_name=='Renamed'
    assert post('select',scenario_id=sc.scenario_id).status_code==303
    assert post('update-overrides',scenario_id=sc.scenario_id,tariff_eur_mwh='95').status_code==303
    assert get_scenario(sc.scenario_id,secured.owner).overrides['tariff_eur_mwh']==95
    assert post('remove-override',scenario_id=sc.scenario_id,field='tariff_eur_mwh').status_code==303
    assert 'tariff_eur_mwh' not in get_scenario(sc.scenario_id,secured.owner).overrides
    base=get_base_case_scenario(secured.owner,record.project_id)
    for op in ['rename','archive']:
        before=snapshot();assert post(op,scenario_id=base.scenario_id,new_name='No').status_code==409;assert snapshot()==before
    assert post('archive',scenario_id=sc.scenario_id).status_code==303
    before=snapshot();assert post('select',scenario_id=sc.scenario_id).status_code==404;assert snapshot()==before
    secured.client.cookies.set(auth.COOKIE_NAME,auth.create_session_token(user_id='foreign-private-owner',username='foreign'))
    for op in ['select','rename','archive']:
        before=snapshot();assert post(op,scenario_id=base.scenario_id,new_name='No').status_code==404;assert snapshot()==before


def request_spec(env,record,operation):
    p=record.project_code;data=identity(record,env.owner)
    if operation=='scenario-grid-save':
        sc=child(record,env.owner);url='/v2/model-react/scenario-grid'
        body=env.client.get(url,params={'project':p}).json()
        column=next(c for c in body['columns'] if c['id']==sc.scenario_id)
        return url,{'project':p,'csrf_token':body['save']['csrf_token'],'workbook_version':body['save']['workbook_version'],
                    'content_hash':body['content_hash'],'edits':[{'scenario_id':sc.scenario_id,'version':column['version'],'values':{'price':95}}]},True
    if operation.startswith('scenario-'):
        sc=child(record,env.owner)
        data.update(scenario_id=sc.scenario_id,scenario_name='Attempt',new_name='Attempt',tariff_eur_mwh='95',field='tariff_eur_mwh')
        return '/v2/workbook/scenarios/'+operation.removeprefix('scenario-'),data,False
    if operation=='opex-annual-exceptions':
        editor=env.client.get('/v2/model-react/opex-projection/annual-exceptions/editor',params={'project':p})
        assert editor.status_code==200,(editor.status_code,editor.text[:200])
        ebody=editor.json()
        assert ebody.get('ok') is True and ebody.get('editable') is True and ebody.get('csrf_token'),ebody
        payload={'project':p,'content_hash':ebody['content_hash'],'workbook_version':ebody['workbook_version'],'scenario_id':ebody['scenario_id'],'base_token':ebody['base_token'],'overrides':[]}
        return '/v2/model-react/opex-projection/annual-exceptions',payload,True
    if operation=='revenue-curves-save':
        proj_resp=env.client.get('/v2/model-react/revenue/curves',params={'project':p})
        assert proj_resp.status_code==200,(proj_resp.status_code,proj_resp.text[:200])
        pbody=proj_resp.json()
        curves=pbody.get('curves') or {}
        save=pbody.get('save') or {}
        assert pbody.get('ok') is True and save.get('csrf_token') and save.get('base_token'),pbody
        req_years=[r['year'] for r in curves.get('rows',[]) if r.get('merchant_required')]
        payload={
            'project':p,
            'content_hash':save['content_hash'],
            'workbook_version':save['workbook_version'],
            'scenario_id':(curves.get('scope') or {}).get('scenario_id'),
            'base_token':save['base_token'],
            'target':'merchant',
            'action':'save',
            'points':[{'year':y,'price_eur_mwh':55.0} for y in req_years],
        }
        return '/v2/model-react/revenue/curves',payload,True
    if operation=='equity-shl-save':
        proj_resp=env.client.get('/v2/model-react/financing/equity-shl',params={'project':p})
        assert proj_resp.status_code==200,(proj_resp.status_code,proj_resp.text[:200])
        pbody=proj_resp.json()
        eq_shl=pbody.get('equity_shl') or {}
        save=pbody.get('save') or {}
        assert pbody.get('ok') is True and save.get('csrf_token') and save.get('base_token'),pbody
        payload={
            'project':p,
            'content_hash':save['content_hash'],
            'workbook_version':save['workbook_version'],
            'scenario_id':(eq_shl.get('scope') or {}).get('scenario_id'),
            'base_token':save['base_token'],
            'action':'save',
            'config':{
                'schema_version':'EQUITY_SHL_CONFIG_V1',
                'amount_unit':'kEUR',
                'rate_unit':'human_percent_v1',
                'sponsor_funding_mode':'SHARE_CAPITAL_THEN_SHL',
                'share_capital_keur':500.0,
                'share_premium_keur':100.0,
                'other_equity_before_shl_keur':0.0,
                'sponsor_funding_timing_policy':'PRO_RATA_CONSTRUCTION',
                'shl':{
                    'annual_coupon_pct':6.0,
                    'day_count_convention':'PERIOD_AXIS_ACTUAL_YEAR',
                    'construction_pik_enabled':True,
                    'construction_interest_method':'SIMPLE',
                    'repayment_method':'CASH_SWEEP',
                    'priority':'SUBORDINATED_AFTER_SENIOR',
                    'timing_basis':'COD_RELATIVE',
                    'principal_eligibility_start_period':None,
                    'maturity_period_index':None,
                },
            },
        }
        return '/v2/model-react/financing/equity-shl',payload,True
    if operation == 'interest-tax-save':
        url = '/v2/model-react/tax/interest'
        response = env.client.get(url, params={'project': p})
        assert response.status_code == 200, response.text[:200]
        editor = response.json()
        assert editor['ok'] is True and editor['editable'] is True and editor['project'] == p
        save = editor['save']
        assert all(save[key] for key in ('workbook_version', 'content_hash', 'base_token', 'csrf_token'))
        return url, {
            'project': p,
            'action': 'save',
            'scenario_id': editor['scenario_id'],
            'workbook_version': save['workbook_version'],
            'content_hash': save['content_hash'],
            'base_token': save['base_token'],
            'csrf_token': save['csrf_token'],
            'config': {
                'schema_version': 'INTEREST_TAX_CONFIG_V1',
                'shl_deductibility': 'custom_deductible_percentage',
                'custom_deductible_pct': 25,
                'atad_enabled': True,
                'atad_ebitda_pct': 0,
                'atad_annual_threshold_keur': 10,
            },
        }, True
    if operation=='standard-additions-add':
        data.update(sheet='opex',codes=['B.03.01'],confirm=True)
        return '/v2/model-react/costlines/standard-additions',data,True
    if operation.startswith(('capex-','opex-')):
        kind,op=operation.split('-',1)
        data.update(label='Attempt',amount_keur='1',sub_line_id='unknown-row',row_version='unknown-version',parent_category_code='C.01',parent_group_code='B.09',kind='capex',contingency_pct='5')
        return '/v2/'+kind+('/contingency' if op=='contingency' else '/line/'+op),data,False
    if operation=='workbook-update':
        data.update(field_id='debt.senior.gearing_pct',value='65',sheet_id='debt')
        return '/v2/workbook/update',data,False
    if operation=='inputs-slice1-update':
        data.update(field_id='debt.senior.gearing_pct',value='65')
        return '/v2/workbook/inputs-slice1/update',data,False
    if operation=='grid-save':
        data.update(cells=[{'field_id':'debt.senior.gearing_pct','value':'65'}])
        return '/v2/workbook/grid/save',data,True
    if operation=='grid-cost-lines-save':
        data.update(sheet='capex',payload='[]')
        return '/v2/workbook/grid/cost-lines/save',data,False
    return ('/v2/reference-seed/reset' if operation=='reference-seed-reset' else '/v2/workbook/export'),data,False


@pytest.mark.parametrize('operation',sorted(OPERATIONS))
def test_each_operation_rejects_missing_invalid_cross_scope_tokens_without_writes(secured,operation,monkeypatch):
    record=secured.create();url,data,is_json=request_spec(secured,record,operation)
    if operation!='opex-annual-exceptions':
        # Routing regression: every operation must hit ITS OWN route. A silent fall-through to
        # /v2/workbook/export previously made 'inputs-slice1-update' test the export guard instead.
        from tests.model_mutation_csrf import ROUTES
        assert ROUTES.get(url)==operation,(operation,url,ROUTES.get(url))
    for bad in ['missing','invalid','generic','wrong_session','wrong_project','wrong_operation','expired']:
        values=dict(data)
        if bad=='missing':values['csrf_token']='' # JSON field remains structurally valid to exercise its refusal gate.
        elif bad=='invalid':values['csrf_token']='invalid'
        elif bad=='generic':values['csrf_token']=auth.generate_csrf_token()
        elif bad=='wrong_session':values['csrf_token']=secured.token(record.project_code,operation,session=auth.create_session_token(user_id=secured.owner,username='another-session'))
        elif bad=='wrong_project':values['csrf_token']=secured.token('other-project',operation)
        elif bad=='wrong_operation':values['csrf_token']=secured.token(record.project_code,'workbook-export' if operation!='workbook-export' else 'grid-save')
        else:
            import itsdangerous.timed
            with monkeypatch.context() as clock:
                clock.setattr(itsdangerous.timed.TimestampSigner,'get_timestamp',lambda self:1)
                values['csrf_token']=secured.token(record.project_code,operation)
        before=snapshot();response=secured.client.post(url,**({'json':values} if is_json else {'data':values}),follow_redirects=False)
        assert response.status_code==403,(operation,bad,response.status_code,response.text[:200])
        if operation in ('opex-annual-exceptions','revenue-curves-save','scenario-grid-save'):
            assert response.json().get('code')=='CSRF_INVALID',(bad,response.text[:200])
        assert snapshot()==before,(operation,bad)


def test_interest_tax_save_requires_csrf_key_in_json_envelope(secured):
    record = secured.create()
    url, payload, is_json = request_spec(secured, record, 'interest-tax-save')
    assert url == '/v2/model-react/tax/interest' and is_json is True
    payload.pop('csrf_token')
    before = snapshot()

    response = secured.client.post(url, json=payload)

    assert response.status_code == 422, response.text[:200]
    assert snapshot() == before


def test_interest_tax_save_actual_token_updates_draft_and_rejects_stale_cas(secured):
    from app.persistence.run_history_repository import get_run_history
    from app.persistence.workspace_repository import get_workspace_state
    from app.workbook.interest_tax_config import SNAPSHOT_KEY

    record = secured.create()
    url, payload, is_json = request_spec(secured, record, 'interest-tax-save')
    assert url == '/v2/model-react/tax/interest' and is_json is True
    before = get_workspace_state(secured.owner, record.project_id)
    history = get_run_history(secured.owner, record.project_id)

    saved = secured.client.post(url, json=payload)
    assert saved.status_code == 200, saved.text[:200]
    assert saved.json()['ok'] is True
    readback = secured.client.get(url, params={'project': record.project_code})
    assert readback.status_code == 200, readback.text[:200]
    current = readback.json()
    assert current['configured'] is True and current['effective'] == payload['config']
    assert saved.json()['content_hash'] == current['save']['content_hash'] != payload['content_hash']
    assert current['save']['base_token'] != payload['base_token']

    after = get_workspace_state(secured.owner, record.project_id)
    assert after.dirty is True
    assert json.loads(after.draft_snapshot[SNAPSHOT_KEY]) == payload['config']
    assert after.last_runtime_snapshot_id == before.last_runtime_snapshot_id
    assert after.last_runtime_summary == before.last_runtime_summary
    assert get_run_history(secured.owner, record.project_id) == history

    committed = snapshot()
    for stale in (payload, {**payload, 'content_hash': current['save']['content_hash']},
                  {**payload, 'base_token': current['save']['base_token']}):
        rejected = secured.client.post(url, json=stale)
        assert rejected.status_code == 409, rejected.text[:200]
        assert snapshot() == committed


@pytest.mark.parametrize('kind',['capex','opex'])
def test_valid_cost_operation_retains_cas_and_row_version_checks(secured,kind):
    record=secured.create();p=record.project_code
    parent={'parent_category_code':'C.01'} if kind=='capex' else {'parent_group_code':'B.09'}
    old=identity(record,secured.owner)
    response=secured.client.post('/v2/'+kind+'/line/add',data={**old,**parent,'label':'Secure row','amount_keur':'1.25','csrf_token':secured.token(p,kind+'-add')},follow_redirects=False)
    assert response.status_code==303
    before=snapshot()
    response=secured.client.post('/v2/'+kind+'/line/add',data={**old,**parent,'label':'Stale row','amount_keur':'1.25','csrf_token':secured.token(p,kind+'-add')},follow_redirects=False)
    assert response.status_code==409 and snapshot()==before
    module=__import__('app.persistence.'+kind+'_sub_lines',fromlist=['list_sub_lines_for_project'])
    with db.get_cursor() as cursor:row=next(r for r in module.list_sub_lines_for_project(cursor,record.project_id,include_inactive=True) if r.label=='Secure row')
    for version,expected in [('not-current',409),(row.updated_at,303)]:
        before=snapshot()
        response=secured.client.post('/v2/'+kind+'/line/deactivate',data={**identity(record,secured.owner),'sub_line_id':row.sub_line_id,'row_version':version,'csrf_token':secured.token(p,kind+'-deactivate')},follow_redirects=False)
        assert response.status_code==expected
        if expected==409:assert snapshot()==before


def test_react_and_legacy_issue_usable_separate_tokens(secured):
    record=secured.create();p=record.project_code
    req=SimpleNamespace(cookies={auth.COOKIE_NAME:secured.cookie},state=SimpleNamespace())
    scenarios=secured.client.get('/v2/model-react/scenarios',params={'project':p}).json()
    token=scenarios['mutations']['create']['csrf_token']
    assert validate_mutation_token(req,p,token,'scenario-create')
    # Swapped-token negatives: a token issued for one operation or project never authorises another.
    assert not validate_mutation_token(req,p,token,'scenario-select')
    assert not validate_mutation_token(req,p,token,'grid-save')
    assert not validate_mutation_token(req,'other-project',token,'scenario-create')
    for endpoint,operation in [('inputs','grid-save'),('fields/debt','workbook-update'),('costlines','grid-cost-lines-save')]:
        payload=secured.client.get('/v2/model-react/'+endpoint,params={'project':p}).json()
        assert payload['ok'] and validate_mutation_token(req,p,payload['save']['csrf_token'],operation)
        assert not validate_mutation_token(req,p,payload['save']['csrf_token'],'scenario-create')


def test_real_htmx_scenario_create_and_select_render_usable_forms(secured):
    from app.persistence.scenarios_repository import list_scenarios
    record=secured.create();p=record.project_code
    response=secured.client.post('/v2/workbook/scenarios/create',data={'project':p,'scenario_name':'React scenario','csrf_token':secured.token(p,'scenario-create')},follow_redirects=False)
    assert response.status_code==303,response.text[:300]
    sc_payload=secured.client.get('/v2/model-react/scenarios',params={'project':p}).json()
    assert sc_payload['ok'] and any(s['name']=='React scenario' for s in sc_payload['scenarios'])
    sc=next(s for s in list_scenarios(secured.owner,record.project_id) if s.scenario_name=='React scenario')
    response=secured.client.post('/v2/workbook/scenarios/select',data={'project':p,'scenario_id':sc.scenario_id,'csrf_token':secured.token(p,'scenario-select')},follow_redirects=False)
    assert response.status_code==303


def test_grid_bound_token_validation_save_and_stale_cas(secured):
    record=secured.create();p=record.project_code
    payload=secured.client.get('/v2/model-react/inputs',params={'project':p}).json()
    data={'project':p,'csrf_token':payload['save']['csrf_token'],'cells':[{'field_id':'debt.senior.gearing_pct','value':'66'}]}
    assert secured.client.post('/v2/workbook/grid/validate',json=data).status_code==200
    values={**data,'content_hash':payload['save']['content_hash'],'workbook_version':payload['save']['workbook_version'],'scenario_id':payload['save']['scenario_id']}
    assert secured.client.post('/v2/workbook/grid/save',json=values).status_code==200
    before=snapshot();assert secured.client.post('/v2/workbook/grid/save',json=values).status_code==409;assert snapshot()==before


def test_real_htmx_run_returns_bound_export_token_after_atomic_commit(run_env, monkeypatch):
    from tests.run_clone_csrf import post_valid_csrf
    from app.persistence.workspace_repository import get_workspace_state
    monkeypatch.setenv('FINCO_WORKBOOK_V2','1')
    monkeypatch.setenv('FINCO_MODEL_REACT_V1','1')
    record=run_env.create()
    data=identity(record,record.user_id)
    response=post_valid_csrf(run_env.client,'/v2/workbook/run',data=data,follow_redirects=False)
    assert response.status_code==303
    ws=get_workspace_state(record.user_id,record.project_id)
    assert ws.last_runtime_snapshot_id
    with db.get_connection() as connection:
        assert connection.execute('SELECT COUNT(*) FROM model_run_history WHERE project_id=?',(record.project_id,)).fetchone()[0]==1
    runs_payload=run_env.client.get('/v2/model-react/runs',params={'project':record.project_code}).json()
    export_token=runs_payload['exports']['last_run']['csrf_token']
    assert export_token
    request=SimpleNamespace(cookies=dict(run_env.client.cookies),state=SimpleNamespace())
    assert validate_mutation_token(request,record.project_code,export_token,'workbook-export')
    def no_engine(*a,**kw):pytest.fail('committed evidence export executed finance')
    monkeypatch.setattr('app.api.project_runner.run_project',no_engine)
    before=snapshot()
    rejected=run_env.client.post('/v2/workbook/export',data={'project':record.project_code,'csrf_token':'invalid'},follow_redirects=False)
    assert rejected.status_code==403 and snapshot()==before
    with db.get_connection() as connection:
        exports_before=connection.execute('SELECT COUNT(*) FROM scenario_exports').fetchone()[0]
    exported=run_env.client.post('/v2/workbook/export',data={'project':record.project_code,'csrf_token':export_token},follow_redirects=False)
    assert exported.status_code==200 and exported.content.startswith(b'PK')
    with db.get_connection() as connection:
        assert connection.execute('SELECT COUNT(*) FROM scenario_exports').fetchone()[0]==exports_before+1
        assert connection.execute('SELECT COUNT(*) FROM model_run_history WHERE project_id=?',(record.project_id,)).fetchone()[0]==1


@pytest.mark.parametrize('kind',['solar','wind'])
def test_canonical_reference_with_real_committed_run_remains_byte_identical(tmp_path,monkeypatch,kind):
    from app.services import project_library_service as library
    from app.persistence.projects_repository import get_reference_by_template_source
    from app.persistence.scenarios_repository import get_base_case_scenario
    from app.persistence.workspace_repository import get_workspace_state
    from app.v2.router import router
    monkeypatch.setenv('FINCO_WORKBOOK_V2','1')
    monkeypatch.setattr(db,'DB_PATH',str(tmp_path/'real-reference.db'));db.init_db()
    library.ensure_reference_models()
    ref=get_reference_by_template_source('generic_'+kind+'_reference')
    definition=next(x for x in library._REFERENCE_DEFINITIONS if x['template_source']==ref.template_source)
    library._seed_reference_last_run(ref,definition,current_composite_hash=library._reference_current_composite_hash(ref))
    ws=get_workspace_state(ref.user_id,ref.project_id);assert ws.last_runtime_snapshot_id
    base=get_base_case_scenario(ref.user_id,ref.project_id)
    with db.get_connection() as connection:
        assert connection.execute('SELECT COUNT(*) FROM model_run_history WHERE project_id=?',(ref.project_id,)).fetchone()[0]>0
    def no_engine(*a,**kw):pytest.fail('reference rejection executed finance')
    monkeypatch.setattr('app.api.project_runner.run_project',no_engine)
    monkeypatch.setattr('app.services.production_financial_authority.run_clean_production',no_engine)
    app=FastAPI();app.include_router(router,prefix='/v2')
    with TestClient(app) as client:
        client.cookies.set(auth.COOKIE_NAME,auth.create_session_token(user_id='ordinary-reference-reader',username='isolated'))
        request=SimpleNamespace(cookies=dict(client.cookies),state=SimpleNamespace())
        for op in ['create','select','rename','archive','update-overrides','remove-override']:
            values={'project':ref.project_code,'scenario_id':base.scenario_id,'scenario_name':'Denied','new_name':'Denied','tariff_eur_mwh':'95','field':'tariff_eur_mwh','csrf_token':mutation_token(request,ref.project_code,'scenario-'+op)}
            before=snapshot();response=client.post('/v2/workbook/scenarios/'+op,data=values,follow_redirects=False)
            assert response.status_code==409 and snapshot()==before


@pytest.mark.parametrize('kind',['solar','wind'])
@pytest.mark.parametrize('op',['select','rename','archive','update-overrides','remove-override'])
def test_reference_child_is_also_immutable_not_just_base_restrictions(secured,kind,op):
    # Defensive fixture: an existing child under a reference is seeded through
    # the repository, not claimed to exist in deployed canonical references.
    ref=secured.ref('generic_'+kind+'_reference');sc=child(ref,ref.user_id)
    data={'project':ref.project_code,'scenario_id':sc.scenario_id,'new_name':'Denied','tariff_eur_mwh':'95','field':'tariff_eur_mwh','csrf_token':secured.token(ref.project_code,'scenario-'+op)}
    before=snapshot();response=secured.client.post('/v2/workbook/scenarios/'+op,data=data,follow_redirects=False)
    assert response.status_code==409 and snapshot()==before


def test_positive_caller_helper_leaves_released_capital_stack_requests_untouched(monkeypatch):
    from tests import model_mutation_csrf as helper
    from unittest.mock import Mock
    client=Mock();data={'project':'private','field_id':'debt.financing.instruments','csrf_token':'deliberately-invalid'}
    monkeypatch.setattr(helper,'mutation_token',lambda *a,**kw:pytest.fail('Capital Stack token was replaced'))
    helper.post_valid_mutation(client,'/v2/workbook/update',data=data)
    client.post.assert_called_once_with('/v2/workbook/update',data=data)
    client.build_request.assert_not_called()


def test_opex_annual_exceptions_editor_token_positive_save_and_cas_scope_refusals(secured):
    record=secured.create();p=record.project_code
    # Seed one real OPEX sub-line so the project has a canonical saved line to override
    added=secured.client.post('/v2/opex/line/add',data={**identity(record,secured.owner),'parent_group_code':'B.09','label':'Security O&M','amount_keur':'100','csrf_token':secured.token(p,'opex-add')},follow_redirects=False)
    assert added.status_code==303

    # Read-only projection emits no tokens; owner editor emits operation-bound csrf_token
    lines_resp=secured.client.get('/v2/model-react/opex-projection/lines',params={'project':p})
    assert lines_resp.status_code==200
    lbody=lines_resp.json()
    assert lbody.get('ok') is True and 'annual_exceptions' not in lbody
    first_line=next(row for g in lbody['groups'] for row in g['lines'])

    ed=secured.client.get('/v2/model-react/opex-projection/annual-exceptions/editor',params={'project':p})
    assert ed.status_code==200
    ebody=ed.json()
    assert ebody['ok'] is True and ebody['editable'] is True and ebody['csrf_token']
    req=SimpleNamespace(cookies={auth.COOKIE_NAME:secured.cookie},state=SimpleNamespace())
    assert validate_mutation_token(req,p,ebody['csrf_token'],'opex-annual-exceptions')
    assert not validate_mutation_token(req,p,ebody['csrf_token'],'grid-save')

    # Positive control: valid editor-issued token mutates draft atomically without invoking engine or Run/History
    with db.get_connection() as connection:
        hist_before=connection.execute('SELECT COUNT(*) FROM model_run_history WHERE project_id=?',(record.project_id,)).fetchone()[0]
    before=snapshot()
    saved=secured.client.post('/v2/model-react/opex-projection/annual-exceptions',json={
        'project':p,
        'csrf_token':ebody['csrf_token'],
        'content_hash':ebody['content_hash'],
        'workbook_version':ebody['workbook_version'],
        'scenario_id':ebody['scenario_id'],
        'base_token':ebody['base_token'],
        'overrides':[{'line_key':first_line['business_code'],'year':2,'amount_keur':321.5}],
    })
    assert saved.status_code==200,saved.text[:300]
    sbody=saved.json()
    assert sbody['ok'] is True and sbody['content_hash']!=ebody['content_hash'] and sbody['base_token']!=ebody['base_token']
    assert sbody.get('run_state') in ('NOT_RUN','STALE','CURRENT')
    assert snapshot()!=before
    with db.get_connection() as connection:
        assert connection.execute('SELECT COUNT(*) FROM model_run_history WHERE project_id=?',(record.project_id,)).fetchone()[0]==hist_before

    # Stale content_hash, stale base_token, and wrong scenario_id all fail closed with 409 and zero writes
    after=snapshot()
    for mutated in (
        {'content_hash':ebody['content_hash'],'base_token':sbody['base_token'],'scenario_id':ebody['scenario_id']},
        {'content_hash':sbody['content_hash'],'base_token':ebody['base_token'],'scenario_id':ebody['scenario_id']},
        {'content_hash':sbody['content_hash'],'base_token':sbody['base_token'],'scenario_id':'nonexistent-scenario-id'},
    ):
        resp=secured.client.post('/v2/model-react/opex-projection/annual-exceptions',json={
            'project':p,'csrf_token':ebody['csrf_token'],'workbook_version':ebody['workbook_version'],
            'overrides':[],**mutated,
        })
        assert resp.status_code==409,(mutated,resp.status_code,resp.text[:200])
        assert snapshot()==after

    # Protected reference: editor exposes no token and POST fails closed without writes
    ref=secured.ref('generic_solar_reference')
    ref_ed=secured.client.get('/v2/model-react/opex-projection/annual-exceptions/editor',params={'project':ref.project_code}).json()
    assert ref_ed.get('editable') is False and not ref_ed.get('csrf_token')
    ref_resp=secured.client.post('/v2/model-react/opex-projection/annual-exceptions',json={
        'project':ref.project_code,'csrf_token':secured.token(ref.project_code,'opex-annual-exceptions'),
        'content_hash':'','workbook_version':ebody['workbook_version'],'scenario_id':None,'base_token':'','overrides':[],
    })
    assert ref_resp.status_code in (403,404,409) and snapshot()==after

    # Foreign tenant: editor exposes no token and POST fails closed without writes
    foreign_cookie=auth.create_session_token(user_id='foreign-opex-user',username='foreign')
    secured.client.cookies.set(auth.COOKIE_NAME,foreign_cookie)
    f_ed=secured.client.get('/v2/model-react/opex-projection/annual-exceptions/editor',params={'project':p})
    assert f_ed.status_code in (403,404) or (f_ed.json().get('editable') is False and not f_ed.json().get('csrf_token'))
    f_resp=secured.client.post('/v2/model-react/opex-projection/annual-exceptions',json={
        'project':p,'csrf_token':secured.token(p,'opex-annual-exceptions',session=foreign_cookie),
        'content_hash':sbody['content_hash'],'workbook_version':ebody['workbook_version'],'scenario_id':ebody['scenario_id'],'base_token':sbody['base_token'],'overrides':[],
    })
    assert f_resp.status_code in (403,404) and snapshot()==after


def test_revenue_curves_save_csrf_token_and_positive_write_control(secured):
    from app.persistence.scenarios_repository import list_scenarios
    from app.persistence.workspace_repository import get_workspace_state

    record=secured.create('wind')
    p=record.project_code
    req=SimpleNamespace(cookies={auth.COOKIE_NAME:secured.cookie},state=SimpleNamespace())
    url,payload,is_json=request_spec(secured,record,'revenue-curves-save')
    assert url=='/v2/model-react/revenue/curves' and is_json is True

    get_resp=secured.client.get(url,params={'project':p}).json()
    tok=get_resp['save']['csrf_token']
    assert validate_mutation_token(req,p,tok,'revenue-curves-save')
    assert not validate_mutation_token(req,p,tok,'workbook-export')
    assert not validate_mutation_token(req,'other-project',tok,'revenue-curves-save')

    # Positive control: valid CSRF + CAS + base_token succeeds, writes draft only (scenarios/history untouched)
    before_scenarios=[s.scenario_id for s in list_scenarios(secured.owner,record.project_id)]
    with db.get_connection() as connection:
        hist_before=connection.execute('SELECT COUNT(*) FROM model_run_history WHERE project_id=?',(record.project_id,)).fetchone()[0]
    before_export=secured.client.get('/v2/model-react/runs',params={'project':p}).json()['exports']['last_run']['available']

    ok_payload={**payload,'csrf_token':tok}
    resp=secured.client.post(url,json=ok_payload)
    assert resp.status_code==200,resp.text[:300]
    body=resp.json()
    assert body['ok'] is True and body['content_hash']!=payload['content_hash'] and body['base_token']!=payload['base_token']
    assert get_workspace_state(secured.owner,record.project_id).dirty is True
    assert [s.scenario_id for s in list_scenarios(secured.owner,record.project_id)]==before_scenarios
    with db.get_connection() as connection:
        assert connection.execute('SELECT COUNT(*) FROM model_run_history WHERE project_id=?',(record.project_id,)).fetchone()[0]==hist_before
    assert secured.client.get('/v2/model-react/runs',params={'project':p}).json()['exports']['last_run']['available']==before_export

    # Protected reference & foreign tenant fail closed with zero DB changes
    snap_after=snapshot()
    ref=secured.ref('generic_solar_reference')
    ref_resp=secured.client.post(url,json={
        'project':ref.project_code,'csrf_token':secured.token(ref.project_code,'revenue-curves-save'),
        'content_hash':body['content_hash'],'workbook_version':body['workbook_version'],'base_token':body['base_token'],
        'target':'co2','action':'clear',
    })
    assert ref_resp.status_code in (403,404,409) and snapshot()==snap_after

    foreign_cookie=auth.create_session_token(user_id='foreign-curves-user',username='foreign')
    secured.client.cookies.set(auth.COOKIE_NAME,foreign_cookie)
    f_resp=secured.client.post(url,json={
        'project':p,'csrf_token':secured.token(p,'revenue-curves-save',session=foreign_cookie),
        'content_hash':body['content_hash'],'workbook_version':body['workbook_version'],'base_token':body['base_token'],
        'target':'co2','action':'clear',
    })
    assert f_resp.status_code in (403,404) and snapshot()==snap_after


def test_equity_shl_save_csrf_cas_and_positive_write_control(secured):
    from app.persistence.scenarios_repository import list_scenarios
    from app.persistence.workspace_repository import get_workspace_state

    record=secured.create('solar')
    p=record.project_code
    req=SimpleNamespace(cookies={auth.COOKIE_NAME:secured.cookie},state=SimpleNamespace())
    url,payload,is_json=request_spec(secured,record,'equity-shl-save')
    assert url=='/v2/model-react/financing/equity-shl' and is_json is True

    get_resp=secured.client.get(url,params={'project':p}).json()
    tok=get_resp['save']['csrf_token']
    assert validate_mutation_token(req,p,tok,'equity-shl-save')
    assert not validate_mutation_token(req,p,tok,'workbook-export')
    assert not validate_mutation_token(req,'other-project',tok,'equity-shl-save')

    # Positive control: valid CSRF + CAS + base_token saves draft only without running engine
    with db.get_connection() as connection:
        hist_before=connection.execute('SELECT COUNT(*) FROM model_run_history WHERE project_id=?',(record.project_id,)).fetchone()[0]
    ok_payload={**payload,'csrf_token':tok}
    resp=secured.client.post(url,json=ok_payload)
    assert resp.status_code==200,resp.text[:300]
    body=resp.json()
    assert body['ok'] is True and body['save']['content_hash']!=payload['content_hash'] and body['save']['base_token']!=payload['base_token']
    assert get_workspace_state(secured.owner,record.project_id).dirty is True
    with db.get_connection() as connection:
        assert connection.execute('SELECT COUNT(*) FROM model_run_history WHERE project_id=?',(record.project_id,)).fetchone()[0]==hist_before

    # Idempotent reload readback + stale CAS / version / malformed payload fail closed
    reloaded=secured.client.get(url,params={'project':p}).json()
    assert reloaded['equity_shl']['config']['share_capital_keur']==pytest.approx(500.0)
    snap_after=snapshot()
    for bad_patch in (
        {'content_hash':payload['content_hash']},
        {'base_token':payload['base_token']},
        {'workbook_version':'0'},
        {'scenario_id':'nonexistent-scenario-id'},
    ):
        r_cas=secured.client.post(url,json={
            **ok_payload,'csrf_token':reloaded['save']['csrf_token'],
            'content_hash':reloaded['save']['content_hash'],'base_token':reloaded['save']['base_token'],
            'workbook_version':reloaded['save']['workbook_version'],
            **bad_patch,
        })
        assert r_cas.status_code==409 and snapshot()==snap_after
    r_bad=secured.client.post(url,json={
        **ok_payload,'csrf_token':reloaded['save']['csrf_token'],
        'content_hash':reloaded['save']['content_hash'],'base_token':reloaded['save']['base_token'],
        'workbook_version':reloaded['save']['workbook_version'],
        'config':{**ok_payload['config'],'share_capital_keur':-10.0},
    })
    assert r_bad.status_code==422 and snapshot()==snap_after

    # Scenario isolation & Base inherit
    sc_resp=secured.client.post('/v2/workbook/scenarios/create',data={'project':p,'scenario_name':'SHL Sec Alt','csrf_token':secured.token(p,'scenario-create')},follow_redirects=False)
    assert sc_resp.status_code==303
    alt=next(s for s in list_scenarios(secured.owner,record.project_id) if s.scenario_name=='SHL Sec Alt')
    assert secured.client.post('/v2/workbook/scenarios/select',data={'project':p,'scenario_id':alt.scenario_id,'csrf_token':secured.token(p,'scenario-select')},follow_redirects=False).status_code==303
    alt_ed=secured.client.get(url,params={'project':p}).json()
    sv_alt=secured.client.post(url,json={
        'project':p,'csrf_token':alt_ed['save']['csrf_token'],'content_hash':alt_ed['save']['content_hash'],
        'workbook_version':alt_ed['save']['workbook_version'],'base_token':alt_ed['save']['base_token'],
        'scenario_id':alt.scenario_id,'action':'save','config':{**ok_payload['config'],'share_capital_keur':700.0},
    })
    assert sv_alt.status_code==200 and sv_alt.json()['equity_shl']['scope']['overridden_in_scenario'] is True
    assert get_workspace_state(secured.owner,record.project_id).draft_snapshot['equity_shl_config_json']!=sv_alt.json()['equity_shl']['raw_json']

    # Protected reference & foreign tenant fail closed with zero writes
    snap_sc=snapshot()
    ref=secured.ref('generic_solar_reference')
    ref_resp=secured.client.post(url,json={
        'project':ref.project_code,'csrf_token':secured.token(ref.project_code,'equity-shl-save'),
        'content_hash':alt_ed['save']['content_hash'],'workbook_version':alt_ed['save']['workbook_version'],'base_token':'','action':'clear',
    })
    assert ref_resp.status_code in (403,404,409) and snapshot()==snap_sc
    foreign_cookie=auth.create_session_token(user_id='foreign-eqshl-user',username='foreign')
    secured.client.cookies.set(auth.COOKIE_NAME,foreign_cookie)
    f_resp=secured.client.post(url,json={
        'project':p,'csrf_token':secured.token(p,'equity-shl-save',session=foreign_cookie),
        'content_hash':alt_ed['save']['content_hash'],'workbook_version':alt_ed['save']['workbook_version'],'base_token':'','action':'clear',
    })
    assert f_resp.status_code in (403,404) and snapshot()==snap_sc

