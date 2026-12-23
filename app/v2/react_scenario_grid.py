"""N-05: all scenarios of one project as a grid, assumptions in rows and scenarios in columns.

Only assumptions the Run really applies per scenario are rows (``scenario_override_authority``). An empty cell means "the same as the
project"; an entered zero stays an entered zero. The two price rows are typed here. Prices by year, contracts, interest rules, the
shareholder loan and the battery keep their own editors and are only described. Building and running costs are not a scenario row.

One save writes every changed scenario in ONE transaction. It names the exact saved project it read (the composite hash) and the version of
each scenario; both are checked before the first write, so a project or a scenario changed elsewhere stops the whole save. The grid is part
of the new workspace: without that switch it can be neither read nor saved. Nothing here runs the model, and a result is shown only beside the Run that stored it.
"""
from __future__ import annotations

import hashlib
import hmac
import json
import math
from typing import Any, Mapping, Optional

from fastapi import APIRouter, HTTPException, Request
from fastapi.responses import JSONResponse

from app.persistence._helpers import _now_utc, _to_json
from app.persistence.db import lifecycle_transaction
from app.persistence.records import ProjectRecord, ScenarioRecord, WorkspaceStateRecord
from app.persistence.scenarios_repository import resolve_scenario_snapshot
from app.ui.protected_reference_service import is_protected_reference
from app.workbook import bess_config
from app.workbook.equity_shl_config import SNAPSHOT_KEY as SHL_KEY
from app.workbook.interest_tax_config import SNAPSHOT_KEY as TAX_KEY, describe_saved_config, unique_pairs
from app.workbook.mutation_csrf import mutation_token, validate_mutation_token
from app.workbook.registry import WORKBOOK
from app.workbook.revenue_curves import (
    CO2_CURVE_SNAPSHOT_KEY, CO2_ENABLED_SNAPSHOT_KEY, CO2_SCALAR_SNAPSHOT_KEY, MERCHANT_SNAPSHOT_KEY, parse_schedule_to_map,
)
from app.workbook.revenue_multistream import SNAPSHOT_KEY as CONTRACTS_KEY
from app.workbook.scenario_override_authority import Q4_ACTION, unbound_override_keys
from app.workbook.workbook_identity import WorkbookIdentityError, assemble_transactional

router = APIRouter()
_PATH = "/model-react/scenario-grid"
_OPERATION = "scenario-grid-save"
_BODY_KEYS = {"project", "csrf_token", "workbook_version", "content_hash", "edits"}
_MAX_BYTES = 64 * 1024
PRICE_KEY = "tariff_eur_mwh"
_CO2_KEYS = (CO2_ENABLED_SNAPSHOT_KEY, CO2_SCALAR_SNAPSHOT_KEY, CO2_CURVE_SNAPSHOT_KEY)
_METRICS = ("project_irr", "equity_irr", "sponsor_irr", "senior_debt_keur", "min_dscr")
_WHAT_IF = {"target_dscr": "Target cover (DSCR)", "gearing_pct": "Senior loan share, %"}


def _json(payload: dict[str, Any], status: int = 200) -> JSONResponse:
    return JSONResponse(payload, status_code=status, headers={"Cache-Control": "no-store"})


def _refuse(status: int, code: str, message: str, **extra) -> HTTPException:
    return HTTPException(status, {"ok": False, "code": code, "message": f"{message} Nothing was saved.", **extra})


def scenario_version(scenario: ScenarioRecord) -> str:
    content = [scenario.scenario_id, bool(scenario.archived), scenario.overrides or {}, scenario.replay_metadata or {}]
    return hashlib.sha256(json.dumps(content, sort_keys=True, default=str).encode()).hexdigest()[:32]


def _number(value: Any) -> Optional[float]:
    try:
        number = float(value)
    except (TypeError, ValueError, OverflowError):
        return None
    return number if math.isfinite(number) and not isinstance(value, bool) else None


