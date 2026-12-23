"""Integrated native BESS editing, using the existing transactional contract writer."""
from datetime import date
import json

from fastapi import APIRouter, Depends, Request
from fastapi.responses import HTMLResponse, JSONResponse, RedirectResponse
from app.auth import resolve_request_session, validate_csrf_token
from app.persistence.projects_repository import resolve_accessible_project
from app.persistence.workspace_repository import get_workspace_state
from app.persistence.scenarios_repository import get_scenario
from app.ui.protected_reference_service import is_protected_reference
from app.utils.workbook_flag import require_v2_active
from app.workbook import bess_config
from app.workbook.financing_csrf import extract_bound_token, issue_token
from app.workbook.registry import WORKBOOK
from app.workbook.update_service import WorkbookUpdateError, WorkbookUpdateService
from app.workbook.workbook_identity import assemble_consistent_for_get
from app.v2.bess_candidate_router import templates, MAX_REQUEST_BYTES

router = APIRouter()


@router.post('/workbook/bess/working-copy')
async def working_copy(request: Request, _: None = Depends(require_v2_active)):
    if not bess_config.ACTIVATION_ENABLED:
        return JSONResponse({'error': 'BESS_FINANCIAL_ACTIVATION_RELEASE_CLOSED'}, status_code=404)
    try:
        form = await request.form()
        if set(form) != {'project', 'csrf_token'}:
            raise ValueError('BESS_CLONE_FORM_SCHEMA')
        user, record, owner = scope(request, str(form['project']))
        if not validate_csrf_token(str(form['csrf_token'])):
            return JSONResponse({'error': 'BESS_CSRF_INVALID'}, status_code=403)
        # FINCO53E: this FINCO42-era clone path stays closed whatever the release switch says. A user-owned Storage project
        # comes ONLY from the canonical New Project creator (request-keyed, scaled), as on the library clone route
        # (FINCO53A); a reference clone here would be an unkeyed, unscaled copy outside that authority. Nothing is created.
        return JSONResponse({'error': 'STORAGE_CLONE_NOT_AVAILABLE',
                             'message': 'Storage cloning is not available: Storage projects are created with the New Project '
                                        'wizard. The reference model is still accessible for viewing.'}, status_code=409)
    except PermissionError as exc:
        return JSONResponse({'error': str(exc)}, status_code=401)
    except LookupError as exc:
        return JSONResponse({'error': str(exc)}, status_code=404)
    except ValueError as exc:
        return JSONResponse({'error': str(exc)}, status_code=409)


def scope(request, project):
    if not bess_config.ACTIVATION_ENABLED:
        raise ValueError("BESS_FINANCIAL_ACTIVATION_RELEASE_CLOSED")
    user = resolve_request_session(request)
    if user is None:
        raise PermissionError("Unauthenticated")
    record, owner = resolve_accessible_project(user.user_id, project)
    if record is None or (record.project_type or "").lower() != "storage":
        raise LookupError("BESS_STANDALONE_SCOPE_REQUIRED")
    return user, record, owner


