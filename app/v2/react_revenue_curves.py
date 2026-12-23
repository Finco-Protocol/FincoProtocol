"""FINCO57: Typed, CAS- and CSRF-protected Solar/Wind revenue curves endpoint.

Provides:
- ``GET  /model-react/revenue/curves?project=<code>``
- ``POST /model-react/revenue/curves``

Invariants:
- Authenticated owner/project access + protected-reference refusal.
- Solar/Wind only (Data Center / EV Charging / Storage are refused).
- Scoped operation-bound CSRF (``revenue-curves-save``).
- Atomic ``BEGIN EXCLUSIVE`` transaction with composite-hash CAS, workbook
  version pin, scenario scope pin, and document ``base_token`` check.
- ``Save != Run``: saves only draft or active non-base scenario overrides and
  marks workspace dirty; never runs the model and never alters Run history.
- Complete operating-year coverage enforced fail-closed when saving from this
  typed editor (zero silent interpolation or extrapolation).
"""
from __future__ import annotations

import json
from typing import Any, Mapping

from fastapi import APIRouter, Request
from fastapi.responses import JSONResponse

from app.persistence._helpers import _now_utc, _to_json
from app.persistence.db import get_connection
from app.workbook.mutation_csrf import mutation_token, validate_mutation_token
from app.workbook.registry import WORKBOOK
from app.workbook.revenue_curves import (
    ADMITTED_TECHNOLOGIES,
    CO2_ENABLED_SNAPSHOT_KEY,
    CO2_SCALAR_SNAPSHOT_KEY,
    CO2_CURVE_SNAPSHOT_KEY,
    MERCHANT_SNAPSHOT_KEY,
    MAX_CURVE_BYTES,
    assert_complete_coverage,
    build_revenue_curves_projection,
    canonical_annual_curve_json,
    curves_document_token,
    resolve_operating_calendar_years,
    stored_curves_scope_and_state,
    validate_annual_price_curve_json,
    validate_non_negative_scalar,
    verify_curves_base_token,
)
from app.workbook.revenue_multistream import SNAPSHOT_KEY as MULTISTREAM_KEY
from app.workbook.workbook_identity import assemble_transactional

router = APIRouter()


def _json(payload: dict[str, Any], status: int = 200) -> JSONResponse:
    return JSONResponse(payload, status_code=status, headers={"Cache-Control": "no-store"})


class _CurvesConflict(ValueError):
    def __init__(self, message: str, *, code: str = "REVENUE_CURVES_CONFLICT", reload: bool = True):
        super().__init__(message)
        self.code = code
        self.reload = reload


def _save_envelope(request: Request, project_code: str, content_hash: str, base_token: str) -> dict[str, Any]:
    return {
        "url": "/v2/model-react/revenue/curves",
        "method": "json",
        "csrf_token": mutation_token(request, project_code, "revenue-curves-save"),
        "content_hash": content_hash,
        "workbook_version": WORKBOOK.version,
        "base_token": base_token,
        "max_bytes": MAX_CURVE_BYTES,
    }


@router.get("/model-react/revenue/curves")
async def react_revenue_curves_get(request: Request, project: str = ""):
    from app.v2.react_workspace_router import _identity_tokens, _pis_or_503, _resolve_project, _workspace_or_404

    user, record, owner, failure = _resolve_project(request, project)
    if failure is not None:
        return failure
    assert record is not None and owner is not None
    ws, failure = _workspace_or_404(record, owner)
    if failure is not None:
        return failure
    pis, failure = _pis_or_503(record, owner, ws)
    if failure is not None:
        return failure
    tokens, failure = _identity_tokens(record, owner)
    if failure is not None:
        return failure

    try:
        projection = build_revenue_curves_projection(pis, ws, record, owner)
    except Exception:  # noqa: BLE001 - fail closed
        return _json({
            "ok": False,
            "code": "REVENUE_CURVES_PROJECTION_UNAVAILABLE",
            "message": "Annual revenue curves could not be projected. Reload to refresh.",
        }, 503)

    return _json({
        "ok": True,
        "project": {
            "code": record.project_code,
            "name": getattr(record, "project_name", None) or record.project_code,
            "project_type": getattr(record, "project_type", None) or "",
            "protected_reference": bool(projection.get("protected_reference")),
        },
        "curves": projection,
        "save": _save_envelope(
            request,
            record.project_code,
            tokens["content_hash"],
            str(projection.get("base_token") or ""),
        ),
    })


