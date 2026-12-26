"""FINCO58: Typed, CAS- and CSRF-protected Solar/Wind Equity & SHL endpoint.

Provides:
- ``GET  /model-react/financing/equity-shl?project=<code>``
- ``POST /model-react/financing/equity-shl``

Invariants:
- Authenticated owner/project access + protected-reference refusal.
- Solar/Wind only (Data Center / EV Charging / Storage are refused).
- Scoped operation-bound CSRF (``equity-shl-save``).
- Atomic ``BEGIN EXCLUSIVE`` transaction with composite-hash CAS, workbook
  version pin, scenario scope pin, and document ``base_token`` check.
- ``Save != Run``: saves only Base draft or active non-base scenario override
  and marks workspace dirty; never runs the model and never alters Run history.
"""
from __future__ import annotations

import json
import logging
from typing import Any, Mapping

from fastapi import APIRouter, Request
from fastapi.responses import JSONResponse

from app.persistence._helpers import _now_utc, _to_json
from app.persistence.db import get_connection
from app.workbook.equity_shl_config import (
    ADMITTED_TECHNOLOGIES,
    MAX_BYTES,
    SNAPSHOT_KEY,
    build_equity_shl_projection,
    canonical_json,
    equity_shl_document_token,
    stored_equity_shl_scope_and_state,
    validate_effective_financing_stack,
    verify_equity_shl_base_token,
)
from app.workbook.mutation_csrf import mutation_token, validate_mutation_token
from app.workbook.registry import WORKBOOK
from app.workbook.workbook_identity import assemble_transactional

router = APIRouter()


def _json(payload: dict[str, Any], status: int = 200) -> JSONResponse:
    return JSONResponse(payload, status_code=status, headers={"Cache-Control": "no-store"})


class _EquityShlConflict(ValueError):
    def __init__(self, message: str, *, code: str = "EQUITY_SHL_CONFLICT", reload: bool = True):
        super().__init__(message)
        self.code = code
        self.reload = reload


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


def _save_envelope(request: Request, project_code: str, content_hash: str, base_token: str) -> dict[str, Any]:
    return {
        "url": "/v2/model-react/financing/equity-shl",
        "method": "json",
        "csrf_token": mutation_token(request, project_code, "equity-shl-save"),
        "content_hash": content_hash,
        "workbook_version": WORKBOOK.version,
        "base_token": base_token,
        "max_bytes": MAX_BYTES,
    }


def _scope_rows_in_tx(cur: Any, *, owner: str, project_id: str) -> tuple[Any, dict[str, Any], Any, bool, dict[str, Any]]:
    """The workspace row, its draft, the active scenario row (or None), whether it is the Base case and its overrides."""
    cur.execute("SELECT * FROM workspace_states WHERE user_id=? AND project_id=?", (owner, project_id))
    ws_row = cur.fetchone()
    if ws_row is None:
        raise _EquityShlConflict("Workspace no longer exists; reload.", code="WORKSPACE_NOT_FOUND")
    draft = json.loads(ws_row["draft_snapshot_json"] or "{}")
    active_scenario_id = ws_row["active_scenario_id"]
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
            raise _EquityShlConflict("Active scenario is unavailable; reload.", code="SCENARIO_UNAVAILABLE")
        is_base_case = bool(scenario_row["is_base_case"])
        if not is_base_case:
            scenario_overrides = json.loads(scenario_row["overrides_json"] or "{}")
    return ws_row, draft, scenario_row, is_base_case, scenario_overrides


def verify_equity_shl_token_in_tx(cur: Any, *, owner: str, project_id: str, base_token: str | None) -> None:
    """Document CAS: the stored Equity & SHL document (in the active scope) must be the one the editor loaded.

    Runs on the caller's exclusive transaction BEFORE any mutation. Raises ``_EquityShlConflict`` (nothing written)."""
    ws_row, draft, _scenario_row, is_base_case, scenario_overrides = _scope_rows_in_tx(cur, owner=owner, project_id=project_id)
    scope, scope_state = stored_equity_shl_scope_and_state(
        draft,
        scenario_overrides if not is_base_case else None,
        ws_row["active_scenario_id"],
        is_base_case,
    )
    try:
        verify_equity_shl_base_token(
            expected_token=base_token,
            project_id=project_id,
            scope=scope,
            state=scope_state,
            require=True,
        )
    except ValueError as exc:
        msg_tok = str(exc)
        tok_code = msg_tok.split(":", 1)[0].strip() if ":" in msg_tok else "EQUITY_SHL_BASE_TOKEN_STALE"
        raise _EquityShlConflict(msg_tok, code=tok_code) from exc


