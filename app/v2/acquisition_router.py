"""M6 underwriting workspace, release-closed financial outputs, committed-source only."""
from __future__ import annotations

from datetime import date
import math

from fastapi import APIRouter, Request
from fastapi.responses import HTMLResponse, JSONResponse, RedirectResponse

from app.model_v2.acquisition.economics import (
    ACTIVATION_ENABLED, STATUS, AcquisitionInputError, AcquisitionPolicyError,
    AcquisitionTerms, TRANSACTION, SHL_POLICY,
)
from app.model_v2.acquisition.evidence import (
    KEY, AcquisitionEvidenceError, validate as validate_evidence,
)
from app.persistence.acquisition_repository import (
    AcquisitionCaseConflict, make_document, read_case, list_cases, save_case,
)

router = APIRouter()


def _num(raw, name):
    # C1F-ERR-01: plain input validation, not a concurrency conflict.
    try:
        value = float(raw)
    except (TypeError, ValueError):
        raise AcquisitionInputError("CASE_" + name + "_INVALID") from None
    if not math.isfinite(value):
        raise AcquisitionInputError("CASE_" + name + "_NONFINITE")
    return value


def _terms(form):
    try:
        close = date.fromisoformat(str(form.get("closing_date") or ""))
        exit_raw = str(form.get("exit_date") or "").strip()
        exit_date = date.fromisoformat(exit_raw) if exit_raw else None
    except ValueError:
        raise AcquisitionInputError("CASE_DATE_INVALID") from None
    value = str(form.get("exit_proceeds_keur") or "").strip()
    terms = AcquisitionTerms(
        closing_date=close,
        purchase_price_keur=_num(form.get("purchase_price_keur"), "purchase_price"),
        transaction_costs_keur=_num(form.get("transaction_costs_keur"), "transaction_costs"),
        buyer_discount_rate=_num(form.get("buyer_discount_rate"), "buyer_discount_rate"),
        target_buyer_irr=_num(form.get("target_buyer_irr"), "target_buyer_irr"),
        bid_lower_bound_keur=_num(form.get("bid_lower_bound_keur"), "bid_lower"),
        bid_upper_bound_keur=_num(form.get("bid_upper_bound_keur"), "bid_upper"),
        closing_adjustment_keur=_num(form.get("closing_adjustment_keur"), "closing_adjustment"),
        exit_date=exit_date, exit_proceeds_keur=_num(value, "exit_proceeds") if value else None,
        ownership_fraction=1.0, transaction_type=TRANSACTION,
        shl_policy=SHL_POLICY, future_funding_policy="SOURCE_PROVEN_EQUITY_CALLS",
    )
    terms.check()
    return terms


_BRIDGE_NUMBERS = (
    "enterprise_value_keur", "senior_debt_keur", "unrestricted_cash_keur",
    "restricted_cash_keur", "shl_balance_keur", "debt_like_keur",
    "working_capital_adjustment_keur", "transaction_adjustment_keur",
)


def _bridge(form, terms):
    supplied = [str(form.get(k) or "").strip() for k in _BRIDGE_NUMBERS]
    if not any(supplied):
        return None
    if not all(supplied):
        raise AcquisitionInputError("CASE_BRIDGE_PARTIAL_UNAVAILABLE")
    values = {k: _num(form.get(k), k) for k in _BRIDGE_NUMBERS}
    return {"balance_date": terms.closing_date.isoformat(),
            "basis": "EXPLICIT_USER_UNDERWRITING", **values}


def _calendar_authority(entry) -> dict[str, str]:
    summary = getattr(entry, "runtime_summary", None) or {}
    version = str(summary.get("date_authority_version") or "").strip() or "LEGACY_CALENDAR/v0"
    mode = str(summary.get("calendar_mode") or "").strip() or (
        "DATED_CONTRACTUAL" if version in ("OD-TIME-01/v1", "OD-TIME-02/v1") else "LEGACY"
    )
    contract = str(summary.get("calendar_contract_version") or "").strip()
    return {
        "date_authority_version": version,
        "calendar_mode": mode,
        "calendar_contract_version": contract,
    }


def _record(request, project):
    from app.v2.router import _get_current_user
    from app.persistence.projects_repository import resolve_accessible_project
    user = _get_current_user(request)
    if not user:
        return None, None, None
    record, owner = resolve_accessible_project(user.user_id, project)
    return user, record, owner


