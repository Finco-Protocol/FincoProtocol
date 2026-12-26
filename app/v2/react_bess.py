"""React JSON projection for the native standalone BESS contract editor.

Read-only presentation adapter over the EXISTING canonical authorities:

* the contract itself is persisted ONLY by the existing transactional writer
  (``POST /v2/workbook/bess/save`` -> ``revenue_contracts_service.save_contracts``: owner / protected-reference /
  scenario / composite-CAS / base-token checks inside ``BEGIN EXCLUSIVE``);
* every number shown after a Run is read back from the committed ``last_runtime_summary`` (the Run's own immutable
  evidence), never recomputed here;
* nothing in this module saves, runs or calculates anything. An unsaved project shows a labelled generic starting document
  (never persisted by a read; the user must acknowledge and Save it).

The projection is available only while ``bess_config.ACTIVATION_ENABLED`` is the literal released switch. While it is closed the
route answers a typed refusal, so the React panel can only ever show a lifecycle that actually works.
"""
from __future__ import annotations

import json
from datetime import date, timedelta
from typing import Any

from fastapi import APIRouter, Request

from app.v2.react_workspace_router import (
    _identity_tokens, _is_protected, _json, _resolve_project, _workspace_or_404,
)
from app.workbook import bess_config
from app.persistence.scenarios_repository import list_scenarios
from app.workbook.financing_csrf import issue_token as _issue_csrf_token
from app.workbook.registry import WORKBOOK

router = APIRouter()

# Exact, human-readable boundary of the released slice (shown in the panel; the server refusals below are the authority).
SUPPORTED_SCOPE = (
    "Standalone grid-connected battery with a user-declared fixed daily (24 UTC rows) or explicit hourly dispatch plan.",
    "Explicit prices, grid charges and auxiliary load in EUR/MWh; no price forecast and no dispatch optimisation.",
    "Semiannual operating calendar; the plan must cover the complete operating horizon.",
    "Financing (candidate, release closed): Senior debt sized by the existing solver + ordinary sponsor equity (no shareholder "
    "loan), or an explicitly selected all-equity structure (0 % gearing, no Senior facility).",
    "Costs (candidate, release closed): total-only CAPEX/OPEX (existing inputs) or explicitly itemized Storage CAPEX and fixed "
    "OPEX lines; dispatch-related costs stay in the battery contract.",
)
UNSUPPORTED_SCOPE = (
    ("BESS_POST_COD_ACCOUNTING_RELEASE_CLOSED", "Augmentation / replacement events"),
    ("BESS_INVENTORY_FINANCIAL_BASIS_UNRESOLVED", "Non-zero initial or terminal stored energy"),
    ("BESS_DUPLICATE_REVENUE_AUTHORITY", "PPA, certificates or multistream revenue beside the battery"),
    ("BESS_HYBRID_NOT_SUPPORTED", "Hybrid generation + storage"),
    ("BESS_NUMBER", "Negative prices (and any non-finite or negative number)"),
    ("NO_DEBT_CAPACITY", "Failed Senior debt sizing under the Senior debt structure (refused at Run; never converted to all "
                         "equity, which must be selected explicitly)"),
    ("BESS_COST_NON_DEPRECIABLE_UNSUPPORTED", "Non-depreciable hard CAPEX lines and a separate tax life"),
)
LIMITS = {"max_horizon_hours": 300_000, "max_contract_bytes": 2_001_000, "calendar": "SEMIANNUAL"}
_PERIOD_AUDIT_KEYS = (
    "period_index", "cash_date", "hours", "gross_sale_revenue_keur", "charging_purchase_cost_keur",
    "auxiliary_purchase_cost_keur", "grid_import_charge_keur", "grid_export_charge_keur", "variable_om_keur",
    "net_after_variable_om_keur", "dc_throughput_mwh", "grid_import_mwh", "grid_export_mwh",
    "opening_energy_mwh", "closing_energy_mwh", "closing_soh", "cumulative_efc", "max_energy_residual_mwh",
)
_HOURS_METHOD_KEYS = ("battery_hours_method", "first_hour_utc", "last_hour_utc")      # only a Run that includes the last day


def _closed():
    return _json({"ok": False, "code": "BESS_FINANCIAL_ACTIVATION_RELEASE_CLOSED",
                  "message": "Standalone Storage/BESS financial modelling is not released."}, 404)


