"""Actual Reference clone, canonical writer/Run/CAS, immutable scenario history."""

from tests.run_clone_csrf import post_valid_csrf
from copy import deepcopy
import json
import re
import pytest

from tests.model_react_test_helpers import react_workbook_tokens
from tests.test_model_decision_workspace_v2 import env  # noqa: F401
from tests.bess_run_confirmation import run_storage as run  # FINCO53C: explicit cost/tax confirmation before a Storage Run


@pytest.fixture
def storage(env, monkeypatch):
    from app.workbook import bess_config
    from app.services.project_library_service import ensure_reference_models
    from app.persistence.projects_repository import get_reference_by_template_source
    from app.persistence.workspace_repository import get_workspace_state, save_workspace_state
    from app.runtime.model_execution import ModelExecutor, ModelExecutionConfig, reset_model_executor_for_tests
    monkeypatch.setattr(bess_config, 'ACTIVATION_ENABLED', True)
    executor = ModelExecutor(ModelExecutionConfig(mode='thread'))
    reset_model_executor_for_tests(executor)
    ensure_reference_models()
    reference = get_reference_by_template_source('generic_storage_reference')
    before = deepcopy(reference.baseline_snapshot)
    # FINCO53G D6: Storage projects come only from the request-keyed New project creator (scale 1: reference capacity).
    from app.services.reference_seed_service import create_storage_project_once, _storage_reference_capacity
    record, outcome = create_storage_project_once(user_id='decision-user', requested_name='Synthetic native battery',
                                                  capacity_mw=float(_storage_reference_capacity()), country_market='XA',
                                                  create_request_id='m7-' + 'a' * 32, purpose='m7-test')
    assert outcome == 'created'
    assert get_reference_by_template_source('generic_storage_reference').baseline_snapshot == before
    ws = get_workspace_state('decision-user', record.project_id)
    snapshot = dict(ws.draft_snapshot)
    snapshot.update(cod_date='2028-01-01', construction_months='12', horizon_years='2', tariff_eur_mwh='0',
                    ppa_term_years='0', p50_hours='0', total_capex_keur='1000', opex_y1_keur='1',
                    gearing_pct='50', interest_rate_pct='5.5', tenor_years='2', target_dscr='1.2',
                    tax_corporate_rate_pct='25')     # D2-M: explicit CIT (template default is refused)
    save_workspace_state(user_id='decision-user', project_id=record.project_id, project_code=record.project_code,
        draft_snapshot=snapshot, saved_snapshot=snapshot, last_runtime_snapshot={}, last_runtime_summary={}, governance_state={})
    yield record
    assert executor.shutdown_and_join() == []
    reset_model_executor_for_tests()


def form(env, record):
    from bs4 import BeautifulSoup
    response = env.client.get('/v2/workbook/bess/inputs', params={'project': record.project_code})
    assert response.status_code == 200, response.text
    parsed = BeautifulSoup(response.text, 'html.parser')
    return {k: parsed.select_one('input[name="' + k + '"]')['value'] for k in ('project', 'content_hash', 'csrf_token', 'workbook_version', 'configuration')}


def save(env, record, data=None):
    return env.client.post('/v2/workbook/bess/save', data=data or form(env, record), follow_redirects=False)


