"""Project Library Service — Reference Models and Working Copies.

Public API
----------
ensure_reference_models()
    Idempotent bootstrap: create Generic Wind Reference and Generic Solar Reference
    under the system sentinel user_id ``__reference__`` if they do not
    already exist.  Safe to call on every application startup.

ensure_reference_canonical_last_runs()
    Idempotent post-bootstrap step: run the canonical financial engine for each
    cloneable reference (Solar, Wind, Data Center) if no last-run result has
    been persisted yet.  Storage is deliberately excluded (runtime not released).
    Safe to call on every application startup after ensure_reference_models().

create_working_copy(user_id, source_reference_id, requested_name=None)
    Clone a reference project into a new user-owned working copy.
    Returns the new ProjectRecord.

assert_project_not_protected(project_record)
    Raise ProtectedProjectError (HTTP 403) if the project is a
    reference.  Call this at the start of every mutation route.

is_protected_reference(project_record)
    Return True for any project with project_role='reference' OR the
    legacy factory_template + generic_wind_reference/generic_solar_reference composite.
"""
from __future__ import annotations

import uuid
from typing import Optional

from app.persistence.projects_repository import (
    REFERENCE_USER_ID,
    get_project_by_id,
    get_reference_by_template_source,
    list_recent_projects,
    save_project,
)
from app.persistence.workspace_repository import (
    save_workspace_state,
    get_workspace_state,
)
from app.persistence.scenarios_repository import (
    get_or_create_base_case_scenario,
)
from app.persistence._helpers import _now_utc, _to_json


class ProtectedProjectError(Exception):
    """Raised when a mutation is attempted on a protected reference project."""
    def __init__(self, project_name: str = ""):
        self.project_name = project_name
        super().__init__(f"Project '{project_name}' is a protected reference and cannot be modified.")


class UnsupportedProjectRuntimeError(Exception):
    """Raised when a clone is requested for a project type whose user-project
    runtime is not yet supported.  The reference remains available for viewing;
    only working-copy creation is blocked until the corresponding runtime phase
    is formally released.
    """
    def __init__(self, project_type: str = ""):
        self.project_type = project_type
        super().__init__(
            f"{project_type} working-copy runtime is not yet supported. "
            "The reference model is still available for viewing."
        )


class ReferenceBootstrapError(RuntimeError):
    """Raised when the canonical-reference bootstrap cannot resolve a
    uniqueness conflict to a winning canonical record.

    The previous behaviour silently returned ``None`` after a
    uniqueness conflict, which let ``ensure_reference_models()`` keep
    going with one missing canonical reference. The new contract is
    fail-closed: if the conflict cannot be re-resolved to a
    canonical winning record, raise this error so the caller knows
    the bootstrap is in an unrecoverable state.
    """


class ReferenceIdentityAssemblyError(RuntimeError):
    """Raised when canonical composite identity cannot be assembled for a reference.

    This is a hard fail-closed signal: callers must NOT proceed with
    running or persisting a canonical Last Run when identity assembly
    fails.  Using a weaker legacy authority as a fallback would violate
    the REFERENCE_LAST_RUN_MODERN_FRESHNESS_AUTHORITY contract.
    """


# ---------------------------------------------------------------------------
# Helper: is_protected_reference
# ---------------------------------------------------------------------------

def is_protected_reference(project_record) -> bool:
    """True if the project is a protected reference.

    Accepts the new explicit ``project_role='reference'`` flag as the
    primary signal, and falls back to the legacy
    ``project_origin='factory_template' + template_source in {generic_wind_reference,generic_solar_reference}``
    combination for rows that were not yet backfilled.
    """
    if project_record is None:
        return False
    role = getattr(project_record, "project_role", None)
    if role == "reference":
        return True
    is_p = getattr(project_record, "is_protected", False)
    if is_p:
        return True
    # Legacy composite check (backfill may not have run yet in unit-test DBs)
    origin = getattr(project_record, "project_origin", None)
    ts = getattr(project_record, "template_source", None)
    spt = getattr(project_record, "source_project_template", None)
    _generic_reference_keys = ("generic_wind_reference", "generic_solar_reference", "generic_storage_reference", "generic_data_center_reference", "generic_ev_charging_reference")
    if origin == "factory_template" and (
        ts in _generic_reference_keys or spt in _generic_reference_keys
    ):
        return True
    return False