@router.get('/workbook/bess/inputs', response_class=HTMLResponse)
async def inputs(request: Request, project: str, _: None = Depends(require_v2_active)):
    try:
        user, record, owner = scope(request, project)
        ws = get_workspace_state(owner, record.project_id)
        if ws is None:
            raise LookupError("Workspace unavailable")
        raw = (ws.draft_snapshot or {}).get(bess_config.SNAPSHOT_KEY)
        selected = get_scenario(ws.active_scenario_id, owner) if ws.active_scenario_id else None
        if selected is not None and selected.project_id == ws.project_id and not selected.archived:
            raw = (selected.overrides or {}).get(bess_config.SNAPSHOT_KEY, raw)
        if raw:
            contract = json.loads(bess_config.canonical_json(raw))
        else:
            from domain.bess.synthetic import example
            from finco_core.engine.period_engine import PeriodEngine
            snapshot = ws.draft_snapshot or {}
            cod = date.fromisoformat(str(snapshot.get('cod_date') or '2031-01-01'))
            from dateutil.relativedelta import relativedelta
            months = int(snapshot.get('construction_months') or 12)
            horizon = int(snapshot.get('horizon_years') or 25)
            axis = tuple(p for p in PeriodEngine(cod - relativedelta(months=months), months, horizon, 0, cod_date=cod).periods() if p.is_operation)
            config = example(axis[0].start_date.isoformat() + 'T00:00:00Z', axis[-1].end_date.isoformat() + 'T00:00:00Z')
            config['battery']['useful_life_years'] = horizon
            contract = {'version': 1, 'configuration': config, 'variable_om_eur_per_dc_mwh': 0}
        identity = assemble_consistent_for_get(owner, record.project_id, WORKBOOK.version)
        from app.workbook.revenue_contracts_service import read_document_token
        return templates.TemplateResponse(request=request, name='v2/partials/bess_workspace.html', context={
            'configuration': contract['configuration'], 'variable_om': contract['variable_om_eur_per_dc_mwh'],
            'native_contract': contract, 'project': record, 'readonly': is_protected_reference(record) or owner != user.user_id,
            'content_hash': identity.composite_hash, 'contracts_base_token': read_document_token(owner, record.project_id, bess_config.FIELD_ID),
            'csrf_token': issue_token(request, record.project_code, purpose=bess_config.CONTRACT_SAVE_CSRF_PURPOSE),
            'workbook_version': WORKBOOK.version,
            'is_initial_example': not raw, 'audit': (ws.last_runtime_summary or {}).get('bess_operating_audit', []),
        }, headers={'Cache-Control': 'no-store'})
    except PermissionError as exc:
        return JSONResponse({'error': str(exc)}, status_code=401)
    except LookupError as exc:
        return JSONResponse({'error': str(exc)}, status_code=404)
    except ValueError as exc:
        return JSONResponse({'error': str(exc)}, status_code=409)


@router.post('/workbook/bess/save')
async def save(request: Request, _: None = Depends(require_v2_active)):
    if not bess_config.ACTIVATION_ENABLED:
        return JSONResponse({'error': 'BESS_FINANCIAL_ACTIVATION_RELEASE_CLOSED'}, status_code=404)
    data = bytearray()
    async for chunk in request.stream():
        data.extend(chunk)
        if len(data) > MAX_REQUEST_BYTES:
            return JSONResponse({'error': 'BESS_REQUEST_TOO_LARGE'}, status_code=413)
    from urllib.parse import parse_qs
    try:
        if request.headers.get('content-type', '').split(';')[0] != 'application/x-www-form-urlencoded':
            raise ValueError('BESS_FORM_ENCODING')
        form = parse_qs(bytes(data).decode('utf-8'), keep_blank_values=True, max_num_fields=6)
        required_keys = {'project', 'content_hash', 'csrf_token', 'workbook_version', 'configuration'}
        if set(form) not in (required_keys, required_keys | {'contracts_base_token'}) or any(len(v) != 1 for v in form.values()):
            raise ValueError('BESS_FORM_SCHEMA')
        form = {k: v[0] for k, v in form.items()}
        user, record, owner = scope(request, form['project'])
        token = extract_bound_token(request, record.project_code, form['csrf_token'],
                                    purpose=bess_config.CONTRACT_SAVE_CSRF_PURPOSE)
        if not validate_csrf_token(token):
            return JSONResponse({'error': 'BESS_CSRF_INVALID'}, status_code=403)
        if owner != user.user_id or is_protected_reference(record):
            return JSONResponse({'error': 'BESS_READ_ONLY'}, status_code=403)
        bess_config.require_storage_creator_provenance(record)    # FINCO53G D6: dedicated Create only (typed 409, nothing written)
        if form['workbook_version'] != WORKBOOK.version:
            raise ValueError('BESS_WORKBOOK_VERSION_MISMATCH')
        from app.workbook.revenue_contracts_service import save_contracts
        save_contracts(owner=owner, project_id=record.project_id, expected_hash=form['content_hash'],
                       raw=form['configuration'], field_id=bess_config.FIELD_ID, base_token=form.get('contracts_base_token'))
        if 'application/json' in request.headers.get('accept', ''):
            # React editor: a definitive typed success, not a followed redirect to the legacy page (nothing else changes).
            return JSONResponse({'ok': True, 'saved': True}, headers={'Cache-Control': 'no-store'})
        from urllib.parse import quote
        return RedirectResponse('/v2/workbook?project=' + quote(record.project_code), status_code=303)
    except PermissionError as exc:
        return JSONResponse({'error': str(exc)}, status_code=401)
    except LookupError as exc:
        return JSONResponse({'error': str(exc)}, status_code=404)
    except (ValueError, UnicodeDecodeError) as exc:
        return JSONResponse({'error': str(exc)}, status_code=409)


