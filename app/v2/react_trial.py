"""Unsaved changes, calculated before a Save and shown beside the last Run. Closed by default.

``POST /v2/model-react/trial`` takes the body of a Save. The changes go through the Save itself, with all of its checks, on a
transaction that is always taken back; the inputs are read from it as a Run would read them. Then the callable of a Run calculates
them. Nothing is stored: no value, version, Run, history entry or file. The calculation stops when the page no longer waits for it.

A battery project is not offered: its Run needs the user's own confirmation of the costs and the tax rate that are saved.
"""
from __future__ import annotations

import logging
from types import SimpleNamespace
from typing import Any

from fastapi import APIRouter, Depends, Request
from fastapi.responses import JSONResponse

from app.runtime.model_execution import stops_with_its_caller
from app.utils.workbook_flag import require_v2_active
from app.v2.grid_router import SaveAllBody, _json, _save_all_answer

router = APIRouter()
log = logging.getLogger(__name__)
URL = "/v2/model-react/trial"
CSRF_PURPOSE = "model-trial-v1"
_RUN_KEYS = {"solar": "Solar", "wind": "Wind", "data center": "Generic Data Center Reference", "data_center": "Generic Data Center Reference",
             "datacenter": "Generic Data Center Reference", "ev charging": "Generic EV Charging Hub Reference",
             "ev_charging": "Generic EV Charging Hub Reference"}


def available(record: Any) -> bool:
    from app.workbook import calculation_methods
    return calculation_methods.TRIAL_BEFORE_SAVE_ACTIVATION_ENABLED is True and _run_key(record) is not None


def _run_key(record: Any) -> str | None:
    return _RUN_KEYS.get(str(getattr(record, "project_type", None) or "").strip().lower())


class TrialRefusal(ValueError):
    def __init__(self, code: str, message: str) -> None:
        super().__init__(message)
        self.code, self.message = code, message


def _as_a_run_would_read(record: Any, owner: str, version: str) -> SimpleNamespace:
    """Called inside the transaction of the Save. The refusals a Run makes before it calculates are made here too."""
    from app.persistence.scenarios_repository import get_scenario
    from app.persistence.workspace_repository import get_workspace_state
    from app.services.agreed_loan_service import AgreedLoanRefusal, inputs_as_a_run
    from app.v2.router import _zero_senior_pre_run_refusal
    from app.workbook import solar_financing_draft
    from app.workbook.equity_shl_config import SNAPSHOT_KEY as OWNERS_KEY
    from app.workbook.service import WorkbookService

    ws = get_workspace_state(user_id=owner, project_id=record.project_id)
    pis = WorkbookService.build_draft_input_set_from_workspace(ws)
    snapshot = pis.to_snapshot() or {}
    if str(snapshot.get("currency") or "EUR").strip().upper() != "EUR":
        raise TrialRefusal("UNSUPPORTED_CURRENCY_EUR_ONLY", "Only projects in EUR can be calculated.")
    scenario = get_scenario(scenario_id=ws.active_scenario_id, user_id=owner) if ws.active_scenario_id else None
    if _run_key(record) == "Solar" and solar_financing_draft.stored_text(ws.draft_snapshot or {}) \
            and not solar_financing_draft.is_separate_named_case(record.project_id, scenario):
        raise TrialRefusal(solar_financing_draft.RUN_CODE, solar_financing_draft.RUN_MESSAGE)
    try:
        inputs = inputs_as_a_run(record, owner, pis, ws.active_scenario_id, ws.active_scenario_name, _run_key(record))
    except AgreedLoanRefusal as exc:
        raise TrialRefusal("TRIAL_INPUTS", exc.message) from exc
    except (ValueError, KeyError, TypeError) as exc:
        raise TrialRefusal("TRIAL_INPUTS", str(exc)) from exc
    zero = _zero_senior_pre_run_refusal(inputs, _run_key(record))
    if zero is not None:
        raise TrialRefusal(str(zero.get("error_code") or zero.get("code") or "ZERO_SENIOR"), zero["message"])
    overrides = {} if scenario is None or scenario.is_base_case else scenario.overrides or {}
    return SimpleNamespace(record=record, owner=owner, version=version, inputs=inputs, ws=ws,
                           scenario=ws.active_scenario_name or "Base Case",
                           owners_terms=overrides[OWNERS_KEY] if OWNERS_KEY in overrides else pis.snapshot_origin.get(OWNERS_KEY))


def _of_the_result(result: dict[str, Any]) -> SimpleNamespace:
    return SimpleNamespace(runtime_summary=result.get("kpis") or {}, debt_schedule=result.get("debt_schedule"),
                           sponsor_schedule=result.get("sponsor_schedule"), ran_at="")


