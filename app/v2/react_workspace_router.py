"""UX-02 React Core Integration — authorized JSON projections for the integrated React workbook.

Presentation-only read surface over the EXISTING canonical authorities.  It adds NO
economic or persistence authority:

* ``GET /model-react/library``    — the user's own workspace projects plus the public
  reference models, via the SAME repository reads the legacy Library page uses
  (``list_workspace_projects_paged`` / ``get_reference_projects``).  Working-copy
  creation stays on the existing ``POST /library/clone/{id}``; nothing is cloned here.
* ``GET /model-react/workspace``  — one coherent shell snapshot per project: identity,
  composite workbook identity, scenario, freshness, persisted Last Run identity,
  Run Integrity and the four independent status dimensions (SC-03).
* ``GET /model-react/statements`` — the SIX statement destinations (P&L, Balance Sheet,
  Cash Flow, CFADS, Debt, Sponsor Returns) adapted from the canonical statement
  presentation services into the harvested React ``StatementWorkbookSnapshot`` shape.
  Every cell arrives as a server-formatted display string; unavailable values stay
  ``null``-backed "—" and are never substituted with zeros or demo data.
* ``GET /model-react/inputs``     — the canonical Hybrid Inputs grid projection
  (``app.v2.router._build_input_grid_ctx`` — the SAME builder the legacy grid panel
  renders), serialized to JSON, plus the Save tokens (CSRF, composite hash, workbook
  version, scenario) the existing ``POST /v2/workbook/grid/save`` requires.

All mutations remain on the canonical routes: scalar grid saves on
``POST /v2/workbook/grid/save`` (C0 atomic writer, composite CAS, CSRF), cost lines on
``POST /v2/workbook/grid/cost-lines/save``, working-copy creation on
``POST /library/clone/{id}``, and Run on ``POST /v2/workbook/run`` (deliberately not
exposed here — the thin Run-outcome adapter is still deferred, as documented in
``docs/react_migration/ux01_poc_implementation.md``).

Feature flag: the same ``FINCO_MODEL_REACT_V1`` gate as the UX-01 PoC surface.
"""
from __future__ import annotations

import json
import math
from dataclasses import asdict, is_dataclass
from typing import Any, Mapping, Optional

from app.workbook.mutation_csrf import mutation_token
from app.workbook.financing_csrf import issue_token as _issue_csrf_token
from fastapi import APIRouter, Request
from fastapi.responses import JSONResponse

from app.auth import generate_csrf_token, resolve_request_session
from app.v2.react_poc_router import REACT_ASSET_VERSION
from app.v2.save_all_commands import EXCLUDED_FIELDS as _SAVE_ALL_EXCLUDED_FIELDS

router = APIRouter()

REACT_WORKSPACE_VERSION = "ux02-v1"


def _json(payload: dict[str, Any], status: int = 200) -> JSONResponse:
    return JSONResponse(payload, status_code=status, headers={"Cache-Control": "no-store"})


def _workspace_documents(record) -> list[str]:
    from app.v2.save_documents import accepted_documents
    return accepted_documents(record)


def _resolve_project(request: Request, project: str):
    """(user, record, owner) or a ready JSONResponse — the canonical authorization order."""
    user = resolve_request_session(request)
    if user is None:
        return None, None, None, _json({"ok": False, "code": "AUTH_REQUIRED"}, 401)
    from app.persistence.projects_repository import resolve_accessible_project

    record, owner = resolve_accessible_project(user.user_id, project)
    if record is None:
        return None, None, None, _json({"ok": False, "code": "PROJECT_NOT_FOUND"}, 404)
    if record.archived and not request.url.path.endswith(("/runs", "/diagnostics", "/trust")):
        from app.services.project_lifecycle_service import project_capability
        return None, None, None, _json({"ok": False, "code": "PROJECT_ARCHIVED",
            "message": "This project is archived. Its saved inputs and history are preserved.",
            "lifecycle": project_capability(request, owner, record.project_id)}, 409)
    return user, record, owner, None


# ───────────────────────────── library ─────────────────────────────

@router.get("/model-react/library")
async def react_workspace_library(request: Request, search: str = "", page: int = 1):
    """Authorized Library read: the caller's own projects + public reference models."""
    user = resolve_request_session(request)
    if user is None:
        return _json({"ok": False, "code": "AUTH_REQUIRED"}, 401)

    import math

    from app.library.router import PAGE_SIZE, _reference_templates
    from app.persistence.projects_repository import list_workspace_projects_paged

    page = max(1, page)
    records, total = list_workspace_projects_paged(
        user_id=user.user_id, page=page, page_size=PAGE_SIZE,
        search=(search or "").strip() or None, role_filter=None)
    references = _reference_templates(search or "", None)

    from app.persistence.workspace_repository import get_workspace_state
    from app.services.project_library_service import is_protected_reference
    from app.workbook.runtime_authority import resolve_runtime_freshness
    from app.workbook.workbook_identity import assemble_consistent_for_get, WorkbookIdentityError
    from app.workbook.registry import WORKBOOK

    def project_entry(record, protected: bool) -> dict[str, Any]:
        entry: dict[str, Any] = {
            "code": record.project_code,
            "project_id": record.project_id,
            "name": getattr(record, "project_name", None) or record.project_code,
            "project_type": getattr(record, "project_type", None) or "",
            "template_source": getattr(record, "template_source", None) or "",
            "protected_reference": protected,
            "reference": protected,
        }
        scope = _vertical_scope(record)
        entry["vertical"] = {"key": scope["key"], "public_name": scope["public_name"], "pilot_tier": scope["pilot_tier"]}
        ws = get_workspace_state(record.user_id, record.project_id)
        last_run: dict[str, Any] | None = None
        if ws is not None:
            try:
                identity = assemble_consistent_for_get(record.user_id, record.project_id, WORKBOOK.version)
                freshness = resolve_runtime_freshness(ws, current_composite_hash=identity.composite_hash)
                last_run = {
                    "available": freshness.has_runtime,
                    "freshness": freshness.state.value,
                    "snapshot_id": getattr(ws, "last_runtime_snapshot_id", None) or "",
                    "ran_at": (getattr(ws, "last_runtime_at", None).isoformat()[:19].replace("T", " ")
                               if getattr(ws, "last_runtime_at", None) else ""),
                }
            except WorkbookIdentityError:
                last_run = {"available": False, "freshness": "NOT_RUN",
                            "snapshot_id": "", "ran_at": ""}
        entry["last_run"] = last_run
        return entry

    return _json({
        "ok": True,
        "react_workspace": {"version": REACT_WORKSPACE_VERSION},
        "projects": [project_entry(r, False) for r in records],
        "references": [project_entry(r, True) for r in references],
        "page": page,
        "page_size": PAGE_SIZE,
        "total": total,
        "total_pages": max(1, math.ceil(total / PAGE_SIZE)),
        "clone_url": "/library/clone/{source_project_id}",
        "csrf_token": _issue_csrf_token(request, "", purpose="library-clone-v1"),
    })


# ───────────────────────────── presentation helpers ─────────────────────────────

# Pilot tier is the Financial Owner's stated release posture (Overnight B brief): Solar and Wind are the
# institutional pilot candidates; Data Center and EV Charging are previews; Storage is LIVE for its present scope
# (standalone grid-merchant battery, owner decision 2026-12-22). It is presentation copy only: a tier opens no feature.
# Capability, runnable and limitations come from the canonical registry.
_PILOT_TIER = {"solar": "PILOT_CANDIDATE", "wind": "PILOT_CANDIDATE",
               "data_center": "PREVIEW", "ev_charging": "PREVIEW", "storage": "LIVE"}

# Tiers whose projects are created without the preview acknowledgement. Every other tier, known or not, still needs it.
_NO_ACKNOWLEDGEMENT_TIERS = frozenset({"PILOT_CANDIDATE", "LIVE"})


def needs_preview_acknowledgement(tier: Any) -> bool:
    """Whether creating a project of this release tier needs the explicit preview acknowledgement (fail-closed)."""
    return tier not in _NO_ACKNOWLEDGEMENT_TIERS


def _vertical_scope(record) -> dict[str, Any]:
    """The project's vertical, read from the canonical product-capability registry (never hardcoded claims).

    Matching is exact on the normalised project type or on the reference-template name; a type that merely
    *contains* a registry key (for example a combined "solar + storage" type) is NOT assumed to be that vertical.
    """
    import re

    from app.product_capability import PRODUCT_CAPABILITIES, as_api_dict

    def norm(value: Any) -> str:
        return re.sub(r"[^a-z0-9]+", "_", str(value or "").strip().lower()).strip("_")

    project_type, template = norm(getattr(record, "project_type", "")), norm(getattr(record, "template_source", ""))
    aliases = {"bess": "storage"}
    for cap in PRODUCT_CAPABILITIES:
        if cap.product_area != "model":
            continue
        if aliases.get(project_type, project_type) == cap.key or template == f"generic_{cap.key}_reference":
            data = as_api_dict(cap)
            return {"key": cap.key, "public_name": cap.public_name, "registry_status": data["status"],
                    "runnable": cap.runnable, "pilot_tier": _PILOT_TIER.get(cap.key, "UNCLASSIFIED"),
                    "limitations": data["limitations"], "status_note": data["status_note"]}
    return {"key": "", "public_name": "", "registry_status": "UNKNOWN", "runnable": False,
            "pilot_tier": "UNCLASSIFIED", "limitations": [], "status_note": ""}


_LENDER_METRICS = ("min_dscr", "avg_dscr", "min_llcr", "plcr", "project_npv_keur", "equity_npv_keur", "pure_equity_npv_keur", "sponsor_npv_keur")


def _lender_metrics(runtime_result) -> list[dict[str, Any]]:
    """Which lender/valuation metrics the committed Run actually persisted.

    Read through the same persisted-KPI view and catalog formatter the Run History uses; a metric the Run
    did not persist is unavailable (never zero, never a proxy).
    """
    unavailable_reason = "This metric is not available in the saved Run."
    rows: list[dict[str, Any]] = []
    try:
        from app.v2.output_metric_projection import KPI_CATALOG, _apply_fmt, _safe_float
        from app.v2.run_history_projection import _enriched_kpis

        kpis = _enriched_kpis(runtime_result)
        catalog = {entry[0]: entry for entry in KPI_CATALOG}
        for key in _LENDER_METRICS:
            _key, label, unit, fmt, _source = catalog[key]
            raw = _safe_float(kpis.get(key))
            reason = ""
            if raw is None:
                if key in ("min_llcr", "plcr"):
                    reason = "Coverage valuation rate not configured for this Run."
                elif key in ("pure_equity_npv_keur", "sponsor_npv_keur"):
                    reason = "Sponsor valuation discount rate not configured for this Run."
                else:
                    reason = unavailable_reason
            rows.append({"key": key, "label": label, "unit": unit, "available": raw is not None,
                         "display": _apply_fmt(raw, fmt) if raw is not None else None,
                         "reason": reason})
    except Exception:  # noqa: BLE001 - presentation adapter fails closed, never fabricates
        rows = [{"key": key, "label": key, "unit": "", "available": False, "display": None,
                 "reason": "Lender metrics could not be read from the committed Run."} for key in _LENDER_METRICS]
    return rows


def _result_notes(runtime_result) -> dict[str, Any] | None:
    """Facts the Results page says beside the figures; ``None`` when the stored statements cannot be read."""
    try:
        from app.v2.result_notes import result_notes
        from app.v2.run_history_projection import _enriched_kpis

        uses = _enriched_kpis(runtime_result).get("total_project_uses_keur")
        return {**result_notes(runtime_result), "to_fund_keur": float(uses) if isinstance(uses, (int, float)) and not isinstance(uses, bool) else None}
    except Exception:  # noqa: BLE001 - presentation adapter fails closed, never fabricates
        return None


def _senior_debt_metric(runtime_result) -> dict[str, Any]:
    """The Senior debt amount the committed Run itself persisted (kEUR), or an explicit absence.

    Read through the same persisted-KPI view as the lender metrics; nothing is sized, derived or defaulted here. The Inputs overview shows it
    only when the Run is the last committed Run of this project/scenario (the caller already passes that Run's identity), else a dash.
    """
    absent = {"available": False, "value_keur": None, "reason": "This Run did not persist a Senior debt amount."}
    try:
        from app.v2.output_metric_projection import _safe_float
        from app.v2.run_history_projection import _enriched_kpis

        raw = _safe_float(_enriched_kpis(runtime_result).get("senior_debt_keur"))
        return absent if raw is None else {"available": True, "value_keur": raw, "reason": ""}
    except Exception:  # noqa: BLE001 - presentation adapter fails closed, never fabricates
        return {**absent, "reason": "The Senior debt amount could not be read from the committed Run."}


def _workspace_r04_bank_readiness(ws, owner: str):
    """Non-mutating R04 bank-case readiness for the active workspace snapshot, or None when not applicable."""
    try:
        from app.workbook.revenue_multistream import assess_workspace_bank_case_readiness

        return assess_workspace_bank_case_readiness(ws, owner)
    except Exception:  # noqa: BLE001 - readiness check must never block workspace load
        return None