def _operating_periods(snapshot: dict) -> tuple:
    """The operating periods of the project's own calendar for the dates in ``snapshot``."""
    from app.workbook.exact_dates import operating_periods

    cod = date.fromisoformat(str(snapshot.get("cod_date") or "2031-01-01"))
    months = int(snapshot.get("construction_months") or 12)
    horizon = int(snapshot.get("horizon_years") or 25)
    return operating_periods(cod, months, horizon, snapshot)


def _starting_contract(snapshot: dict) -> dict:
    """Generic illustrative starting document over the project's real operating axis (never saved by a read)."""
    from domain.bess.synthetic import example

    horizon = int(snapshot.get("horizon_years") or 25)
    axis = _operating_periods(snapshot)
    from app.workbook import calculation_methods
    from domain.bess.calendar_v2 import SETTLE_BEFORE_PERIOD_END_DAY, SETTLE_THROUGH_PERIOD_END_DAY, operating_end
    from app.workbook import exact_dates
    policy = (SETTLE_THROUGH_PERIOD_END_DAY if calculation_methods.BESS_CALENDAR_V2_ACTIVATION_ENABLED
              and (calculation_methods.BESS_CALENDAR_V2_FOR_NEW_PROJECTS or exact_dates.uses(snapshot)) else SETTLE_BEFORE_PERIOD_END_DAY)
    config = example(axis[0].start_date.isoformat() + "T00:00:00Z",
                     operating_end(axis[-1].end_date, policy).strftime("%Y-%m-%dT%H:%M:%SZ"))
    config["settlement_policy"] = policy
    config["battery"]["useful_life_years"] = horizon
    # The declared project discharge power sizes the generic 1 MW starting document linearly (power and energy keep the duration).
    try:
        ratio = float(snapshot.get("capacity_mw") or 1.0)
    except (TypeError, ValueError):
        ratio = 1.0
    if ratio > 0 and ratio != 1.0:
        battery = config["battery"]
        for key in ("charge_power_mw", "discharge_power_mw", "grid_import_limit_mw", "grid_export_limit_mw",
                    "installed_energy_mwh", "usable_energy_mwh"):
            battery[key] = round(battery[key] * ratio, 9)
        for row in config["dispatch"]:
            for key in ("charge_mw", "discharge_mw", "auxiliary_grid_mw"):
                row[key] = round(row[key] * ratio, 9)
    return {"version": 1, "configuration": config, "variable_om_eur_per_dc_mwh": 0}


def _effective_raw(ws, owner: str):
    from app.persistence.scenarios_repository import get_scenario

    raw = (ws.draft_snapshot or {}).get(bess_config.SNAPSHOT_KEY)
    selected = get_scenario(ws.active_scenario_id, owner) if ws.active_scenario_id else None
    if selected is not None and selected.project_id == ws.project_id and not selected.archived:
        raw = (selected.overrides or {}).get(bess_config.SNAPSHOT_KEY, raw)
    return raw


def _contract_sha(raw) -> str | None:
    """Canonical digest of the effective contract (None when no contract is saved) - the editor's contract identity."""
    import hashlib
    if not raw:
        return None
    try:
        return hashlib.sha256(bess_config.canonical_json(raw).encode("utf-8")).hexdigest()
    except ValueError:
        return None


def _evidence(ws, effective_raw, *, composite_hash: str) -> dict[str, Any]:
    """Committed Last Run evidence only; absent values stay absent (never zero).

    Freshness is the CANONICAL ``resolve_runtime_freshness`` verdict over the full workbook identity (inputs, costs, financing,
    scenario, contract), never a contract-only comparison. ``input_contract_matches_saved`` is kept as a clearly narrower
    detail: whether the contract recorded by the Last Run equals the contract the editor shows. ``last_run_scenario_id`` is
    reported so a Run that belongs to another scenario is never presented as this scenario's result.
    """
    from app.workbook.runtime_authority import resolve_runtime_freshness

    summary = ws.last_runtime_summary or {}
    rows = summary.get("bess_operating_audit") or []
    periods = [{**{key: row.get(key) for key in _PERIOD_AUDIT_KEYS}, **{key: row[key] for key in _HOURS_METHOD_KEYS if key in row}} for row in rows if isinstance(row, dict)]
    matches = False
    if periods and summary.get("bess_input_contract") and effective_raw:
        try:
            matches = (bess_config.canonical_json(summary["bess_input_contract"]) == bess_config.canonical_json(effective_raw))
        except ValueError:
            matches = False
    freshness = resolve_runtime_freshness(ws, current_composite_hash=composite_hash)
    run_scenario = getattr(ws, "last_runtime_scenario_id", None) or None
    active_scenario = getattr(ws, "active_scenario_id", None) or None
    return {"present": bool(periods), "periods": periods, "input_contract_matches_saved": matches,
            "freshness": freshness.state.value, "snapshot_id": getattr(ws, "last_runtime_snapshot_id", None) or "",
            "last_run_scenario_id": run_scenario, "same_scenario_as_editor": run_scenario == active_scenario}