# ---------------------------------------------------------------------------
# Strict clone authorization
# ---------------------------------------------------------------------------

# All canonical reference template sources — includes types not yet cloneable.
# Used by _is_canonical_reference() to verify a protected reference row.
CANONICAL_REFERENCE_TEMPLATE_SOURCES = frozenset({
    "generic_wind_reference",
    "generic_solar_reference",
    "generic_storage_reference",
    "generic_data_center_reference",
    "generic_ev_charging_reference",
})

# Subset of CANONICAL_REFERENCE_TEMPLATE_SOURCES for which working-copy
# creation is currently supported.  Storage remains canonical-but-not-cloneable
# until Storage Runtime V1 is released.
CLONEABLE_TEMPLATE_SOURCES = frozenset({
    "generic_wind_reference",
    "generic_solar_reference",
    "generic_data_center_reference",
    "generic_ev_charging_reference",
})


def _is_canonical_reference(source) -> bool:
    """Return True iff source is a fully-explicit canonical protected reference.

    Uses CANONICAL_REFERENCE_TEMPLATE_SOURCES (not CLONEABLE_TEMPLATE_SOURCES)
    so that Storage remains a canonical protected reference even though its
    working-copy runtime is not yet supported.

    This is stricter than is_protected_reference() which accepts legacy
    composite combinations.  For clone authorization we require the full
    explicit contract so that user-owned factory_template rows (pre-migration)
    cannot be cloned via this service.
    """
    return (
        getattr(source, "user_id", None) == "__reference__"
        and getattr(source, "project_role", None) == "reference"
        and bool(getattr(source, "is_protected", False))
        and getattr(source, "template_source", None) in CANONICAL_REFERENCE_TEMPLATE_SOURCES
        and not bool(getattr(source, "archived", True))
    )


# ---------------------------------------------------------------------------
# Mutation guard
# ---------------------------------------------------------------------------

def assert_project_not_protected(project_record) -> None:
    """Raise ProtectedProjectError if this is a reference project."""
    if is_protected_reference(project_record):
        raise ProtectedProjectError(getattr(project_record, "project_name", ""))


# ---------------------------------------------------------------------------
# Reference models: canonical bootstrap definitions
# ---------------------------------------------------------------------------

_REFERENCE_DEFINITIONS = [
    {
        "template_source": "generic_wind_reference",
        "project_type": "Wind",
        "display_name": "Generic Wind Reference",
        "project_code": "generic_wind_reference-reference",
        "factory": "create_generic_wind_reference",
    },
    {
        "template_source": "generic_solar_reference",
        "project_type": "Solar",
        "display_name": "Generic Solar Reference",
        "project_code": "generic_solar_reference-reference",
        "factory": "create_generic_solar_reference",
    },
    {
        "template_source": "generic_storage_reference",
        "project_type": "Storage",
        "display_name": "Generic Storage Reference",
        "project_code": "generic_storage_reference-reference",
        "factory": "create_generic_storage_reference",
    },
    {
        "template_source": "generic_data_center_reference",
        "project_type": "Data Center",
        "display_name": "Generic Data Center Reference",
        "project_code": "generic_data_center_reference-reference",
        "factory": "create_generic_data_center_reference",
    },
    {
        "template_source": "generic_ev_charging_reference",
        "project_type": "EV Charging",
        "display_name": "Generic EV Charging Hub Reference",
        "project_code": "generic_ev_charging_reference-reference",
        "factory": "create_generic_ev_charging_reference",
    },
]


def _get_factory(factory_name: str):
    from app import project_factories
    return getattr(project_factories, factory_name)