def _solar_draft_run_block(context):
    """Project the existing POST Run refusal without publishing draft terms or authorizing a Run."""
    from app.workbook import solar_financing_draft as draft
    if str(context.project_record.project_type or "").strip().lower() != "solar" or not draft.stored_text(context.identity.scalar_snapshot):
        return None
    scenario_id = context.identity.scenario.scenario_id
    scenario = next((row for row in context.scenarios if row.scenario_id == scenario_id), None)
    if scenario_id and scenario is None:
        # The workspace's ancillary recently edited scenario list is bounded;
        # an older active case still has the same owner/project scope.
        from app.persistence.scenarios_repository import get_scenario
        scenario = get_scenario(scenario_id, context.owner_id)
    if draft.is_separate_named_case(context.project_id, scenario):
        return None
    return {"code": draft.RUN_CODE,
            "message": "Run is blocked for this saved Solar draft. Remove the draft in Financing and save to run the existing terms."}


# ───────────────────────────── workspace shell ─────────────────────────────

@router.get("/model-react/workspace")
async def react_workspace_shell(request: Request, project: str):
    """One coherent authorized shell snapshot for the integrated React workspace."""
    user, record, owner, failure = _resolve_project(request, project)
    if failure is not None:
        return failure
    assert record is not None and owner is not None

    from app.services.project_library_service import is_protected_reference
    from app.workbook import bess_config

    try:
        from app.api.v1_1.institutional import get_run_integrity_checks
        from app.v2.post_run_context import PostRunContextChanged, PostRunRequestContext
        from app.workbook.workbook_identity import WorkbookIdentityError

        context = PostRunRequestContext.capture(owner_id=owner, project_id=record.project_id)
        integrity_state, report = get_run_integrity_checks(owner, record.project_id, context=context)
        from app.persistence.scenario_insight_reads import resolve_last_run_scenario
        last_run_scenario = resolve_last_run_scenario(
            owner, record.project_id, context.workspace.last_runtime_scenario_id).label
        save_all_reason = None
        if refusal := bess_config.storage_edit_refusal(record):
            save_all_reason = refusal.message
        elif is_protected_reference(record) or owner != user.user_id:
            save_all_reason = "This project is read-only for you; Save All is not available."
        payload = {
            "ok": True,
            "react_workspace": {"version": REACT_WORKSPACE_VERSION},
            "project": {"code": record.project_code,
                        "name": getattr(record, "project_name", None) or record.project_code,
                        "project_type": getattr(record, "project_type", None) or "",
                        "template_source": getattr(record, "template_source", None) or "",
                        "protected_reference": is_protected_reference(record)},
            "vertical": _vertical_scope(record),
            "workbook": {"version": context.identity.workbook_version,
                         "composite_hash": context.identity.composite_hash,
                         "scenario_id": context.workspace.active_scenario_id,
                         "scenario_name": context.workspace.active_scenario_name},
            "freshness": {"state": context.freshness.state.value,
                          "basis": context.freshness.source,
                          "has_runtime": context.freshness.has_runtime,
                          "is_stale": context.freshness.is_stale},
            "identity": None,
            "integrity": None,
            "save_all": ({"available": False, "reason": save_all_reason} if save_all_reason else
                         {"available": True, "url": "/v2/workbook/save-all",
                          "outcome_url": "/v2/workbook/save-all/outcome",      # what became of one request (reads only)
                          "csrf_token": _issue_csrf_token(request, project, purpose="model-save-all-v1"),
                          # B2: every other document of the workspace that joins the same transaction for THIS project.
                          "workspace_documents": _workspace_documents(record),
                          "sections": ["cells", "contracts", "cost_lines"], "max_items": 200,
                          # B1: typed documents written inside the same transaction by their one existing writer.
                          "documents": ["equity_shl"],
                          # B1: the server's own exclusion list (one source), so no client offers a cell Save All refuses.
                          "excluded": sorted(_SAVE_ALL_EXCLUDED_FIELDS)}),
            "integrity_available": integrity_state == "AVAILABLE",
            "status_dimensions": None,
            "engine": {"persisted_version": None, "current_version": None,
                       "currency": None, "treatment": "EVIDENCE_ONLY_D2_PENDING"},
            "bank_case_readiness": _workspace_r04_bank_readiness(context.workspace, owner),
            "financing_run_block": _solar_draft_run_block(context),
        }
        from app.v2 import react_trial
        if save_all_reason is None and react_trial.available(record):      # absent while the method is closed
            payload["trial"] = {"url": react_trial.URL, "csrf_token": _issue_csrf_token(request, project, purpose=react_trial.CSRF_PURPOSE)}
        if context.runtime_result is not None and context.freshness.state.value != "NOT_RUN":
            from app.v2.output_workspace_projection import build_output_workspace_safe

            outputs = build_output_workspace_safe(
                runtime_result=context.runtime_result, workspace=context.workspace,
                freshness=context.freshness, last_run_scenario=last_run_scenario,
                integrity_report=report if integrity_state == "AVAILABLE" else None,
                statement_projection=context.projection.fs)
            payload["identity"] = outputs.get("identity")
            payload["integrity"] = outputs.get("integrity")
            payload["status_dimensions"] = outputs.get("status_dimensions")
            dimensions = outputs.get("status_dimensions") or {}
            payload["engine"] = {"persisted_version": dimensions.get("engine_persisted_version"),
                                 "current_version": dimensions.get("engine_current_version"),
                                 "currency": dimensions.get("engine_currency"),
                                 "treatment": dimensions.get("engine_superseded_treatment")}
        context.validate_current()
        return _json(payload)
    except (PostRunContextChanged, WorkbookIdentityError, PermissionError):
        return _json({"ok": False, "code": "WORKSPACE_UNAVAILABLE",
                      "message": "The workspace changed while the response was assembled. Reload to refresh."}, 503)


# ───────────────────────────── statements (six destinations) ─────────────────────────────

def _column_labels(table: Optional[Mapping[str, Any]]) -> list[str]:
    if not isinstance(table, Mapping):
        return []
    return [str(c.get("label") or "") for c in table.get("columns") or ()]


def _row_texts(row: Mapping[str, Any]) -> list[str]:
    return [str(c.get("text") or "—") if c.get("v") is not None else "—"
            for c in row.get("cells") or ()]


def _row_values(row: Mapping[str, Any]) -> list[Optional[float]]:
    """Canonical numeric cell values, aligned 1:1 with ``_row_texts`` (None = not persisted)."""
    return [c.get("v") if isinstance(c.get("v"), (int, float)) and not isinstance(c.get("v"), bool) else None
            for c in row.get("cells") or ()]


def _sheet_from_tables(table: Any, annual_table: Any, sheet_id: str, label: str) -> dict[str, Any]:
    """Adapt one canonical statement table (+ its annual view) into the harvested
    ``StatementSheet`` shape.  Cells are the server-formatted display strings; a
    missing annual counterpart renders as unavailable dashes, never zeros."""
    if not isinstance(table, Mapping) or not table.get("available"):
        return {"id": sheet_id, "label": label, "title": (table or {}).get("title") or label,
                "unit": "keur", "rows": [], "available": False,
                "note": (table or {}).get("note") or "This Run has no such statement.",
                "unavailable": (table or {}).get("unavailable") or []}
    model_periods = _column_labels(table)
    annual_by_key: dict[str, list[str]] = {}
    annual_values_by_key: dict[str, list[Optional[float]]] = {}
    annual_periods: list[str] = []
    if isinstance(annual_table, Mapping) and annual_table.get("available"):
        annual_periods = _column_labels(annual_table)
        for row in annual_table.get("rows") or ():
            annual_by_key[str(row.get("key"))] = _row_texts(row)
            annual_values_by_key[str(row.get("key"))] = _row_values(row)
    rows = [
        {
            "id": str(row.get("key")),
            "label": str(row.get("label") or ""),
            "model": _row_texts(row),
            "annual": annual_by_key.get(str(row.get("key")), ["—"] * len(annual_periods)),
            "kind": "metric" if row.get("total") else "detail",
            # Canonical row metadata: the projection's own unit and numeric cell values
            # (aligned with the display text), so the client never infers a unit from a label.
            "unit": row.get("unit"),
            "model_v": _row_values(row),
            "annual_v": annual_values_by_key.get(str(row.get("key")), [None] * len(annual_periods)),
        }
        for row in table.get("rows") or ()
    ]
    sections = [
        {
            "id": str(sec.get("id") or ""),
            "label": str(sec.get("label") or ""),
            "rowKeys": [str(k) for k in (sec.get("row_keys") or ()) if k],
        }
        for sec in table.get("sections") or ()
        if isinstance(sec, Mapping) and (sec.get("row_keys") or ())
    ]
    return {"id": sheet_id, "label": label, "title": table.get("title") or label,
            "unit": (table.get("rows") or [{}])[0].get("unit", "keur") if table.get("rows") else "keur",
            "units": sorted({str(r.get("unit")) for r in table.get("rows") or () if r.get("unit")}),
            "rows": rows, "sections": sections, "available": bool(table.get("rows")),
            "note": table.get("note") or "", "unavailable": table.get("unavailable") or [],
            "modelPeriods": model_periods, "annualPeriods": annual_periods,
            "periodBands": _period_band(model_periods),
            "_model_periods": model_periods, "_annual_periods": annual_periods}


def _simple_table_sheet(table: Any, sheet_id: str, label: str) -> dict[str, Any]:
    """Same adaptation for the single-view canonical tables (CFADS)."""
    return _sheet_from_tables(table, None, sheet_id, label)


def _period_band(labels: list[str]) -> list[dict[str, Any]]:
    """Canonical period bands: one band per calendar year, in server label order.
    Computed from the canonical column labels only — no client date arithmetic."""
    bands: list[dict[str, Any]] = []
    for label in labels:
        year = label[-4:] if len(label) >= 4 and label[-4:].isdigit() else label
        if bands and bands[-1]["label"] == year:
            bands[-1]["span"] += 1
        else:
            bands.append({"label": year, "span": 1})
    return bands


def _debt_sheet(outputs: Mapping[str, Any]) -> tuple[dict[str, Any], dict[str, Any]]:
    """Debt destination.  Aggregate PF-waterfall Senior lines render as the sheet;
    the Run's own F3 facility schedules render as ``debtRowsByFacility``."""
    debt = outputs.get("debt") or {}
    if not isinstance(debt, Mapping) or debt.get("mode") == "UNAVAILABLE":
        sheet = {"id": "debt", "label": "Debt", "title": "Debt schedules", "unit": "keur",
                 "rows": [], "available": False,
                 "note": (debt or {}).get("note") or "This Run has no debt schedule.",
                 "unavailable": []}
        return sheet, {}
    by_facility: dict[str, Any] = {}
    rows: list[dict[str, Any]] = []
    model_periods: list[str] = []
    annual_periods: list[str] = []
    for facility in debt.get("facilities") or ():
        operating = facility.get("operating") or {}
        if not operating.get("available"):
            continue
        fid = str(facility.get("id") or "senior")
        ann = operating.get("annual") or {}
        ann_ok = bool(ann.get("available"))
        ann_by_key = {str(r.get("key")): r for r in (ann.get("rows") or ()) if isinstance(r, Mapping)} if ann_ok else {}
        ann_cols = [str(c.get("label") or "") for c in ann.get("columns") or ()] if ann_ok else []
        facility_rows = [{"id": str(r.get("key")), "label": f"{facility.get('label')} — {r.get('label')}",
                          "model": _row_texts(r),
                          "annual": _row_texts(ann_by_key[str(r.get("key"))]) if str(r.get("key")) in ann_by_key else (["—"] * len(ann_cols)),
                          "kind": "metric" if r.get("total") else "detail",
                          "unit": r.get("unit"),
                          "model_v": _row_values(r),
                          "annual_v": _row_values(ann_by_key[str(r.get("key"))]) if str(r.get("key")) in ann_by_key else ([None] * len(ann_cols))}
                         for r in operating.get("rows") or ()]
        by_facility[fid] = facility_rows
        if not rows:
            rows = facility_rows
            model_periods = [str(c.get("label") or "") for c in operating.get("columns") or ()]
            annual_periods = ann_cols
    if not rows:
        sheet = {"id": "debt", "label": "Debt", "title": "Debt schedules", "unit": "keur",
                 "rows": [], "available": False,
                 "note": debt.get("note") or "No facility schedule is available for this Run.", "unavailable": []}
        return sheet, {}
    sheet = {"id": "debt", "label": "Debt", "title": "Debt schedules", "unit": "keur",
             "units": sorted({str(r["unit"]) for r in rows if r.get("unit")}),
             "rows": rows, "available": True, "note": debt.get("note") or "",
             "modelPeriods": model_periods, "annualPeriods": annual_periods,
             "periodBands": _period_band(model_periods),
             "_model_periods": model_periods, "_annual_periods": annual_periods,
             "unavailable": []}
    return sheet, {"by_facility": by_facility, "model_periods": model_periods}