@router.get("/model-react/bess")
async def react_bess(request: Request, project: str):
    if not bess_config.ACTIVATION_ENABLED:
        return _closed()
    user, record, owner, failure = _resolve_project(request, project)
    if failure is not None:
        return failure
    assert record is not None and owner is not None
    from app.persistence.projects_repository import CREATE_REQUEST_KEY

    create_state = str(((record.replay_metadata or {}).get(CREATE_REQUEST_KEY) or {}).get("state") or "COMPLETE")
    if create_state != "COMPLETE":     # an interrupted create is never shown as a project (it is hidden from the library too)
        return _json({"ok": False, "code": "BESS_PROJECT_NOT_READY",
                      "message": "This project was not fully created. Create it again from the New Project wizard."}, 409)
    if (record.project_type or "").strip().lower() != "storage":
        return _json({"ok": False, "code": "BESS_STANDALONE_SCOPE_REQUIRED"}, 409)
    from app.workbook.revenue_contracts_service import read_document_token

    # One consistent snapshot: the contract, the composite CAS hash and the base token are three reads. They are accepted only
    # when the hash and base token read BEFORE the workspace equal those read AFTER it (a competing Save in between changes
    # one of them); otherwise retry, and refuse rather than pair an old contract with a new CAS identity.
    for _attempt in range(4):
        tokens, failure = _identity_tokens(record, owner)
        if failure is not None:
            return failure
        base_token = read_document_token(owner, record.project_id, bess_config.FIELD_ID)
        ws, failure = _workspace_or_404(record, owner)
        if failure is not None:
            return failure
        raw = _effective_raw(ws, owner)
        tokens_after, failure = _identity_tokens(record, owner)
        if failure is not None:
            return failure
        if (tokens_after["content_hash"] == tokens["content_hash"]
                and read_document_token(owner, record.project_id, bess_config.FIELD_ID) == base_token):
            break
    else:
        return _json({"ok": False, "code": "BESS_STATE_MOVING",
                      "message": "The project changed while it was being read. Reload to refresh."}, 409)
    try:
        if raw:
            contract = json.loads(bess_config.canonical_json(raw))
        else:
            contract = _starting_contract(ws.draft_snapshot or {})
    except Exception:  # noqa: BLE001 - fail closed: never present an unvalidated document as the saved one
        return _json({"ok": False, "code": "BESS_CONTRACT_UNAVAILABLE",
                      "message": "The Storage contract could not be read. Reload to refresh."}, 503)
    from app.workbook import calculation_methods as methods
    readonly = (_is_protected(record) or owner != user.user_id
                or not bess_config.storage_creator_provenance(record))   # FINCO53G D6: dedicated Create only
    return _json({
        "ok": True,
        "project": {"code": record.project_code, "protected_reference": _is_protected(record), "read_only": readonly},
        "contract": contract,
        "starting_values": not raw,
        "supported_scope": list(SUPPORTED_SCOPE),
        "unsupported": [{"code": c, "label": label} for c, label in UNSUPPORTED_SCOPE],
        "limits": {**LIMITS, **({"hourly_plan": True} if methods.BESS_HOURLY_PLAN_ACTIVATION_ENABLED else {})},
        "evidence": _evidence(ws, raw, composite_hash=tokens["content_hash"]),
        "identity": {"project": record.project_code, "scenario_id": getattr(ws, "active_scenario_id", None) or None,
                     "composite_hash": tokens["content_hash"], "contract_sha256": _contract_sha(raw)},
        "save": {"url": "/v2/workbook/bess/save", "method": "form",
                 "csrf_token": _issue_csrf_token(request, record.project_code, purpose=bess_config.CONTRACT_SAVE_CSRF_PURPOSE),
                 "content_hash": tokens["content_hash"], "workbook_version": tokens["workbook_version"],
                 "contracts_base_token": base_token},
        # FINCO53C (closed candidate): the Storage financing structure and tax inputs as saved (read-only here; edited
        # through the typed Project Setup / Debt / Tax fields), and the Run confirmation endpoint. Nothing is derived.
        "run_inputs": _run_inputs(ws.draft_snapshot or {}, ws, owner),
        # FINCO53D (closed candidate): total-only vs explicitly itemized Storage CAPEX / fixed OPEX, saved input vs Last Run.
        "costs": _costs(request, record, ws, tokens, readonly),
        # FINCO53C-A: the structure and its gearing are only valid TOGETHER (ALL_EQUITY needs an explicit 0 %), so the panel
        # saves both in ONE all-or-none canonical Save All (same CAS, bound token, idempotent request id). Never a Run.
        "structure_save": (None if readonly or not bess_config.ACTIVATION_ENABLED else {
            "url": "/v2/workbook/save-all",
            "csrf_token": _issue_csrf_token(request, record.project_code, purpose="model-save-all-v1"),
            "content_hash": tokens["content_hash"], "workbook_version": tokens["workbook_version"],
            "scenario_id": getattr(ws, "active_scenario_id", None) or None,
            "mode_field": "project_setup.bess.financing_mode", "gearing_field": "debt.senior.gearing_pct"}),
    })