@router.post('/workbook/bess/run-confirmation')
async def run_confirmation(request: Request, _: None = Depends(require_v2_active)):
    """FINCO53C: Save the user's confirmation of the exact effective Storage costs/tax a Run refusal offered (a Save, never a Run).

    Accepted only for the exact offer the server issued with the typed Run refusal: the bound CSRF purpose pins session,
    project, scope (base case / active scenario), the composite-hash CAS the values were computed at, and the digest. The
    write is CAS-bound to THAT composite hash, so any change after the refusal (costs, tax, scenario, contract) is refused
    instead of being confirmed with stale values. The Run re-derives the digest and refuses on any mismatch.
    """
    if not bess_config.ACTIVATION_ENABLED:
        return JSONResponse({'error': 'BESS_FINANCIAL_ACTIVATION_RELEASE_CLOSED'}, status_code=404)
    if request.headers.get('content-type', '').split(';')[0] != 'application/x-www-form-urlencoded':
        return JSONResponse({'error': 'BESS_FORM_ENCODING'}, status_code=415)
    data = bytearray()
    async for chunk in request.stream():
        data.extend(chunk)
        if len(data) > 4096:
            return JSONResponse({'error': 'BESS_REQUEST_TOO_LARGE'}, status_code=413)
    from urllib.parse import parse_qs
    try:
        form = parse_qs(bytes(data).decode('utf-8'), keep_blank_values=True, max_num_fields=7, strict_parsing=True)
        required = {'project', 'scope', 'content_hash', 'csrf_token', 'workbook_version', 'digest'}
        if set(form) != required or any(len(v) != 1 for v in form.values()):
            raise ValueError('BESS_FORM_SCHEMA')
        form = {k: v[0] for k, v in form.items()}
        import re
        if not re.fullmatch(r'[0-9a-f]{64}', form['digest']):
            raise ValueError('BESS_RUN_CONFIRMATION_SCHEMA')
        user, record, owner = scope(request, form['project'])
        token = extract_bound_token(request, record.project_code, form['csrf_token'], purpose=bess_config.offer_purpose(
            form['scope'], form['content_hash'], form['digest']))
        if not validate_csrf_token(token):
            return JSONResponse({'error': 'BESS_RUN_CONFIRMATION_OFFER_INVALID'}, status_code=403)
        if owner != user.user_id or is_protected_reference(record):
            return JSONResponse({'error': 'BESS_READ_ONLY'}, status_code=403)
        bess_config.require_storage_creator_provenance(record)    # FINCO53G D6: dedicated Create only (typed 409, nothing written)
        if (getattr(record, 'project_type', '') or '').strip().lower() != 'storage':
            raise ValueError('BESS_RUN_CONFIRMATION_STORAGE_ONLY')
        if form['workbook_version'] != WORKBOOK.version:
            raise ValueError('BESS_WORKBOOK_VERSION_MISMATCH')
        ws = get_workspace_state(owner, record.project_id)
        if ws is None:
            raise LookupError('BESS_WORKSPACE_NOT_FOUND')
        active = getattr(ws, 'active_scenario_id', None) or None
        is_base = True
        if active:
            rec = get_scenario(active, owner)
            if rec is None or rec.project_id != record.project_id or rec.archived:
                raise ValueError('BESS_RUN_CONFIRMATION_SCOPE_CHANGED')
            is_base = bool(rec.is_base_case)
        if bess_config.confirmation_scope(active, is_base) != form['scope']:
            raise ValueError('BESS_RUN_CONFIRMATION_SCOPE_CHANGED')
        try:
            scopes = bess_config.confirmation_map((ws.draft_snapshot or {}).get(bess_config.RUN_CONFIRMATION_KEY))
        except ValueError:
            scopes = {}                                  # an unreadable map is replaced, never merged into
        scopes[form['scope']] = form['digest']
        with bess_config.confirmation_write_gate():      # the ONLY writer of this field
            WorkbookUpdateService.apply_draft_update(
                ws=ws, field_id=bess_config.RUN_CONFIRMATION_FIELD_ID, raw_value=bess_config.confirmation_json(scopes),
                content_hash=form['content_hash'], workbook_version=WORKBOOK.version, project_record=record)
        return JSONResponse({'ok': True, 'saved': True, 'scope': form['scope'], 'digest': form['digest']},
                            headers={'Cache-Control': 'no-store'})
    except WorkbookUpdateError as exc:
        return JSONResponse({'error': f'{type(exc).__name__}: {exc}'}, status_code=409)
    except PermissionError as exc:
        return JSONResponse({'error': str(exc)}, status_code=401)
    except LookupError as exc:
        return JSONResponse({'error': str(exc)}, status_code=404)
    except (ValueError, UnicodeDecodeError) as exc:
        return JSONResponse({'error': str(exc)}, status_code=409)


