"""Authenticated, bounded, non-persisting native Storage setup validation."""
import re

from fastapi import APIRouter, Request
from fastapi.responses import JSONResponse
from pydantic import BaseModel, ConfigDict, Field, ValidationError
from starlette.concurrency import run_in_threadpool

from app.auth import resolve_request_session, validate_csrf_token
from app.services.bess_setup_preview import capability, preview
from app.workbook.financing_csrf import extract_bound_token, issue_token
from domain.bess.contracts import BessInputError

router = APIRouter()
PURPOSE = "on-bess-01-preview"
MAX_BYTES = 2_100_000


class PreviewBody(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)
    request_id: str = Field(pattern=r"^[0-9a-f]{32}$")
    csrf_token: str = Field(max_length=512)
    native_json: str = Field(max_length=2_001_000)
    edits: dict[str, str] = Field(default_factory=dict, max_length=9)


def _json(payload, status=200):
    return JSONResponse({"persisted": False, "financial_calculation_count": 0, **payload},
                        status_code=status, headers={"Cache-Control": "no-store"})


_CREATOR_CLOSED = {"scope": "STORAGE_DEDICATED_CREATOR", "technology_key": "storage", "public_release": "NOT_RELEASED",
                   "creator_available": False, "creator_path": None}


def storage_creator():
    """FINCO53K: server-authoritative, explicitly scoped Storage release/creator projection for the preview UI.

    Additive and separate from the preview-only ``create/save/run_supported`` booleans and ``release_state``,
    which keep describing THIS preview (always False / ACTIVATION_BLOCKED). The dedicated creator is reported
    available only when the literal activation switch is ``True``, exactly one registry row is LIVE + runnable,
    and the New project creator's own eligibility (``_creatable``) agrees. Anything else fails closed.
    """
    try:
        from app.product_capability import PRODUCT_CAPABILITIES, ProductStatus
        from app.v2.react_new_project import _creatable
        from app.workbook import bess_config

        rows = [c for c in PRODUCT_CAPABILITIES if c.product_area == "model" and c.key == "storage"]
        creatable, _reason = _creatable("storage")
        if (bess_config.ACTIVATION_ENABLED is True and len(rows) == 1 and rows[0].status == ProductStatus.LIVE
                and rows[0].runnable is True and creatable is True):
            return {**_CREATOR_CLOSED, "public_release": "LIMITED_RELEASE", "creator_available": True,
                    "creator_path": "#new-project/new"}
    except Exception:  # noqa: BLE001 - an unreadable capability is reported closed, never open
        pass
    return dict(_CREATOR_CLOSED)


def _capability():
    return {**capability(), "storage_creator": storage_creator()}


@router.get("/model-react/new-project/bess-options")
async def bess_options(request: Request):
    if resolve_request_session(request) is None:
        return _json({"ok": False, "code": "AUTH_REQUIRED"}, 401)
    import uuid
    request_id = uuid.uuid4().hex
    return _json({"ok": True, "capability": _capability(), "request_id": request_id,
                  "csrf_token": issue_token(request, request_id, purpose=PURPOSE)})


@router.post("/model-react/new-project/bess-preview")
async def bess_preview(request: Request):
    if resolve_request_session(request) is None:
        return _json({"ok": False, "code": "AUTH_REQUIRED"}, 401)
    origin = request.headers.get("origin")
    if ((origin and origin.rstrip("/") != str(request.base_url).rstrip("/"))
            or request.headers.get("sec-fetch-site") == "cross-site"):
        return _json({"ok": False, "code": "CSRF_INVALID"}, 403)
    if request.headers.get("content-type", "").split(";", 1)[0] != "application/json":
        return _json({"ok": False, "code": "BESS_JSON_REQUIRED"}, 415)
    data = bytearray()
    async for chunk in request.stream():
        data.extend(chunk)
        if len(data) > MAX_BYTES:
            return _json({"ok": False, "code": "BESS_REQUEST_TOO_LARGE"}, 413)
    try:
        body = PreviewBody.model_validate_json(bytes(data))
    except ValidationError:
        return _json({"ok": False, "code": "BESS_SETUP_BODY_INVALID"}, 422)
    if not validate_csrf_token(extract_bound_token(request, body.request_id, body.csrf_token, purpose=PURPOSE)):
        return _json({"ok": False, "code": "CSRF_INVALID"}, 403)
    cap = _capability()
    if not cap["preview_supported"]:
        return _json({"ok": False, "code": "BESS_PREVIEW_UNAVAILABLE", "capability": cap}, 409)
    try:
        result = await run_in_threadpool(preview, body.native_json, body.edits)
    except BessInputError as exc:
        # Native errors can include submitted keys. Do not reflect user document
        # fragments, source identities or unbounded parser details to the UI/log.
        code = str(exc).split(":", 1)[0]
        if not re.fullmatch(r"BESS_[A-Z_]+", code):
            code = "BESS_NATIVE_SCHEMA"
        messages = {
            "BESS_DURATION": "Duration cannot match usable MWh / discharge MW within the native schema's precision. Check these quantities; no value was rounded into acceptance.",
            "BESS_RTE": "Round-trip efficiency must equal charge efficiency times discharge efficiency. Enter fractions explicitly.",
            "BESS_CAPACITY": "Check usable versus installed energy and the explicit state-of-charge range.",
            "BESS_EFFICIENCY": "Charge efficiency, discharge efficiency and minimum state of health must be positive fractions.",
            "BESS_POLICY": "The native schema requires standalone grid BESS, EUR/MWh and its explicit UTC hourly and physical conventions.",
            "BESS_DISPATCH": "Supply the complete hourly timeline or exactly 24 fixed daily UTC dispatch rows.",
            "BESS_HORIZON": "The declared end must follow the start within the native hourly horizon.",
        }
        message = messages.get(code, "Native configuration validation failed. Check explicit units, battery relationships, dates and dispatch completeness.")
        if code == "BESS_NUMBER":
            from app.services.bess_setup_preview import EDIT_FIELDS
            label = next((label for name, label, _unit in EDIT_FIELDS if re.search(r"\b" + name + r"\b", str(exc))), "Numeric input")
            message = label + ": enter a finite numeric value in the stated unit and native range."
        return _json({"ok": False, "code": code,
                      "message": message}, 422)
    # Recheck availability after parsing; no preview grants financial admission.
    cap = _capability()
    if not cap["preview_supported"]:
        return _json({"ok": False, "code": "BESS_PREVIEW_UNAVAILABLE", "capability": cap}, 409)
    return _json({"ok": True, "preview": result, "capability": cap})