@router.get("/model-react/statements")
async def react_workspace_statements(request: Request, project: str):
    """The six canonical statement destinations for the harvested React workbook."""
    user, record, owner, failure = _resolve_project(request, project)
    if failure is not None:
        return failure
    assert record is not None and owner is not None

    try:
        from app.api.v1_1.institutional import get_run_integrity_checks
        from app.persistence.scenario_insight_reads import resolve_last_run_scenario
        from app.v2.output_workspace_projection import build_output_workspace_safe
        from app.v2.post_run_context import PostRunContextChanged, PostRunRequestContext
        from app.workbook.workbook_identity import WorkbookIdentityError

        context = PostRunRequestContext.capture(owner_id=owner, project_id=record.project_id)
        integrity_state, report = get_run_integrity_checks(owner, record.project_id, context=context)
        state = context.freshness.state.value
        outputs: dict[str, Any] = {"statements": [], "cfads": None, "debt": None, "returns": None,
                                   "identity": None, "integrity": None, "status_dimensions": None,
                                   "state": "NOT_RUN"}
        if context.runtime_result is not None and state != "NOT_RUN":
            from app.persistence.scenario_insight_reads import resolve_last_run_scenario as _rlr
            last_run_scenario = _rlr(
                owner, record.project_id,
                getattr(context.workspace, "last_runtime_scenario_id", None)).label
            outputs = build_output_workspace_safe(
                runtime_result=context.runtime_result, workspace=context.workspace,
                freshness=context.freshness, last_run_scenario=last_run_scenario,
                integrity_report=report if integrity_state == "AVAILABLE" else None,
                statement_projection=context.projection.fs)

        statements = outputs.get("statements") or []
        pl = _sheet_from_tables(statements[0] if len(statements) > 0 else None,
                                statements[0].get("annual") if len(statements) > 0 else None,
                                "pl", "Profit & Loss")
        balance = _sheet_from_tables(statements[1] if len(statements) > 1 else None,
                                     statements[1].get("annual") if len(statements) > 1 else None,
                                     "balance", "Balance Sheet")
        cashflow = _sheet_from_tables(statements[2] if len(statements) > 2 else None,
                                      statements[2].get("annual") if len(statements) > 2 else None,
                                      "cashflow", "Cash Flow (PF waterfall)")
        cfads = _simple_table_sheet(outputs.get("cfads"), "cfads", "CFADS")
        debt_sheet, debt_facilities = _debt_sheet(outputs)
        returns = outputs.get("returns") or {}
        distributions = returns.get("distributions") or {}
        equity_shl = returns.get("equity_shl") or distributions
        sponsor = _sheet_from_tables(
            equity_shl if equity_shl.get("available") else None,
            equity_shl.get("annual") if equity_shl.get("available") else None,
            "sponsor", "Equity & SHL",
        )

        def periods_of(sheet: dict[str, Any]) -> tuple[list[str], list[str]]:
            return sheet.pop("_model_periods", []), sheet.pop("_annual_periods", [])

        model_periods, annual_periods = periods_of(pl)
        for sheet in (balance, cashflow, cfads, debt_sheet):
            mp, ap = periods_of(sheet)
            model_periods = model_periods or mp
            annual_periods = annual_periods or ap
        sp_mp, sp_ap = periods_of(sponsor)
        model_periods = model_periods or sp_mp
        annual_periods = annual_periods or sp_ap
        debt_periods = debt_facilities.get("model_periods") or []
        if not model_periods:
            model_periods = debt_periods

        identity = outputs.get("identity") or {}
        dimensions = outputs.get("status_dimensions") or {}
        snapshot = {
            "annualPeriods": annual_periods,
            "modelPeriods": model_periods,
            "periodBands": _period_band(model_periods),
            "sheets": [pl, balance, cashflow, cfads, debt_sheet, sponsor],
            "debtRowsByFacility": debt_facilities.get("by_facility") or {},
        }
        # Run Integrity is the Run's own committed verdict: PASS/FAIL/INCOMPLETE when
        # the canonical integrity authority evaluated it, UNAVAILABLE when evidence
        # exists but cannot be read, "not evaluated" only when nothing was evaluated.
        if integrity_state == "AVAILABLE" and isinstance(outputs.get("integrity"), Mapping):
            integrity_value = str(outputs["integrity"].get("status") or "UNAVAILABLE")
        else:
            integrity_value = "UNAVAILABLE" if state != "NOT_RUN" else "not evaluated"
        status = {
            "label": "Last Run",
            # The FULL canonical snapshot id: presentation formats it (frontend runIdentity) and never truncates it.
            "runId": identity.get("snapshot_id") or "Not supplied",
            "freshness": state.lower() if state in ("CURRENT", "STALE") else "not run",
            "integrity": integrity_value,
            "engineVersion": (identity.get("engine_version") or None) if isinstance(identity, Mapping) else None,
            "dataOrigin": "caller-provided",
        }
        payload = {
            "ok": True,
            "react_workspace": {"version": REACT_WORKSPACE_VERSION},
            "project": {"code": record.project_code,
                        "name": getattr(record, "project_name", None) or record.project_code,
                        "project_type": getattr(record, "project_type", None) or "",
                        "protected_reference": False},
            "state": outputs.get("state") or ("NOT_RUN" if state == "NOT_RUN" else "UNAVAILABLE"),
            "message": ("" if outputs.get("state") not in (None, "UNAVAILABLE")
                        else "The saved Run results could not be displayed; nothing is estimated."),
            "snapshot": snapshot if outputs.get("state") in ("CURRENT", "STALE") else None,
            "status": status,
            "results": {"available": bool(returns.get("available")),
                        "metrics": returns.get("metrics") or [],
                        "lender_metrics": (_lender_metrics(context.runtime_result)
                                           if context.runtime_result is not None and state != "NOT_RUN" else []),
                        "senior_debt": (_senior_debt_metric(context.runtime_result)
                                        if context.runtime_result is not None and state != "NOT_RUN" else None),
                        "notes": _result_notes(context.runtime_result) if context.runtime_result is not None and state != "NOT_RUN" else None,
                        "distributions": distributions,
                        "sponsor_table": returns.get("sponsor"),
                        "sponsor_source": returns.get("sponsor_source"),
                        "distribution_source": returns.get("distribution_source"),
                        "scenario": identity.get("scenario") if isinstance(identity, Mapping) else None,
                        "ran_at": identity.get("ran_at") if isinstance(identity, Mapping) else None,
                        "engine_version": identity.get("engine_version") if isinstance(identity, Mapping) else None},
            "freshness": {"state": state, "basis": context.freshness.source,
                          "is_stale": context.freshness.is_stale},
            "integrity": outputs.get("integrity"),
            "integrity_available": integrity_state == "AVAILABLE",
            "status_dimensions": dimensions,
            "banner": outputs.get("banner") or "",
        }
        context.validate_current()
        return _json(payload)
    except (PostRunContextChanged, WorkbookIdentityError, PermissionError):
        return _json({"ok": False, "code": "WORKSPACE_UNAVAILABLE",
                      "message": "The workspace changed while the response was assembled. Reload to refresh."}, 503)


# ───────────────────────────── inputs grid ─────────────────────────────

def _jsonable(value: Any) -> Any:
    from datetime import date, datetime
    from decimal import Decimal
    from uuid import UUID

    if is_dataclass(value):
        return {k: _jsonable(v) for k, v in asdict(value).items()}
    if isinstance(value, dict):
        return {str(k): _jsonable(v) for k, v in value.items()}
    if isinstance(value, (list, tuple)):
        return [_jsonable(v) for v in value]
    if isinstance(value, (datetime, date)):
        return value.isoformat()
    if isinstance(value, Decimal):
        return str(value)
    if isinstance(value, UUID):
        return str(value)
    return value


@router.get("/model-react/inputs")
async def react_workspace_inputs(request: Request, project: str):
    """The canonical Hybrid Inputs grid projection, serialized for the React grid.

    Same builder the legacy grid panel renders (``_build_input_grid_ctx``); the ONLY
    write path remains the existing ``POST /v2/workbook/grid/save``.
    """
    user, record, owner, failure = _resolve_project(request, project)
    if failure is not None:
        return failure
    assert record is not None and owner is not None

    from app.persistence.workspace_repository import get_workspace_state
    from app.services.project_library_service import is_protected_reference
    from app.workbook import bess_config

    storage_refusal = bess_config.storage_edit_refusal(record)
    if storage_refusal and storage_refusal.code == bess_config.RELEASE_CLOSED:
        return _json({"ok": False, "code": storage_refusal.code, "message": storage_refusal.message}, 409)

    ws = get_workspace_state(owner, record.project_id)
    if ws is None:
        return _json({"ok": False, "code": "WORKSPACE_NOT_FOUND"}, 404)
    from app.v2.router import _build_input_grid_ctx
    from app.workbook.draft_recovery import RECOVERY_CODE, diagnose_draft

    recovery = diagnose_draft(ws.draft_snapshot)
    if recovery is not None:
        # The stored draft cannot be materialised.  Return a typed, truthful recovery state with the SAME
        # operation-bound grid-save token and composite CAS the healthy projection issues: the owner repairs
        # through the existing atomic grid writer; nothing is corrected, clamped or discarded here.
        from app.workbook.registry import WORKBOOK as _WB
        from app.workbook.workbook_identity import assemble_consistent_for_get as _assemble, WorkbookIdentityError as _IdErr
        try:
            _identity = _assemble(owner, record.project_id, _WB.version)
        except _IdErr:
            return _json({"ok": False, "code": "WORKSPACE_UNAVAILABLE",
                          "message": "The workspace identity could not be assembled. Reload to refresh."}, 503)
        _protected = is_protected_reference(record)
        body = recovery.to_dict()
        return _json({
            "ok": False,
            "code": RECOVERY_CODE,
            "message": body["message"],
            "react_workspace": {"version": REACT_WORKSPACE_VERSION},
            "project": {"code": record.project_code,
                        "name": getattr(record, "project_name", None) or record.project_code,
                        "protected_reference": _protected},
            "recovery": body,
            "save": None if _protected or storage_refusal else {
                "url": "/v2/workbook/grid/save",
                "csrf_token": mutation_token(request, project, "grid-save"),
                "content_hash": _identity.composite_hash,
                "workbook_version": _WB.version,
                "scenario_id": ws.active_scenario_id,
                "max_cells": 50,
                "max_value_chars": 64},
            # The revenue contract BOOK has exactly one canonical writer; a book-level recovery issue is repaired through it (same CAS, CSRF,
            # owner/scenario/protected-reference checks and complete proposed-state validation as the editor's Save).
            "contracts_save": None if _protected or storage_refusal else {
                "url": "/v2/workbook/revenue/contracts",
                "csrf_token": generate_csrf_token(),
                "content_hash": _identity.composite_hash,
                "workbook_version": _WB.version},
        }, 409)

    try:
        ctx = _build_input_grid_ctx(record, _pis_with_identity(record, owner, ws), ws, owner,
                                    project_editable=not is_protected_reference(record) and not storage_refusal)
        projection = _jsonable(ctx.get("input_grid"))
    except Exception:  # noqa: BLE001 - presentation adapter fails closed, never fabricates
        return _json({"ok": False, "code": "GRID_PROJECTION_UNAVAILABLE",
                      "message": "The input grid could not be projected. Reload to refresh."}, 503)

    from app.workbook.input_set import ProjectInputSet
    from app.workbook.registry import WORKBOOK
    from app.workbook.workbook_identity import assemble_consistent_for_get, WorkbookIdentityError

    try:
        identity = assemble_consistent_for_get(owner, record.project_id, WORKBOOK.version)
        composite_hash = identity.composite_hash
    except WorkbookIdentityError:
        return _json({"ok": False, "code": "WORKSPACE_UNAVAILABLE",
                      "message": "The workspace identity could not be assembled. Reload to refresh."}, 503)

    from app.v2.grid_router import _post_save_plausibility_warnings
    _eff_snap = dict(ws.draft_snapshot or {})
    if getattr(ws, "active_scenario_id", None):
        try:
            from app.persistence.scenarios_repository import get_scenario
            from app.workbook.scenario_revenue_authority import bind_scenario_tariff
            _sc = get_scenario(ws.active_scenario_id, owner)
            if (
                _sc is not None
                and _sc.project_id == ws.project_id
                and not _sc.archived
                and not _sc.is_base_case
                and isinstance(_sc.overrides, dict)
            ):
                if "tariff_eur_mwh" in _sc.overrides:
                    _eff_snap = bind_scenario_tariff(_eff_snap, _sc.overrides)
                elif (
                    (_sc.replay_metadata or {}).get("action") == "q4_finding_whatif_v1"
                    and "rev_ppa_base_tariff" in _sc.overrides
                ):
                    _eff_snap["rev_ppa_base_tariff"] = str(_sc.overrides["rev_ppa_base_tariff"])
        except Exception:  # noqa: BLE001
            pass
    _warnings = _post_save_plausibility_warnings(ProjectInputSet.from_snapshot(_eff_snap, workbook=WORKBOOK))

    out = {
        "ok": True,
        "react_workspace": {"version": REACT_WORKSPACE_VERSION},
        "project": {"code": record.project_code,
                    "name": getattr(record, "project_name", None) or record.project_code,
                    "protected_reference": is_protected_reference(record)},
        "grid": projection,
        "save": {"url": "/v2/workbook/grid/save",
                 "csrf_token": "" if storage_refusal else mutation_token(request, project, "grid-save"),
                 "content_hash": composite_hash,
                 "workbook_version": WORKBOOK.version,
                 "scenario_id": ws.active_scenario_id,
                 "max_cells": 50,
                 "max_value_chars": 64},
        "cost_line_boundary": {
            "note": "CAPEX and OPEX are built from line items. They are edited and saved in the "
                    "CAPEX and OPEX line-item editors, not in this grid; the totals shown here follow those lines.",
            "capex_opex_editable": False,
        },
    }
    if _warnings:
        out["warnings"] = _warnings
    return _json(out)