def ensure_reference_models() -> list:
    """Idempotent bootstrap: create Generic Wind Reference and Generic Solar Reference
    under the system sentinel user_id if they do not already exist.

    One canonical reference per template_source.  Repeated calls are safe.
    Always ensures workspace and base-case scenario exist (self-healing).
    Returns a list of newly-created ProjectRecords (empty if both existed).
    """
    created = []
    for defn in _REFERENCE_DEFINITIONS:
        was_existing = get_reference_by_template_source(defn["template_source"]) is not None
        record = _ensure_reference_project(defn)
        if record is None:
            continue
        _ensure_reference_workspace_and_scenario(record, defn)
        if not was_existing:
            created.append(record)
    return created


# Template sources that receive a canonical last run at startup.
# Storage is deliberately excluded — its working-copy runtime is not released.
_CANONICAL_LAST_RUN_SOURCES = frozenset({
    "generic_solar_reference",
    "generic_wind_reference",
    "generic_data_center_reference",
    "generic_ev_charging_reference",
})

# Maps template_source → project_type string consumed by run_project().
# These map to the factory-lookup keys inside run_project._run_project_impl.
_TEMPLATE_SOURCE_TO_RUN_PROJECT_TYPE = {
    "generic_solar_reference": "Generic Solar Reference",
    "generic_wind_reference": "Generic Wind Reference",
    "generic_data_center_reference": "Generic Data Center Reference",
    "generic_ev_charging_reference": "Generic EV Charging Reference",
}


def _reference_current_composite_hash(record) -> str:
    """Compute the composite workbook identity hash for a canonical reference.

    Raises ReferenceIdentityAssemblyError on any failure — callers must NOT
    proceed with seeding when identity cannot be assembled.
    """
    try:
        from app.workbook.registry import WORKBOOK
        from app.workbook.workbook_identity import assemble_consistent_for_get
        identity = assemble_consistent_for_get(record.user_id, record.project_id, WORKBOOK.version)
        return identity.composite_hash
    except Exception as exc:
        raise ReferenceIdentityAssemblyError(
            f"Cannot assemble canonical composite identity for "
            f"{getattr(record, 'project_code', record)}: "
            f"{type(exc).__name__}: {exc}"
        ) from exc


def _current_engine_version() -> str:
    """Return the canonical financial engine version identifier."""
    from financial_engine.version import ENGINE_VERSION
    return ENGINE_VERSION


def ensure_reference_canonical_last_runs() -> list[str]:
    """Idempotent: seed a canonical engine last-run for each cloneable reference.

    For each reference in _CANONICAL_LAST_RUN_SOURCES:
      1. Compute the current composite workbook identity hash.
      2. Skip if the workspace already has a matching last_runtime_composite_hash
         (same canonical inputs, same workbook version — already current).
      3. Invoke run_project() to get the full canonical runtime payload.
      4. Persist via v2_atomic_run_commit() — same modern persistence path as
         a normal user Run (composite hash bound, full schedule artifacts).

    Idempotency / invalidation contract:
      - NO-OP when last_runtime_composite_hash == current composite hash.
      - Re-seeds when workbook version bumps, factory snapshot changes, or
        any component of the composite identity changes.
      - Re-seeds when provenance is missing or hash is absent.

    Returns a list of template_source strings for which a new last-run was seeded.
    Safe to call on every startup after ensure_reference_models().
    """
    seeded = []
    current_engine_ver = _current_engine_version()
    for defn in _REFERENCE_DEFINITIONS:
        ts = defn["template_source"]
        if ts not in _CANONICAL_LAST_RUN_SOURCES:
            continue
        try:
            record = get_reference_by_template_source(ts)
            if record is None:
                continue
            # Raises ReferenceIdentityAssemblyError on failure — fail closed.
            current_hash = _reference_current_composite_hash(record)
            ws = get_workspace_state(record.user_id, record.project_id)
            stored_hash = getattr(ws, "last_runtime_composite_hash", None) if ws else None
            stored_engine_ver = (
                ws.replay_metadata.get("engine_version")
                if (ws and ws.replay_metadata) else None
            )
            identity_engine_ver = (
                ws.last_runtime_identity.get("engine_version")
                if (ws and ws.last_runtime_identity) else None
            )
            if (stored_hash and stored_hash == current_hash
                    and stored_engine_ver and stored_engine_ver == current_engine_ver
                    and identity_engine_ver and identity_engine_ver != "NOT_AVAILABLE"):
                # Last run bound to current composite identity AND engine version — skip.
                continue
            _seed_reference_last_run(record, defn, current_composite_hash=current_hash)
            seeded.append(ts)
        except Exception as exc:
            import logging
            logging.getLogger(__name__).warning(
                "ensure_reference_canonical_last_runs: could not seed last-run "
                "for %s: %s: %s", ts, type(exc).__name__, exc,
            )
    return seeded