def test_full_native_save_run_stale_reopen_scenario_history(env, storage):
    from app.persistence.workspace_repository import get_workspace_state
    from app.persistence.run_history_repository import get_run_history
    from app.persistence.scenarios_repository import list_scenarios, duplicate_scenario, select_scenario
    from app.workbook.runtime_authority import resolve_runtime_freshness
    from app.workbook.service import WorkbookService
    response = save(env, storage)
    assert response.status_code == 303, response.text
    first, rr = run(env, storage)
    from app.run_integrity import run_integrity_checks
    integrity = run_integrity_checks(first.last_integrity_evidence).to_dict()
    assert integrity['overall'] == 'PASS', [r for r in integrity['checks'] if r['status'] != 'PASS']
    assert first.last_runtime_summary['bess_operating_audit']
    assert first.last_runtime_summary['bess_input_contract']
    original = deepcopy(get_run_history('decision-user', storage.project_id))
    data = form(env, storage)
    contract = json.loads(data['configuration'])
    contract['configuration']['dispatch'][20]['sell_price_eur_mwh'] = 120
    data['configuration'] = json.dumps(contract)
    assert save(env, storage, data).status_code == 303
    dirty = get_workspace_state('decision-user', storage.project_id)
    assert dirty.dirty and dirty.last_runtime_summary == first.last_runtime_summary
    assert 'STALE' in env.client.get('/v2/model-react/workspace', params={'project': storage.project_code}).text
    second, result = run(env, storage)
    assert second.last_runtime_summary['bess_input_contract'] != first.last_runtime_summary['bess_input_contract']
    assert second.last_runtime_summary['bess_operating_audit'][0]['gross_sale_revenue_keur'] != first.last_runtime_summary['bess_operating_audit'][0]['gross_sale_revenue_keur']
    history = get_run_history('decision-user', storage.project_id)
    prior = next(h for h in history if h.runtime_snapshot_id == first.last_runtime_snapshot_id)
    assert prior.runtime_summary == original[0].runtime_summary
    base = next(s for s in list_scenarios('decision-user', storage.project_id) if s.is_base_case)
    child = duplicate_scenario('decision-user', base.scenario_id, 'Battery downside')
    assert select_scenario('decision-user', storage.project_id, child.scenario_id)
    data = form(env, storage)
    contract = json.loads(data['configuration'])
    contract['configuration']['dispatch'][20]['sell_price_eur_mwh'] = 90
    data['configuration'] = json.dumps(contract)
    assert save(env, storage, data).status_code == 303
    child_run, child_rr = run(env, storage)
    assert child_run.last_runtime_scenario_id == child.scenario_id
    assert select_scenario('decision-user', storage.project_id, base.scenario_id)
    restored = get_workspace_state('decision-user', storage.project_id)
    assert restored.last_runtime_summary == second.last_runtime_summary
    assert restored.last_runtime_snapshot_id == second.last_runtime_snapshot_id


@pytest.mark.parametrize('fault', [
    'missing', 'forged', 'expired', 'plain-signed', 'other-project', 'other-operation',
    'other-session', 'owner', 'protected', 'cas', 'version', 'augmentation', 'unknown',
])
def test_save_adversaries_are_atomic_and_have_no_engine_calls(env, storage, monkeypatch, fault):
    from app.persistence.workspace_repository import get_workspace_state
    from app.persistence.db import get_connection
    from app.auth import COOKIE_NAME, create_session_token
    data = form(env, storage)
    expected = 409
    if fault == 'missing': data['csrf_token'] = ''; expected = 403
    elif fault == 'forged': data['csrf_token'] += 'forged'; expected = 403
    elif fault == 'expired':
        from itsdangerous import TimestampSigner
        from app.auth import generate_csrf_token
        from app.workbook import bess_config, financing_csrf
        from types import SimpleNamespace

        get_timestamp = TimestampSigner.get_timestamp
        def old_timestamp(self):
            return get_timestamp(self) - 86401

        with monkeypatch.context() as time_override:
            time_override.setattr(TimestampSigner, "get_timestamp", old_timestamp)
            expired = generate_csrf_token()
        request = SimpleNamespace(cookies=dict(env.client.cookies), state=SimpleNamespace())
        with monkeypatch.context() as token_override:
            token_override.setattr(financing_csrf.auth, "generate_csrf_token", lambda: expired)
            data['csrf_token'] = financing_csrf.issue_token(
                request, storage.project_code, purpose=bess_config.CONTRACT_SAVE_CSRF_PURPOSE)
        expected = 403
    elif fault == 'plain-signed':
        from app.auth import generate_csrf_token
        data['csrf_token'] = generate_csrf_token()
        expected = 403
    elif fault == 'other-project':
        from app.persistence.projects_repository import get_reference_by_template_source
        reference = get_reference_by_template_source('generic_storage_reference')
        data['csrf_token'] = form(env, reference)['csrf_token']
        expected = 403
    elif fault == 'other-operation':
        projection = env.client.get('/v2/model-react/bess', params={'project': storage.project_code}).json()
        data['csrf_token'] = projection['costs']['save']['csrf_token']
        expected = 403
    elif fault == 'other-session':
        env.client.cookies.set(COOKIE_NAME, create_session_token(user_id='decision-user', username='second session'))
        expected = 403
    elif fault == 'owner': env.client.cookies.set(COOKIE_NAME, create_session_token(user_id='battery-other', username='other')); expected = 404
    elif fault == 'protected':
        conn = get_connection(); conn.execute('UPDATE projects SET is_protected=1 WHERE project_id=?', (storage.project_id,)); conn.commit(); conn.close()
        expected = 403
    elif fault == 'cas': data['content_hash'] = 'old'
    elif fault == 'version': data['workbook_version'] = 'old'
    else:
        raw = json.loads(data['configuration'])
        if fault == 'unknown': raw['unapproved'] = 1
        else:
            from tests.test_m7_bess_physics import event
            raw['configuration']['events'] = [event()]
        data['configuration'] = json.dumps(raw)
    before = get_workspace_state('decision-user', storage.project_id)
    monkeypatch.setattr('app.services.production_financial_authority.run_clean_production', lambda *a, **k: pytest.fail('No financial Run on Save'))
    response = save(env, storage, data)
    assert response.status_code == expected, response.text
    assert get_workspace_state('decision-user', storage.project_id) == before


