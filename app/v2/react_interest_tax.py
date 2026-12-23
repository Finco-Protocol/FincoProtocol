"""Scoped Solar/Wind interest-tax editor and committed financing evidence."""
from __future__ import annotations

import json

from fastapi import APIRouter, HTTPException, Request
from fastapi.responses import JSONResponse

from app.persistence._helpers import _now_utc, _to_json
from app.persistence.db import lifecycle_transaction
from app.persistence.records import ProjectRecord, WorkspaceStateRecord
from app.persistence.scenarios_repository import resolve_scenario_snapshot
from app.services.financing_tax_reserve_evidence import read_evidence
from app.ui.protected_reference_service import is_protected_reference
from app.workbook.input_set import ProjectInputSet
from app.workbook.interest_tax_config import (
    MAX_BYTES, SNAPSHOT_KEY, VERSION, VERTICALS, InterestTaxConfig,
    document_token, policy_lock, unique_pairs,
)
from app.workbook.mutation_csrf import mutation_token, validate_mutation_token
from app.workbook.registry import WORKBOOK
from app.workbook.runtime_authority import resolve_runtime_freshness
from app.workbook.scenario_override_authority import Q4_ACTION
from app.workbook.workbook_identity import assemble_transactional

router = APIRouter()
_PATH = "/model-react/tax/interest"
_OPERATION = "interest-tax-save"
_BODY_KEYS = frozenset({
    "project", "action", "config", "scenario_id", "content_hash", "base_token", "workbook_version", "csrf_token",
})


def _json(data, status=200):
    return JSONResponse(data, status_code=status, headers={"Cache-Control": "no-store"})


def _assert_scope(record, user, owner, *, write=False):
    if write and (user.user_id != owner or is_protected_reference(record)):
        raise HTTPException(403, "This project is read-only.")
    if record.project_type.lower() not in VERTICALS:
        raise HTTPException(422, "Interest tax assumptions apply to Solar and Wind projects.")


def _load(cursor, owner, project_id, *, write=False):
    cursor.execute(
        "SELECT * FROM projects WHERE project_id=? AND user_id=? AND archived=0",
        (project_id, owner),
    )
    row = cursor.fetchone()
    if row is None:
        raise HTTPException(404, "Project unavailable.")
    if write and is_protected_reference(ProjectRecord.from_row(row)):
        raise HTTPException(403, "This project is read-only.")
    cursor.execute("SELECT * FROM workspace_states WHERE project_id=? AND user_id=?", (project_id, owner))
    row = cursor.fetchone()
    if row is None:
        raise HTTPException(404, "Workspace unavailable.")
    workspace = WorkspaceStateRecord.from_row(row)
    scenario = None
    if workspace.active_scenario_id:
        cursor.execute(
            "SELECT * FROM scenarios WHERE scenario_id=? AND project_id=? AND user_id=? AND archived=0",
            (workspace.active_scenario_id, project_id, owner),
        )
        scenario = cursor.fetchone()
        if scenario is None:
            raise HTTPException(409, "Active scenario unavailable. Reload the workspace.")
    return workspace, scenario


def _identity(cursor, draft, owner, project_id, workspace):
    return assemble_transactional(
        draft_snapshot_json=_to_json(draft), project_id=project_id, user_id=owner,
        active_scenario_id=workspace.active_scenario_id,
        active_scenario_name=workspace.active_scenario_name,
        cursor=cursor, workbook_version=WORKBOOK.version,
    ).composite_hash


def _override_state(scenario):
    return json.loads(scenario["overrides_json"] or "{}") if scenario and not scenario["is_base_case"] else {}


def _effective_tax(effective):
    return ProjectInputSet.from_snapshot(effective).to_projectinputs().tax


def _scenario_lock(scenario):
    if scenario is None or scenario["is_base_case"]:
        return None
    metadata = json.loads(scenario["replay_metadata_json"] or "{}")
    if isinstance(metadata, dict) and metadata.get("action") == Q4_ACTION:
        return "This reviewed sensitivity has fixed assumptions. Create a scenario to edit interest tax."
    return None


def _with_other_deductions(evidence):
    """The step between the interest and the taxable profit, per tax year, from the same Run's own figures (nothing is stored)."""
    years = ((evidence or {}).get("interest") or {}).get("tax_years")
    if not years:
        return evidence
    parts = ("ebitda_keur", "allowed_aggregate_interest_keur", "taxable_income_before_losses_keur")
    rows = [{**row, "other_deductions_keur": row[parts[0]] - row[parts[1]] - row[parts[2]]
             if all(isinstance(row.get(name), (int, float)) for name in parts) else None} for row in years]
    return {**evidence, "interest": {**evidence["interest"], "tax_years": rows}}