COST_ITEMS_PURPOSE = 'bess-cost-items-v1'
_COST_FORM_REQUIRED = {'project', 'csrf_token', 'content_hash', 'workbook_version', 'document'}


def _cost_lines_or_none(snapshot):
    """Effective hard CAPEX / fixed OPEX lines a Working Copy resolves to (``None`` + reason when it cannot be built)."""
    from app.input_adapter import build_projectinputs_from_snapshot
    from app.workbook.bess_costs import effective_cost_lines
    try:
        return effective_cost_lines(build_projectinputs_from_snapshot(dict(snapshot))), None
    except Exception as exc:  # noqa: BLE001 - shown as unavailable in the preview, never guessed
        return None, str(exc)[:300]


class CostConversionUnconfirmed(ValueError):
    """The mode of the cost document changes and the exact preview was not confirmed yet. Nothing was written."""

    def __init__(self, preview, digest):
        super().__init__('BESS_COST_CONVERSION_ACK_REQUIRED')
        self.answer = {'error': 'BESS_COST_CONVERSION_ACK_REQUIRED', 'preview': preview, 'acknowledge': digest,
                       'message': 'Review the conversion (old total, new total, difference, timing and '
                                  'depreciation) and acknowledge it explicitly. Nothing was saved.'}


def save_cost_document(*, record, owner, ws, document, acknowledge, content_hash, cur=None):
    """The ONE writer body of the Storage cost document. ``cur`` is a composing caller's cursor (Save All), which holds the exclusive
    transaction and already compared the composite identity; ``ws`` is then the row read on it. The rules are the same either way."""
    from app.workbook import bess_costs
    active = getattr(ws, 'active_scenario_id', None) or None
    if active:
        rec = get_scenario(active, owner)
        if rec is None or rec.project_id != record.project_id or rec.archived or not rec.is_base_case:
            raise ValueError('BESS_COST_BASE_CASE_ONLY: Storage cost lines are a Working Copy (base case) input; '
                             'select the base case to edit them')
    new_doc = bess_costs.parse(document)
    canonical = bess_costs.canonical_json(new_doc)
    current = dict(ws.draft_snapshot or {})
    stored_raw = current.get(bess_costs.SNAPSHOT_KEY)
    try:
        old_doc = bess_costs.effective_document(current)
        old_mode = old_doc['mode'] if old_doc else bess_costs.MODE_TOTAL_ONLY
    except bess_costs.BessCostError:
        old_doc, old_mode = None, 'UNREADABLE'
    done = {'ok': True, 'saved': True, 'mode': new_doc['mode'], 'document_sha256': bess_costs.document_sha256(canonical)}
    if old_doc is not None and bess_costs.canonical_json(old_doc) == canonical:
        return {**done, 'unchanged': True}
    proposed = dict(current)
    proposed[bess_costs.SNAPSHOT_KEY] = canonical
    new_lines, new_error = _cost_lines_or_none(proposed)
    if new_doc['mode'] == bess_costs.MODE_ITEMIZED:
        if new_lines is None:
            # The document itself is valid, but it cannot be applied to THIS project (e.g. construction-period axis).
            raise ValueError(new_error if (new_error or '').startswith('BESS_') else f'BESS_COST_NOT_APPLICABLE: {new_error}')
        bess_costs.assert_single_authority(proposed, record.project_id, None)
    if old_mode != new_doc['mode']:
        old_lines, _old_error = _cost_lines_or_none(current) if stored_raw is None or old_doc is not None else (None, None)
        preview = bess_costs.transition_preview(old_mode, old_lines, new_doc, new_lines)
        digest = bess_costs.preview_digest(preview)
        if acknowledge != digest:
            raise CostConversionUnconfirmed(preview, digest)
    with bess_costs.cost_write_gate():                # the ONLY writer of this field
        WorkbookUpdateService.apply_draft_update(
            ws=ws, field_id=bess_costs.FIELD_ID, raw_value=canonical, content_hash=content_hash,
            workbook_version=WORKBOOK.version, project_record=record, cur=cur)
    return {**done, 'unchanged': False}