def _history_entry(owner, record, history_id):
    from app.persistence.run_history_repository import get_run_history_entry
    entry = get_run_history_entry(owner, record.project_id, history_id)
    if entry is None:
        raise AcquisitionCaseConflict("CASE_SOURCE_RUN_UNAVAILABLE")
    return entry


def _run_evidence(entry, owner, project_id):
    raw = (entry.runtime_summary or {}).get(KEY)
    if raw is None:
        return None, "EVIDENCE_UNAVAILABLE"
    try:
        evidence = validate_evidence(
            raw, owner_id=owner, project_id=project_id,
            snapshot_id=entry.runtime_snapshot_id, composite_hash=entry.composite_hash,
            scenario_id=entry.last_runtime_scenario_id)
        return evidence, "AVAILABLE_SOURCE_FACTS"
    except (AcquisitionEvidenceError, KeyError, TypeError, ValueError) as exc:
        return None, str(exc)


def _review_gate(request):
    """Off by default; never available in staging/pilot/production or demo."""
    import os
    from app.auth import get_app_mode, resolve_admin_session
    return (get_app_mode() in ("development", "internal")
            and os.getenv("FINCO_M6_CANDIDATE_REVIEW") == "1"
            and resolve_admin_session(request) is not None)


@router.get("/valuation-acquisition", response_class=HTMLResponse)
async def acquisition_page(request: Request, project: str = "", history_id: str = "",
                           case_id: str = "", saved: str = ""):
    from app.model_v2.acquisition.csrf_binding import issue_token
    from app.persistence.run_history_repository import get_run_history
    from app.ui.protected_reference_service import is_protected_reference
    from main_web import templates

    user, record, owner = _record(request, project)
    if user is None:
        return RedirectResponse("/login", status_code=302)
    if record is None:
        return HTMLResponse("Project not found.", status_code=404)
    try:
        history = get_run_history(owner, record.project_id, limit=25)
        cases = list_cases(owner_id=owner, project_id=record.project_id)
        stored = read_case(owner_id=owner, project_id=record.project_id, case_id=case_id) if case_id else None
        if case_id and stored is None:
            return HTMLResponse("Acquisition case not found.", status_code=404)
        if stored:
            history_id = stored["document"]["source"]["history_id"]
        if not history_id and history:
            history_id = history[0].history_id
        selected = _history_entry(owner, record, history_id) if history_id else None
        evidence, evidence_status = (
            _run_evidence(selected, owner, record.project_id)
            if selected else (None, "EVIDENCE_UNAVAILABLE"))
        source_outdated = bool(stored and history
                               and history[0].history_id != history_id)
        if stored and selected:
            doc = stored["document"]["source"]
            if (selected.runtime_snapshot_id, selected.composite_hash,
                selected.last_runtime_scenario_id) != (
                doc["snapshot_id"], doc["composite_hash"], doc["scenario_id"]):
                evidence_status = "CASE_SOURCE_IDENTITY_MISMATCH"
                evidence = None
        # IMPORTANT: no call to evaluate() or enterprise_equity_bridge() on GET.
        # These remain release-closed, tested offline, and NOT model KPIs.
        from dataclasses import asdict
        defaults = asdict(AcquisitionTerms(
            closing_date=date.today(), purchase_price_keur=0.0,
            transaction_costs_keur=0.0, buyer_discount_rate=0.1,
            target_buyer_irr=0.1, bid_lower_bound_keur=0.0,
            bid_upper_bound_keur=100000.0))
        values = stored["document"]["terms"] if stored else defaults
        bridge = stored["document"]["closing_bridge"] if stored else None
        comparison = []
        for meta in cases:
            sibling = read_case(owner_id=owner, project_id=record.project_id,
                                case_id=meta["case_id"])
            if sibling is None:
                continue
            other = sibling["document"]
            same_basis = bool(stored
                and other["source"] == stored["document"]["source"]
                and other["terms"]["closing_date"] == values["closing_date"])
            comparison.append({
                "id": meta["case_id"], "revision": meta["revision"],
                "price": other["terms"]["purchase_price_keur"],
                "closing_date": other["terms"]["closing_date"],
                "status": ("COMPARABLE_SOURCE_AND_DATE" if same_basis else "NOT_COMPARABLE"),
            })
        return templates.TemplateResponse(request=request, name="v2/acquisition.html",
            context={
                "project_code": record.project_code,
                "project_name": record.project_name,
                "history": history, "history_id": history_id, "selected": selected,
                "source_calendar": _calendar_authority(selected) if selected else None,
                "cases": cases, "stored": stored, "values": values,
                "bridge": bridge, "bridge_keys": _BRIDGE_NUMBERS,
                "comparison": comparison,
                "source_outdated": source_outdated,
                "evidence_status": evidence_status,
                "evidence_rows": evidence["equity_periods"] if evidence else (),
                "project_rows": evidence["project_cashflows"] if evidence else (),
                "status": STATUS, "release_closed": not ACTIVATION_ENABLED,
                "review_allowed": _review_gate(request),
                "readonly": is_protected_reference(record),
                "csrf_token": issue_token(request, record.project_code), "saved": saved == "1",
            }, headers={"Cache-Control": "private, no-store"})
    except (AcquisitionCaseConflict, ValueError, TypeError) as exc:
        import html
        return HTMLResponse("UNAVAILABLE: " + html.escape(str(exc)), status_code=409,
                            headers={"Cache-Control": "private, no-store"})


