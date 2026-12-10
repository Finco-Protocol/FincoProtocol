"""A3/A4 Model Reference API router — read-only GET endpoints + A4 preview POST.

HTTP status mapping:
  200  OK           — data returned
  400  Bad Request  — invalid preview request (A4 only)
  404  Not Found    — key not in canonical supported set (exact membership only)

Supported keys: generic_solar_reference, generic_wind_reference,
generic_data_center_reference, generic_ev_charging_reference.
Everything else (including storage, aliases, invalid format) → 404.

All route handlers are synchronous (def) so FastAPI dispatches to a threadpool.
"""
from __future__ import annotations

from fastapi import APIRouter
from fastapi.responses import JSONResponse

from app.api.v1 import model_preview as _preview
from app.api.v1 import model_reference as _ref
from app.api.v1 import model_run as _run
from app.api.v1.schemas import (
    API_VERSION,
    ApiErrorEnvelope,
    ModelReferenceEnvelope,
    ModelReferenceListEnvelope,
    ModelReferencePreviewEnvelope,
    ModelReferencePreviewRequest,
    ModelReferenceRunEnvelope,
    ModelReferenceRunRequest,
)
from app.product_capability import PRODUCT_CAPABILITIES, as_api_dict

router = APIRouter()


meta_router = APIRouter()
MODEL_REFERENCE_CAPABILITIES = (
    "model.references.list",
    "model.references.template",
    "model.references.capex",
    "model.references.opex",
    "model.references.preview",
    "model.references.run",
)


@meta_router.get("/meta", response_model=None)
def get_model_api_meta():
    """Version and capabilities for the financial modelling API."""
    return {"api_version": API_VERSION, "capabilities": list(MODEL_REFERENCE_CAPABILITIES)}


# ── GET /api/v1/capabilities ──────────────────────────────────────────────────

@router.get("/capabilities")
def get_capabilities():
    """Return the canonical product-capability registry.

    Read-only, deterministic, user-state-free.  Sourced directly from
    app.product_capability — the single source of truth for what FINCO
    supports today.
    """
    return {
        "api_version": API_VERSION,
        "state": "AVAILABLE",
        "data": {
            "capabilities": [as_api_dict(c) for c in PRODUCT_CAPABILITIES],
        },
    }


def _not_found(key: str) -> JSONResponse:
    return JSONResponse(
        status_code=404,
        content={
            "api_version": API_VERSION,
            "error": "MODEL_REFERENCE_NOT_FOUND",
            "detail": "No canonical model reference found for the requested key.",
        },
    )


def _preview_invalid(detail: str) -> JSONResponse:
    return JSONResponse(
        status_code=400,
        content={
            "api_version": API_VERSION,
            "error": "MODEL_PREVIEW_REQUEST_INVALID",
            "detail": detail,
        },
    )


def _run_invalid(detail: str) -> JSONResponse:
    return JSONResponse(
        status_code=400,
        content={
            "api_version": API_VERSION,
            "error": "MODEL_RUN_REQUEST_INVALID",
            "detail": detail,
        },
    )


def _run_unavailable(detail: str, error: str = "MODEL_RUN_ENGINE_UNAVAILABLE") -> JSONResponse:
    return JSONResponse(
        status_code=503,
        content={
            "api_version": API_VERSION,
            "error": error,
            "detail": detail,
        },
    )


# ── GET /api/v1/model/references ──────────────────────────────────────────────

@router.get(
    "/model/references",
    response_model=ModelReferenceListEnvelope,
)
def list_model_references():
    """List all canonical model references."""
    data = _ref.build_references_list_data()
    return ModelReferenceListEnvelope(state="AVAILABLE", data=data)


# ── GET /api/v1/model/references/{reference_key} ──────────────────────────────

@router.get(
    "/model/references/{reference_key}",
    response_model=ModelReferenceEnvelope,
    responses={404: {"model": ApiErrorEnvelope}},
)
def get_model_reference(reference_key: str):
    """Return full grouped reference detail for one canonical reference."""
    if not _ref.is_supported_key(reference_key):
        return _not_found(reference_key)
    pi = _ref.get_pi(reference_key)
    data = _ref.build_reference_detail_data(reference_key, pi)
    return ModelReferenceEnvelope(state="AVAILABLE", reference_key=reference_key, data=data)


# ── GET /api/v1/model/references/{reference_key}/capex ───────────────────────

@router.get(
    "/model/references/{reference_key}/capex",
    response_model=ModelReferenceEnvelope,
    responses={404: {"model": ApiErrorEnvelope}},
)
def get_model_reference_capex(reference_key: str):
    """Return canonical CAPEX items for one reference."""
    if not _ref.is_supported_key(reference_key):
        return _not_found(reference_key)
    pi = _ref.get_pi(reference_key)
    data = _ref.build_reference_capex_data(reference_key, pi)
    return ModelReferenceEnvelope(state="AVAILABLE", reference_key=reference_key, data=data)


# ── GET /api/v1/model/references/{reference_key}/opex ────────────────────────