_LOAN_NOT_COVERED = "DSRA_SIMULTANEOUS_EXCESS_RELEASE_AND_SHORTFALL_POLICY_UNRESOLVED"
_TOO_MUCH_MONEY = "EQUITY_SHL_EXCESS_FUNDING"
_OWNER_LOAN_TERMS = ("SHL_", "GENERIC_SHL_")


def _stack_answer(inputs: Any) -> tuple[Exception | None, bool]:
    """Why these inputs cannot be funded (None when they can), and whether it is shown that the owners' money is not too much.

    A loan that the income does not cover stops the calculation before it says anything about the owners' money. The money is then
    compared with the costs without the loan reserve, and without the loan. Those say only whether it is too much."""
    from dataclasses import replace

    from financial_engine.senior_debt.models import SeniorDebtNonConvergenceError

    def attempt(**terms: Any) -> Exception | None:
        try:
            validate_effective_financing_stack(replace(inputs, financing=replace(inputs.financing, **terms)) if terms else inputs)
        except (ValueError, SeniorDebtNonConvergenceError) as exc:
            return exc
        return None

    first = attempt()
    if not _loan_stopped(first):
        return first, _fits(first)
    second = attempt(dsra_months=0)
    if _loan_stopped(second):
        second = attempt(dsra_months=0, gearing_ratio=0.0)
    return (second, False) if _too_much(second) else (first, _fits(second))


def _loan_stopped(error: Exception | None) -> bool:
    return error is not None and (not isinstance(error, ValueError) or str(error).startswith(_LOAN_NOT_COVERED))


def _fits(error: Exception | None) -> bool:
    """No error, or one that comes only after the money was found not to exceed the costs: the terms of the owners' loan, or a gap."""
    return error is None or str(error).startswith((*_OWNER_LOAN_TERMS, "PR9_CONSTRUCTION_FUNDING_SHORTFALL"))


def _too_much(error: Exception | None) -> bool:
    return str(error or "").startswith(_TOO_MUCH_MONEY)


def _check_stack(cur: Any, inputs: Any, snapshot: Mapping[str, Any], *, project_id: str, overrides: Mapping[str, Any] | None) -> None:
    """The owners' money of these inputs. Raises ValueError.

    The money is compared with the total in the snapshot. That total does not follow the cost lines, so money that is more than the total
    is refused only when the lines with their saved payment months and costs by year, read on the caller's transaction as a Run does, do
    not show that it fits.
    This is not a promise that a Run succeeds. Saved and left to the Run, which says why it stops: a loan that the income does not
    cover, and anything that fits the total but not the cost lines, which can be lower."""
    from dataclasses import replace

    refused, _ = _stack_answer(inputs)
    if refused is None or _loan_stopped(refused):
        return
    from app.workbook import no_senior
    owner_loan_alone = no_senior.used(inputs) and str(refused).startswith(_OWNER_LOAN_TERMS)      # it pays by the cost lines, as the Run does
    if _too_much(refused) or owner_loan_alone:
        from types import SimpleNamespace

        from app.capex_profiles.runtime import apply_snapshot_profiles
        from app.opex_annual_exceptions import apply_annual_exceptions_to_opex, effective_raw
        from app.persistence.db import _LIFECYCLE_TRANSACTION
        from app.services.capex_sub_lines_integration import apply_user_sub_lines_replacing_base
        from app.services.opex_sub_lines_integration import apply_user_sub_lines_to_opex

        token = _LIFECYCLE_TRANSACTION.set(cur.connection)
        try:
            folded = replace(
                inputs, capex=apply_user_sub_lines_replacing_base(inputs.capex, project_id=project_id, scenario_overrides=overrides),
                opex=apply_user_sub_lines_to_opex(inputs.opex, project_id=project_id, scenario_overrides=overrides))
            by_year = effective_raw(dict(snapshot), None if overrides is None else SimpleNamespace(is_base_case=False, overrides=overrides))
            folded = replace(folded, opex=apply_annual_exceptions_to_opex(folded.opex, by_year, horizon_years=folded.info.horizon_years))
            by_lines, fits = _stack_answer(apply_snapshot_profiles(folded, snapshot, project_id=project_id, scenario_overrides=overrides))
        except ValueError as unread:
            by_lines, fits = unread, False
        finally:
            _LIFECYCLE_TRANSACTION.reset(token)
        if fits and str(by_lines or "").startswith(_OWNER_LOAN_TERMS):
            raise by_lines                            # the money fits the lines; the terms of the owners' loan do not
        if fits:
            return
    raise refused