@router.post("/valuation-acquisition/save")
async def acquisition_save(request: Request):
    from app.auth import validate_csrf_token
    from app.ui.protected_reference_service import is_protected_reference
    from app.v2.router import _get_current_user
    user = _get_current_user(request)
    if user is None:
        return JSONResponse({"error": "UNAUTHENTICATED"}, status_code=401)
    form = await request.form()
    from app.model_v2.acquisition.csrf_binding import extract_bound_token
    project = str(form.get("project") or "").strip()
    if not validate_csrf_token(extract_bound_token(request, project, form.get("csrf_token"))):
        return JSONResponse({"error": "M6_CSRF_INVALID"}, status_code=403)
    user, record, owner = _record(request, project)
    if record is None:
        return JSONResponse({"error": "PROJECT_NOT_FOUND"}, status_code=404)
    if is_protected_reference(record):
        return JSONResponse({"error": "PROTECTED_REFERENCE"}, status_code=409)
    try:
        history_id = str(form.get("history_id") or "")
        entry = _history_entry(owner, record, history_id)
        evidence, reason = _run_evidence(entry, owner, record.project_id)
        if evidence is None:
            raise AcquisitionCaseConflict(reason)
        existing_id = str(form.get("case_id") or "") or None
        # C1F-ERR-01 (C07): a non-integer expected_revision used to surface the
        # interpreter text "invalid literal for int() with base 10" inside a 409.
        raw_expected_revision = str(form.get("expected_revision") or "0").strip()
        try:
            expected_revision = int(raw_expected_revision)
        except ValueError:
            raise AcquisitionInputError("EXPECTED_REVISION_INVALID") from None
        if expected_revision < 0:
            raise AcquisitionInputError("EXPECTED_REVISION_INVALID")
        terms = _terms(form)
        from app.model_v2.acquisition.economics import validate_acquisition_dates_against_source
        validate_acquisition_dates_against_source(evidence, terms)
        document = make_document(entry, terms, closing_bridge=_bridge(form, terms))
        case_id, revision = save_case(
            owner_id=owner, project_id=record.project_id,
            document=document, case_id=existing_id,
            expected_revision=expected_revision)
        from urllib.parse import urlencode
        return RedirectResponse("/v2/valuation-acquisition?" + urlencode({
            "project": record.project_code, "case_id": case_id, "saved": "1"}),
            status_code=303)
    except AcquisitionCaseConflict as exc:
        # True concurrency/source-state conflict: 409 with the stable reason code.
        return JSONResponse({"error": str(exc), "status": STATUS}, status_code=409,
                            headers={"Cache-Control": "private, no-store"})
    except AcquisitionPolicyError as exc:
        # C1F-ERR-01: plain validation/policy refusal, stable code text, 422.
        return JSONResponse({"error": str(exc), "status": STATUS}, status_code=422,
                            headers={"Cache-Control": "private, no-store"})
    except AcquisitionInputError as exc:
        return JSONResponse({"error": str(exc), "status": STATUS}, status_code=422,
                            headers={"Cache-Control": "private, no-store"})
    except (ValueError, TypeError) as exc:
        # Joint-correction review (2026-11-19): every client-reachable input
        # path is now typed above, so a residual ValueError/TypeError is an
        # UNEXPECTED internal fault. It must not be presented as user
        # validation: controlled 500 with a safe external body and full
        # server-side exception telemetry. Nothing caller-supplied (project
        # code, form payload) is embedded in the log line.
        import logging
        logging.getLogger(__name__).exception(
            "ACQUISITION_SAVE_UNEXPECTED_ERROR type=%s", type(exc).__name__)
        return JSONResponse({"error": "INTERNAL_ERROR", "status": STATUS},
                            status_code=500,
                            headers={"Cache-Control": "private, no-store"})