def _read_projection(workspace, effective, overrides, *, record, content_hash, request, editable, scenario):
    tax = _effective_tax(effective)
    draft = workspace.draft_snapshot
    scenario_id = workspace.active_scenario_id
    token = document_token(record.project_id, scenario_id, draft, overrides)
    run_id = workspace.last_runtime_snapshot_id
    run_hash = workspace.last_runtime_composite_hash
    run_identity = workspace.last_runtime_identity or {}
    freshness = resolve_runtime_freshness(workspace, current_composite_hash=content_hash)
    run = read_evidence(
        workspace.last_runtime_summary or {}, snapshot_id=run_id, composite_hash=run_hash,
        scenario_id=workspace.last_runtime_scenario_id,
    )
    custom = tax.shl_interest_deductible_pct
    lock = _scenario_lock(scenario) or policy_lock(tax)
    return {
        "ok": True,
        "project": record.project_code,
        "scenario_id": scenario_id,
        "scenario_name": workspace.active_scenario_name,
        "editable": editable and lock is None,
        "lock_reason": lock,
        "configured": bool(effective.get(SNAPSHOT_KEY)),
        "scenario_override": SNAPSHOT_KEY in overrides,
        "effective": {
            "schema_version": VERSION,
            "shl_deductibility": tax.shl_interest_deductibility.value,
            "custom_deductible_pct": custom * 100 if custom is not None
            and tax.shl_interest_deductibility.value == "custom_deductible_percentage" else None,
            "atad_enabled": tax.atad_enabled,
            "atad_ebitda_pct": tax.atad_ebitda_limit * 100 if tax.atad_enabled else None,
            "atad_annual_threshold_keur": tax.atad_min_interest_keur if tax.atad_enabled else None,
        },
        # What a Run takes now, whether it was typed or comes from the template (an empty input is not zero).
        "rates": {"cit_rate_pct": round(float(tax.corporate_rate) * 100.0, 10), "loss_years": int(tax.loss_carryforward_years)},
        "run": {
            "snapshot_id": run_id,
            "scenario_name": run_identity.get("scenario_name") or None,
            "stale": freshness.is_stale,
            "evidence": _with_other_deductions(run),
        } if run_id else None,
        "save": {
            "workbook_version": WORKBOOK.version,
            "content_hash": content_hash,
            "base_token": token,
            "csrf_token": mutation_token(request, record.project_code, _OPERATION),
        },
    }


@router.get(_PATH)
def get_interest_tax(request: Request, project: str):
    from app.v2.react_workspace_router import _resolve_project

    user, record, owner, failure = _resolve_project(request, project)
    if failure is not None:
        return failure
    _assert_scope(record, user, owner)
    with lifecycle_transaction(readonly=True) as conn:
        cursor = conn.cursor()
        workspace, scenario = _load(cursor, owner, record.project_id)
        draft = workspace.draft_snapshot
        overrides = _override_state(scenario)
        content_hash = _identity(cursor, draft, owner, record.project_id, workspace)
        try:
            projection = _read_projection(
                workspace, resolve_scenario_snapshot(draft, overrides), overrides, record=record, request=request,
                content_hash=content_hash, editable=user.user_id == owner and not is_protected_reference(record),
                scenario=scenario,
            )
        except ValueError:
            return _json({"ok": False, "detail": "Interest tax assumptions could not be read."}, 422)
        return _json({**projection, "scenario_edit": bool(scenario and not scenario["is_base_case"])})


@router.get(_PATH + "/runs")
def get_interest_tax_run(request: Request, project: str, run: str):
    from app.persistence.run_history_repository import get_run_history_entry
    from app.v2.react_workspace_router import _resolve_project

    user, record, owner, failure = _resolve_project(request, project)
    if failure is not None:
        return failure
    _assert_scope(record, user, owner)
    entry = get_run_history_entry(owner, record.project_id, run)
    if entry is None:
        raise HTTPException(404, "Run unavailable.")
    evidence = read_evidence(entry.runtime_summary or {}, snapshot_id=entry.runtime_snapshot_id,
                             composite_hash=entry.composite_hash, scenario_id=entry.last_runtime_scenario_id)
    return _json({
        "ok": True,
        "snapshot_id": entry.runtime_snapshot_id,
        "scenario_name": entry.active_scenario_name or None,
        "evidence": _with_other_deductions(evidence),
    })


_CHANGED = "Saved inputs changed. Reload and review before saving."


def read_document(action, config):
    """``(action, stored text)`` of one interest-tax document; nothing is read from or written to the project."""
    try:
        if action == "save":
            raw = InterestTaxConfig.from_document(config).to_json()
        elif action in ("clear", "inherit") and config is None:
            raw = ""
        else:
            raise ValueError("Choose Save, Reset or Inherit.")
    except ValueError as exc:
        raise HTTPException(422, str(exc)) from exc
    return action, raw