def _seed_reference_last_run(record, defn: dict, *, current_composite_hash: str) -> None:
    """Execute the canonical engine for one reference and persist the full last-run.

    ONE canonical financial calculation via run_project() — no second engine call.
    Gearing fields (actual_gearing_pct, gearing_cap_pct, senior_debt_keur) are read
    from the payload produced by that single calculation.

    Persists via v2_atomic_run_commit() with replay_metadata in the same atomic
    transaction — provenance can never exist without the Last Run or vice versa.

    current_composite_hash must be a valid hash string (callers must call
    _reference_current_composite_hash which raises on failure — never None here).
    """
    from datetime import datetime, timezone

    from app.api.project_runner import run_project
    from app.persistence.workspace_repository import v2_atomic_run_commit

    ts = defn["template_source"]
    run_project_type = _TEMPLATE_SOURCE_TO_RUN_PROJECT_TYPE[ts]

    # ONE canonical calculation — gearing fields enriched by run_project() itself.
    payload = run_project(run_project_type, "Base")
    runtime_kpis = dict(payload["kpis"])

    now = datetime.now(timezone.utc)
    now_iso = now.strftime("%Y%m%dT%H%M%S%fZ")
    runtime_snapshot_id = f"canonical_last_run__{ts}__{now_iso}"

    ws = get_workspace_state(record.user_id, record.project_id)
    active_scenario_id = getattr(ws, "active_scenario_id", None) if ws else None
    active_scenario_name = getattr(ws, "active_scenario_name", None) if ws else None

    _provenance = {
        "origin": "canonical_reference_last_run",
        "composite_hash_source": "v2_atomic",
        "engine_version": _current_engine_version(),
        "template_source": ts,
        "factory": defn["factory"],
        "seeded_at": now.isoformat(),
        "reference_project_id": record.project_id,
        "reference_project_code": record.project_code,
    }

    # V2 atomic commit — provenance persisted atomically in the same transaction.
    v2_atomic_run_commit(
        user_id=record.user_id,
        project_id=record.project_id,
        project_code=record.project_code,
        expected_composite_hash=current_composite_hash,
        runtime_snapshot_id=runtime_snapshot_id,
        runtime_origin="canonical_reference_last_run",
        runtime_summary=runtime_kpis,
        financial_statements=payload.get("financial_statements"),
        debt_schedule=payload.get("debt_schedule"),
        tax_schedule=payload.get("tax_schedule"),
        distribution_schedule=payload.get("distribution_schedule"),
        sponsor_schedule=payload.get("sponsor_schedule"),
        active_scenario_id=active_scenario_id,
        active_scenario_name=active_scenario_name,
        ran_at=now,
        replay_metadata=_provenance,
    )