@router.get(
    "/model/references/{reference_key}/opex",
    response_model=ModelReferenceEnvelope,
    responses={404: {"model": ApiErrorEnvelope}},
)
def get_model_reference_opex(reference_key: str):
    """Return canonical OPEX items for one reference."""
    if not _ref.is_supported_key(reference_key):
        return _not_found(reference_key)
    pi = _ref.get_pi(reference_key)
    data = _ref.build_reference_opex_data(reference_key, pi)
    return ModelReferenceEnvelope(state="AVAILABLE", reference_key=reference_key, data=data)


# ── POST /api/v1/model/references/{reference_key}/preview ────────────────────

@router.post(
    "/model/references/{reference_key}/preview",
    response_model=ModelReferencePreviewEnvelope,
    responses={
        400: {"model": ApiErrorEnvelope},
        404: {"model": ApiErrorEnvelope},
    },
)
def post_model_reference_preview(
    reference_key: str,
    body: ModelReferencePreviewRequest,
) -> JSONResponse | ModelReferencePreviewEnvelope:
    """Stateless capacity-scaling preview for one canonical reference.

    Returns scaled CAPEX/OPEX seed rows and preserved reference assumptions
    for the requested capacity_mw. No project is created. No model runs.
    """
    if not _ref.is_supported_key(reference_key):
        return _not_found(reference_key)
    extra = body.model_extra
    if extra:
        return _preview_invalid("Only capacity_mw is accepted.")
    capacity_mw, err = _preview.validate_capacity_mw(body.capacity_mw)
    if err:
        return _preview_invalid(err)
    data = _preview.build_preview_response_data(reference_key, capacity_mw)
    return ModelReferencePreviewEnvelope(
        state="AVAILABLE",
        reference_key=reference_key,
        data=data,
    )


# ── POST /api/v1/model/references/{reference_key}/run ────────────────────────

@router.post(
    "/model/references/{reference_key}/run",
    response_model=ModelReferenceRunEnvelope,
    responses={
        400: {"model": ApiErrorEnvelope},
        404: {"model": ApiErrorEnvelope},
        503: {"model": ApiErrorEnvelope},
    },
)
def post_model_reference_run(
    reference_key: str,
    body: ModelReferenceRunRequest,
) -> JSONResponse | ModelReferenceRunEnvelope:
    """Stateless production model run for one canonical reference at requested capacity.

    Executes exactly one canonical production financial calculation (clean G2C engine).
    Returns summary KPIs. Zero project creation. Zero DB writes. Zero persistence.
    """
    from app.services.production_financial_authority import (
        CleanNotReadyError,
        CleanProductionRunUnavailable,
        ProductionAuthorityResolutionError,
    )

    if not _ref.is_supported_key(reference_key):
        return _not_found(reference_key)
    extra = body.model_extra
    if extra:
        return _run_invalid("Only capacity_mw is accepted.")
    capacity_mw, err = _preview.validate_capacity_mw(body.capacity_mw)
    if err:
        return _run_invalid(err)

    from app.api.v1.run_limiter import acquire_run_slot, release_run_slot
    if not acquire_run_slot():
        return _run_unavailable(
            "Model run capacity currently exhausted. Retry shortly.",
            error="MODEL_RUN_CAPACITY_EXHAUSTED",
        )
    # P0-A: this is a plain ``def`` route (already off the event loop) but the run is still ~20 s of
    # CPU. Execute it in the shared bounded model executor so concurrency is one number for the
    # whole process. Worker failures come back as a picklable envelope (ModelWorkerError).
    from app.runtime.model_execution import (
        BUSY_CODE, BUSY_MESSAGE, ModelExecutionBusy, ModelExecutionFailed, ModelExecutionTimeout,
        ModelWorkerError, run_model_process_sync,
    )
    from app.runtime.native_activation import activated, native_result
    try:
        data = native_result(run_model_process_sync(activated(_run.build_run_response_data), reference_key, capacity_mw))
    except ModelExecutionBusy:
        return JSONResponse(
            status_code=429, headers={"Retry-After": "5"},
            content={"api_version": API_VERSION, "error": BUSY_CODE, "detail": BUSY_MESSAGE},
        )
    except (ModelExecutionTimeout, ModelExecutionFailed):
        return _run_unavailable("The calculation could not be completed. Retry shortly.")
    except ModelWorkerError as exc:
        detail = exc.detail or exc.message or "Model run unavailable."
        if exc.error_type == "CleanNotReadyError":
            return _run_unavailable(detail, error="MODEL_RUN_NOT_READY")
        if exc.error_type in ("CleanProductionRunUnavailable", "ProductionAuthorityResolutionError"):
            return _run_unavailable(detail)
        return _run_unavailable("The calculation could not be completed. Retry shortly.")
    except CleanNotReadyError as exc:
        return _run_unavailable(exc.detail, error="MODEL_RUN_NOT_READY")
    except (CleanProductionRunUnavailable, ProductionAuthorityResolutionError) as exc:
        return _run_unavailable(exc.detail)
    finally:
        release_run_slot()

    return ModelReferenceRunEnvelope(
        state="AVAILABLE",
        reference_key=reference_key,
        data=data,
    )