def _pis_with_identity(record, owner: str, ws):
    """Same PIS assembly the legacy grid panel uses before rendering."""
    from app.v2.router import _build_pis_with_composite_identity

    return _build_pis_with_composite_identity(ws, record, owner)


# ─────────────────── UX-04/05/06: canonical surface projections ───────────────────
#
# Read-only JSON projections over the SAME canonical authorities the legacy V2
# workbook uses.  Every mutation stays on the existing canonical writer route:
# scalar/financing fields on POST /v2/workbook/update (bound financing CSRF),
# CAPEX/OPEX line batches on POST /v2/workbook/grid/cost-lines/save, revenue
# contracts on POST /v2/workbook/revenue/contracts, Run on POST /v2/workbook/run
# (form contract, 303 on success / ?v2_err=… on failure — no new Run authority).
# Nothing here computes, estimates or fabricates a financial value.

_REACT_FIELD_SHEETS = ("project_setup", "debt", "revenue", "tax")


def _identity_tokens(record, owner: str):
    """Composite CAS identity + the canonical save tokens, or a fail-closed response."""
    from app.workbook.registry import WORKBOOK
    from app.workbook.workbook_identity import WorkbookIdentityError, assemble_consistent_for_get

    try:
        identity = assemble_consistent_for_get(owner, record.project_id, WORKBOOK.version)
    except WorkbookIdentityError:
        return None, _json({"ok": False, "code": "WORKSPACE_UNAVAILABLE",
                            "message": "The workspace identity could not be assembled. Reload to refresh."}, 503)
    return {"csrf_token": generate_csrf_token(),
            "content_hash": identity.composite_hash,
            "workbook_version": WORKBOOK.version}, None


def _workspace_or_404(record, owner: str):
    from app.persistence.workspace_repository import get_workspace_state

    ws = get_workspace_state(owner, record.project_id)
    if ws is None:
        return None, _json({"ok": False, "code": "WORKSPACE_NOT_FOUND"}, 404)
    return ws, None


def _pis_or_503(record, owner: str, ws):
    """The canonical PIS assembly, failing closed as the inputs projection does."""
    try:
        return _pis_with_identity(record, owner, ws), None
    except Exception:  # noqa: BLE001 - presentation adapter fails closed, never fabricates
        return None, _json({"ok": False, "code": "SHEET_PROJECTION_UNAVAILABLE",
                            "message": "The sheet could not be projected. Reload to refresh."}, 503)


def _is_protected(record) -> bool:
    from app.services.project_library_service import is_protected_reference

    return is_protected_reference(record)


@router.get("/model-react/fields/{sheet_id}")
async def react_sheet_fields(request: Request, sheet_id: str, project: str):
    """Registry-sheet field grid (project_setup | debt | revenue | tax).

    One entry per canonical FieldSpec with its binding label ("bound" = editable
    through POST /v2/workbook/update, "partial", "display-only", "template-locked")
    and validation metadata.  Financing fields authenticate with the BOUND
    financing CSRF token the legacy financing form uses; everything else uses the
    grid CSRF token.  No values are computed here — they come from the same PIS
    the legacy sheets render.
    """
    if sheet_id not in _REACT_FIELD_SHEETS:
        return _json({"ok": False, "code": "SHEET_UNKNOWN"}, 404)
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

    from app.v2.router import _build_sheet_fields
    from app.workbook.financing_csrf import issue_token

    try:
        fields = _jsonable(_build_sheet_fields(sheet_id, pis))
    except Exception:  # noqa: BLE001 - fail closed
        return _json({"ok": False, "code": "SHEET_PROJECTION_UNAVAILABLE",
                      "message": "The sheet could not be projected. Reload to refresh."}, 503)
    production = {}
    if sheet_id == "project_setup" and str(getattr(record, "project_type", "") or "").strip().lower() in {"solar", "wind"}:
        from app.v2.effective_production_basis import effective_production_basis, last_run_production

        production["production_basis"] = effective_production_basis(pis)
        production["last_run_production"] = last_run_production(ws.last_runtime_summary)
    return _json({
        "ok": True,
        "react_workspace": {"version": REACT_WORKSPACE_VERSION},
        "sheet": sheet_id,
        "project": {"code": record.project_code,
                    "protected_reference": _is_protected(record)},
        "fields": fields,
        **production,
        "save": {"url": "/v2/workbook/update",
                 "method": "form",
                 "csrf_token": mutation_token(request, project, "workbook-update"),
                 "financing_csrf_token": issue_token(request, project),
                 "content_hash": tokens["content_hash"],
                 "workbook_version": tokens["workbook_version"]},
    })



def _eligible_cost_groups(sheet: str) -> list[dict[str, str]]:
    """Groups that accept a custom row, from the same sets the canonical command
    checks use (rejected and derived groups are excluded; the server still
    re-validates every Add)."""
    if sheet == "capex":
        from app.persistence.capex_sub_lines import ALLOWED_PARENT_CATEGORIES
        from app.v2.capex_commands import _DERIVED_GROUP_CODES
        codes = sorted(set(ALLOWED_PARENT_CATEGORIES) - set(_DERIVED_GROUP_CODES))
    else:
        from app.persistence.opex_sub_lines import ALLOWED_PARENT_GROUPS
        from app.v2.opex_commands import _DERIVED_GROUP_CODES
        codes = sorted(set(ALLOWED_PARENT_GROUPS) - set(_DERIVED_GROUP_CODES))
    labels: dict[str, str] = {}
    if sheet == "capex":
        # Presentation names of the canonical C.NN catalogue (the authority is the code set above).
        labels = {f"C.{i:02d}": f"C.{i:02d} {name}" for i, name in enumerate((
            "Production Units", "EPC Contract", "Grid Connection", "Operations Preparation", "Other EPC Costs",
            "Construction Insurances", "Lease / Construction Taxes", "Audit & Legal", "Construction Management A",
            "Commissioning", "Other Professional Services", "Construction Management B", "Contingency",
            "Construction Taxes", "Project Acquisition / Development", "Project Rights"), start=1)}
    try:
        if sheet == "opex":
            from app.ui.opex_sheet_projection import CANONICAL_OPEX_GROUPS
            labels = {g.code: f"{g.code} {g.name}" for g in CANONICAL_OPEX_GROUPS}
    except Exception:  # noqa: BLE001 - labels are presentation only
        labels = {}
    return [{"code": code, "label": labels.get(code, code)} for code in codes]


_CONTINGENCY_SUPPORTED_VERTICALS: frozenset[str] = frozenset({"solar", "wind"})


def _costlines_contingency_info(
    record: Any,
    owner: str,
    sheet: str,
    *,
    ws: Any = None,
    pis: Any = None,
) -> dict[str, Any]:
    """Pure, provenance-free view metadata for C.13 / B.13 contingency authority."""
    from app.contingency_authority import (
        CAPEX_BASIS_OTHER_ELIGIBLE,
        OPEX_BASIS_SAME_PERIOD,
        resolve_pct,
    )
    from app.persistence.workspace_repository import get_workspace_state
    from app.workbook.scenario_authority import resolve_active_scenario_overrides

    ws = ws if ws is not None else get_workspace_state(owner, record.project_id)
    scenario_overrides, scenario_err = resolve_active_scenario_overrides(record, ws, owner)
    pct, source = resolve_pct(getattr(record, "replay_metadata", None), scenario_overrides, sheet)
    reference_pct: float | None = None
    if sheet == "opex":
        try:
            from app.ui.project_context import build_project_context_for_record
            from app.workbook.service import WorkbookService

            if pis is None and ws is not None:
                pis = WorkbookService.build_draft_input_set_from_workspace(ws)
            if pis is not None or (ws is not None and getattr(ws, "draft_snapshot", None) is not None):
                snap = pis.to_snapshot() if pis is not None else dict(ws.draft_snapshot)
                ctx = build_project_context_for_record(
                    project_code=record.project_code,
                    project_name=getattr(record, "project_name", None) or record.project_code,
                    project_type=getattr(record, "project_type", "") or "",
                    project_origin=getattr(record, "project_origin", "") or "",
                    template_source=getattr(record, "template_source", None),
                    baseline_snapshot=snap,
                )
                raw_ref_pct = getattr(ctx, "opex_contingency_pct", None)
                if (
                    raw_ref_pct is not None
                    and not isinstance(raw_ref_pct, bool)
                    and isinstance(raw_ref_pct, (int, float))
                    and math.isfinite(float(raw_ref_pct))
                ):
                    reference_pct = float(raw_ref_pct)
        except Exception:  # noqa: BLE001 - fail closed to None rather than guessing 0
            reference_pct = None
    protected = _is_protected(record)
    scenario_blocked = bool(scenario_err)
    editable = (not protected) and (source != "scenario_override") and (not scenario_blocked)
    scenario_id = getattr(ws, "active_scenario_id", None) if ws is not None else None
    return {
        "kind": sheet,
        "target": "C.13" if sheet == "capex" else "B.13",
        "pct": pct,
        "source": source,
        "reference_pct": reference_pct,
        "basis_mode": CAPEX_BASIS_OTHER_ELIGIBLE if sheet == "capex" else OPEX_BASIS_SAME_PERIOD,
        "editable": editable,
        "scenario_error": "Active scenario could not be resolved." if scenario_blocked else None,
        "scenario_id": str(scenario_id) if scenario_id else None,
        "derived": _capex_contingency_derived(record, ws, pis, scenario_overrides, pct) if sheet == "capex" and not scenario_blocked else None,
        "page_total": None if scenario_blocked else _cost_page_total(record, owner, ws, pis, scenario_overrides, sheet),
    }


def _cost_page_total(
    record: Any, owner: str, ws: Any, pis: Any, scenario_overrides: Optional[Mapping[str, Any]], sheet: str,
) -> Optional[dict[str, Any]]:
    """One total for the cost page, from the same folded costs a Run takes: every line once, then the percentage line over them.

    CAPEX covers what is entered here (financing and reserve groups are calculated later). OPEX is the first year of operation.
    ``None`` when it cannot be built; never a partial sum."""
    try:
        from app.workbook.service import WorkbookService

        if sheet == "capex":
            derived = _capex_contingency_derived(record, ws, pis, scenario_overrides, None)
            if derived is None:
                return None
            lines, reserve, pct = derived["basis_keur"], derived["amount_keur"], None
        else:
            from app.opex_annual_exceptions import apply_annual_exceptions_to_opex, effective_raw
            from app.persistence.scenarios_repository import get_scenario
            from app.services.opex_sub_lines_integration import apply_user_sub_lines_to_opex
            from finco_core.opex.projections import opex_year

            if pis is None:
                return None
            inputs = WorkbookService.to_projectinputs(pis)
            items = apply_user_sub_lines_to_opex(inputs.opex, project_id=record.project_id, scenario_overrides=scenario_overrides)
            scenario = get_scenario(ws.active_scenario_id, owner) if ws.active_scenario_id else None
            if ws.active_scenario_id and (scenario is None or scenario.archived or scenario.project_id != record.project_id):
                return None
            raw = effective_raw(ws.draft_snapshot, scenario)
            if raw:
                items = apply_annual_exceptions_to_opex(items, raw, horizon_years=inputs.info.horizon_years)
            shares = [item.percentage_of_opex for item in items if item.percentage_of_opex > 0]
            lines = opex_year([item for item in items if not item.percentage_of_opex > 0], 1)
            reserve, pct = opex_year(items, 1) - lines, sum(shares) * 100.0 if shares else None
        if not all(math.isfinite(v) for v in (lines, reserve)):
            return None
        return {"lines_keur": lines, "reserve_keur": reserve, "reserve_pct": pct, "total_keur": lines + reserve}
    except Exception:  # noqa: BLE001 - the page then shows no total rather than a guessed one
        return None


