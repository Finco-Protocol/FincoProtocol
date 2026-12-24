"""Analysis: the loan of one saved Run under other prices or operating cost. Reads only; closed by default.

* ``GET /model-react/analysis/agreed-loan/runs``   — the saved Runs to choose from, the changes offered and the assumptions.
* ``GET /model-react/analysis/agreed-loan``        — one Run, one kind of change, up to five sizes of it, in ONE admitted execution.
* ``GET /model-react/analysis/agreed-loan/export`` — the same request as an Excel file; it carries the same result digest.

While ``AGREED_LOAN_STRESS_ACTIVATION_ENABLED`` is ``False`` every address answers 404 and no calculation is started.
"""
from __future__ import annotations

import logging
from typing import Any

from fastapi import APIRouter, Request
from fastapi.responses import JSONResponse, Response

from app.runtime.model_execution import stops_with_its_caller

router = APIRouter()
log = logging.getLogger(__name__)
RUN_LIMIT = 25

ASSUMPTIONS = (
    "The loan amount, dates, principal, interest and last payment date are those of the chosen Run. Nothing is worked out again for the bank.",
    "Money pays operation and tax first, then what is due now (interest, then principal), then late amounts. Loans of the same rank share in proportion.",
    "The reserve pays only the bank. It is not released to the owners while the bank is owed anything.",
    "Late amounts carry no interest and no penalty. This is an assumption of this analysis, not a term of the loan.",
    "The owners do not add money. They receive nothing while something is owed, the reserve is short or cover is below the payout limit.",
    "A shareholder loan that is short on its repayment date is repaid from later cash before anything is paid to equity, without interest after that date.",
    "Loan interest is deducted from tax in the period in which it is due, also when it is paid late or not at all.",
    "Cover (DSCR) is the cash of the period divided by what is due in it, whether or not it was paid.",
    "Loan life cover (LLCR) uses the discount rate and method of the Run, from the first loan period to the last payment date.",
    "Income statement and balance sheet are not shown for a changed case: how late amounts are booked is not agreed.",
)


def _scope(request: Request, project: str):
    from app.v2.react_analysis import _fail, _scope as analysis_scope
    from app.workbook.calculation_methods import agreed_loan_stress_available

    record, owner, vertical, refused = analysis_scope(request, project)
    if refused is not None:
        return None, None, None, refused
    if not agreed_loan_stress_available(record.project_type):
        return None, None, None, _fail(404, "AGREED_LOAN_NOT_AVAILABLE", "This analysis is not available.")
    return record, owner, vertical, None


@router.get("/model-react/analysis/agreed-loan/runs")
async def react_agreed_loan_runs(request: Request, project: str):
    record, owner, _vertical, refused = _scope(request, project)
    if refused is not None:
        return refused
    from app.persistence.run_history_repository import RunHistoryError, get_run_history
    from app.persistence.workspace_repository import get_workspace_state
    from app.services.agreed_loan_service import DRIVERS, MAX_CASES, MAX_CHANGE_PCT, has_loan_record, inputs_are_kept
    from app.v2.react_analysis import _fail, _json

    try:
        entries = get_run_history(owner, record.project_id, limit=RUN_LIMIT)
        ws = get_workspace_state(user_id=owner, project_id=record.project_id)
    except RunHistoryError:
        return _fail(422, "RUN_HISTORY_UNAVAILABLE", "The saved Runs of this project cannot be read.")
    return _json({
        "ok": True,
        "runs": [{"history_id": e.history_id, "ran_at": e.ran_at, "scenario": e.active_scenario_name or "Base Case",
                  "usable": ws is not None and has_loan_record(e) and inputs_are_kept(ws, owner, e)} for e in entries],
        "drivers": [{"key": k, "label": d["label"], "default_levels": list(d["levels"])} for k, d in DRIVERS.items()],
        "limits": {"max_cases": MAX_CASES, "max_change_pct": MAX_CHANGE_PCT}, "assumptions": list(ASSUMPTIONS),
    })


async def _calculate(request: Request, project: str, run: str, driver: str, levels: str):
    """(record, payload) or (None, ready refusal)."""
    record, owner, vertical, refused = _scope(request, project)
    if refused is not None:
        return None, refused
    from app.persistence.workspace_repository import get_workspace_state
    from app.runtime.model_execution import BUSY_MESSAGE, ModelExecutionBusy, ModelExecutionTimeout, run_model_process
    from app.runtime.native_activation import activated, native_result
    from app.services import agreed_loan_service as service
    from app.services.sensitivity_matrix import RUNTIME_KEYS
    from app.v2.react_analysis import _fail, _json

    try:
        sizes = service.parse_levels(levels, driver)
        ws = get_workspace_state(user_id=owner, project_id=record.project_id)
        if ws is None:
            return None, _fail(404, "MATRIX_WORKSPACE_NOT_FOUND", "Workspace not found.")
        saved = service.load_saved_run(record=record, owner=owner, ws=ws, history_id=run)
    except service.AgreedLoanRefusal as exc:
        return None, _fail(404 if exc.code == "AGREED_LOAN_RUN_NOT_FOUND" else 422, exc.code, exc.message)
    try:
        result = native_result(await run_model_process(
            activated(service.run_agreed_loan_cases), RUNTIME_KEYS[vertical], saved.inputs, saved.evidence, saved.facilities, driver, sizes))
    except ModelExecutionBusy:
        return None, _json({"ok": False, "code": "MODEL_BUSY", "message": BUSY_MESSAGE + " Nothing was changed."}, 429,
                           {"Retry-After": "5", "X-Finco-Model-Busy": "1"})
    except ModelExecutionTimeout:
        return None, _fail(504, "CALCULATION_TIMEOUT", "The calculation took too long and was stopped.")
    except Exception:  # noqa: BLE001
        log.exception("react_agreed_loan: executor failure project=%s", record.project_code)
        return None, _fail(500, "AGREED_LOAN_FAILED", "The analysis could not be completed.")
    if "refused" in result:
        return None, _fail(422, result["refused"]["code"], result["refused"]["message"])
    payload = service.build_payload(saved, driver, sizes, result)
    payload["assumptions"] = list(ASSUMPTIONS)
    return record, payload


@router.get("/model-react/analysis/agreed-loan")
@stops_with_its_caller
async def react_agreed_loan(request: Request, project: str, run: str = "", driver: str = "price", levels: str = ""):
    from app.v2.react_analysis import _json

    record, out = await _calculate(request, project, run, driver, levels)
    if isinstance(out, JSONResponse):
        return out
    from app.export.agreed_loan_workbook import screen_view
    return _json({"ok": True, **out, "view": screen_view(out)})


@router.get("/model-react/analysis/agreed-loan/export")
@stops_with_its_caller
async def react_agreed_loan_export(request: Request, project: str, run: str = "", driver: str = "price", levels: str = ""):
    record, out = await _calculate(request, project, run, driver, levels)
    if isinstance(out, JSONResponse):
        return out
    from app.export.agreed_loan_workbook import build_agreed_loan_workbook
    from app.export.filename import model_results_filename

    name: Any = model_results_filename(record.project_name, "agreed-loan", out["run"]["snapshot_id"])
    return Response(build_agreed_loan_workbook(record.project_name, out),
                    media_type="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
                    headers={"Content-Disposition": f'attachment; filename="{name}"', "Cache-Control": "no-store",
                             "X-Finco-Result-Digest": out["result_digest"]})