def _by_year(raw: Any) -> Optional[str]:
    years = parse_schedule_to_map(raw if isinstance(raw, str) else None)
    return f"By year, {min(years)} to {max(years)}" if years else None


def _text(number: float) -> str:
    """Every stored digit: the page compares this text with what was typed."""
    return f"{number:.15g}"


def _price(snapshot: Mapping[str, Any]) -> tuple[Optional[str], Optional[str]]:
    if snapshot.get(CONTRACTS_KEY):
        return None, "In the contracts"
    number = _number(snapshot.get("rev_ppa_base_tariff"))
    number = _number(snapshot.get(PRICE_KEY)) if number is None else number
    return (None, "Not entered") if number is None else (_text(number), _text(number))


def _co2(snapshot: Mapping[str, Any]) -> tuple[Optional[str], Optional[str]]:
    if str(snapshot.get(CO2_ENABLED_SNAPSHOT_KEY) or "").strip().lower() not in ("true", "1", "yes"):
        return "0", "None"
    by_year = _by_year(snapshot.get(CO2_CURVE_SNAPSHOT_KEY))
    if by_year:
        return None, by_year
    number = _number(snapshot.get(CO2_SCALAR_SNAPSHOT_KEY))
    if number is None:                    # switched on without a price: the model has its own starting value, so this is not zero
        return None, "Not entered"
    return _text(number), _text(number)


def _rows(project_type: str) -> list[dict[str, Any]]:
    kind = project_type.strip().lower()
    if kind == "storage":
        return [{"id": "battery", "label": "Battery", "unit": "", "typed": False, "page": "inputs/technical", "keys": (bess_config.SNAPSHOT_KEY,),
                 "describe": lambda s, own: (None, "Own setup" if own else "Battery page")}]
    if kind not in ("solar", "wind"):
        return []
    return [
        {"id": "price", "label": "Contract price", "unit": "€/MWh", "typed": True, "page": "inputs/revenue", "keys": (PRICE_KEY,), "describe": lambda s, own: _price(s)},
        {"id": "co2", "label": "CO2 certificate price", "unit": "€/MWh", "typed": True, "page": "inputs/revenue", "keys": _CO2_KEYS, "describe": lambda s, own: _co2(s)},
        {"id": "market", "label": "Market prices by year", "unit": "", "typed": False, "page": "inputs/revenue", "keys": (MERCHANT_SNAPSHOT_KEY,),
         "describe": lambda s, own: (None, _by_year(s.get(MERCHANT_SNAPSHOT_KEY)) or "None")},
        {"id": "contracts", "label": "Contracts", "unit": "", "typed": False, "page": "inputs/revenue", "keys": (CONTRACTS_KEY,),
         "describe": lambda s, own: (None, "Own contracts" if own else "List of contracts" if s.get(CONTRACTS_KEY) else "One price")},
        {"id": "interest", "label": "Interest that lowers the tax", "unit": "", "typed": False, "page": "inputs/tax", "keys": (TAX_KEY,),
         "describe": lambda s, own: (None, describe_saved_config(s.get(TAX_KEY)))},
        {"id": "shareholder-loan", "label": "Shareholder loan and capital", "unit": "", "typed": False, "page": "financing", "keys": (SHL_KEY,),
         "describe": lambda s, own: (None, "Own terms" if own else "Funding page")},
    ]


#: Whole parts of the project a scenario can hold for itself, by row. The grid never writes one: it can only let it go, so the project counts again.
RESET_ROWS: dict[str, tuple[str, ...]] = {"market": (MERCHANT_SNAPSHOT_KEY,), "contracts": (CONTRACTS_KEY,), "interest": (TAX_KEY,), "shareholder-loan": (SHL_KEY,)}


def _lock(scenario: ScenarioRecord) -> str:
    if (scenario.replay_metadata or {}).get("action") == Q4_ACTION:
        return "Made by What-if with one checked change. Make a new scenario to try other values."
    if unbound_override_keys(scenario.overrides, scenario.replay_metadata):
        return "Holds an old change the model does not use, so it cannot be run. Make a new scenario instead."
    return ""