def _capex_contingency_derived(
    record: Any, ws: Any, pis: Any, scenario_overrides: Optional[Mapping[str, Any]], pct: Optional[float],
) -> Optional[dict[str, Any]]:
    """Batch E (E2): the derived C.13 amount the Run adds, read from the SAME fold the Run uses.

    The saved draft is folded by ``apply_user_sub_lines_replacing_base`` (REPLACE semantics: a category with active lines is owned by them, one
    without keeps its base amount; the typed percentage is applied last, exactly as the Run does). The basis is the canonical eligible sum
    (``capex_basis_keur``: C.01-C.12 and C.14-C.16, never C.13 / C.17 / C.18), the amount is the folded C.13, the all-in is the folded total.
    Read-only; not a line, not editable and not a Run result. ``None`` (never zero) when the fold cannot be built."""
    try:
        from app.contingency_authority import capex_basis_keur
        from app.services.capex_sub_lines_integration import apply_user_sub_lines_replacing_base
        from app.workbook.service import WorkbookService

        if pis is None and ws is not None:
            pis = WorkbookService.build_draft_input_set_from_workspace(ws)
        if pis is None:
            return None
        capex = WorkbookService.to_projectinputs(pis).capex
        folded = apply_user_sub_lines_replacing_base(capex, project_id=record.project_id, scenario_overrides=scenario_overrides)
        basis = float(capex_basis_keur(folded))
        amount = float(folded.contingencies.amount_keur)
        if not all(math.isfinite(v) for v in (basis, amount)):
            return None
        if pct is None:
            return {"mode": "reference_amount", "basis_keur": basis, "amount_keur": amount, "all_in_total_keur": None}
        # all-in = the hard CAPEX the Run reports (C.01-C.16): the eligible basis plus the derived C.13 (financing/reserve groups are calculated, not lines)
        return {"mode": "percentage", "basis_keur": basis, "amount_keur": amount, "all_in_total_keur": basis + amount}
    except Exception:  # noqa: BLE001 - guidance only; never a guessed figure
        return None


def _costlines_advisories(sheet: str, projection: Optional[Mapping[str, Any]]) -> list[dict[str, Any]]:
    if sheet != "capex" or not projection:
        return []
    try:
        from app.cost_line_ledger.advisories import capex_scope_advisories

        return capex_scope_advisories(projection.get("groups") or [])
    except Exception:  # noqa: BLE001 - guidance only; fail closed to "no advisory"
        return []


@router.get("/model-react/costlines")
async def react_cost_lines(request: Request, sheet: str = "capex", project: str = ""):
    """CAPEX/OPEX line-item projection + the canonical batch Save contract.

    Rows come from the same loaders the atomic batch writer verifies row versions
    against; the only write path remains POST /v2/workbook/grid/cost-lines/save.
    """
    if sheet not in ("capex", "opex"):
        return _json({"ok": False, "code": "SHEET_UNKNOWN"}, 404)
    user, record, owner, failure = _resolve_project(request, project)
    if failure is not None:
        return failure
    assert record is not None and owner is not None
    from app.workbook import bess_config

    storage_refusal = bess_config.storage_edit_refusal(record)
    tokens, failure = _identity_tokens(record, owner)
    if failure is not None:
        return failure

    try:
        from app.v2.cost_batch_commands import MAX_BATCH_LINES, _list_capex, _list_opex
        from app.persistence.db import get_connection

        with get_connection() as conn:
            cur = conn.cursor()
            rows = (_list_capex if sheet == "capex" else _list_opex)(cur, record.project_id, include_inactive=True)
        lines = [{"sub_line_id": r.sub_line_id, "label": r.label, "amount_keur": r.amount_keur,
                  "row_version": r.updated_at, "notes": getattr(r, "comments", None),
                  "inflation_pct": getattr(r, "inflation_pct", None), "active": r.is_active,
                  "category": getattr(r, "parent_category_code", None) or getattr(r, "parent_group_code", "")}
                 for r in rows]
        eligible_groups = _eligible_cost_groups(sheet)
        # WF-06B: additive, provenance-free ledger classification and group subtotals (Solar/Wind only; absent otherwise).
        # Existing ``lines`` are unchanged; this block never alters an amount and fails closed to ``None``.
        projection = None
        ws_shared = None
        pis_shared = None
        technology = str(getattr(record, "project_type", "") or "").strip().lower()
        if technology in _CONTINGENCY_SUPPORTED_VERTICALS:
            try:
                from app.cost_line_ledger import project_cost_lines
                projection = project_cost_lines(technology, sheet, lines, codes={r.sub_line_id: r.business_code for r in rows})
            except Exception:  # noqa: BLE001 - classification is presentation metadata only
                projection = None
        if technology in _CONTINGENCY_SUPPORTED_VERTICALS:
            try:
                from app.persistence.workspace_repository import get_workspace_state as _gws
                from app.workbook.service import WorkbookService as _WS
                ws_shared = _gws(owner, record.project_id)
                pis_shared = _WS.build_draft_input_set_from_workspace(ws_shared) if ws_shared is not None else None
            except Exception:  # noqa: BLE001
                ws_shared = None
                pis_shared = None
        if projection is not None and sheet == "opex":
            # The six scalar group bases (same field ids and writer as the canonical cells), with whether each can change the Run. Independent of the
            # per-MW block: a capacity problem must never hide an editable base. Absent (never guessed) when it cannot be read; the page then says so.
            try:
                from app.cost_line_ledger.opex_bases import opex_bases
                from app.v2.opex_authority import opex_group_authority_notes

                if pis_shared is not None:
                    projection["bases"] = opex_bases(pis_shared.get, opex_group_authority_notes(record.project_id, getattr(record, "template_source", "") or ""),
                                                     protected=_is_protected(record))
            except Exception:  # noqa: BLE001 - fail closed: no base list rather than a guessed one
                projection.pop("bases", None)
        if projection is not None:
            # Read-only "per MW" figures: stored amount / the project's saved installed capacity. Never stored, never fed to the Run.
            try:
                from app.cost_line_ledger.capacity import CAPACITY_FIELD_ID, attach_per_mw, capacity_basis
                from app.cost_line_ledger import assert_no_source_provenance

                raw_capacity = pis_shared.get(CAPACITY_FIELD_ID) if pis_shared is not None else None
                attach_per_mw(projection, sheet, capacity_basis(technology, raw_capacity))
                assert_no_source_provenance(projection)
            except Exception:  # noqa: BLE001 - fail closed: no per-MW figure rather than a guessed one
                from app.cost_line_ledger.capacity import capacity_basis as _basis
                projection["capacity"] = {**_basis(technology, None), "available": False, "reason": "MISSING", "time_basis": "per year" if sheet == "opex" else None}
                for row in projection.get("lines", []):
                    row["per_mw_keur"] = None
    except Exception:  # noqa: BLE001 - fail closed, never fabricate line items
        return _json({"ok": False, "code": "COST_LINES_UNAVAILABLE",
                      "message": "Cost lines could not be projected. Reload to refresh."}, 503)
    contingency = (
        _costlines_contingency_info(record, owner, sheet, ws=ws_shared, pis=pis_shared)
        if technology in _CONTINGENCY_SUPPORTED_VERTICALS
        else None
    )
    save_envelope: dict[str, Any] = {
        "url": "/v2/workbook/grid/cost-lines/save",
        "method": "form",
        "csrf_token": "" if storage_refusal else mutation_token(request, project, "grid-cost-lines-save"),
        "content_hash": tokens["content_hash"],
        "workbook_version": tokens["workbook_version"],
        "max_batch_lines": MAX_BATCH_LINES,
    }
    if contingency is not None:
        save_envelope["contingency"] = {
            "url": "/v2/model-react/costlines/contingency",
            "method": "form",
            "csrf_token": mutation_token(request, project or record.project_code, "capex-contingency"),
        }
    return _json({
        "ok": True,
        "react_workspace": {"version": REACT_WORKSPACE_VERSION},
        "sheet": sheet,
        "project": {"code": record.project_code,
                    "protected_reference": _is_protected(record),
                    **({"read_only_reason": storage_refusal.message} if storage_refusal else {})},
        "lines": lines,
        "projection": projection,
        # WF06C: read-only scope guidance over the SAVED group totals (never an amount change); empty when nothing applies.
        "advisories": _costlines_advisories(sheet, projection),
        "contingency": contingency,
        "save": save_envelope,
        # WF-React-2: canonical line-management routes.  Only deactivation
        # (soft delete) exists - there is no hard delete.  These routes carry
        # composite CAS (content_hash + workbook_version, row_version) and an
        # explicit session/project/operation-bound request token.
        "line_management": {
            "csrf_tokens": {} if storage_refusal else {
                op: mutation_token(request, project, sheet + "-" + op)
                for op in ("add", "update", "deactivate", "reactivate", "reorder")
            },
            "add": {"url": f"/v2/{sheet}/line/add",
                    "group_field": "parent_category_code" if sheet == "capex" else "parent_group_code"},
            "deactivate": {"url": f"/v2/{sheet}/line/deactivate"},
            "reactivate": {"url": f"/v2/{sheet}/line/reactivate"},
            "eligible_groups": eligible_groups,
            "csrf_note": "Line requests require session/project/operation-bound CSRF, composite CAS and row versions.",
        },
    })


def _standard_additions_context(request: Request, project: str, sheet: str):
    """(user, record, owner, plan, can_apply, reason) or a ready JSONResponse — shared by the preview and the apply."""
    if sheet not in ("capex", "opex"):
        return _json({"ok": False, "code": "SHEET_UNKNOWN"}, 404)
    user, record, owner, failure = _resolve_project(request, project)
    if failure is not None:
        return failure
    return user, record, owner


def _standard_additions_group_bases(record, owner: str) -> Optional[list[dict[str, Any]]]:
    """Groups whose saved scalar base currently carries a non-zero amount that the Run uses; ``None`` when it cannot be read (never read as "none")."""
    try:
        from app.cost_line_ledger.opex_bases import opex_bases
        from app.persistence.workspace_repository import get_workspace_state
        from app.v2.opex_authority import opex_group_authority_notes
        from app.workbook.service import WorkbookService

        ws = get_workspace_state(owner, record.project_id)
        pis = WorkbookService.build_draft_input_set_from_workspace(ws) if ws is not None else None
        if pis is None:
            return None
        bases = opex_bases(pis.get, opex_group_authority_notes(record.project_id, getattr(record, "template_source", "") or ""), protected=False)
    except Exception:  # noqa: BLE001 - guidance only
        return None
    out = []
    for b in bases:
        try:
            amount = float(b["value"]) if b["value"] != "" else 0.0
        except ValueError:
            return None   # an unreadable base is "unavailable", never silently "no base"
        if b["used_by_run"] and amount != 0.0:
            out.append({"group": b["group"], "field_id": b["field_id"], "value": b["value"]})
    return out


@router.get("/model-react/costlines/standard-additions")
async def react_standard_additions_preview(request: Request, sheet: str = "opex", project: str = ""):
    """READ-ONLY preview of the standard catalogue lines this project does not carry yet.

    Nothing is written. The plan is the pure ``plan_standard_additions`` over the saved rows; the apply is the separate, explicitly
    confirmed ``POST`` below (own CSRF operation, composite CAS) and is never part of the staged Save.
    """
    ctx = _standard_additions_context(request, project, sheet)
    if isinstance(ctx, JSONResponse):
        return ctx
    user, record, owner = ctx
    from app.v2.standard_additions_commands import preview_standard_additions
    from app.workbook import bess_config

    technology = str(getattr(record, "project_type", "") or "").strip().lower()
    storage_refusal = bess_config.storage_edit_refusal(record)
    protected = _is_protected(record)
    tokens, failure = _identity_tokens(record, owner)
    if failure is not None:
        return failure
    try:
        plan = preview_standard_additions(record, sheet)
    except Exception:  # noqa: BLE001 - fail closed, never fabricate a plan
        return _json({"ok": False, "code": "STANDARD_ADDITIONS_UNAVAILABLE",
                      "message": "The standard-line preview could not be built. Reload to refresh."}, 503)
    reason = None
    if technology not in _CONTINGENCY_SUPPORTED_VERTICALS:
        reason = "Standard lines are available for Solar and Wind projects only."
    elif protected:
        reason = "Reference projects are read-only; create a working copy to add lines."
    elif storage_refusal:
        reason = storage_refusal.message
    can_apply = reason is None and bool(plan["counts"]["ADD"])
    group_bases = _standard_additions_group_bases(record, owner) if sheet == "opex" and technology in _CONTINGENCY_SUPPORTED_VERTICALS else []
    group_bases_unavailable = group_bases is None
    return _json({
        "ok": True,
        "sheet": sheet,
        "plan": plan,
        # OPEX group base amounts the Run ADDS to the lines of the same group (read-only; absent never means 0): entering a cost in a line
        # AND in its group base counts it twice, so the preview names every base that currently carries an amount.
        "group_bases": group_bases or [],
        "group_bases_unavailable": group_bases_unavailable,
        "can_apply": can_apply,
        "refusal": reason,
        "apply": {
            "url": "/v2/model-react/costlines/standard-additions",
            "method": "form",
            "csrf_token": "" if reason else mutation_token(request, project, "standard-additions-add"),
            "content_hash": tokens["content_hash"],
            "workbook_version": tokens["workbook_version"],
        },
        "disclosure": ("Adding lines is a separate saved action: it is not part of the staged Save Changes, it never runs the model, and it "
                       "marks the Last Run out of date."),
    })