@router.post('/workbook/bess/costs')
async def save_cost_items(request: Request, _: None = Depends(require_v2_active)):
    """FINCO53D: Save (never Run) the Storage itemized cost document. The ONLY writer of ``project_setup.bess.cost_items``.

    Owner / protected-reference / Storage scope, operation-bound CSRF, composite-hash CAS (all-or-none single-field write),
    strict bounded schema, base-case only, single cost authority, and an explicit acknowledgment of the exact conversion
    preview whenever the mode changes (TOTAL_ONLY <-> ITEMIZED): nothing is allocated, discarded or resurrected silently.
    Re-sending the document that is already saved is an idempotent success (a lost response can be retried safely).
    """
    if not bess_config.ACTIVATION_ENABLED:
        return JSONResponse({'error': 'BESS_FINANCIAL_ACTIVATION_RELEASE_CLOSED'}, status_code=404)
    if request.headers.get('content-type', '').split(';')[0] != 'application/x-www-form-urlencoded':
        return JSONResponse({'error': 'BESS_FORM_ENCODING'}, status_code=415)
    data = bytearray()
    async for chunk in request.stream():
        data.extend(chunk)
        if len(data) > 65_536:
            return JSONResponse({'error': 'BESS_REQUEST_TOO_LARGE'}, status_code=413)
    from urllib.parse import parse_qs
    try:
        form = parse_qs(bytes(data).decode('utf-8'), keep_blank_values=True, max_num_fields=7, strict_parsing=True)
        if set(form) not in (_COST_FORM_REQUIRED, _COST_FORM_REQUIRED | {'acknowledge'}) or any(len(v) != 1 for v in form.values()):
            raise ValueError('BESS_FORM_SCHEMA')
        form = {k: v[0] for k, v in form.items()}
        user, record, owner = scope(request, form['project'])
        if not validate_csrf_token(extract_bound_token(request, record.project_code, form['csrf_token'], purpose=COST_ITEMS_PURPOSE)):
            return JSONResponse({'error': 'BESS_CSRF_INVALID'}, status_code=403)
        if owner != user.user_id or is_protected_reference(record):
            return JSONResponse({'error': 'BESS_READ_ONLY'}, status_code=403)
        bess_config.require_storage_creator_provenance(record)    # FINCO53G D6: dedicated Create only (typed 409, nothing written)
        if form['workbook_version'] != WORKBOOK.version:
            raise ValueError('BESS_WORKBOOK_VERSION_MISMATCH')
        ws = get_workspace_state(owner, record.project_id)
        if ws is None:
            raise LookupError('BESS_WORKSPACE_NOT_FOUND')
        return JSONResponse(save_cost_document(record=record, owner=owner, ws=ws, document=form['document'], acknowledge=form.get('acknowledge'),
                                               content_hash=form['content_hash']), headers={'Cache-Control': 'no-store'})
    except CostConversionUnconfirmed as exc:
        return JSONResponse(exc.answer, status_code=409, headers={'Cache-Control': 'no-store'})
    except WorkbookUpdateError as exc:
        return JSONResponse({'error': f'{type(exc).__name__}: {exc}'}, status_code=409)
    except PermissionError as exc:
        return JSONResponse({'error': str(exc)}, status_code=401)
    except LookupError as exc:
        return JSONResponse({'error': str(exc)}, status_code=404)
    except (ValueError, UnicodeDecodeError) as exc:
        return JSONResponse({'error': str(exc)}, status_code=409)