def _ensure_reference_project(defn: dict):
    """Get or create the canonical project record. Returns the record.

    Fail-closed contract for ``IntegrityError`` (typically a
    uniqueness conflict on
    ``ux_projects_canonical_reference_source``):

    1. Re-fetch the canonical winning record.
    2. If the winning record satisfies the full canonical contract
       (``_is_canonical_reference``), return it.
    3. Otherwise raise :class:`ReferenceBootstrapError` with a clear
       message identifying the template source. The caller
       (``ensure_reference_models``) propagates the error so a
       partial bootstrap never silently continues.
    """
    template_source = defn["template_source"]
    existing = get_reference_by_template_source(template_source)
    if existing is not None:
        return existing
    try:
        factory_fn = _get_factory(defn["factory"])
        project_inputs = factory_fn()
        snapshot = _build_reference_snapshot(project_inputs, defn)
        record = save_project(
            user_id=REFERENCE_USER_ID,
            project_code=defn["project_code"],
            project_name=defn["display_name"],
            source_project_template=template_source,
            project_type=defn["project_type"],
            project_origin="factory_template",
            template_source=template_source,
            baseline_snapshot=snapshot,
            is_readonly=True,
            is_protected=True,
            project_role="reference",
            governance_state={
                "g20": "BLOCKED",
                "r99_r102": "NOT_APPROVED",
                "lender_ready": False,
                "reference_model": True,
            },
            replay_metadata={
                "factory": defn["factory"],
                "bootstrapped_at": _now_utc().isoformat(),
                "reference": True,
            },
        )
        return record
    except Exception as _exc:
        # Use type name to avoid importing sqlite3 at module level
        # (guardrail: no direct DB imports outside persistence layer).
        if type(_exc).__name__ != "IntegrityError":
            raise
        # Concurrent bootstrap: re-fetch the winning record.
        winner = get_reference_by_template_source(template_source)
        if winner is not None and _is_canonical_reference(winner):
            return winner
        # Conflict cannot be resolved to a canonical winning record.
        # Do NOT silently continue with a missing reference.
        raise ReferenceBootstrapError(
            f"Canonical {template_source} reference could not be "
            f"resolved after a uniqueness conflict. A conflicting "
            f"row exists that is not a canonical reference, or no "
            f"winning record could be re-fetched. Inspect the "
            f"``projects`` table for template_source='{template_source}'."
        ) from _exc


def _ensure_reference_workspace_and_scenario(record, defn: dict) -> None:
    """Idempotently ensure workspace and base scenario exist for a reference.

    Also reconciles the workspace snapshot when the canonical factory baseline
    has changed — ensures the canonical reference displayed in the workbook is
    always consistent with the canonical Last Run authority.
    """
    import json as _json
    from app.persistence.projects_repository import _compute_baseline_snapshot
    from app.persistence.db import get_cursor
    from app.persistence._helpers import _to_json
    snapshot = _compute_baseline_snapshot(defn["project_type"], defn["template_source"])

    ws = get_workspace_state(record.user_id, record.project_id)
    if ws is not None:
        # FIN-VAL: reference reconciliation is NOT a rate-unit migration.
        # Preserve existing source pricing/provenance byte-for-byte; only a
        # NEW Working Copy receives the new canonical rate contract below.
        from app.input_adapter import RATE_UNIT_KEY
        for key in ("interest_rate_pct", RATE_UNIT_KEY):
            if key in ws.draft_snapshot:
                snapshot[key] = ws.draft_snapshot[key]
            else:
                snapshot.pop(key, None)
    if ws is None:
        save_workspace_state(
            user_id=record.user_id,
            project_id=record.project_id,
            project_code=record.project_code,
            draft_snapshot=snapshot,
            saved_snapshot=snapshot,
            last_runtime_snapshot={},
            last_runtime_summary={},
            governance_state=record.governance_state,
        )
    else:
        # Reconcile: if the canonical factory baseline has changed, update the
        # workspace draft/saved snapshot so the composite identity reflects it.
        # Only draft_snapshot and saved_snapshot are touched — runtime fields
        # (last_runtime_*) are managed exclusively by the seeding path.
        canonical_json = _json.dumps(snapshot, sort_keys=True)
        stored_json = _json.dumps(ws.draft_snapshot or {}, sort_keys=True)
        if canonical_json != stored_json:
            now = _now_utc()
            with get_cursor() as _cur:
                _cur.execute(
                    "UPDATE workspace_states "
                    "SET draft_snapshot_json=?, saved_snapshot_json=?, updated_at=? "
                    "WHERE user_id=? AND project_id=?",
                    (
                        _to_json(snapshot), _to_json(snapshot),
                        now.isoformat(), record.user_id, record.project_id,
                    ),
                )

    get_or_create_base_case_scenario(
        record.user_id,
        record.project_id,
        record.project_code,
        record.project_name,
        defn["project_type"],
        defn["template_source"],
        snapshot,
        record.governance_state,
    )


def _build_reference_snapshot(project_inputs, defn: dict) -> dict:
    """Build a workspace-ready snapshot dict for a reference project."""
    from app.persistence.projects_repository import _compute_baseline_snapshot
    return _compute_baseline_snapshot(defn["project_type"], defn["template_source"])