_DATE_FIELDS = {"cod_date": "The start of operation", "construction_months": "The months of building", "horizon_years": "The years of operation"}


#: The limit of the field itself, so that this preview never refuses what the Save accepts.
_BUILDING_MONTHS = int(WORKBOOK.field("project_setup.technical.construction_months").max_value)


def _typed_dates(params) -> dict[str, str]:
    """The three date fields as typed, checked before any calendar is made from them."""
    out: dict[str, str] = {}
    for key, name in _DATE_FIELDS.items():
        text = (params.get(key) or "").strip()
        if not text:
            continue
        try:
            if key == "cod_date":
                text = date.fromisoformat(text).isoformat()
            else:
                number = float(text)
                if number != int(number) or not 1 <= number <= (_BUILDING_MONTHS if key == "construction_months" else bess_config.STORAGE_MAX_HORIZON_YEARS):
                    raise ValueError
                text = str(int(number))
        except (ValueError, OverflowError):
            limit = f" A battery project can run for at most {bess_config.STORAGE_MAX_HORIZON_YEARS} years." if key == "horizon_years" else ""
            raise ValueError(f"{name} cannot be used for the battery plan.{limit}") from None
        out[key] = text
    from app.workbook import exact_dates
    choice = (params.get("calendar") or "").strip()
    if choice:
        if choice != exact_dates.EXACT_DATES_VERSION or not (exact_dates.released() and exact_dates.covers("storage")):
            raise ValueError("Exact operating dates are not available for this project.")
        out[exact_dates.SNAPSHOT_KEY] = choice
    return out