def check_equity_stack_in_tx(cur: Any, *, owner: str, project_id: str) -> None:
    """The financing stack of the open case, as it now stands on the caller's transaction. Raises ValueError."""
    from app.persistence.scenarios_repository import resolve_scenario_snapshot
    from app.workbook.input_set import ProjectInputSet

    _ws_row, draft, scenario_row, is_base_case, overrides = _scope_rows_in_tx(cur, owner=owner, project_id=project_id)
    own = None if is_base_case or scenario_row is None else overrides
    effective = draft if own is None else resolve_scenario_snapshot(draft, own)
    _check_stack(cur, ProjectInputSet.from_snapshot(effective).to_projectinputs(), effective, project_id=project_id, overrides=own)


def check_scenario_stack_in_tx(cur: Any, *, owner: str, project_id: str, scenario_id: str) -> None:
    """The same check for one named scenario, open or not, as it now stands on the caller's transaction. Raises ValueError."""
    from app.persistence.scenarios_repository import resolve_scenario_snapshot
    from app.workbook.input_set import ProjectInputSet

    draft = _scope_rows_in_tx(cur, owner=owner, project_id=project_id)[1]
    row = cur.execute("SELECT overrides_json FROM scenarios WHERE scenario_id=? AND user_id=? AND project_id=? AND archived=0 AND is_base_case=0",
                      (scenario_id, owner, project_id)).fetchone()
    if row is None:
        raise _EquityShlConflict("The scenario is unavailable; reload.", code="SCENARIO_UNAVAILABLE")
    own = json.loads(row["overrides_json"] or "{}")
    effective = resolve_scenario_snapshot(draft, own)
    _check_stack(cur, ProjectInputSet.from_snapshot(effective).to_projectinputs(), effective, project_id=project_id, overrides=own)


def apply_equity_shl_in_tx(cur: Any, *, owner: str, project_id: str, action: str, config: Any, check_stack: bool = True) -> dict[str, Any]:
    """The ONE Equity & SHL document writer body, on the caller's exclusive transaction (no CAS, no commit, no identity).

    Used by the standalone endpoint and by the atomic Save All. Writes the Base draft (returned) or the active non-base
    scenario override; validates the effective financing stack of the resulting scope. Raises ValueError / _EquityShlConflict.
    ``check_stack=False``: more is written on this transaction; the caller ends with ``check_equity_stack_in_tx``."""
    from app.persistence.scenarios_repository import resolve_scenario_snapshot
    from app.workbook.input_set import ProjectInputSet

    if action not in ("save", "clear", "inherit"):
        raise ValueError("INVALID_ACTION: action must be 'save', 'clear', or 'inherit'.")
    _ws_row, draft, scenario_row, is_base_case, scenario_overrides = _scope_rows_in_tx(cur, owner=owner, project_id=project_id)
    if action == "inherit" and is_base_case:
        raise ValueError("BASE_CANNOT_INHERIT: Base Case cannot inherit from another scenario.")

    if action == "save":
        if not isinstance(config, Mapping):
            raise ValueError("EQUITY_SHL_CONFIG_REQUIRED: 'config' object is required.")
        canonical_val = canonical_json(json.dumps(config, allow_nan=False))
    else:
        canonical_val = ""

    if not is_base_case and scenario_row is not None:
        new_overrides = dict(scenario_overrides)
        if action == "inherit":
            new_overrides.pop(SNAPSHOT_KEY, None)
        elif canonical_val == "":
            if str(draft.get(SNAPSHOT_KEY) or "").strip() != "":
                new_overrides[SNAPSHOT_KEY] = ""
            else:
                new_overrides.pop(SNAPSHOT_KEY, None)
        else:
            new_overrides[SNAPSHOT_KEY] = canonical_val
        effective = resolve_scenario_snapshot(draft, new_overrides)
        pi_eff = ProjectInputSet.from_snapshot(effective).to_projectinputs()
        if check_stack:
            _check_stack(cur, pi_eff, effective, project_id=project_id, overrides=new_overrides)
        cur.execute(
            "UPDATE scenarios SET overrides_json=?, snapshot_json=?, updated_at=? WHERE scenario_id=? AND user_id=?",
            (_to_json(new_overrides), _to_json(effective), _now_utc().isoformat(), scenario_row["scenario_id"], owner),
        )
        return draft
    new_draft = dict(draft)
    if canonical_val == "":
        new_draft.pop(SNAPSHOT_KEY, None)
    else:
        new_draft[SNAPSHOT_KEY] = canonical_val
    pis_new = ProjectInputSet.from_snapshot(new_draft)
    pi_eff = pis_new.to_projectinputs()
    if check_stack:
        _check_stack(cur, pi_eff, new_draft, project_id=project_id, overrides=None)
    draft = pis_new.to_snapshot()
    cur.execute("UPDATE workspace_states SET draft_snapshot_json=?, updated_at=? WHERE user_id=? AND project_id=?",
                (_to_json(draft), _now_utc().isoformat(), owner, project_id))
    return draft