@router.post("/model-react/costlines/standard-additions")
async def react_standard_additions_apply(request: Request):
    """Explicit, user-confirmed creation of missing standard lines at an explicit 0 (see ``standard_additions_commands``)."""
    from app.v2.standard_additions_commands import StandardAdditionError, add_standard_lines
    from app.workbook.mutation_csrf import validate_mutation_token

    content_type = (request.headers.get("content-type") or "").lower()
    if "application/json" in content_type:
        try:
            body = await request.json()
        except Exception:  # noqa: BLE001
            return _json({"ok": False, "code": "INVALID_JSON", "message": "Invalid JSON body."}, 400)
        if not isinstance(body, Mapping):
            return _json({"ok": False, "code": "INVALID_JSON", "message": "JSON object expected."}, 400)
        raw_codes = body.get("codes")
    else:
        body = await request.form()
        raw_codes = body.getlist("codes") if hasattr(body, "getlist") else body.get("codes")
    project = str(body.get("project") or "").strip()
    sheet = str(body.get("sheet") or "").strip().lower()
    ctx = _standard_additions_context(request, project, sheet)
    if isinstance(ctx, JSONResponse):
        return ctx
    user, record, owner = ctx
    if not validate_mutation_token(request, project, body.get("csrf_token"), "standard-additions-add"):
        return _json({"ok": False, "code": "CSRF_INVALID", "message": "Invalid mutation CSRF token."}, 403)
    if str(body.get("confirm") or "").strip().lower() not in ("1", "true", "yes"):
        return _json({"ok": False, "code": "CONFIRMATION_REQUIRED",
                      "message": "Adding standard lines needs an explicit confirmation. Nothing was changed."}, 422)
    if _is_protected(record):
        return _json({"ok": False, "code": "PROTECTED_REFERENCE", "message": "Reference projects are read-only."}, 403)
    if isinstance(raw_codes, str):
        raw_codes = [c for c in raw_codes.replace(",", " ").split() if c]
    if not isinstance(raw_codes, (list, tuple)) or not all(isinstance(c, str) for c in raw_codes):
        return _json({"ok": False, "code": "INVALID_CODES", "message": "codes must be a list of standard line codes."}, 422)
    try:
        result = add_standard_lines(
            project_record=record, user_id=owner, sheet=sheet, codes=list(raw_codes),
            workbook_version=str(body.get("workbook_version") or "").strip(),
            expected_content_hash=str(body.get("content_hash") or "").strip())
    except StandardAdditionError as exc:
        message = str(exc)
        return _json({"ok": False, "code": exc.code,
                      "message": message if message.endswith("Nothing was changed.") else message + " Nothing was changed."}, exc.status)
    # The command has ALREADY committed here: a failure to assemble fresh tokens must never turn the answer into a refusal.
    tokens, failure = _identity_tokens(record, owner)
    return _json({
        "ok": True, "sheet": sheet, "changed": result["changed"], "created": result["created"],
        "already_present": result["already_present"],
        "save": None if failure is not None else {
            "content_hash": tokens["content_hash"], "workbook_version": tokens["workbook_version"],
            "csrf_token": mutation_token(request, project or record.project_code, "standard-additions-add")},
    })


@router.post("/model-react/costlines/contingency")
async def react_costlines_contingency_set(request: Request):
    """Set or clear the typed C.13 (capex) or B.13 (opex) contingency %."""
    from app.contingency_authority import resolve_pct
    from app.persistence.projects_repository import get_project_by_id
    from app.persistence.workspace_repository import get_workspace_state
    from app.v2.capex_commands import (
        CapexCommandError,
        CapexInvalidAmountError,
        CapexStaleIdentityError,
        set_contingency_percentage,
    )
    from app.workbook.mutation_csrf import validate_mutation_token
    from app.workbook.scenario_authority import resolve_active_scenario_overrides

    content_type = (request.headers.get("content-type") or "").lower()
    if "application/json" in content_type:
        try:
            body = await request.json()
        except Exception:  # noqa: BLE001
            return _json({"ok": False, "code": "INVALID_JSON", "message": "Invalid JSON body."}, 400)
        if not isinstance(body, Mapping):
            return _json({"ok": False, "code": "INVALID_JSON", "message": "JSON object expected."}, 400)
    else:
        body = await request.form()

    project = str(body.get("project") or "").strip()
    user, record, owner, failure = _resolve_project(request, project)
    if failure is not None:
        return failure
    assert record is not None and owner is not None

    if not validate_mutation_token(request, project, body.get("csrf_token"), "capex-contingency"):
        return _json({"ok": False, "code": "CSRF_INVALID", "message": "Invalid mutation CSRF token."}, 403)

    kind = str(body.get("kind") or "").strip().lower()
    if kind not in ("capex", "opex"):
        return _json({"ok": False, "code": "INVALID_CONTINGENCY_KIND", "message": f"Unknown contingency kind {kind!r}."}, 422)
    technology = str(getattr(record, "project_type", "") or "").strip().lower()
    if technology not in _CONTINGENCY_SUPPORTED_VERTICALS:
        return _json({"ok": False, "code": "UNSUPPORTED_VERTICAL", "message": "Contingency percentage authority is supported for Solar and Wind projects only."}, 422)
    if _is_protected(record):
        return _json({"ok": False, "code": "PROTECTED_REFERENCE", "message": "Reference projects are read-only."}, 403)

    ws = get_workspace_state(owner, record.project_id)
    scenario_overrides, scenario_err = resolve_active_scenario_overrides(record, ws, owner)
    if scenario_err:
        return _json({"ok": False, "code": "SCENARIO_RESOLUTION_ERROR", "message": "Active scenario could not be resolved. Reload before changing contingency."}, 422)
    _sc_pct, sc_source = resolve_pct(getattr(record, "replay_metadata", None), scenario_overrides, kind)
    if sc_source == "scenario_override":
        return _json({"ok": False, "code": "SCENARIO_OVERRIDE_ACTIVE", "message": "Contingency is controlled by the active scenario override; edit or clear the scenario override first."}, 409)

    clear_val = body.get("clear")
    if clear_val is True or (isinstance(clear_val, str) and clear_val.strip().lower() in ("1", "true", "yes")):
        pct: float | None = None
    elif clear_val is not None and not isinstance(clear_val, bool) and str(clear_val).strip().lower() not in ("", "0", "false", "no"):
        return _json({"ok": False, "code": "INVALID_CLEAR_FLAG", "message": "Invalid clear flag."}, 422)
    else:
        raw_pct = body.get("contingency_pct")
        if raw_pct is None or isinstance(raw_pct, bool) or (isinstance(raw_pct, str) and raw_pct.strip() == ""):
            return _json({"ok": False, "code": "INVALID_CONTINGENCY_PCT", "message": "Enter a contingency percentage between 0 and 100, or use Clear."}, 422)
        try:
            pct = float(str(raw_pct).strip())
        except (TypeError, ValueError):
            return _json({"ok": False, "code": "INVALID_CONTINGENCY_PCT", "message": "Contingency percentage must be a valid finite number."}, 422)
        if not math.isfinite(pct) or pct < 0.0 or pct > 100.0:
            return _json({"ok": False, "code": "INVALID_CONTINGENCY_PCT", "message": "Contingency percentage must be finite and between 0 and 100."}, 422)

    workbook_version = str(body.get("workbook_version") or "").strip()
    content_hash = str(body.get("content_hash") or "").strip()
    try:
        set_contingency_percentage(
            project_record=record,
            user_id=owner,
            kind=kind,
            pct=pct,
            workbook_version=workbook_version,
            expected_content_hash=content_hash,
        )
    except CapexStaleIdentityError:
        return _json({"ok": False, "code": "STALE_WORKBOOK", "message": "The workbook changed since this page loaded. Reload to refresh."}, 409)
    except (CapexInvalidAmountError, ValueError) as exc:
        return _json({"ok": False, "code": "INVALID_CONTINGENCY_PCT", "message": str(exc)}, 422)
    except CapexCommandError as exc:
        return _json({"ok": False, "code": "CONTINGENCY_SAVE_REFUSED", "message": str(exc)}, 422)

    updated = get_project_by_id(record.project_id) or record
    tokens, failure = _identity_tokens(updated, owner)
    if failure is not None:
        return failure
    updated_ws = get_workspace_state(owner, updated.project_id)
    return _json({
        "ok": True,
        "kind": kind,
        "contingency": _costlines_contingency_info(updated, owner, kind, ws=updated_ws),
        "save": {
            "content_hash": tokens["content_hash"],
            "workbook_version": tokens["workbook_version"],
            "csrf_token": mutation_token(request, project or updated.project_code, "capex-contingency"),
        },
    })


@router.get("/model-react/revenue")
async def react_revenue_contracts(request: Request, project: str):
    """Revenue/PPA contract editor projection + the canonical Save contract.

    The editor state is the SAME builder the legacy revenue contract form renders;
    the only write path remains POST /v2/workbook/revenue/contracts (composite CAS,
    bound CSRF, 409 on conflict).  No price or allocation is calculated here.
    """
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

    from app.v2.router import _build_revenue_contract_editor
    from app.workbook.financing_csrf import issue_token

    from app.workbook.bess_config import storage_edit_refusal
    refusal = storage_edit_refusal(record)

    try:
        editor = _jsonable(_build_revenue_contract_editor(pis, ws))
    except Exception:  # noqa: BLE001 - fail closed
        return _json({"ok": False, "code": "REVENUE_PROJECTION_UNAVAILABLE",
                      "message": "Revenue contracts could not be projected. Reload to refresh."}, 503)
    return _json({
        "ok": True,
        "react_workspace": {"version": REACT_WORKSPACE_VERSION},
        "project": {"code": record.project_code,
                    "protected_reference": _is_protected(record)},
        "contracts": editor,
        "bank_case_readiness": _workspace_r04_bank_readiness(ws, owner),
        "save": {"url": "/v2/workbook/revenue/contracts",
                 "method": "form",
                 # The released Revenue writer retains its plain signed token
                 # contract; this is not a bound grid-edit or financing token.
                 "csrf_token": "" if refusal else tokens["csrf_token"],
                 "content_hash": tokens["content_hash"],
                 "workbook_version": tokens["workbook_version"]},
    })



@router.post("/model-react/revenue/review")
async def react_revenue_r04_review(request: Request):
    """OD-R04-02 proposed-state REVIEW of the global P50 cap for the editor's unsaved contract book.

    Strictly read-only (no Save, no Run, no History, no write of any kind) and server-authoritative: the whole proposed book is parsed by the
    canonical contract parser and evaluated against the SAME canonical technical inputs (effective for the active scenario) with the SAME
    exact slice arithmetic the Save/Run validation uses.  Bound to the signed-in owner, the project and the current content revision
    (``stale`` is reported when the project moved on).  It is advisory: only the canonical writer commits, and it re-validates.
    """
    from app.workbook.mutation_csrf import validate_signed_form_token

    form = await request.form()
    if not validate_signed_form_token(form.get("csrf_token")):
        return _json({"ok": False, "code": "REVENUE_REVIEW_CSRF_INVALID"}, 403)
    project = str(form.get("project") or "").strip()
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
    raw = form.get("contracts")
    if not isinstance(raw, str) or len(raw) > 100_000:
        return _json({"ok": False, "code": "REVENUE_REVIEW_BOOK_INVALID", "message": "A contract book of at most 100000 characters is required."}, 422)
    stale = str(form.get("content_hash") or "") != tokens["content_hash"]
    try:
        from app.persistence.scenarios_repository import get_scenario, resolve_scenario_snapshot
        from app.workbook.input_set import ProjectInputSet
        from app.workbook.revenue_multistream import SNAPSHOT_KEY
        from domain.revenue.multistream_runtime import parse_config
        from domain.revenue.r04_global_p50_cap import R04CapValidationError

        config = parse_config(raw)
        if config is None or not getattr(config, "has_absolute_annual_quantity", False):
            return _json({"ok": True, "applicable": False, "stale": stale, "saved_content_hash": tokens["content_hash"]})
        snapshot = dict(pis.snapshot_origin)
        scenario = get_scenario(ws.active_scenario_id, ws.user_id) if ws.active_scenario_id else None
        if scenario is not None and scenario.project_id == ws.project_id and not scenario.archived and not scenario.is_base_case:
            snapshot = resolve_scenario_snapshot(snapshot, scenario.overrides)
        snapshot.pop(SNAPSHOT_KEY, None)                    # technical/timeline facts only; the proposed book is evaluated, not stored
        proposed = ProjectInputSet.from_snapshot(snapshot).to_projectinputs()
        review = config.review_global_p50_cap(proposed)
        bank_case_readiness = config.assess_bank_case_readiness(proposed).to_dict()
    except R04CapValidationError as exc:
        return _json({"ok": False, "code": exc.code, "message": str(exc), "details": exc.details, "stale": stale}, 422)
    except (ValueError, TypeError) as exc:
        return _json({"ok": False, "code": "REVENUE_REVIEW_BOOK_INVALID", "message": str(exc)[:600], "stale": stale}, 422)
    except Exception:  # noqa: BLE001 - fail closed, never a half review
        return _json({"ok": False, "code": "REVENUE_REVIEW_UNAVAILABLE", "message": "The cap review could not be computed. Reload to refresh."}, 503)
    return _json({
        "ok": True,
        "applicable": True,
        "stale": stale,
        "saved_content_hash": tokens["content_hash"],
        "review": review,
        "bank_case_readiness": bank_case_readiness,
    })