def verify_in_tx(cursor, *, owner, project_id, base_token):
    """The saved interest-tax terms are still the ones the editor read (on the caller's transaction, before any write)."""
    workspace, scenario = _load(cursor, owner, project_id, write=True)
    if base_token != document_token(project_id, workspace.active_scenario_id, workspace.draft_snapshot, _override_state(scenario)):
        raise HTTPException(409, _CHANGED)


def apply_in_tx(cursor, *, owner, project_id, action, raw):
    """The ONE writer body of the interest-tax terms, on the caller's transaction. Returns the new composite hash."""
    workspace, scenario = _load(cursor, owner, project_id, write=True)
    scenario_id = workspace.active_scenario_id
    draft = dict(workspace.draft_snapshot)
    overrides = _override_state(scenario)
    content_hash = _identity(cursor, draft, owner, project_id, workspace)
    try:
        current_source = resolve_scenario_snapshot(draft, overrides)
        current_source.pop(SNAPSHOT_KEY, None)
        lock = _scenario_lock(scenario) or policy_lock(_effective_tax(current_source))
    except ValueError as exc:
        raise HTTPException(422, str(exc)) from exc
    if lock:
        raise HTTPException(422, lock)
    scenario_edit = bool(scenario and not scenario["is_base_case"])
    if action == "inherit" and not scenario_edit:
        raise HTTPException(422, "Only a scenario can inherit the Base Case.")
    if action == "clear" and scenario_edit:
        raise HTTPException(422, "Select Inherit Base Case to remove this scenario override.")
    before = (dict(draft), dict(overrides))
    if scenario_edit:
        if action == "inherit":
            overrides.pop(SNAPSHOT_KEY, None)
        else:
            overrides[SNAPSHOT_KEY] = raw
    elif raw:
        draft[SNAPSHOT_KEY] = raw
    else:
        draft.pop(SNAPSHOT_KEY, None)
    try:
        effective = resolve_scenario_snapshot(draft, overrides)
        _effective_tax(effective)
    except ValueError as exc:
        raise HTTPException(422, str(exc)) from exc

    changed = (draft, overrides) != before
    if changed:
        now = _now_utc().isoformat()
        if scenario_edit:
            cursor.execute(
                "UPDATE scenarios SET overrides_json=?, snapshot_json=?, updated_at=? WHERE scenario_id=? AND user_id=?",
                (_to_json(overrides), _to_json(effective), now, scenario_id, owner),
            )
        content_hash = _identity(cursor, draft, owner, project_id, workspace)
        cursor.execute(
            "UPDATE workspace_states SET draft_snapshot_json=?, draft_content_hash=?, dirty=1, updated_at=? "
            "WHERE workspace_id=? AND user_id=?",
            (_to_json(draft), content_hash, now, workspace.workspace_id, owner),
        )
    return content_hash


async def _body(request):
    data = bytearray()
    async for chunk in request.stream():
        if len(data) + len(chunk) > MAX_BYTES:
            raise HTTPException(413, "Interest tax request is too large.")
        data.extend(chunk)
    try:
        body = json.loads(data.decode("utf-8"), object_pairs_hook=unique_pairs)
    except ValueError as exc:
        raise HTTPException(400, "Invalid interest tax request.") from exc
    if not isinstance(body, dict) or set(body) != _BODY_KEYS:
        raise HTTPException(422, "The interest tax document and all save tokens are required.")
    return body


@router.post(_PATH)
async def save_interest_tax(request: Request):
    from app.v2.react_workspace_router import _resolve_project

    body = await _body(request)
    if not isinstance(body["project"], str):
        raise HTTPException(422, "Project code required.")
    user, record, owner, failure = _resolve_project(request, body["project"])
    if failure is not None:
        return failure
    _assert_scope(record, user, owner, write=True)
    if not validate_mutation_token(request, record.project_code, body["csrf_token"], _OPERATION):
        raise HTTPException(403, "Invalid save token.")
    if body["workbook_version"] != WORKBOOK.version:
        raise HTTPException(409, "Workbook version changed. Reload before saving.")

    action, raw = read_document(body["action"], body["config"])
    with lifecycle_transaction() as conn:
        cursor = conn.cursor()
        workspace, scenario = _load(cursor, owner, record.project_id, write=True)
        content_hash = _identity(cursor, dict(workspace.draft_snapshot), owner, record.project_id, workspace)
        if body["scenario_id"] != workspace.active_scenario_id or body["content_hash"] != content_hash:
            raise HTTPException(409, _CHANGED)
        verify_in_tx(cursor, owner=owner, project_id=record.project_id, base_token=body["base_token"])
        content_hash = apply_in_tx(cursor, owner=owner, project_id=record.project_id, action=action, raw=raw)
    return _json({"ok": True, "content_hash": content_hash, "scenario_id": workspace.active_scenario_id})