def test_invalid_dispatch_run_preserves_last_run_and_history(env, storage):
    from app.persistence.workspace_repository import get_workspace_state
    from app.persistence.run_history_repository import get_run_history
    assert save(env, storage).status_code == 303
    first, rr = run(env, storage)
    original = deepcopy(get_run_history('decision-user', storage.project_id))
    data = form(env, storage)
    raw = json.loads(data['configuration'])
    raw['configuration']['dispatch'][0]['discharge_mw'] = .1
    data['configuration'] = json.dumps(raw)
    assert save(env, storage, data).status_code == 303
    from tests.bess_run_confirmation import run_confirmed
    response = run_confirmed(env, storage.project_code, post=lambda: post_valid_csrf(env.client, '/v2/workbook/run', data={'project': storage.project_code, **react_workbook_tokens(env.client, storage.project_code)}, headers={'HX-Request': 'true'}))
    assert 'role="alert"' in response.text
    assert 'previous Last Run is unchanged' in response.text
    after = get_workspace_state('decision-user', storage.project_id)
    assert after.last_runtime_summary == first.last_runtime_summary
    assert after.last_runtime_snapshot_id == first.last_runtime_snapshot_id
    assert len(get_run_history('decision-user', storage.project_id)) == len(original)
    assert after.dirty


def test_protected_reference_clone_endpoint_has_csrf_and_leaves_source_immutable(env, storage):
    """FINCO53E: the legacy clone path is closed even with the switch open (FINCO53A: the creator is the only Storage source)."""
    from app.persistence.projects_repository import get_reference_by_template_source, list_project_records
    from app.auth import generate_csrf_token
    reference = get_reference_by_template_source('generic_storage_reference')
    before = deepcopy(reference.baseline_snapshot)
    projects_before = [p.project_code for p in list_project_records(user_id='decision-user')]
    data = {'project': reference.project_code, 'csrf_token': ''}
    response = env.client.post('/v2/workbook/bess/working-copy', data=data, follow_redirects=False)
    assert response.status_code == 403
    data['csrf_token'] = generate_csrf_token()
    response = env.client.post('/v2/workbook/bess/working-copy', data=data, follow_redirects=False)
    assert response.status_code == 409 and response.json()['error'] == 'STORAGE_CLONE_NOT_AVAILABLE'
    assert [p.project_code for p in list_project_records(user_id='decision-user')] == projects_before   # nothing created
    assert get_reference_by_template_source('generic_storage_reference').baseline_snapshot == before
    data['project'] = storage.project_code
    assert env.client.post('/v2/workbook/bess/working-copy', data=data).status_code == 409