def _last_run_export_availability(record, owner) -> tuple[bool, str, str]:
    """Whether the canonical Last Run export would succeed for the ACTIVE scenario: ``(available, reason, code)``.

    Uses the same single-read resolver the export route uses (no engine, no
    write), so the React client never offers a download the server will refuse -
    for example right after selecting a scenario that has no committed Run.
    The code names the REAL refusal so the screen never claims "no committed Run"
    when one exists (a Run executed with a monthly CAPEX construction profile cannot be
    re-materialised by the Last Run export; its immutable historical export still works).
    """
    if (getattr(record, "project_origin", "") or "") != "user_created":
        return False, "Only Working Copies created by a user can be exported.", "NOT_USER_CREATED"
    try:
        from app.persistence.workspace_repository import get_workspace_state
        from app.services.export_service import resolve_canonical_last_run_from_workspace

        resolve_canonical_last_run_from_workspace(record, owner, get_workspace_state(owner, record.project_id))
    except ValueError as exc:
        text = str(exc)
        if "CAPEX_PROFILE_UNBOUND_SURFACE" in text:
            return (False, "The Last Run used a monthly CAPEX construction profile, which the Last Run export cannot re-create. "
                           "Its immutable Run record can still be exported below.", "CAPEX_PROFILE_RUN")
        if "no committed run exists" in text.lower() or "No saved working-copy state" in text:
            return False, "No committed Run exists for the active scenario.", "NO_COMMITTED_RUN"
        return (False, "The Last Run export is not available for the active scenario because its Run evidence cannot be re-bound. "
                       "Its immutable Run record can still be exported from the Run list.", "EXPORT_BINDING_UNAVAILABLE")
    except Exception:  # noqa: BLE001 - fail closed; the route itself re-validates
        return False, "The Last Run could not be read.", "READ_FAILED"
    return True, "", ""


def _last_run_history_id(record, owner, history) -> "str | None":
    """History id of the immutable row that IS the active scenario's committed Last Run (matched on the committed
    runtime snapshot id), or None.  Used only to offer that row's own immutable export when the Last Run export is closed."""
    try:
        from app.persistence.workspace_repository import get_workspace_state

        ws = get_workspace_state(owner, record.project_id)
        snapshot_id = getattr(ws, "last_runtime_snapshot_id", None) if ws is not None else None
        if not snapshot_id:
            return None
        for entry in history:
            data = entry.to_dict() if hasattr(entry, "to_dict") else dict(entry)
            if data.get("runtime_snapshot_id") == snapshot_id and data.get("history_id"):
                return str(data["history_id"])
    except Exception:  # noqa: BLE001 - the fallback is an optional convenience; never block the run list
        return None
    return None


@router.get("/model-react/runs")
async def react_run_history(request: Request, project: str):
    """Persisted Run History + the committed Last Run identity.

    Every entry comes from the canonical run-history repository (immutable
    committed evidence); unavailable fields stay null and are never substituted.
    """
    user, record, owner, failure = _resolve_project(request, project)
    if failure is not None:
        return failure
    assert record is not None and owner is not None

    from app.persistence.run_history_repository import get_run_history

    try:
        history = get_run_history(owner, record.project_id)
    except Exception:  # noqa: BLE001 - fail closed
        return _json({"ok": False, "code": "RUN_HISTORY_UNAVAILABLE",
                      "message": "Run history could not be read. Reload to refresh."}, 503)
    entries = []
    for entry in history:
        data = entry.to_dict() if hasattr(entry, "to_dict") else dict(entry)
        # Summary is an allowlist over immutable ledger identity, not the full
        # financial payload or actor identifiers. Detail/export keep their own
        # canonical authorization and persisted evidence surfaces.
        entries.append(_jsonable({key: data.get(key) for key in (
            "history_id", "project_code", "runtime_snapshot_id", "runtime_origin",
            "ran_at", "engine_version", "workbook_version", "active_scenario_id",
            "active_scenario_name", "last_runtime_scenario_id", "composite_hash",
        )}))
    export_available, export_reason, export_code = _last_run_export_availability(record, owner)
    export_fallback = None
    if not export_available and export_code in ("CAPEX_PROFILE_RUN", "EXPORT_BINDING_UNAVAILABLE"):
        fallback_id = _last_run_history_id(record, owner, history)
        if fallback_id:
            export_fallback = {"history_id": fallback_id, "url": "/v2/workbook/run-history/export"}
    return _json({
        "ok": True,
        "react_workspace": {"version": REACT_WORKSPACE_VERSION},
        "project": {"code": record.project_code,
                    "protected_reference": _is_protected(record)},
        "runs": entries,
        # WF-React-2: read-only canonical export entry points.  The Last Run
        # export always reflects the last COMMITTED Run, never unsaved or newer
        # Working Copy edits; the historical export is bound to one immutable row.
        "exports": {
            "last_run": {"url": "/v2/workbook/export", "csrf_token": mutation_token(request, project, "workbook-export"), "method": "form-download",
                         "authority": "CANONICAL_LAST_RUN",
                         "available": export_available,
                         "unavailable_reason": export_reason,
                         "unavailable_code": export_code or None,
                         # The immutable historical row that IS the Last Run, offered only when the Last Run export is closed.
                         "historical_fallback": export_fallback,
                         "note": "Exports the inputs and results of the last Run, "
                                 "not edits made since."},
            "historical": {"url": "/v2/workbook/run-history/export", "query": ["project", "history_id"],
                           "note": "One immutable committed Run; no engine execution."},
        },
        "run_contract": {"url": "/v2/workbook/run",
                         "csrf_token": _issue_csrf_token(request, project, purpose="workbook-run-v1"),
                         "method": "form",
                         "note": "Saving never runs the model; a Run starts only when you press Run model."},
    })


@router.get("/model-react/diagnostics")
async def react_diagnostics(request: Request, project: str):
    """Model Quality / diagnostics projection over the committed Last Run.

    ``build_quality_insight_safe`` is the canonical fail-closed evaluator: every
    check is evaluated from persisted evidence only; NOT RUN stays NOT RUN and a
    stale Working Copy is reported as STALE, never as current.
    """
    user, record, owner, failure = _resolve_project(request, project)
    if failure is not None:
        return failure
    assert record is not None and owner is not None
    from app.v2.diagnostics_client import diagnostics_client_payload
    from app.v2.insight_quality_projection import build_quality_insight_safe
    from app.v2.post_run_context import PostRunContextChanged, PostRunRequestContext
    from app.workbook.workbook_identity import WorkbookIdentityError

    try:
        context = PostRunRequestContext.capture(owner_id=owner, project_id=record.project_id)
        effective_inputs = None
        if context.freshness.state.value == "CURRENT":
            try:
                effective_inputs = context.inputs.to_projectinputs()
            except Exception:  # thresholds stay unbound without valid effective inputs
                pass
        from app.persistence.scenario_insight_reads import resolve_last_run_scenario
        scenario_name = resolve_last_run_scenario(
            owner, record.project_id, context.workspace.last_runtime_scenario_id).label
        projection = build_quality_insight_safe(
            context.workspace, run_state=context.freshness.state.value,
            project_inputs=effective_inputs,
            active_scenario_id=context.workspace.active_scenario_id,
            scenario_name=scenario_name or "",
            include_diagnostics=True)
        diagnostics = projection.get("diagnostics")
        from app.api.v1_1.institutional import get_run_integrity_checks
        integrity_state, integrity = get_run_integrity_checks(owner, record.project_id, context=context)
        context.validate_current()
        return _json({
            "ok": True,
            "react_workspace": {"version": REACT_WORKSPACE_VERSION},
            "project": {"code": record.project_code,
                        "protected_reference": _is_protected(record)},
            "run_state": context.freshness.state.value,
            "integrity": integrity if integrity_state == "AVAILABLE" else None,
            "insight": {k: v for k, v in projection.items() if k != "diagnostics"},
            "diagnostics": (diagnostics_client_payload(diagnostics) if isinstance(diagnostics, dict)
                            else {"state": "UNAVAILABLE", "available": False}),
        })
    except (PostRunContextChanged, WorkbookIdentityError, PermissionError):
        return _json({"ok": False, "code": "DIAGNOSTICS_UNAVAILABLE",
                      "message": "The workspace changed while diagnostics were assembled. Reload to refresh."}, 503)


@router.get("/model-react/trust")
async def react_trust(request: Request, project: str):
    """Read persisted Run integrity only; never run a regression or sign on GET.

    Reference regression and certificate issuance are separate explicit actions
    on the existing authorized canonical routes, not validation of this project.
    """
    user, record, owner, failure = _resolve_project(request, project)
    if failure is not None:
        return failure
    assert record is not None and owner is not None

    from urllib.parse import urlencode
    from app.api.v1_1.institutional import get_run_integrity_checks, get_run_identity
    from app.v2.post_run_context import PostRunContextChanged, PostRunRequestContext
    from app.v2.result_status import last_run_matches_active_scenario
    from app.workbook.workbook_identity import WorkbookIdentityError

    try:
        context = PostRunRequestContext.capture(owner_id=owner, project_id=record.project_id)
        identity_state, identity = get_run_identity(owner, record.project_id, context=context)
        integrity_state, integrity = get_run_integrity_checks(owner, record.project_id, context=context)
        has_run = identity_state == "AVAILABLE" and context.freshness.has_runtime
        matches_active = last_run_matches_active_scenario(context.workspace, owner) is True
        integrity_visible = integrity_state == "AVAILABLE" and has_run and matches_active
        query = urlencode({"project": record.project_code})
        validation = {
            "state": "DEFERRED" if has_run else "UNAVAILABLE",
            "reason": "EXPLICIT_REFERENCE_REGRESSION_REQUIRED" if has_run else "COMMITTED_LAST_RUN_REQUIRED",
            "authority": "REFERENCE_REGRESSION_CHECK",
            "scope": "Pinned canonical reference regression only; not validation of this Working Copy or its Run.",
            "load_url": f"/v2/workbook/trust/validation?{query}" if has_run else None,
            "not_verify": True,
        }
        certificate = {
            "state": "DEFERRED" if has_run else "UNAVAILABLE",
            "reason": "EXPLICIT_CERTIFICATE_REQUEST_REQUIRED" if has_run else "COMMITTED_LAST_RUN_REQUIRED",
            "authority": "SIGNED_RUN_CERTIFICATE",
            "scope": "Provenance only; availability and signing-key readiness are not established by this read.",
            "load_url": f"/v2/workbook/trust/certificate?{query}" if has_run else None,
            "not_verify": True,
        }
        context.validate_current()
        return _json({
            "ok": True,
            "react_workspace": {"version": REACT_WORKSPACE_VERSION},
            "project": {"code": record.project_code,
                        "protected_reference": _is_protected(record)},
            "run_state": context.freshness.state.value,
            "identity": identity if identity_state == "AVAILABLE" else None,
            "integrity": integrity if integrity_visible else None,
            "certificate": certificate,
            "validation": validation,
        })
    except (PostRunContextChanged, WorkbookIdentityError, PermissionError):
        return _json({"ok": False, "code": "TRUST_UNAVAILABLE",
                      "message": "The workspace changed while trust evidence was assembled. Reload to refresh."}, 503)


# ───────────────────── UX-07: scenario management & compare ─────────────────────
#
# Scenario management projects the canonical scenario records; every mutation
# (create/select/rename/archive) stays on the existing canonical form routes.
# The compare projection lists ASSUMPTION-LEVEL differences (override keys and
# values) and the persisted Run identity of each side; financial KPI deltas are
# NOT computed here — statements/results come from the persisted evidence
# projections, and a missing comparable side is reported unavailable, never zero.

_REACT_SCENARIO_SHEET = "debt"  # kept for reference; scenarios are not registry fields