def _init_reference_workspace(record, project_inputs, snapshot: dict, defn: dict) -> None:
    """Backward-compat shim — delegates to _ensure_reference_workspace_and_scenario."""
    _ensure_reference_workspace_and_scenario(record, defn)


# ---------------------------------------------------------------------------
# Working copy creation
# ---------------------------------------------------------------------------

CREATE_INCOMPLETE_LEASE_SECONDS = 300


class CreateRequestConflict(ValueError):
    """The same create request id was reused with different inputs."""


class _NameCollision(Exception):
    """Internal: another request took the chosen project code first; nothing was written, so the whole create can be re-planned."""


class _AlreadyCreated(Exception):
    """Internal: this request id is already committed; carries the ``(record, outcome)`` to return."""


def _observe_create_request(user_id: str, create_request: dict):
    """(record, outcome) for an already-committed request id, else None.  Reads and the stale-abandon CAS only — never creates."""
    from datetime import timedelta

    from app.persistence.projects_repository import (
        CREATE_ABANDONED, CREATE_COMPLETE, CREATE_REQUEST_KEY, abandon_stale_create, find_project_by_create_request,
    )

    record = find_project_by_create_request(user_id, create_request["request_id"])
    if record is None:
        return None
    meta = (record.replay_metadata or {}).get(CREATE_REQUEST_KEY) or {}
    if meta.get("params_digest") != create_request["params_digest"]:
        raise CreateRequestConflict("This request id was already used with different inputs.")
    state = meta.get("state")
    if state == CREATE_COMPLETE:
        return record, "replayed"
    if state == CREATE_ABANDONED:
        return record, "abandoned"
    now = _now_utc()
    cutoff = (now - timedelta(seconds=CREATE_INCOMPLETE_LEASE_SECONDS)).isoformat()
    if abandon_stale_create(user_id, record.project_id, created_before=cutoff, now=now.isoformat()):
        return find_project_by_create_request(user_id, create_request["request_id"]), "abandoned"
    return record, "in_progress"


def _clone_metadata(source, now, create_request: Optional[dict]) -> dict:
    metadata = {
        "cloned_from_project_id": source.project_id,
        "cloned_from_project_code": source.project_code,
        "cloned_at": now.isoformat(),
    }
    if create_request is not None:
        from app.persistence.projects_repository import CREATE_CREATING, CREATE_REQUEST_KEY

        metadata[CREATE_REQUEST_KEY] = {
            "request_id": create_request["request_id"], "params_digest": create_request["params_digest"],
            "purpose": create_request.get("purpose", ""), "state": CREATE_CREATING}
    return metadata


def _insert_working_copy_row(user_id: str, create_request: Optional[dict], **row):
    """``save_project`` for the new row.  With a create request, a unique-index refusal that is THIS request already committed
    (another worker won the INSERT) is reported as ``_AlreadyCreated`` instead of an error; any other refusal propagates."""
    import sqlite3

    if create_request is None:
        return save_project(user_id=user_id, **row)
    try:
        return save_project(user_id=user_id, insert_only=True, **row)     # a keyed create is INSERT-only: it can never overwrite a row
    except sqlite3.IntegrityError:
        observed = _observe_create_request(user_id, create_request)
        if observed is None:
            raise _NameCollision()       # a different request took this project code between our check and our INSERT: nothing written
        raise _AlreadyCreated(observed)


def create_working_copy(
    user_id: str,
    source_reference_id: str,
    requested_name: Optional[str] = None,
) -> "ProjectRecord":
    """Clone a reference project into a new user-owned working copy (see ``_create_working_copy``)."""
    return _create_working_copy(user_id, source_reference_id, requested_name)[0]


def _create_working_copy(
    user_id: str,
    source_reference_id: str,
    requested_name: Optional[str] = None,
    create_request: Optional[dict] = None,
) -> "tuple[ProjectRecord, str]":
    for _attempt in range(5):
        try:
            return _create_working_copy_steps(user_id, source_reference_id, requested_name, create_request)
        except _AlreadyCreated as already:
            return already.args[0]
        except _NameCollision:
            continue                      # re-plan: the colliding project now exists, so the next unique name differs
    raise RuntimeError("Could not allocate a unique project code for the create request.")