def _load(cursor, owner: str, project_id: str) -> tuple[ProjectRecord, WorkspaceStateRecord, list[ScenarioRecord]]:
    cursor.execute("SELECT * FROM projects WHERE project_id=? AND user_id=? AND archived=0", (project_id, owner))
    project = cursor.fetchone()
    cursor.execute("SELECT * FROM workspace_states WHERE project_id=? AND user_id=?", (project_id, owner))
    workspace = cursor.fetchone()
    if project is None or workspace is None:
        raise _refuse(404, "PROJECT_NOT_FOUND", "The project is not available.")
    cursor.execute("SELECT * FROM scenarios WHERE project_id=? AND user_id=? AND archived=0 ORDER BY is_base_case DESC, created_at, scenario_id",
                   (project_id, owner))
    return ProjectRecord.from_row(project), WorkspaceStateRecord.from_row(workspace), [ScenarioRecord.from_row(row) for row in cursor.fetchall()]


def _hash(cursor, owner: str, project_id: str, draft: Mapping[str, Any], scenario_id, name) -> str:
    return assemble_transactional(draft_snapshot_json=_to_json(dict(draft)), project_id=project_id, user_id=owner, active_scenario_id=scenario_id,
                                  active_scenario_name=name, cursor=cursor, workbook_version=WORKBOOK.version).composite_hash


def _same_project(cursor, owner: str, project_id: str, workspace: WorkspaceStateRecord, content_hash: str) -> None:
    """The saved project, its lines and the scenario in use are exactly those the page read. The version of a scenario cannot tell: its
    inherited values change with the project while its own document stays the same."""
    now = _hash(cursor, owner, project_id, dict(workspace.draft_snapshot or {}), workspace.active_scenario_id, workspace.active_scenario_name)
    if not hmac.compare_digest(now.encode(), content_hash.encode("utf-8", "surrogatepass")):
        raise _refuse(409, "PROJECT_CHANGED", "The project was changed elsewhere. Your values are still here. Look at them and save again.", reload=True)


def _available() -> Optional[JSONResponse]:
    from app.v2.react_poc_router import workspace_frame_on

    return None if workspace_frame_on() else _json({"ok": False, "code": "NOT_AVAILABLE", "message": "This page is not switched on."}, 404)


def _read_only(project: ProjectRecord) -> str:
    if is_protected_reference(project):
        return "Examples cannot be changed. Start a project from this example."
    refusal = bess_config.storage_edit_refusal(project)
    return refusal.message if refusal else ""


def _result(entry: Any, current: Optional[bool], base: Optional[Mapping[str, Any]]) -> dict[str, Any]:
    """Figures the Run stored, and their change from the project's own Run when both belong to the inputs saved now."""
    from app.v2.output_metric_projection import KPI_CATALOG, _apply_fmt, _safe_float
    from app.v2.run_history_projection import _enriched_kpis
    from app.v2.sensitivity_matrix_projection import format_delta

    if entry is None:
        return {"state": "NOT_RUN", "ran_at": None, "snapshot_id": None, "metrics": {}}
    formats, kpis = {row[0]: row[3] for row in KPI_CATALOG}, _enriched_kpis(entry)
    metrics = {}
    for key in _METRICS:
        raw = _safe_float(kpis.get(key))
        before = base["metrics"].get(key, {}).get("raw") if base and base["state"] == "CURRENT" and current else None
        delta = raw - before if raw is not None and before is not None else None
        metrics[key] = {"raw": raw, "display": _apply_fmt(raw, formats[key]) if raw is not None else None,
                        "change": format_delta(delta, formats[key]) if delta is not None else None}
    return {"state": "CURRENT" if current else "OLDER_INPUTS", "ran_at": str(entry.ran_at or "")[:16].replace("T", " "),
            "snapshot_id": entry.runtime_snapshot_id, "metrics": metrics}