def money_near_the_cost_lines(*, owner: str, project_id: str) -> str | None:
    """A note for saved terms that Save accepts and a Run may refuse: the project total is above its cost lines, and the owners' fixed money with
    the largest loan share allowed (the loan itself may be smaller) is more than those lines. Arithmetic on saved values, no calculation. ``None`` when there is nothing to say or it cannot be told."""
    from app.persistence.scenarios_repository import resolve_scenario_snapshot
    from app.services.capex_sub_lines_integration import apply_user_sub_lines_replacing_base
    from app.workbook.input_set import ProjectInputSet
    from app.workbook.multisenior_config import SNAPSHOT_KEY as LOANS_KEY

    try:
        connection = get_connection()
        try:
            _ws, draft, scenario_row, is_base_case, overrides = _scope_rows_in_tx(connection.cursor(), owner=owner, project_id=project_id)
        finally:
            connection.close()
        own = None if is_base_case or scenario_row is None else overrides
        effective = draft if own is None else resolve_scenario_snapshot(draft, own)
        if not str(effective.get(SNAPSHOT_KEY) or "").strip() or str(effective.get(LOANS_KEY) or "").strip():
            return None                                                                      # nothing entered, or several loans with amounts of their own
        terms = json.loads(effective[SNAPSHOT_KEY])
        money = sum(float(terms.get(key) or 0) for key in ("share_capital_keur", "share_premium_keur", "other_equity_before_shl_keur"))
        inputs = ProjectInputSet.from_snapshot(effective).to_projectinputs()
        total = inputs.capex.total_capex_before_idc
        lines = apply_user_sub_lines_replacing_base(inputs.capex, project_id=project_id, scenario_overrides=own).total_capex_before_idc
        if total - lines <= 1 or money <= (1 - float(inputs.financing.gearing_ratio)) * lines:
            return None
        return (f"The project total ({total:,.0f} k€) is higher than its cost lines ({lines:,.0f} k€). A run uses the lines, so the fixed capital "
                "entered here can be more than it needs. If a run stops for that reason, complete the cost lines on Costs or lower the capital.")
    except Exception:  # noqa: BLE001 - a note never keeps the page from opening
        logging.getLogger("finco.equity_shl").warning("note on cost lines unavailable project=%s", project_id, exc_info=True)
        return None


@router.get("/model-react/financing/equity-shl")
async def react_equity_shl_get(request: Request, project: str = ""):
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
        projection = build_equity_shl_projection(pis, ws, record, owner)
    except Exception:  # noqa: BLE001 - fail closed
        return _json({
            "ok": False,
            "code": "EQUITY_SHL_PROJECTION_UNAVAILABLE",
            "message": "Equity & SHL configuration could not be projected. Reload to refresh.",
        }, 503)
    if projection.get("applicable") and not projection.get("parse_error"):
        projection["run_note"] = money_near_the_cost_lines(owner=owner, project_id=record.project_id)

    return _json({
        "ok": True,
        "project": {
            "code": record.project_code,
            "name": getattr(record, "project_name", None) or record.project_code,
            "project_type": getattr(record, "project_type", None) or "",
            "protected_reference": bool(projection.get("protected_reference")),
        },
        "equity_shl": projection,
        "save": _save_envelope(
            request,
            record.project_code,
            tokens["content_hash"],
            str(projection.get("base_token") or ""),
        ),
    })