class _PayloadTooLarge(Exception):
    pass


class _DuplicateJsonKey(ValueError):
    pass


def _no_duplicate_keys(pairs: list[tuple[str, Any]]) -> dict[str, Any]:
    out: dict[str, Any] = {}
    for k, v in pairs:
        if k in out:
            raise _DuplicateJsonKey(f"Duplicate JSON key: {k!r}")
        out[k] = v
    return out


async def _read_bounded_body(request: Request, max_bytes: int) -> bytes:
    content_length = request.headers.get("content-length")
    if content_length:
        try:
            if int(content_length) > max_bytes:
                raise _PayloadTooLarge()
        except ValueError:
            pass
    chunks: list[bytes] = []
    total = 0
    async for chunk in request.stream():
        total += len(chunk)
        if total > max_bytes:
            raise _PayloadTooLarge()
        chunks.append(chunk)
    return b"".join(chunks)


def read_document(document: Mapping[str, Any]) -> tuple[str, str]:
    """``(target, action)`` of one price-schedule document; the prices themselves are checked against the project in ``apply_in_tx``."""
    target = str(document.get("target") or "").strip().lower()
    action = str(document.get("action") or "save").strip().lower()
    if target not in ("merchant", "co2"):
        raise ValueError("INVALID_TARGET: target must be 'merchant' or 'co2'.")
    if action not in ("save", "clear", "inherit"):
        raise ValueError("INVALID_ACTION: action must be 'save', 'clear', or 'inherit'.")
    return target, action


def _scope_in_tx(cur: Any, *, owner: str, project_id: str) -> tuple[Any, dict[str, Any], Any, bool, dict[str, Any]]:
    """The workspace row, its draft, the active scenario row (or None), whether it is the Base case and its overrides."""
    cur.execute("SELECT * FROM workspace_states WHERE user_id=? AND project_id=?", (owner, project_id))
    ws_row = cur.fetchone()
    if ws_row is None:
        raise _CurvesConflict("Workspace no longer exists; reload.", code="WORKSPACE_NOT_FOUND")
    active_scenario_id = ws_row["active_scenario_id"]
    draft = json.loads(ws_row["draft_snapshot_json"] or "{}")
    scenario_row = None
    is_base_case = True
    scenario_overrides: dict[str, Any] = {}
    if active_scenario_id:
        cur.execute(
            "SELECT * FROM scenarios WHERE scenario_id=? AND user_id=? AND project_id=? AND archived=0",
            (active_scenario_id, owner, project_id),
        )
        scenario_row = cur.fetchone()
        if scenario_row is None:
            raise _CurvesConflict("Active scenario is unavailable; reload.", code="SCENARIO_UNAVAILABLE")
        is_base_case = bool(scenario_row["is_base_case"])
        if not is_base_case:
            scenario_overrides = json.loads(scenario_row["overrides_json"] or "{}")
    return ws_row, draft, scenario_row, is_base_case, scenario_overrides


def verify_in_tx(cur: Any, *, owner: str, project_id: str, base_token: str | None) -> None:
    """The saved price schedules are still the ones the editor read (on the caller's transaction, before any write)."""
    ws_row, draft, _scenario_row, is_base_case, scenario_overrides = _scope_in_tx(cur, owner=owner, project_id=project_id)
    active_scenario_id = ws_row["active_scenario_id"]
    scope, scope_state = stored_curves_scope_and_state(
        draft,
        scenario_overrides if not is_base_case else None,
        active_scenario_id,
        is_base_case,
    )
    try:
        verify_curves_base_token(
            expected_token=base_token,
            project_id=project_id,
            scope=scope,
            state=scope_state,
            require=True,
        )
    except ValueError as exc:
        msg_tok = str(exc)
        tok_code = msg_tok.split(":", 1)[0].strip() if ":" in msg_tok else "CURVES_BASE_TOKEN_STALE"
        raise _CurvesConflict(msg_tok, code=tok_code) from exc