def _grid(request: Request, record: Any, owner: str, *, editable: bool) -> dict[str, Any]:
    from app.persistence.run_history_repository import RunHistoryError, get_run_history

    with lifecycle_transaction(readonly=True) as conn:
        cursor = conn.cursor()
        project, workspace, scenarios = _load(cursor, owner, record.project_id)
        draft = dict(workspace.draft_snapshot or {})
        base = next((s for s in scenarios if s.is_base_case), None)
        columns_of = [(base, True)] + [(s, False) for s in scenarios if not s.is_base_case]
        hashes = []
        for scenario, _is_base in columns_of:
            ids = {(scenario.scenario_id, scenario.scenario_name)} if scenario else set()
            if scenario is None or scenario.is_base_case:
                ids |= {(None, None), (workspace.active_scenario_id, workspace.active_scenario_name)} if workspace.active_scenario_id in (
                    None, "", scenario.scenario_id if scenario else None) else {(None, None)}
            found = set()
            for scenario_id, name in ids:
                try:
                    found.add(_hash(cursor, owner, record.project_id, draft, scenario_id, name))
                except WorkbookIdentityError:
                    continue
            hashes.append(found)
        content_hash = _hash(cursor, owner, record.project_id, draft, workspace.active_scenario_id, workspace.active_scenario_name)
    try:
        history = get_run_history(owner, record.project_id)
    except RunHistoryError:
        history = []

    rows, columns, base_result = _rows(project.project_type or ""), [], None
    reason = _read_only(project)
    for (scenario, is_base), own_hashes in zip(columns_of, hashes):
        overrides = {} if is_base or scenario is None else dict(scenario.overrides or {})
        problem = ""
        try:
            effective = resolve_scenario_snapshot(draft, overrides)
        except ValueError:
            effective, problem = dict(draft), "The saved values of this scenario do not fit the project as it is now. Open it and correct them."
        cells = {}
        for row in rows:
            own = any(key in overrides for key in row["keys"])
            value, text = row["describe"](effective, own)
            cells[row["id"]] = {"own": own, "value": value if own else None, "text": text,
                                "typed": bool(row["typed"]) and not (row["id"] == "price" and effective.get(CONTRACTS_KEY))}
        run_ids = {None, "", scenario.scenario_id if scenario else None} if is_base else {scenario.scenario_id}
        entry = next((e for e in history if e.active_scenario_id in run_ids), None)
        result = _result(entry, bool(entry and entry.composite_hash in own_hashes), base_result)
        base_result = result if is_base else base_result
        columns.append({
            "id": scenario.scenario_id if scenario else "", "name": "Base" if is_base else scenario.scenario_name, "is_base": is_base,
            "active": bool(scenario and scenario.scenario_id == workspace.active_scenario_id) or (is_base and not workspace.active_scenario_id),
            "version": None if is_base else scenario_version(scenario), "locked": "" if is_base else _lock(scenario), "problem": problem,
            "other": [_WHAT_IF.get(k, k) for k in sorted(overrides) if not any(k in row["keys"] for row in rows)
                      and k in _WHAT_IF and (scenario.replay_metadata or {}).get("action") == Q4_ACTION],
            "cells": cells, "result": result,
        })
    return {
        "ok": True, "project": {"code": record.project_code}, "read_only": reason, "content_hash": content_hash,
        "rows": [{**{k: row[k] for k in ("id", "label", "unit", "typed", "page")}, "reset": row["id"] in RESET_ROWS} for row in rows], "columns": columns,
        "metrics": [{"key": "project_irr", "label": "Project IRR"}, {"key": "equity_irr", "label": "Equity IRR"}, {"key": "sponsor_irr", "label": "Total sponsor IRR"},
                    {"key": "senior_debt_keur", "label": "Senior loan"}, {"key": "min_dscr", "label": "Lowest cover (DSCR)"}],
        "save": {"url": f"/v2{_PATH}", "workbook_version": WORKBOOK.version,
                 "csrf_token": mutation_token(request, record.project_code, _OPERATION) if editable and not reason else ""},
    }