@router.post("/model-react/financing/equity-shl")
async def react_equity_shl_save(request: Request):
    from app.persistence.records import ProjectRecord
    from app.persistence.workspace_repository import get_workspace_state
    from app.ui.protected_reference_service import is_protected_reference
    from app.v2.react_workspace_router import _is_protected, _resolve_project
    from app.workbook.input_set import ProjectInputSet

    try:
        raw_bytes = await _read_bounded_body(request, MAX_BYTES)
    except _PayloadTooLarge:
        return _json({
            "ok": False,
            "code": "PAYLOAD_TOO_LARGE",
            "message": f"Payload exceeds {MAX_BYTES} bytes.",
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

    if not validate_mutation_token(request, record.project_code, body.get("csrf_token"), "equity-shl-save"):
        return _json({"ok": False, "code": "CSRF_INVALID", "message": "Invalid mutation CSRF token."}, 403)
    if _is_protected(record):
        return _json({
            "ok": False,
            "code": "PROTECTED_REFERENCE",
            "message": "Protected template project; create an editable copy before modifying.",
        }, 403)

    project_type = str(getattr(record, "project_type", "") or "").strip().lower()
    if project_type not in ADMITTED_TECHNOLOGIES:
        return _json({
            "ok": False,
            "code": "UNSUPPORTED_VERTICAL",
            "message": "Editable Equity & SHL terms apply to Solar and Wind projects only.",
        }, 422)

    workbook_version = str(body.get("workbook_version") or "").strip()
    if workbook_version != WORKBOOK.version:
        return _json({
            "ok": False,
            "code": "WORKBOOK_VERSION_MISMATCH",
            "reload": True,
            "message": "Workbook schema version changed; reload before saving.",
        }, 409)

    action = str(body.get("action") or "save").strip().lower()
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
            raise _EquityShlConflict("Project is unavailable or read-only; reload.", code="PROTECTED_OR_UNAVAILABLE")

        cur.execute("SELECT * FROM workspace_states WHERE user_id=? AND project_id=?", (owner, record.project_id))
        ws_row = cur.fetchone()
        if ws_row is None:
            raise _EquityShlConflict("Workspace no longer exists; reload.", code="WORKSPACE_NOT_FOUND")

        active_scenario_id = ws_row["active_scenario_id"]
        if expected_scenario_id is not None and str(expected_scenario_id or "") != str(active_scenario_id or ""):
            raise _EquityShlConflict(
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
            raise _EquityShlConflict(
                "Working inputs or scenario selection changed; reload and review before saving. Nothing was saved.",
                code="STALE_CONTENT_HASH",
            )

        verify_equity_shl_token_in_tx(cur, owner=owner, project_id=record.project_id, base_token=base_token)
        draft = apply_equity_shl_in_tx(cur, owner=owner, project_id=record.project_id, action=action, config=body.get("config"))

        new_identity = assemble_transactional(draft_snapshot_json=_to_json(draft), **identity_args)
        cur.execute(
            "UPDATE workspace_states SET draft_snapshot_json=?, draft_content_hash=?, dirty=1, updated_at=? WHERE workspace_id=? AND user_id=?",
            (_to_json(draft), new_identity.composite_hash, _now_utc().isoformat(), ws_row["workspace_id"], owner),
        )
        conn.commit()
    except _EquityShlConflict as exc:
        conn.rollback()
        return _json({"ok": False, "code": exc.code, "reload": exc.reload, "message": str(exc)}, 409)
    except (ValueError, TypeError) as exc:
        conn.rollback()
        msg = str(exc)
        code = msg.split(":", 1)[0].strip() if ":" in msg else "EQUITY_SHL_INVALID"
        return _json({"ok": False, "code": code, "message": msg}, 422)
    except Exception:
        conn.rollback()
        return _json({
            "ok": False,
            "code": "EQUITY_SHL_SAVE_FAILED",
            "message": "Could not save Equity & SHL terms. Reload and verify saved values.",
        }, 500)
    finally:
        conn.close()

    ws_after = get_workspace_state(owner, record.project_id)
    pis_after = ProjectInputSet.from_snapshot(dict(ws_after.draft_snapshot or {})).with_composite_hash(new_identity.composite_hash)
    projection_after = build_equity_shl_projection(pis_after, ws_after, record, owner)
    new_base_token = str(projection_after.get("base_token") or "")
    if not new_base_token:
        scope_after, state_after = stored_equity_shl_scope_and_state(
            dict(ws_after.draft_snapshot or {}), None, active_scenario_id, True
        )
        new_base_token = equity_shl_document_token(project_id=record.project_id, scope=scope_after, state=state_after)

    return _json({
        "ok": True,
        "content_hash": new_identity.composite_hash,
        "workbook_version": WORKBOOK.version,
        "base_token": new_base_token,
        "equity_shl": projection_after,
        "save": _save_envelope(request, record.project_code, new_identity.composite_hash, new_base_token),
    })