@router.post("/valuation-acquisition/review-candidate")
async def acquisition_review_candidate(request: Request):
    """Explicit admin-only DEV review, never financial activation or persisted KPI."""
    if not _review_gate(request):
        return JSONResponse({"status": STATUS, "error": "REVIEW_BOUNDARY_CLOSED"},
                            status_code=403, headers={"Cache-Control": "private, no-store"})
    from app.auth import validate_csrf_token
    from app.model_v2.acquisition.economics import evaluate, enterprise_equity_bridge
    from app.persistence.acquisition_repository import _terms_from_doc
    form = await request.form()
    from app.model_v2.acquisition.csrf_binding import extract_bound_token
    project = str(form.get("project") or "").strip()
    if not validate_csrf_token(extract_bound_token(request, project, form.get("csrf_token"))):
        return JSONResponse({"error": "M6_REVIEW_CSRF_INVALID"}, status_code=403)
    record, owner = _record(request, project)[1:]
    if record is None:
        return JSONResponse({"error": "PROJECT_NOT_FOUND"}, status_code=404)
    try:
        stored = read_case(owner_id=owner, project_id=record.project_id,
                           case_id=str(form.get("case_id") or ""))
        if stored is None:
            raise AcquisitionCaseConflict("CASE_NOT_FOUND")
        doc = stored["document"]
        entry = _history_entry(owner, record, doc["source"]["history_id"])
        if (entry.runtime_snapshot_id, entry.composite_hash, entry.last_runtime_scenario_id) != (
            doc["source"]["snapshot_id"], doc["source"]["composite_hash"], doc["source"]["scenario_id"]):
            raise AcquisitionCaseConflict("CASE_RUN_REBIND_DENIED")
        source, state = _run_evidence(entry, owner, record.project_id)
        if source is None:
            raise AcquisitionCaseConflict(state)
        terms = _terms_from_doc(doc)
        candidate = evaluate(source, terms)
        bridge = doc["closing_bridge"]
        if bridge:
            bridge_out = enterprise_equity_bridge(**{k: v for k, v in bridge.items()
                                                     if k not in ("balance_date", "basis")})
            candidate["enterprise_equity_bridge"] = bridge_out
            candidate["bridge_vs_purchase_price_delta_keur"] = (
                bridge_out["equity_value_keur"] - terms.purchase_price_keur
            )
        else:
            candidate["enterprise_equity_bridge"] = {"status": "UNAVAILABLE"}
        return JSONResponse({
            "status": STATUS, "scope": "EXPLICIT_ADMIN_DEV_REVIEW_ONLY",
            "source_history_id": entry.history_id,
            "source_snapshot_id": entry.runtime_snapshot_id,
            "source_calendar": _calendar_authority(entry),
            "case_revision": stored["revision"],
            "candidate": candidate,
        }, headers={"Cache-Control": "private, no-store"})
    except AcquisitionCaseConflict as exc:
        return JSONResponse({"status": STATUS, "error": str(exc)},
                            status_code=409, headers={"Cache-Control": "private, no-store"})
    except (AcquisitionPolicyError, AcquisitionInputError, AcquisitionEvidenceError) as exc:
        return JSONResponse({"status": STATUS, "error": str(exc)},
                            status_code=422, headers={"Cache-Control": "private, no-store"})
    except (ValueError, TypeError, OverflowError) as exc:
        import logging
        logging.getLogger(__name__).exception(
            "ACQUISITION_REVIEW_UNEXPECTED_ERROR type=%s", type(exc).__name__)
        return JSONResponse({"status": STATUS, "error": "INTERNAL_ERROR"},
                            status_code=500, headers={"Cache-Control": "private, no-store"})