@router.get(_PATH)
def react_scenario_grid(request: Request, project: str):
    from app.v2.react_workspace_router import _resolve_project

    if (closed := _available()) is not None:
        return closed
    user, record, owner, failure = _resolve_project(request, project)
    if failure is not None:
        return failure
    try:
        return _json(_grid(request, record, owner, editable=user.user_id == owner))
    except HTTPException as exc:
        return _json(exc.detail, exc.status_code)
    except WorkbookIdentityError:
        return _json({"ok": False, "code": "SCENARIOS_UNAVAILABLE", "message": "The scenarios could not be read. Reload the page."}, 503)


def read_edits(edits: Any) -> list[dict[str, Any]]:
    """The changes of one Save: each names one scenario, the version that was read and the values typed for it."""
    if not isinstance(edits, list) or not edits:
        raise _refuse(422, "INVALID_REQUEST", "The changes and the save tokens are required.")
    seen = set()
    for edit in edits:
        if (not isinstance(edit, dict) or set(edit) != {"scenario_id", "version", "values"} or not isinstance(edit["scenario_id"], str)
                or not isinstance(edit["values"], dict) or not edit["values"] or set(edit["values"]) - {"price", "co2", *RESET_ROWS}
                or any(edit["values"][row] is not None for row in RESET_ROWS if row in edit["values"]) or edit["scenario_id"] in seen):
            raise _refuse(422, "INVALID_REQUEST", "A change does not name a scenario and its values.")
        seen.add(edit["scenario_id"])
    return edits


async def _body(request: Request) -> dict[str, Any]:
    data = bytearray()
    async for chunk in request.stream():
        if len(data) + len(chunk) > _MAX_BYTES:
            raise _refuse(413, "PAYLOAD_TOO_LARGE", "The request is too large.")
        data.extend(chunk)
    try:
        body = json.loads(data.decode("utf-8"), object_pairs_hook=unique_pairs)
    except ValueError as exc:
        raise _refuse(400, "INVALID_JSON", "The request could not be read.") from exc
    if isinstance(body, dict) and (not isinstance(body.get("content_hash"), str) or not body["content_hash"]):
        raise _refuse(422, "PROJECT_VERSION_REQUIRED", "The page did not say which saved project it read. Reload it.", reload=True)
    if not isinstance(body, dict) or set(body) != _BODY_KEYS or not isinstance(body["project"], str):
        raise _refuse(422, "INVALID_REQUEST", "The changes and the save tokens are required.")
    read_edits(body["edits"])
    return body


def _typed(raw: Any, label: str, scenario: str) -> Optional[float]:
    """``None`` = the same as the project. A number, zero included, is the scenario's own value."""
    if raw is None:
        return None
    number = _number(raw) if isinstance(raw, (int, float)) else None
    if number is None or number < 0:
        raise _refuse(422, "SCENARIO_VALUE_INVALID", f"{label} of {scenario} must be a number of 0 or more, or empty.")
    return number


def _apply(overrides: dict[str, Any], values: Mapping[str, Any], draft: Mapping[str, Any], name: str) -> dict[str, Any]:
    changed = dict(overrides)
    for row, keys in RESET_ROWS.items():       # only ever null: the same as the project
        if row in values:
            for key in keys:
                changed.pop(key, None)
    if "price" in values:
        price = _typed(values["price"], "The contract price", name)
        changed.pop(PRICE_KEY, None)
        if price is not None:
            changed[PRICE_KEY] = price
    if "co2" in values:
        price = _typed(values["co2"], "The CO2 certificate price", name)
        for key in _CO2_KEYS:
            changed.pop(key, None)
        if price is not None:                      # the same three stored values as the CO2 editor on the Revenue page
            changed[CO2_ENABLED_SNAPSHOT_KEY] = "true" if price > 0 else "false"
            changed[CO2_SCALAR_SNAPSHOT_KEY] = repr(price)
            if str(draft.get(CO2_CURVE_SNAPSHOT_KEY) or "").strip():
                changed[CO2_CURVE_SNAPSHOT_KEY] = ""
    return changed