def _of_the_last_run(ws: Any) -> SimpleNamespace | None:
    if not ws.last_runtime_snapshot_id or not ws.last_runtime_summary:
        return None
    return SimpleNamespace(runtime_summary=ws.last_runtime_summary, debt_schedule=ws.last_debt_schedule,
                           sponsor_schedule=ws.last_sponsor_schedule, ran_at=str(ws.last_runtime_at or ""))


def compare(last: Any, trial: Any, last_scenario: str, scenario: str) -> list[dict[str, Any]]:
    """One row for each figure of the Run comparison: last Run, trial, difference. The trial alone when the project was never run."""
    from app.v2.react_compare import build_kpi_rows
    entries = [trial] if last is None else [last, trial]
    names = [scenario] if last is None else [last_scenario, scenario]
    rows = build_kpi_rows(entries, [{"scenario": n} for n in names])
    return [{"key": r["key"], "label": r["label"], "unit": r["unit"], "last_raw": None if last is None else r["raw_values"][0],
             "last": "—" if last is None else r["values"][0], "trial_raw": r["raw_values"][-1], "trial": r["values"][-1],
             "difference": "—" if last is None else r["abs_deltas"][-1]} for r in rows]


@router.post("/model-react/trial")
@stops_with_its_caller
async def react_trial(body: SaveAllBody, request: Request, _: None = Depends(require_v2_active)):
    def refuse(code: str, message: str, status: int = 422) -> JSONResponse:
        return _json({"ok": False, "code": code, "message": message}, status)

    def read(record: Any, owner: str, version: str) -> SimpleNamespace:
        if not available(record):
            raise TrialRefusal("TRIAL_NOT_AVAILABLE", "A trial is not available for this project.")
        return _as_a_run_would_read(record, owner, version)

    from app.workbook import calculation_methods
    if calculation_methods.TRIAL_BEFORE_SAVE_ACTIVATION_ENABLED is not True:
        return refuse("TRIAL_NOT_AVAILABLE", "A trial is not available.", 404)
    refused: list[Exception] = []
    found = _save_all_answer(body, request, refused, purpose=CSRF_PURPOSE, trial=read)
    if refused and isinstance(refused[0], TrialRefusal):
        return refuse(refused[0].code, refused[0].message)
    if isinstance(found, JSONResponse):
        return found
    if not isinstance(found, SimpleNamespace):
        return refuse("TRIAL_ALREADY_SAVED", "These changes are saved already. Run the model.", 409)

    from app.api.project_runner import run_project
    from app.persistence.scenario_insight_reads import resolve_last_run_scenario
    from app.runtime.model_execution import BUSY_MESSAGE, ModelExecutionBusy, ModelExecutionFailed, ModelExecutionTimeout, run_model_process
    from app.runtime.native_activation import activated, native_result
    from app.v2.router import _engine_failure_message
    from app.workbook.equity_shl_config import funding_gap

    kind = str(found.record.project_type or "").strip().lower()
    try:
        result = native_result(await run_model_process(activated(run_project), _run_key(found.record), "Base", project_inputs_override=found.inputs))
    except ModelExecutionBusy:
        return JSONResponse({"ok": False, "code": "MODEL_BUSY", "message": BUSY_MESSAGE + " Nothing was changed."}, 429,
                            headers={"Retry-After": "5", "X-Finco-Model-Busy": "1", "Cache-Control": "no-store"})
    except (ModelExecutionTimeout, ModelExecutionFailed):
        return refuse("TRIAL_NOT_FINISHED", "The trial could not be completed. Nothing was changed. Try again.", 504)
    except Exception as exc:  # noqa: BLE001 - the same typed sentence a Run would show
        log.info("react_trial: refused by the calculation project=%s", found.record.project_code)
        return refuse("TRIAL_REFUSED", _engine_failure_message(exc, owner_terms=kind in ("solar", "wind")))
    gap = funding_gap(found.owners_terms, result)
    if gap is not None:
        return refuse(gap["code"], gap["message"].replace("The Run was not saved", "Nothing was saved"))
    last = _of_the_last_run(found.ws)
    last_scenario = resolve_last_run_scenario(found.owner, found.record.project_id, found.ws.last_runtime_scenario_id).label if last else ""
    return _json({
        "ok": True, "trial": True, "saved": False, "is_a_run": False, "version_if_saved": found.version, "scenario": found.scenario,
        "last_run": None if last is None else {"ran_at": last.ran_at, "scenario": last_scenario},
        "rows": compare(last, _of_the_result(result), last_scenario, found.scenario)})


__all__ = ["CSRF_PURPOSE", "URL", "available", "router"]