@router.get("/model-react/bess/plan-dates")
async def react_bess_plan_dates(request: Request, project: str):
    """What other operating dates mean for the battery plan as it is saved. Reads only: nothing is stored, run, repeated or filled in here.

    A 24-hour plan repeats every day by its own rule, so it needs only its two dates. A plan with a price for every hour is never moved,
    repeated or cut: the hours it does not have are named and the change is refused."""
    if not bess_config.ACTIVATION_ENABLED:
        return _closed()
    _user, record, owner, failure = _resolve_project(request, project)
    if failure is not None:
        return failure
    assert record is not None and owner is not None
    if (record.project_type or "").strip().lower() != "storage":
        return _json({"ok": False, "code": "BESS_STANDALONE_SCOPE_REQUIRED", "message": "This is not a battery project."}, 409)
    ws, failure = _workspace_or_404(record, owner)
    if failure is not None:
        return failure
    from app.workbook import exact_dates
    from domain.bess.calendar_v2 import SETTLE_THROUGH_PERIOD_END_DAY, operating_end, operating_windows, policy_of
    from domain.bess.contracts import DispatchMode
    from finco_core.inputs.bess_calendar import parse_native_contract

    snapshot, raw = dict(ws.draft_snapshot or {}), _effective_raw(ws, owner)
    try:
        typed = _typed_dates(request.query_params)
    except ValueError as exc:
        return _json({"ok": False, "code": "BESS_PLAN_DATES_INVALID", "message": str(exc)}, 422)
    try:
        config = parse_native_contract(raw or json.dumps(_starting_contract(snapshot))).configuration
        axis = _operating_periods({**snapshot, **typed})
        dated = {**snapshot, **typed}
        policy = SETTLE_THROUGH_PERIOD_END_DAY if exact_dates.uses(dated) else policy_of(config)
        start, end = operating_windows(axis, policy)[0][0], operating_end(axis[-1].end_date, policy)
        windows = operating_windows(axis, policy)
        scenarios = [s for s in list_scenarios(owner, record.project_id) if not s.is_base_case]
        active = next((s for s in scenarios if s.scenario_id == ws.active_scenario_id), None)
        moved = active is not None and bool(typed) and [(p.start_date, p.end_date) for p in _operating_periods(snapshot)] != [(p.start_date, p.end_date) for p in axis]
    except (ValueError, OverflowError, IndexError):
        return _json({"ok": False, "code": "BESS_PLAN_DATES_INVALID", "message": "These dates cannot be used for the battery plan."}, 422)

    hours = lambda a, b: max(0, int((b - a).total_seconds() // 3600))  # noqa: E731
    stamp = lambda at: at.strftime("%Y-%m-%dT%H:%M:%SZ")  # noqa: E731
    kept = lambda a, b: hours(max(a, config.start), min(b, config.end))  # noqa: E731

    def without(a, b, c, d):
        """The parts of [a, b) outside [c, d)."""
        parts = [(a, min(b, c)), (max(a, d), b)] if a < d and c < b else [(a, b)]
        return [{"start": stamp(x), "end": stamp(y), "hours": hours(x, y)} for x, y in parts if x < y]

    hourly = config.mode is DispatchMode.EXPLICIT_HOURLY
    needed = hours(start, end)
    blocked = ""
    if moved:
        blocked = f"The scenario {active.scenario_name} is in use. The dates belong to the whole project, so open Base to change them."
    elif any(o.start < start or o.end > end for o in config.outages) or any(not start <= e.at < end for e in config.events):
        blocked = "The plan has planned stops outside the new dates. FINCO does not move or remove them."
    elif hourly and (config.start, config.end) != (start, end):
        blocked = (f"This plan has its own price for every hour. It has {kept(start, end):,} of the {needed:,} hours of the new dates. "
                   "FINCO does not make up, repeat or drop hours. Keep the present dates.")
    return _json({
        "ok": True, "contract_sha256": _contract_sha(raw), "dates": typed, "mode": "hourly" if hourly else "daily",
        "present": {"start": stamp(config.start), "end": stamp(config.end)}, "required": {"start": stamp(start), "end": stamp(end)},
        "changed": moved or (config.start, config.end) != (start, end) or policy != policy_of(config), "blocked": blocked,
        **({"settlement_policy": policy} if policy != policy_of(config) else {}),
        "own_plans": [s.scenario_name for s in scenarios if s is not active and (s.overrides or {}).get(bess_config.SNAPSHOT_KEY)],
        "hours": {"present": hours(config.start, config.end), "required": needed, "kept": kept(start, end)},
        "added": without(start, end, config.start, config.end), "removed": without(config.start, config.end, start, end),
        "periods": [{"start": stamp(a), "end": stamp(b), "hours": hours(a, b), "kept": kept(a, b)} for a, b in windows],
        "years": int((typed.get("horizon_years") or snapshot.get("horizon_years") or 25)), "battery_life_years": config.battery.useful_life_years,
    })


def _run_inputs(snapshot: dict, ws=None, owner=None) -> dict:
    from app.workbook import bess_config
    raw_mode = snapshot.get(bess_config.FINANCING_MODE_KEY)
    raw_mode = "" if raw_mode is None else str(raw_mode).strip()
    cit = snapshot.get("tax_corporate_rate_pct")
    active = getattr(ws, "active_scenario_id", None) or None
    is_base, scope_known = True, True
    if active:
        from app.persistence.scenarios_repository import get_scenario
        rec = get_scenario(active, owner)
        # A missing / archived / foreign active scenario is NOT the base case (Run and the endpoint refuse it): unreadable.
        scope_known = bool(rec is not None and not rec.archived
                           and getattr(rec, "project_id", None) == getattr(ws, "project_id", None))
        is_base = bool(scope_known and rec.is_base_case)
    scope = bess_config.confirmation_scope(active, is_base)
    try:
        scopes = bess_config.confirmation_map(snapshot.get(bess_config.RUN_CONFIRMATION_KEY))
        readable = scope_known
    except ValueError:
        scopes, readable = {}, False
    return {
        "financing_mode": raw_mode or bess_config.SENIOR_DEBT,
        "financing_mode_explicit": bool(raw_mode),
        "gearing_pct": snapshot.get("gearing_pct"),
        "cit_rate_pct": None if cit is None or str(cit).strip() == "" else str(cit),
        "tax_template": bess_config.TAX_TEMPLATE_DISCLOSURE,
        "confirmation_saved": scope in scopes,
        "confirmation": {"scope": scope, "digest": scopes.get(scope), "readable": readable},
        "confirm_url": "/v2/workbook/bess/run-confirmation",
        # FINCO53G: D2-M (an entered CIT is required before Run) and the D7 Storage operating envelope, shown before Run.
        "cit_required": True,
        "envelope": {"id": bess_config.STORAGE_ENVELOPE_ID, "max_horizon_years": bess_config.STORAGE_MAX_HORIZON_YEARS,
                     "max_concurrent_storage_runs_per_process": bess_config.STORAGE_MAX_CONCURRENT_RUNS_PER_PROCESS,
                     "disclosure": bess_config.ENVELOPE_DISCLOSURE},
    }


def _costs(request, record, ws, tokens: dict, readonly: bool) -> dict:
    """Storage cost lines: the saved document (or the proposed empty labels), what the Working Copy resolves to, the inactive
    total-only reference while itemized, and the committed Last Run record. Read only; nothing is defaulted or allocated."""
    from app.input_adapter import build_projectinputs_from_snapshot
    from app.workbook import bess_costs

    snapshot = dict(ws.draft_snapshot or {})
    error = None
    try:
        doc = bess_costs.effective_document(snapshot)
    except bess_costs.BessCostError as exc:
        doc, error = None, str(exc)
    mode = doc["mode"] if doc else bess_costs.MODE_TOTAL_ONLY

    def _lines(snap):
        try:
            inputs = build_projectinputs_from_snapshot(dict(snap))
            periods = bess_costs.construction_periods(inputs)
            return bess_costs.effective_cost_lines(inputs), [
                # PeriodEngine end dates are exclusive; the UI shows the last calendar day of each construction period.
                {"index": i + 1, "start": p.start_date.isoformat(), "end": (p.end_date - timedelta(days=1)).isoformat()}
                for i, p in enumerate(periods)], None
        except Exception as exc:  # noqa: BLE001 - shown as unavailable with its reason, never estimated
            return None, [], str(exc)[:300]

    effective, periods, build_error = _lines(snapshot)
    total_only = effective
    if mode == bess_costs.MODE_ITEMIZED:
        without = {k: v for k, v in snapshot.items() if k != bess_costs.SNAPSHOT_KEY}
        total_only, periods_t, _err = _lines(without)
        periods = periods or periods_t
    last_run = (ws.last_runtime_summary or {}).get("bess_cost_authority")
    return {
        "mode": mode, "explicit": doc is not None, "readable": error is None, "error": error,
        "document": doc or bess_costs.starting_document(),
        "document_sha256": bess_costs.document_sha256(bess_costs.canonical_json(doc)) if doc else None,
        "construction_periods": periods, "effective": effective, "effective_error": build_error,
        "total_only_reference": total_only,
        "asset_classes": [{"value": k, "label": v} for k, v in bess_costs.ASSET_CLASSES.items()],
        "treatments": [bess_costs.DEPRECIABLE, bess_costs.NON_DEPRECIABLE],
        "life_years_max": bess_costs.MAX_LIFE_YEARS,
        "indexation_bounds_pct": [float(b) for b in bess_costs.INDEXATION_BOUNDS_PCT],
        "excluded": [{"cost": c, "where": w} for c, w in bess_costs.EXCLUDED_COSTS],
        "tax_life_disclosure": bess_costs.TAX_LIFE_DISCLOSURE, "timing_disclosure": bess_costs.TIMING_DISCLOSURE,
        "last_run": last_run if isinstance(last_run, dict) else None,
        "save": (None if readonly or not bess_config.ACTIVATION_ENABLED else {
            "url": "/v2/workbook/bess/costs",
            "csrf_token": _issue_csrf_token(request, record.project_code, purpose="bess-cost-items-v1"),
            "content_hash": tokens["content_hash"], "workbook_version": tokens["workbook_version"]}),
    }