def _load_editable(cursor, owner: str, project_id: str):
    project, workspace, scenarios = _load(cursor, owner, project_id)
    if reason := _read_only(project):
        raise _refuse(409, "READ_ONLY", reason)
    if (project.project_type or "").strip().lower() not in ("solar", "wind"):
        raise _refuse(422, "SCENARIO_VALUE_UNSUPPORTED", "These prices can be changed for solar and wind projects only.")
    return project, workspace, scenarios


def verify_in_tx(cursor, *, owner: str, project_id: str, edits: list[dict[str, Any]]) -> None:
    """Every edited scenario is still the one that was read (on the caller's transaction, before any write)."""
    known = {s.scenario_id: s for s in _load_editable(cursor, owner, project_id)[2] if not s.is_base_case}
    for edit in edits:
        scenario = known.get(edit["scenario_id"])
        if scenario is None:
            raise _refuse(409, "SCENARIO_NOT_FOUND", "One of the scenarios was removed. Reload the page.", reload=True)
        if edit["version"] != scenario_version(scenario):
            raise _refuse(409, "SCENARIO_CHANGED", f"{scenario.scenario_name} was changed elsewhere.", scenario_id=scenario.scenario_id, reload=True)


def owner_terms_let_go_in_tx(cursor, *, owner: str, project_id: str, edits: list[dict[str, Any]]) -> dict[str, str]:
    """The scenarios, by name, whose own owners' money and loan these edits remove. Read before the edits are written."""
    asked = {edit["scenario_id"] for edit in edits if "shareholder-loan" in edit["values"]}
    if not asked:
        return {}
    return {s.scenario_id: s.scenario_name for s in _load(cursor, owner, project_id)[2]
            if s.scenario_id in asked and not s.is_base_case and SHL_KEY in (s.overrides or {})}


def check_owner_terms_in_tx(cursor, *, owner: str, project_id: str, scenarios: Mapping[str, str]) -> None:
    """The project's owners' money and loan have to fit each scenario that takes them over: the rule of the Funding page, per scenario."""
    from app.v2.react_equity_shl import check_scenario_stack_in_tx

    for scenario_id, name in scenarios.items():
        try:
            check_scenario_stack_in_tx(cursor, owner=owner, project_id=project_id, scenario_id=scenario_id)
        except (ValueError, TypeError) as exc:                 # as the Funding page reads them
            code = str(exc).split(":", 1)[0].strip() if ":" in str(exc) else "EQUITY_SHL_INVALID"
            raise _refuse(422, code, f"{name}: the shareholder loan and capital of the project do not fit this scenario. Keep its own terms, or "
                          "change the terms on the Funding page.", scenario_id=scenario_id, detail=str(exc)[:200]) from exc