@router.get("/model-react/scenarios")
async def react_scenarios(request: Request, project: str):
    """Scenario records + the active scenario, projected from the canonical
    scenario repository.  Mutations remain on the canonical form routes:
    POST /v2/workbook/scenarios/{create,select,rename,archive}."""
    user, record, owner, failure = _resolve_project(request, project)
    if failure is not None:
        return failure
    assert record is not None and owner is not None
    ws, failure = _workspace_or_404(record, owner)
    if failure is not None:
        return failure

    from app.persistence.scenarios_repository import list_scenarios
    from app.workbook import bess_config

    storage_refusal = bess_config.storage_edit_refusal(record)

    def scenario_token(operation: str) -> str:
        return "" if storage_refusal else mutation_token(request, project, operation)

    try:
        records = list_scenarios(owner, record.project_id, include_archived=True)
    except Exception:  # noqa: BLE001 - fail closed
        return _json({"ok": False, "code": "SCENARIOS_UNAVAILABLE",
                      "message": "Scenarios could not be read. Reload to refresh."}, 503)
    from app.v2.scenario_presentation import OVERRIDE_EDITOR_FIELDS
    from app.workbook.scenario_override_authority import supported_editor_fields

    # What a scenario may actually override, read from the same canonical authority the override editor
    # and the Run use.  Everything else inherits from the Working Copy.
    supported_keys = set(supported_editor_fields())
    override_capability = [{"field_id": key, "label": label, "unit": unit}
                           for key, label, unit in OVERRIDE_EDITOR_FIELDS if key in supported_keys]
    scenarios = [{
        "scenario_id": r.scenario_id,
        "name": r.scenario_name,
        "is_base_case": bool(r.is_base_case),
        "archived": bool(r.archived),
        "override_count": len(r.overrides or {}),
        "updated_at": _jsonable(getattr(r, "updated_at", None)),
        "active": r.scenario_id == ws.active_scenario_id,
    } for r in records]
    return _json({
        "ok": True,
        "react_workspace": {"version": REACT_WORKSPACE_VERSION},
        "project": {"code": record.project_code,
                    "protected_reference": _is_protected(record),
                    **({"read_only_reason": storage_refusal.message} if storage_refusal else {})},
        "active_scenario_id": ws.active_scenario_id,
        "active_scenario_name": ws.active_scenario_name,
        "scenarios": scenarios,
        "override_capability": {"supported": override_capability},
        "mutations": {
            "create": {"url": "/v2/workbook/scenarios/create", "csrf_token": scenario_token("scenario-create"), "fields": ["project", "scenario_name"]},
            "select": {"url": "/v2/workbook/scenarios/select", "csrf_token": scenario_token("scenario-select"), "fields": ["project", "scenario_id"]},
            "rename": {"url": "/v2/workbook/scenarios/rename", "csrf_token": scenario_token("scenario-rename"), "fields": ["project", "scenario_id", "new_name"]},
            "archive": {"url": "/v2/workbook/scenarios/archive", "csrf_token": scenario_token("scenario-archive"), "fields": ["project", "scenario_id"]},
            "note": "Creating, selecting, renaming or archiving a scenario NEVER starts a Run.",
        },
    })


@router.get("/model-react/scenario-compare")
async def react_scenario_compare(request: Request, project: str, scenario_id: str = ""):
    """Assumption-level compare between the canonical Base Case snapshot and the
    EFFECTIVE resolved scenario inputs.

    Resolution goes through ``resolve_scenario_snapshot`` — the established
    canonical authority: an override replaces its Base value only for keys in
    ``SCENARIO_INPUT_FIELDS``; every other key inherits, so a newly created
    scenario with empty overrides reports ZERO differences.  An explicitly
    overridden zero is distinguished from an absent override by the
    ``explicitly_overridden`` flag.  Persisted Run identities are attributed per
    side from the immutable run history (``active_scenario_id``); a side with no
    committed Run is UNAVAILABLE and never borrows the other side's Last Run.
    Financial KPI deltas are not computed in the browser.
    """
    user, record, owner, failure = _resolve_project(request, project)
    if failure is not None:
        return failure
    assert record is not None and owner is not None
    ws, failure = _workspace_or_404(record, owner)
    if failure is not None:
        return failure

    from app.persistence._helpers import SCENARIO_INPUT_FIELDS
    from app.persistence.run_history_repository import get_run_history
    from app.persistence.scenarios_repository import get_scenario, resolve_scenario_snapshot

    scenario = get_scenario(scenario_id, owner) if scenario_id else None
    if scenario_id and (scenario is None or scenario.project_id != record.project_id or scenario.archived):
        # Foreign and archived scenarios are denied outright (404: not a
        # comparable case of this project).
        return _json({"ok": False, "code": "SCENARIO_NOT_FOUND"}, 404)

    base_snapshot = dict(ws.draft_snapshot or {})
    overrides = dict(scenario.overrides or {}) if scenario is not None else {}
    from app.workbook.interest_tax_config import SNAPSHOT_KEY as interest_tax_key, describe_saved_config
    effective = resolve_scenario_snapshot(base_snapshot, overrides)

    from app.v2.scenario_presentation import OVERRIDE_EDITOR_FIELDS

    editor_labels = {key: (label, unit) for key, label, unit in OVERRIDE_EDITOR_FIELDS}
    differences = []
    for key in sorted(SCENARIO_INPUT_FIELDS):
        if key == interest_tax_key:
            if base_snapshot.get(key) != effective.get(key):
                differences.append({
                    "field_id": "interest-tax",
                    "label": "Interest deductibility",
                    "unit": "",
                    "base_value": describe_saved_config(base_snapshot.get(key)),
                    "scenario_value": describe_saved_config(effective.get(key)),
                    "explicitly_overridden": key in overrides,
                    "scenario_only": key not in base_snapshot and key in overrides,
                })
            continue
        base_value = base_snapshot.get(key)
        scenario_value = effective.get(key)
        if scenario_value != base_value:
            differences.append({
                "field_id": key,
                "label": editor_labels[key][0] if key in editor_labels else None,
                "unit": editor_labels[key][1] if key in editor_labels else None,
                "base_value": _jsonable(base_value),
                "scenario_value": _jsonable(scenario_value),
                "explicitly_overridden": key in overrides,
                "scenario_only": base_value is None and key in overrides,
            })

    # Persisted Run identities, attributed per side from the immutable history.
    try:
        history = get_run_history(owner, record.project_id)
        entries = [entry.to_dict() if hasattr(entry, "to_dict") else dict(entry) for entry in history]
    except Exception:  # noqa: BLE001 - evidence read fails closed to UNAVAILABLE
        entries = None
    def _runs_for(sid: Optional[str]) -> list[dict[str, Any]]:
        if entries is None:
            return []
        if sid is None:
            return [e for e in entries if not e.get("active_scenario_id")]
        return [e for e in entries if e.get("active_scenario_id") == sid]

    scenario_side_runs = _runs_for(scenario.scenario_id) if scenario is not None else []
    latest = scenario_side_runs[0] if scenario_side_runs else None
    scenario_run_evidence = (
        {"snapshot_id": latest.get("runtime_snapshot_id"), "ran_at": latest.get("ran_at"),
         "history_id": latest.get("history_id"), "state": "AVAILABLE"} if latest
        else {"state": "UNAVAILABLE", "note": "No committed Run exists for this scenario."}
        if entries is not None
        else {"state": "UNAVAILABLE", "note": "Run history could not be read."}
    )
    return _json({
        "ok": True,
        "react_workspace": {"version": REACT_WORKSPACE_VERSION},
        "project": {"code": record.project_code,
                    "protected_reference": _is_protected(record)},
        "base": {"label": f"Project / {ws.active_scenario_name or 'Base Case'}",
                 "scenario_id": ws.active_scenario_id,
                 "run_evidence": {"state": "UNAVAILABLE",
                                  "note": "The project itself has no Run of its own. Each Run is "
                                          "shown against the scenario it was run under; see Run history."}},
        "scenario": ({"label": scenario.scenario_name, "scenario_id": scenario.scenario_id,
                      "archived": bool(scenario.archived),
                      "override_count": len(overrides),
                      "run_evidence": scenario_run_evidence} if scenario is not None else None),
        "differences": differences,
        "kpi_compare": {"available": False,
                        "reason": "KPI differences between scenarios are not calculated here. Each scenario's "
                                  "results come from its own committed Run; run the scenario to get them."},
    })


@router.get("/model-react/scenario-overrides")
async def react_scenario_overrides(request: Request, project: str, scenario_id: str):
    """Override-editor projection for ONE non-base scenario.

    Lists exactly the fields the canonical Run applies (`supported_editor_fields`),
    each with its Working Copy value, the persisted override (if any) and whether
    the effective value is inherited or overridden.  Other overrides stay out of
    the editor.  Read-only: edits go through the canonical
    /v2/workbook/scenarios/{update-overrides,remove-override} routes.
    """
    user, record, owner, failure = _resolve_project(request, project)
    if failure is not None:
        return failure
    assert record is not None and owner is not None
    ws, failure = _workspace_or_404(record, owner)
    if failure is not None:
        return failure

    from app.persistence.scenarios_repository import get_scenario
    from app.v2.scenario_presentation import OVERRIDE_EDITOR_FIELDS
    from app.workbook import bess_config
    from app.workbook.interest_tax_config import SNAPSHOT_KEY as interest_tax_key
    from app.workbook.scenario_override_authority import supported_editor_fields

    scenario = get_scenario(scenario_id, owner)
    if scenario is None or scenario.project_id != record.project_id or scenario.archived:
        return _json({"ok": False, "code": "SCENARIO_NOT_FOUND"}, 404)
    base = dict(ws.draft_snapshot or {})
    overrides = dict(scenario.overrides or {})
    supported = set(supported_editor_fields())
    fields = [{
        "field_id": key, "label": label, "unit": unit,
        "base_value": _jsonable(base.get(key)),
        "override_value": _jsonable(overrides[key]) if key in overrides else None,
        "overridden": key in overrides,
    } for key, label, unit in OVERRIDE_EDITOR_FIELDS if key in supported]
    storage_refusal = bess_config.storage_edit_refusal(record)
    editable = not scenario.is_base_case and not _is_protected(record) and not storage_refusal
    return _json({
        "ok": True,
        "react_workspace": {"version": REACT_WORKSPACE_VERSION},
        "project": {"code": record.project_code, "protected_reference": _is_protected(record)},
        "scenario": {"scenario_id": scenario.scenario_id, "name": scenario.scenario_name,
                     "is_base_case": bool(scenario.is_base_case)},
        "editable": editable,
        "fields": fields,
        "interest_tax_override": interest_tax_key in overrides,
        "unsupported_override_keys": sorted(k for k in overrides if k != interest_tax_key and k not in supported),
        "mutations": {
            "update": {"url": "/v2/workbook/scenarios/update-overrides", "csrf_token": "" if storage_refusal else mutation_token(request, project, "scenario-update-overrides"), "fields": ["project", "scenario_id", "<field_id>"]},
            "remove": {"url": "/v2/workbook/scenarios/remove-override", "csrf_token": "" if storage_refusal else mutation_token(request, project, "scenario-remove-override"), "fields": ["project", "scenario_id", "field"]},
            "note": "A scenario can override only the assumptions listed here; any other override is refused. "
                    "Saving an override never runs the model.",
        },
    })


# ───────────────────────────── PR-U2b: OPEX lines by year (read-only, own module) ─────────────────────────────
# A read-only GET over the same OPEX view model as the group projection. Its own section, outside the historical RC-M and RC-UX blocks.
from app.v2.react_opex_lines import router as _u2_opex_lines_router  # noqa: E402
from app.v2.react_revenue_curves import router as _finco57_revenue_curves_router  # noqa: E402
from app.v2.react_equity_shl import router as _finco58_equity_shl_router  # noqa: E402

router.include_router(_u2_opex_lines_router)
router.include_router(_finco57_revenue_curves_router)
router.include_router(_finco58_equity_shl_router)


# ───────────────────────────── RC-M: React adapters (own modules) ─────────────────────────────
# New Project wizard, Sensitivity, Goal Seek, Financing Studio and Investors: authenticated JSON adapters over the canonical creation, sensitivity-matrix,
# goal-seek and Debt-sheet authorities (no new authority).  Each lives in its own module, so this pinned file changes by exactly these includes.
from app.v2.react_analysis import router as _analysis_router  # noqa: E402
from app.v2.react_financing import router as _financing_router  # noqa: E402
from app.v2.react_goal_seek import router as _goal_seek_router  # noqa: E402
from app.v2.react_investors import router as _investors_router  # noqa: E402
from app.v2.react_new_project import router as _new_project_router  # noqa: E402

router.include_router(_new_project_router)
router.include_router(_analysis_router)
router.include_router(_goal_seek_router)
router.include_router(_financing_router)
router.include_router(_investors_router)


# ───────────────────────────── RC-UX: React adapters (single aggregator) ─────────────────────────────
# Run compare, CAPEX studio, import workspace, reporting: read-only / canonical-writer adapters registered in app/v2/react_rcux.py.
from app.v2.react_rcux import router as _rcux_router  # noqa: E402

router.include_router(_rcux_router)

from app.v2.react_interest_tax import router as _interest_tax_router  # noqa: E402

router.include_router(_interest_tax_router)

from app.v2.react_scenario_grid import router as _scenario_grid_router  # noqa: E402

router.include_router(_scenario_grid_router)