def _create_working_copy_steps(
    user_id: str,
    source_reference_id: str,
    requested_name: Optional[str] = None,
    create_request: Optional[dict] = None,
) -> "tuple[ProjectRecord, str]":
    """Clone a reference project into a new user-owned working copy.

    ``create_request`` = ``{"request_id", "params_digest", "purpose"}`` makes the create idempotent: the request identity is part of
    the project row's own INSERT (unique per user), so at most one project exists per (user, request id) across any number of
    workers.  Returns ``(record, outcome)``: ``created`` | ``replayed`` | ``in_progress`` | ``abandoned``.

    Steps:
    1. Authorize: source must be a valid reference (project_role='reference').
    2. Compute a unique name for the user (deterministic suffix if taken).
    3. Create project record with project_role='working_copy', source_project_id.
    4. Copy source workspace snapshot.
    5. Initialize independent workspace_state + base-case scenario.
    6. Return the new ProjectRecord.
    """
    from app.persistence.projects_repository import (
        list_project_records,
        get_project_by_code,
    )

    if create_request is not None:
        observed = _observe_create_request(user_id, create_request)
        if observed is not None:
            return observed

    # Step 1 — verify source is a canonical reference
    source = get_project_by_id(source_reference_id)
    if source is None:
        raise ValueError(f"Source project {source_reference_id!r} not found.")
    # Step 1b — canonical authorization first (before cloneability check).
    # A non-reference source (user-owned project, arbitrary ID) must never reach
    # the cloneability path.  An arbitrary user-owned Storage project ID must not
    # receive the "reference model still available for viewing" message.
    if not _is_canonical_reference(source):
        raise ValueError(
            f"Project {source_reference_id!r} (role={getattr(source, 'project_role', None)!r}) "
            "is not a canonical reference model and cannot be cloned via this service."
        )
    # Step 1c — cloneability check.
    # Canonical references whose runtime is not yet supported raise a typed
    # UnsupportedProjectRuntimeError so the clone route can return a helpful
    # 400 response.  The reference itself remains viewable.
    if getattr(source, "template_source", None) not in CLONEABLE_TEMPLATE_SOURCES:
        from app.workbook.bess_config import ACTIVATION_ENABLED
        # FINCO53G D6: only the request-keyed New project creator may seed a Storage project from the reference; an unkeyed
        # (or server-generated-key) caller such as a plain clone stays refused even with the release open.
        _creator_keyed = (create_request is not None and create_request.get("purpose") != "unkeyed-server-generated"
                          and not str(create_request.get("request_id", "")).startswith("server-"))
        if not (ACTIVATION_ENABLED and _creator_keyed and source.template_source == "generic_storage_reference"
                and (source.project_type or "").lower() == "storage"):
            _source_type = (getattr(source, "project_type", "") or "").strip()
            raise UnsupportedProjectRuntimeError(_source_type)

    # Step 2 — determine default name
    if requested_name:
        base_name = requested_name
    else:
        # e.g. "Generic Wind Reference" → "Generic Wind Working Copy"
        base_name = source.project_name.replace(" Reference", " Working Copy")
        if "Working Copy" not in base_name:
            base_name = f"{source.project_name} Working Copy"

    # Step 3 — pick a unique name/code for this user
    display_name, project_code = _unique_project_name(user_id, base_name)

    # Step 4 — copy source workspace snapshot
    src_ws = get_workspace_state(source.user_id, source.project_id)
    snapshot = (src_ws.saved_snapshot if src_ws else source.baseline_snapshot) or {}
    snapshot = dict(snapshot)
    # New-copy normalization is allowed ONLY by an explicit unit contract,
    # or the closed, immutable canonical factory-reference producer contract.
    # Template name or numeric magnitude alone is not provenance.
    # FINCO53N: the dedicated Storage creator (FINCO53G D6) copies its protected factory reference through this same step,
    # so it carries the same proof: databases written before the rate-unit contract hold the legacy ratio without a unit.
    if source.template_source in {
        "generic_solar_reference", "generic_wind_reference",
        "generic_data_center_reference", "generic_ev_charging_reference",
        "generic_storage_reference",
    }:
        from app.persistence.projects_repository import _compute_baseline_snapshot
        from app.input_adapter import RATE_UNIT_KEY, RATE_UNIT, assert_rate_unit, RateUnitProvenanceError
        rate_seed = _compute_baseline_snapshot(source.project_type, source.template_source)
        source_unit = snapshot.get(RATE_UNIT_KEY)
        if source_unit is not None:
            assert_rate_unit(snapshot)
            origin_contract = RATE_UNIT
        else:
            definition = next((d for d in _REFERENCE_DEFINITIONS
                               if d["template_source"] == source.template_source), None)
            producer = source.replay_metadata or {}
            old_rate = str(float(rate_seed["interest_rate_pct"]) / 100.0)
            proven = (definition is not None
                      and source.project_code == definition["project_code"]
                      and source.project_origin == "factory_template"
                      and producer.get("reference") is True
                      and producer.get("factory") == definition["factory"]
                      and str(source.baseline_snapshot.get("interest_rate_pct")) == old_rate
                      and str(snapshot.get("interest_rate_pct")) == old_rate)
            if not proven:
                raise RateUnitProvenanceError(
                    "RATE_UNIT_PROVENANCE_AMBIGUOUS: source does not match the trusted immutable "
                    "factory-reference ratio contract. No copy or conversion was made.")
            snapshot["interest_rate_pct"] = rate_seed["interest_rate_pct"]
            origin_contract = "canonical_factory_reference_ratio_v0"
        snapshot[RATE_UNIT_KEY] = RATE_UNIT
        snapshot["_finval_interest_rate_origin"] = {
            "version": 1, "source_contract": origin_contract,
            "source_project_id": source.project_id,
            "template_source": source.template_source,
        }
    snapshot["project_origin"] = "user_created"
    snapshot["project_name"] = display_name
    snapshot["active_project"] = project_code

    now = _now_utc()
    record = _insert_working_copy_row(
        user_id, create_request,
        project_code=project_code,
        project_name=display_name,
        source_project_template=source.template_source or source.source_project_template,
        project_type=source.project_type,
        project_origin="user_created",
        template_source=source.template_source,
        baseline_snapshot=snapshot,
        is_readonly=False,
        is_protected=False,
        project_role="working_copy",
        source_project_id=source.project_id,
        governance_state={"g20": "BLOCKED", "r99_r102": "NOT_APPROVED", "lender_ready": False},
        replay_metadata=_clone_metadata(source, now, create_request),
    )

    # Step 5 — initialize independent workspace + scenario
    save_workspace_state(
        user_id=user_id,
        project_id=record.project_id,
        project_code=project_code,
        draft_snapshot=snapshot,
        saved_snapshot=snapshot,
        last_runtime_snapshot={},
        last_runtime_summary={},
        governance_state=record.governance_state,
    )
    get_or_create_base_case_scenario(
        user_id,
        record.project_id,
        project_code,
        display_name,
        source.project_type or "Solar",
        record.template_source or record.source_project_template,
        snapshot,
        record.governance_state,
    )

    return record, "created"


def _unique_project_name(user_id: str, base_name: str) -> tuple[str, str]:
    """Return (display_name, project_code) that are unique for this user."""
    from app.persistence.projects_repository import get_project_by_code

    def _slugify(name: str) -> str:
        import re
        slug = name.lower()
        slug = re.sub(r"[^a-z0-9]+", "-", slug).strip("-")
        return slug[:60]

    candidate_name = base_name
    candidate_code = _slugify(base_name)
    suffix = 2
    while get_project_by_code(user_id, candidate_code) is not None:
        candidate_name = f"{base_name} {suffix}"
        candidate_code = _slugify(candidate_name)
        suffix += 1
        if suffix > 100:
            candidate_code = f"{_slugify(base_name)}-{uuid.uuid4().hex[:6]}"
            candidate_name = f"{base_name} ({candidate_code[-6:]})"
            break

    return candidate_name, candidate_code