def apply_in_tx(cur: Any, *, owner: str, project_id: str, document: Mapping[str, Any]) -> str:
    """The ONE writer body of a merchant or CO2 schedule, on the caller's transaction. Returns the new composite hash."""
    from app.persistence.scenarios_repository import resolve_scenario_snapshot
    from app.workbook.input_set import ProjectInputSet

    target, action = read_document(document)
    body = document
    ws_row, draft, scenario_row, is_base_case, scenario_overrides = _scope_in_tx(cur, owner=owner, project_id=project_id)
    if action == "inherit" and is_base_case:
        raise ValueError("BASE_CANNOT_INHERIT: Base Case cannot inherit from another scenario.")

    timeline = resolve_operating_calendar_years(
        draft,
        scenario_overrides=scenario_overrides if not is_base_case else None,
    )
    effective_pre = (
        resolve_scenario_snapshot(draft, scenario_overrides)
        if (not is_base_case and scenario_overrides)
        else dict(draft)
    )
    multistream_active = bool(str(effective_pre.get(MULTISTREAM_KEY) or "").strip())

    updates: dict[str, str] = {}
    deletes: tuple[str, ...] = ()

    if target == "merchant":
        if multistream_active and action in ("save", "clear"):
            raise ValueError(
                "REVENUE_V2_PRICING_AUTHORITY: explicit revenue contracts are active and own merchant pricing."
            )
        if action == "inherit":
            deletes = (MERCHANT_SNAPSHOT_KEY,)
        elif action == "clear":
            updates[MERCHANT_SNAPSHOT_KEY] = ""
        else:
            points = body.get("points")
            if not isinstance(points, list):
                raise ValueError("MERCHANT_POINTS_INVALID: 'points' must be an array of {year, price_eur_mwh}.")
            raw_json = json.dumps(points, allow_nan=False)
            items = validate_annual_price_curve_json(raw_json, label="Merchant curve")
            assert_complete_coverage(
                items,
                timeline["required_merchant_years"],
                code="MERCHANT_CURVE_INCOMPLETE_COVERAGE",
                label="Merchant price curve",
            )
            updates[MERCHANT_SNAPSHOT_KEY] = canonical_annual_curve_json(items, label="Merchant curve")

    else:  # target == "co2"
        if action == "inherit":
            deletes = (CO2_ENABLED_SNAPSHOT_KEY, CO2_SCALAR_SNAPSHOT_KEY, CO2_CURVE_SNAPSHOT_KEY)
        elif action == "clear":
            updates[CO2_ENABLED_SNAPSHOT_KEY] = "false"
            updates[CO2_SCALAR_SNAPSHOT_KEY] = "0.0"
            updates[CO2_CURVE_SNAPSHOT_KEY] = ""
        else:
            raw_enabled = body.get("co2_enabled")
            if not isinstance(raw_enabled, bool):
                raise ValueError("CO2_ENABLED_INVALID: 'co2_enabled' must be a boolean.")
            co2_mode = str(body.get("co2_mode") or "scalar").strip().lower()
            if co2_mode not in ("scalar", "annual_schedule"):
                raise ValueError("CO2_MODE_INVALID: 'co2_mode' must be flat or annual_schedule.")
            updates[CO2_ENABLED_SNAPSHOT_KEY] = "true" if raw_enabled else "false"
            if co2_mode == "scalar":
                scalar_val = validate_non_negative_scalar(
                    body.get("co2_scalar_eur_mwh"),
                    label="CO2 certificate price",
                )
                updates[CO2_SCALAR_SNAPSHOT_KEY] = repr(scalar_val)
                updates[CO2_CURVE_SNAPSHOT_KEY] = ""
            else:
                points = body.get("points")
                if not isinstance(points, list):
                    raise ValueError("CO2_POINTS_INVALID: 'points' must be an array of {year, price_eur_mwh}.")
                raw_json = json.dumps(points, allow_nan=False)
                items = validate_annual_price_curve_json(raw_json, label="CO2 certificate curve")
                assert_complete_coverage(
                    items,
                    timeline["all_operating_years"],
                    code="CO2_SCHEDULE_INCOMPLETE_COVERAGE",
                    label="CO2 certificate curve",
                )
                updates[CO2_CURVE_SNAPSHOT_KEY] = canonical_annual_curve_json(
                    items, label="CO2 certificate curve"
                )
                updates[CO2_SCALAR_SNAPSHOT_KEY] = ""

    if not is_base_case and scenario_row is not None:
        new_overrides = dict(scenario_overrides)
        for k in deletes:
            new_overrides.pop(k, None)
        for k, v in updates.items():
            if v == "":
                # Keep explicit clear on non-base scenario only when base has a value;
                # otherwise remove the override key to stay clean.
                if str(draft.get(k) or "").strip() != "":
                    new_overrides[k] = ""
                else:
                    new_overrides.pop(k, None)
            else:
                new_overrides[k] = v
        effective = resolve_scenario_snapshot(draft, new_overrides)
        ProjectInputSet.from_snapshot(effective).to_projectinputs()
        cur.execute(
            "UPDATE scenarios SET overrides_json=?, snapshot_json=?, updated_at=? WHERE scenario_id=? AND user_id=?",
            (_to_json(new_overrides), _to_json(effective), _now_utc().isoformat(), scenario_row["scenario_id"], owner),
        )
    else:
        new_draft = dict(draft)
        for k, v in updates.items():
            if v == "":
                new_draft.pop(k, None)
            else:
                new_draft[k] = v
        pis_new = ProjectInputSet.from_snapshot(new_draft)
        pis_new.to_projectinputs()
        draft = pis_new.to_snapshot()

    new_identity = assemble_transactional(
        draft_snapshot_json=_to_json(draft), project_id=project_id, user_id=owner, active_scenario_id=ws_row["active_scenario_id"],
        active_scenario_name=ws_row["active_scenario_name"], cursor=cur, workbook_version=WORKBOOK.version)
    cur.execute(
        "UPDATE workspace_states SET draft_snapshot_json=?, draft_content_hash=?, dirty=1, updated_at=? WHERE workspace_id=? AND user_id=?",
        (_to_json(draft), new_identity.composite_hash, _now_utc().isoformat(), ws_row["workspace_id"], owner),
    )
    return new_identity.composite_hash