def apply_in_tx(cursor, *, owner: str, project_id: str, edits: list[dict[str, Any]], check_owner_terms: bool = True) -> tuple[str, list[str]]:
    """The ONE writer body of the typed scenario values, on the caller's transaction. Returns the composite hash and the changed scenarios.

    ``check_owner_terms=False``: more is written on this transaction; the caller ends with ``check_owner_terms_in_tx``."""
    from app.workbook.input_set import ProjectInputSet

    _project, workspace, scenarios = _load_editable(cursor, owner, project_id)
    draft, known = dict(workspace.draft_snapshot or {}), {s.scenario_id: s for s in scenarios if not s.is_base_case}
    planned = []
    for edit in edits:                     # every value is checked before the first write
        scenario = known.get(edit["scenario_id"])
        if scenario is None:
            raise _refuse(409, "SCENARIO_NOT_FOUND", "One of the scenarios was removed. Reload the page.", reload=True)
        if lock := _lock(scenario):
            raise _refuse(422, "SCENARIO_LOCKED", f"{scenario.scenario_name}: {lock}", scenario_id=scenario.scenario_id)
        overrides = _apply(dict(scenario.overrides or {}), edit["values"], draft, scenario.scenario_name)
        try:
            if PRICE_KEY in overrides and (overrides.get(CONTRACTS_KEY) or draft.get(CONTRACTS_KEY)):
                raise ValueError("The price is in the contracts. Change them on the Revenue page.")
            effective = resolve_scenario_snapshot(draft, overrides)
            ProjectInputSet.from_snapshot(effective).to_projectinputs()
        except ValueError as exc:
            text = str(exc) if str(exc).startswith("The price is") else "These values do not fit the project."
            raise _refuse(422, "SCENARIO_VALUE_REFUSED", f"{scenario.scenario_name}: {text}", scenario_id=scenario.scenario_id, detail=str(exc)[:200]) from exc
        if overrides != (scenario.overrides or {}):
            planned.append((scenario, overrides, effective))
    let_go = owner_terms_let_go_in_tx(cursor, owner=owner, project_id=project_id, edits=edits) if check_owner_terms else {}
    now = _now_utc().isoformat()
    for scenario, overrides, effective in planned:
        cursor.execute("UPDATE scenarios SET overrides_json=?, snapshot_json=?, updated_at=? WHERE scenario_id=? AND user_id=?",
                       (_to_json(overrides), _to_json(effective), now, scenario.scenario_id, owner))
    check_owner_terms_in_tx(cursor, owner=owner, project_id=project_id, scenarios=let_go)
    content_hash = _hash(cursor, owner, project_id, draft, workspace.active_scenario_id, workspace.active_scenario_name)
    if any(s.scenario_id == workspace.active_scenario_id for s, _o, _e in planned):
        cursor.execute("UPDATE workspace_states SET draft_content_hash=?, dirty=1, updated_at=? WHERE workspace_id=? AND user_id=?",
                       (content_hash, now, workspace.workspace_id, owner))
    return content_hash, [s.scenario_id for s, _o, _e in planned]


@router.post(_PATH)
async def save_scenario_grid(request: Request):
    from app.v2.react_workspace_router import _resolve_project

    if (closed := _available()) is not None:
        return closed
    try:
        body = await _body(request)
        user, record, owner, failure = _resolve_project(request, body["project"])
        if failure is not None:
            return failure
        if user.user_id != owner:
            raise _refuse(403, "READ_ONLY", "Only the owner can change this project.")
        if not validate_mutation_token(request, record.project_code, body["csrf_token"], _OPERATION):
            raise _refuse(403, "CSRF_INVALID", "This page is too old to save from. Reload it.")
        if body["workbook_version"] != WORKBOOK.version:
            raise _refuse(409, "WORKBOOK_VERSION_MISMATCH", "FINCO was updated. Reload the page.")
        with lifecycle_transaction() as conn:
            cursor = conn.cursor()
            _same_project(cursor, owner, record.project_id, _load(cursor, owner, record.project_id)[1], body["content_hash"])
            verify_in_tx(cursor, owner=owner, project_id=record.project_id, edits=body["edits"])
            content_hash, saved = apply_in_tx(cursor, owner=owner, project_id=record.project_id, edits=body["edits"])
    except HTTPException as exc:
        return _json(exc.detail if isinstance(exc.detail, dict) else {"ok": False, "code": "REFUSED", "message": str(exc.detail)}, exc.status_code)
    except WorkbookIdentityError:
        return _json({"ok": False, "code": "SCENARIOS_UNAVAILABLE", "message": "The saved project could not be read. Nothing was saved."}, 422)
    return _json({"ok": True, "content_hash": content_hash, "saved": saved})