@router.post("/model-react/revenue/curves")
async def react_revenue_curves_save(request: Request):
    from app.v2.react_workspace_router import _is_protected, _resolve_project
    from app.persistence.records import ProjectRecord
    from app.persistence.workspace_repository import get_workspace_state
    from app.ui.protected_reference_service import is_protected_reference
    from app.workbook.input_set import ProjectInputSet

    try:
        raw_bytes = await _read_bounded_body(request, MAX_CURVE_BYTES)
    except _PayloadTooLarge:
        return _json({
            "ok": False,
            "code": "PAYLOAD_TOO_LARGE",
            "message": f"Payload exceeds {MAX_CURVE_BYTES} bytes.",
        }, 413)
    try:
        body = json.loads(raw_bytes.decode("utf-8"), object_pairs_hook=_no_duplicate_keys)
    except _DuplicateJsonKey as exc:
        return _json({"ok": False, "code": "DUPLICATE_JSON_KEY", "message": str(exc)}, 400)
    except Exception:
        return _json({"ok": False, "code": "INVALID_JSON", "message": "Invalid JSON body."}, 400)
    if not isinstance(body, Mapping):
        return _json({"ok": False, "code": "INVALID_JSON", "message": "JSON object expected."}, 400)

    project = str(body.get("project") or "").strip()
    user, record, owner, failure = _resolve_project(request, project)
    if failure is not None:
        return failure
    assert record is not None and owner is not None

    if not validate_mutation_token(request, record.project_code, body.get("csrf_token"), "revenue-curves-save"):
        return _json({"ok": False, "code": "CSRF_INVALID", "message": "Invalid mutation CSRF token."}, 403)
    if _is_protected(record):
        return _json({
            "ok": False,
            "code": "PROTECTED_REFERENCE",
            "message": "Protected template project; create an editable copy before modifying.",
        }, 409)

    project_type = str(getattr(record, "project_type", "") or "").strip().lower()
    if project_type not in ADMITTED_TECHNOLOGIES:
        return _json({
            "ok": False,
            "code": "UNSUPPORTED_VERTICAL",
            "message": "Annual merchant and CO2 schedules apply to Solar and Wind projects only.",
        }, 422)

    workbook_version = str(body.get("workbook_version") or "").strip()
    if workbook_version != WORKBOOK.version:
        return _json({
            "ok": False,
            "code": "WORKBOOK_VERSION_MISMATCH",
            "reload": True,
            "message": "Workbook schema version changed; reload before saving.",
        }, 409)

    target = str(body.get("target") or "").strip().lower()
    action = str(body.get("action") or "save").strip().lower()
    if target not in ("merchant", "co2"):
        return _json({"ok": False, "code": "INVALID_TARGET", "message": "target must be 'merchant' or 'co2'."}, 422)
    if action not in ("save", "clear", "inherit"):
        return _json({"ok": False, "code": "INVALID_ACTION", "message": "action must be 'save', 'clear', or 'inherit'."}, 422)

    expected_hash = str(body.get("content_hash") or "").strip()
    expected_scenario_id = body.get("scenario_id")
    base_token = str(body.get("base_token") or "").strip() or None

    conn = get_connection()
    try:
        conn.execute("BEGIN EXCLUSIVE")
        cur = conn.cursor()

        cur.execute("SELECT * FROM projects WHERE project_id=? AND user_id=? AND archived=0", (record.project_id, owner))
        proj_row = cur.fetchone()
        if proj_row is None or is_protected_reference(ProjectRecord.from_row(proj_row)):
            raise _CurvesConflict("Project is unavailable or read-only; reload.", code="PROTECTED_OR_UNAVAILABLE")

        cur.execute("SELECT * FROM workspace_states WHERE user_id=? AND project_id=?", (owner, record.project_id))
        ws_row = cur.fetchone()
        if ws_row is None:
            raise _CurvesConflict("Workspace no longer exists; reload.", code="WORKSPACE_NOT_FOUND")

        active_scenario_id = ws_row["active_scenario_id"]
        if expected_scenario_id is not None and str(expected_scenario_id or "") != str(active_scenario_id or ""):
            raise _CurvesConflict(
                "Active scenario changed since this page loaded; reload before saving. Nothing was saved.",
                code="SCENARIO_CHANGED",
            )

        draft = json.loads(ws_row["draft_snapshot_json"] or "{}")
        identity_args = dict(
            project_id=record.project_id,
            user_id=owner,
            active_scenario_id=active_scenario_id,
            active_scenario_name=ws_row["active_scenario_name"],
            cursor=cur,
            workbook_version=WORKBOOK.version,
        )
        identity = assemble_transactional(draft_snapshot_json=_to_json(draft), **identity_args)
        if not expected_hash or identity.composite_hash != expected_hash:
            raise _CurvesConflict(
                "Working inputs or scenario selection changed; reload and review before saving. Nothing was saved.",
                code="STALE_CONTENT_HASH",
            )

        verify_in_tx(cur, owner=owner, project_id=record.project_id, base_token=base_token)
        new_hash = apply_in_tx(cur, owner=owner, project_id=record.project_id, document=body)
        conn.commit()
    except _CurvesConflict as exc:
        conn.rollback()
        return _json({"ok": False, "code": exc.code, "reload": exc.reload, "message": str(exc)}, 409)
    except (ValueError, TypeError) as exc:
        conn.rollback()
        msg = str(exc)
        code = msg.split(":", 1)[0].strip() if ":" in msg else "REVENUE_CURVES_INVALID"
        return _json({"ok": False, "code": code, "message": msg}, 422)
    except Exception:
        conn.rollback()
        return _json({
            "ok": False,
            "code": "REVENUE_CURVES_SAVE_FAILED",
            "message": "Could not save revenue schedule. Reload and verify saved values.",
        }, 500)
    finally:
        conn.close()

    ws_after = get_workspace_state(owner, record.project_id)
    pis_after = ProjectInputSet.from_snapshot(dict(ws_after.draft_snapshot or {})).with_composite_hash(new_hash)
    projection_after = build_revenue_curves_projection(pis_after, ws_after, record, owner)
    new_base_token = str(projection_after.get("base_token") or "")
    if not new_base_token:
        scope_after, state_after = stored_curves_scope_and_state(
            dict(ws_after.draft_snapshot or {}), None, active_scenario_id, True
        )
        new_base_token = curves_document_token(project_id=record.project_id, scope=scope_after, state=state_after)

    return _json({
        "ok": True,
        "content_hash": new_hash,
        "workbook_version": WORKBOOK.version,
        "base_token": new_base_token,
        "curves": projection_after,
        "save": _save_envelope(request, record.project_code, new_hash, new_base_token),
    })
