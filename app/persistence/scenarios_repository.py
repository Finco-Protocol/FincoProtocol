"""Scenario persistence functions extracted from app.persistence.repository.

This module holds Group B scenario persistence functions extracted
during Phase 53G-2 (reads) and Phase 53G-3 (low-risk actions). The
functions are re-exported from app.persistence.repository for
backward compatibility.

Function inventory (Group B-reads, Phase 53G-2):

- get_scenario
- list_scenarios
- resolve_scenario_snapshot
- resolve_active_scenario_runtime_snapshot

Function inventory (Group B low-risk actions, Phase 53G-3):

- rename_scenario
- archive_scenario
- select_scenario
- duplicate_scenario
- promote_scenario_to_base_case

Functions NOT in this module (stay in repository.py until their own
extraction PR):

- save_scenario                         (Group B high-risk write, 53G-4)
- add_scenario                          (Group B high-risk write, 53G-5)
- update_scenario_overrides             (Group B high-risk write, 53G-6)
- get_or_create_base_case_scenario      (Group B high-risk write, 53G-7)
- seed_scenarios_if_needed              (NOT Group B, stays in repository.py)
- get_scenario_provenance               (NOT Group B, stays in repository.py)
- get_base_case_scenario                (NOT Group B, stays in repository.py)
- record_workspace_runtime              (NOT Group B, stays in repository.py)
- runtime_guard_for_snapshot            (NOT Group B, stays in repository.py)

Behavior is preserved exactly as it was in repository.py. The only
differences from the originals are:

1. TYPE_CHECKING forward-reference for ScenarioRecord to avoid circular
   imports. The class object is resolved at runtime via lazy import
   inside function bodies where needed.

Public surface preserved:

- app.persistence.repository.get_scenario                 ✓
- app.persistence.repository.list_scenarios               ✓
- app.persistence.repository.resolve_scenario_snapshot     ✓
- app.persistence.repository.resolve_active_scenario_runtime_snapshot ✓
- app.persistence.repository.rename_scenario              ✓
- app.persistence.repository.archive_scenario             ✓
- app.persistence.repository.select_scenario              ✓
- app.persistence.repository.duplicate_scenario           ✓
- app.persistence.repository.promote_scenario_to_base_case ✓
"""
from __future__ import annotations

import uuid
from typing import TYPE_CHECKING, Any, Optional

from app.persistence._helpers import _now_utc, _to_json, SCENARIO_INPUT_FIELDS
from app.persistence.db import get_cursor
from app.persistence.project_lifecycle_repository import workspace_freshness_writer

if TYPE_CHECKING:
    from app.persistence.records import ScenarioRecord


# ============================================================
# Group B-reads (Phase 53G-2)
# ============================================================


class DuplicateScenarioName(ValueError):
    """A non-archived scenario with this name already exists in the project."""

def _refuse_closed_storage(cur, project_id) -> None:
    from app.workbook import bess_config

    bess_config.assert_storage_v1_open_in_tx(cur, project_id)


def _refuse_closed_storage_for_scenario(cur, user_id: str, scenario_id: str) -> None:
    cur.execute("SELECT project_id FROM scenarios WHERE scenario_id=? AND user_id=?", (scenario_id, user_id))
    row = cur.fetchone()
    if row is not None:
        _refuse_closed_storage(cur, row[0])



def resolve_scenario_snapshot(
    base_input_set: dict[str, Any],
    overrides: dict[str, Any],
) -> dict[str, Any]:
    """Resolve effective snapshot: base + overrides.

    Missing override keys inherit from base_input_set.
    Unknown keys in overrides are silently dropped.
    Empty overrides returns a copy of base_input_set.
    """
    base = dict(base_input_set)
    for key, value in overrides.items():
        if key in SCENARIO_INPUT_FIELDS:
            base[key] = value
    # Scenario-only alias binding; global adapter precedence is unchanged.
    from app.workbook.scenario_revenue_authority import bind_scenario_tariff
    return bind_scenario_tariff(base, overrides)


def get_scenario(scenario_id: str, user_id: str) -> "Optional[ScenarioRecord]":
    from app.persistence.records import ScenarioRecord
    with get_cursor() as cur:
        cur.execute("SELECT * FROM scenarios WHERE scenario_id=? AND user_id=?", (scenario_id, user_id))
        row = cur.fetchone()
    return ScenarioRecord.from_row(row) if row else None


def list_scenarios(
    user_id: str,
    project_id: Optional[str] = None,
    include_archived: bool = False,
    limit: int = 25,
) -> "list[ScenarioRecord]":
    from app.persistence.records import ScenarioRecord
    query = "SELECT * FROM scenarios WHERE user_id=?"
    params: list[Any] = [user_id]
    if project_id:
        query += " AND project_id=?"
        params.append(project_id)
    if not include_archived:
        query += " AND archived=0"
    query += " ORDER BY updated_at DESC LIMIT ?"
    params.append(limit)

    with get_cursor() as cur:
        cur.execute(query, tuple(params))
        return [ScenarioRecord.from_row(row) for row in cur.fetchall()]


def resolve_active_scenario_runtime_snapshot(
    user_id: str,
    project_id: str,
    active_scenario_id: Optional[str],
) -> tuple[Optional["ScenarioRecord"], Optional[dict[str, Any]], Optional[str]]:
    """Resolve the clean saved runtime snapshot for the active scenario.

    Returns a tuple of:
      (scenario_record, resolved_snapshot, warning_message)

    Rules:
    - Base Case => full base_input_set / snapshot
    - Non-base => resolve_scenario_snapshot(base_case.base_input_set, overrides_json)
    - Missing / invalid scenario => (None, None, warning)
    """
    from app.persistence.repository import get_base_case_scenario

    if not active_scenario_id:
        return None, None, None

    scenario_record = get_scenario(active_scenario_id, user_id)
    if scenario_record is None or scenario_record.archived or scenario_record.project_id != project_id:
        return None, None, (
            "Selected saved scenario was unavailable, so runtime fell back to the last clean saved boundary."
        )

    if scenario_record.is_base_case:
        snapshot = dict(scenario_record.base_input_set or scenario_record.snapshot or {})
        return scenario_record, snapshot, None

    base_case = None
    if scenario_record.parent_scenario_id:
        parent = get_scenario(scenario_record.parent_scenario_id, user_id)
        if parent is not None and parent.project_id == project_id and parent.is_base_case and not parent.archived:
            base_case = parent
    if base_case is None:
        base_case = get_base_case_scenario(user_id, project_id)

    base_input_set = {}
    # Q4 forks a CAS-reviewed complete Working Copy. Its immutable child
    # source snapshot must remain authoritative when an older Base scenario
    # has fewer populated values. Reuse this one canonical scenario resolver;
    # do not overwrite the Base or silently replace the child's source.
    if (scenario_record.replay_metadata or {}).get("action") == "q4_finding_whatif_v1":
        if not scenario_record.base_input_set:
            return scenario_record, None, "Q4 source snapshot unavailable."
        base_input_set = dict(scenario_record.base_input_set)
    elif base_case is not None:
        base_input_set = dict(base_case.base_input_set or base_case.snapshot or {})
    elif scenario_record.base_input_set:
        base_input_set = dict(scenario_record.base_input_set)

    snapshot = resolve_scenario_snapshot(base_input_set, scenario_record.overrides or {})
    warning = None
    if base_case is None:
        warning = (
            "Selected scenario did not have a resolvable Base Case record, so runtime used the scenario's saved base input set."
        )
    return scenario_record, snapshot, warning


# ============================================================
# Group B low-risk actions (Phase 53G-3)
# ============================================================


def rename_scenario(user_id: str, scenario_id: str, new_name: str, *, reject_duplicate_name: bool = False) -> bool:
    """Rename a scenario.

    ``reject_duplicate_name`` makes the clash check and the UPDATE ONE transaction (same rule as :func:`add_scenario`: another
    non-archived, non-base scenario of the same project with the same case-insensitive name); the scenario itself is excluded so a
    case-only rename of its own name still works.  Raises :class:`DuplicateScenarioName`; off by default for existing callers.
    """
    with get_cursor() as cur:
        _refuse_closed_storage_for_scenario(cur, user_id, scenario_id)
        if reject_duplicate_name:
            cur.execute(
                "SELECT 1 FROM scenarios t JOIN scenarios o ON o.project_id=t.project_id AND o.user_id=t.user_id "
                "WHERE t.scenario_id=? AND t.user_id=? AND o.scenario_id<>t.scenario_id AND o.archived=0 AND o.is_base_case=0 "
                "AND lower(trim(o.scenario_name))=? LIMIT 1",
                (scenario_id, user_id, (new_name or "").strip().lower()))
            if cur.fetchone() is not None:
                raise DuplicateScenarioName(new_name)
        cur.execute(
            "UPDATE scenarios SET scenario_name=?, updated_at=? WHERE scenario_id=? AND user_id=?",
            (new_name, _now_utc().isoformat(), scenario_id, user_id),
        )
        return cur.rowcount > 0


def archive_scenario(user_id: str, scenario_id: str) -> bool:
    with get_cursor() as cur:
        _refuse_closed_storage_for_scenario(cur, user_id, scenario_id)
        cur.execute(
            "UPDATE scenarios SET archived=1, updated_at=? WHERE scenario_id=? AND user_id=?",
            (_now_utc().isoformat(), scenario_id, user_id),
        )
        return cur.rowcount > 0


def promote_scenario_to_base_case(user_id: str, scenario_id: str) -> "Optional[ScenarioRecord]":
    """Promote an existing scenario to be its project's Base Case.

    The target is resolved first and must be this user's non-archived scenario; otherwise nothing is
    changed and ``None`` is returned.  Only the Base Case of the *same project* is demoted, and the
    demotion and promotion share one write transaction, so a failure leaves the project exactly as it was.
    Idempotent: safe to call on a scenario that is already the base case.
    """
    with get_cursor() as cur:
        if not cur.connection.in_transaction:
            cur.execute("BEGIN IMMEDIATE")
        cur.execute(
            "SELECT project_id FROM scenarios WHERE scenario_id=? AND user_id=? AND archived=0",
            (scenario_id, user_id),
        )
        target = cur.fetchone()
        if target is None:
            return None
        _refuse_closed_storage(cur, target[0])
        now = _now_utc().isoformat()
        cur.execute(
            "UPDATE scenarios SET is_base_case=0, updated_at=? "
            "WHERE user_id=? AND project_id=? AND is_base_case=1 AND scenario_id<>?",
            (now, user_id, target[0], scenario_id),
        )
        cur.execute(
            "UPDATE scenarios SET is_base_case=1, updated_at=? WHERE scenario_id=? AND user_id=? AND project_id=?",
            (now, scenario_id, user_id, target[0]),
        )
        if cur.rowcount != 1:
            raise RuntimeError("promote_scenario_to_base_case: target row vanished")
    return get_scenario(scenario_id, user_id)


def duplicate_scenario(user_id: str, scenario_id: str, new_name: Optional[str] = None) -> "Optional[ScenarioRecord]":
    from app.persistence.records import ScenarioRecord
    import copy
    record = get_scenario(scenario_id, user_id)
    if record is None:
        return None
    copy_name = new_name or f"{record.scenario_name} Copy"
    new_scenario_id = uuid.uuid4().hex[:16]
    now = _now_utc()
    replay_metadata = copy.deepcopy(record.replay_metadata or {})
    replay_metadata.setdefault("project_id", record.project_id)
    replay_metadata["scenario_id"] = new_scenario_id

    # Duplicate preserves scenario payload integrity (snapshot, base_input_set,
    # and overrides) while still creating a fresh non-base scenario shell with
    # a new scenario_id / name / timestamps and copied_from_scenario_id lineage.
    snapshot = copy.deepcopy(record.snapshot or {})
    governance_state = copy.deepcopy(record.governance_state or {})
    last_run_summary = copy.deepcopy(record.last_run_summary or {})
    base_input_set = copy.deepcopy(record.base_input_set or {})
    overrides = copy.deepcopy(record.overrides or {})

    with get_cursor() as cur:
        _refuse_closed_storage(cur, record.project_id)
        cur.execute(
            """
            INSERT INTO scenarios (
                scenario_id, project_id, user_id, scenario_name, project_code,
                source_project_template, copied_from_scenario_id, archived,
                is_base_case, parent_scenario_id,
                base_input_set_json, overrides_json,
                snapshot_json, governance_state_json,
                last_run_summary_json, replay_metadata_json,
                schema_version, created_at, updated_at
            ) VALUES (?, ?, ?, ?, ?, ?, ?, 0, 0, NULL, ?, ?, ?, ?, ?, ?, ?, ?, ?)
            """,
            (
                new_scenario_id,
                record.project_id,
                user_id,
                copy_name,
                record.project_code,
                record.source_project_template,
                record.scenario_id,
                _to_json(base_input_set),
                _to_json(overrides),
                _to_json(snapshot),
                _to_json(governance_state),
                _to_json(last_run_summary),
                _to_json(replay_metadata),
                record.schema_version or "1.0",
                now.isoformat(),
                now.isoformat(),
            ),
        )

    return ScenarioRecord(
        scenario_id=new_scenario_id,
        project_id=record.project_id,
        user_id=user_id,
        scenario_name=copy_name,
        project_code=record.project_code,
        source_project_template=record.source_project_template,
        copied_from_scenario_id=record.scenario_id,
        archived=False,
        is_base_case=False,
        parent_scenario_id=None,
        base_input_set=base_input_set,
        overrides=overrides,
        schema_version=record.schema_version or "1.0",
        snapshot=snapshot,
        governance_state=governance_state,
        last_run_summary=last_run_summary,
        replay_metadata=replay_metadata,
        created_at=now,
        updated_at=now,
    )


@workspace_freshness_writer
def select_scenario(
    user_id: str,
    project_id: str,
    scenario_id: str,
) -> bool:
    """Set the active scenario for the given project in workspace_state.

    Scenario-aware Last Run authority. Everything — the scenario row, the
    CURRENT workspace row, the scoped Run History lookup, the composite
    identity and the write — happens inside ONE ``BEGIN EXCLUSIVE``
    transaction (same pattern as ``v2_atomic_draft_update`` /
    ``v2_atomic_run_commit``); no pre-transaction read is ever used as
    economic or freshness authority.

    * The newest successful Run History row for project + scenario is the
      Last Run authority. It is promoted verbatim (immutable payloads, run
      composite hash, run-bound identity, recorded scenario id).
    * No such row: the scenario has no evidence — Last Run is cleared
      (NOT RUN), exactly as before.
    * The newest row exists but cannot be decoded: ``RunHistoryError`` is
      raised and NOTHING is written. An older row is never substituted.

    Returns False when the scenario/workspace is not valid for this
    project and user (decided inside the transaction).
    """
    from app.persistence.db import get_connection
    from app.persistence.records import ScenarioRecord, WorkspaceStateRecord
    from app.persistence.workspace_repository import _now_utc

    conn = get_connection()
    cur = None
    try:
        conn.execute("BEGIN EXCLUSIVE")
        cur = conn.cursor()
        cur.execute("SELECT * FROM scenarios WHERE scenario_id=? AND user_id=?",
                    (scenario_id, user_id))
        srow = cur.fetchone()
        record = ScenarioRecord.from_row(srow) if srow else None
        if record is None or record.project_id != project_id or record.archived:
            conn.execute("ROLLBACK")
            return False
        _refuse_closed_storage(cur, project_id)
        cur.execute("SELECT * FROM workspace_states WHERE user_id=? AND project_id=?",
                    (user_id, project_id))
        wrow = cur.fetchone()
        if wrow is None:
            conn.execute("ROLLBACK")
            return False
        ws = WorkspaceStateRecord.from_row(wrow)

        now = _now_utc()
        merged_replay_metadata = dict(ws.replay_metadata or {})
        merged_replay_metadata.update({"action": "select_scenario", "scenario_id": scenario_id})
        base_params = (
            scenario_id,
            record.scenario_name,
            # saved_snapshot preserved (form state is project-level);
            # use existing snapshot, never fall back to draft
            _workspace_state_to_json(ws.saved_snapshot if ws.saved_snapshot else ws.draft_snapshot),
        )

        # Newest scoped row ONLY (may raise RunHistoryError -> rollback, no write).
        newest = _newest_scenario_run_entry(
            cur, user_id, project_id, scenario_id,
            include_pre_scenario_base=bool(record.is_base_case))
        if newest is not None:
            merged_replay_metadata["p1_ux_fix_1"] = "restored_scenario_last_run"
            _restore_scenario_last_run(
                cur, ws=ws, entry=newest, record=record,
                base_params=base_params, replay_metadata=merged_replay_metadata, now=now)
        else:
            merged_replay_metadata["p1_ux_fix_1"] = "cleared_runtime_evidence"
            cur.execute(
                """
                UPDATE workspace_states
                SET active_scenario_id=?, active_scenario_name=?,
                    saved_snapshot_json=?,
                    last_runtime_snapshot_json='{}',
                    last_runtime_summary_json='{}',
                    last_runtime_snapshot_id=NULL,
                    last_runtime_origin=NULL,
                    dirty=0,
                    replay_metadata_json=?,
                    updated_at=?,
                    last_runtime_at=NULL
                WHERE workspace_id=? AND user_id=?
                """,
                (
                    *base_params,
                    # R9/N03: last_runtime_scenario_id is NOT updated here.
                    # It records which scenario produced the LAST RUN, not the
                    # newly selected scenario. Preserving it allows stale-scenario
                    # detection (active_scenario_id != last_runtime_scenario_id).
                    _workspace_state_to_json(merged_replay_metadata),
                    now.isoformat(),
                    ws.workspace_id,
                    user_id,
                ),
            )
        conn.execute("COMMIT")
        return True
    except Exception:
        try:
            conn.execute("ROLLBACK")
        except Exception:
            pass
        raise
    finally:
        if cur is not None:
            cur.close()
        conn.close()


def _newest_scenario_run_entry(cur, user_id: str, project_id: str, scenario_id: str,
                               include_pre_scenario_base: bool = False):
    """The NEWEST successful Run History entry for project + scenario, or None.

    ``ORDER BY ran_at DESC, history_id DESC LIMIT 1`` is the Last Run
    authority. A malformed newest row raises ``RunHistoryError`` — an older
    valid row is NEVER substituted for it.

    A Base Case run committed before any scenario row existed records no
    scenario id (None == Base Case in the canonical identity); it is in scope
    for the Base scenario only.
    """
    from app.persistence.run_history_repository import _decode_entry

    scope = ("(last_runtime_scenario_id=? OR last_runtime_scenario_id IS NULL)"
             if include_pre_scenario_base else "last_runtime_scenario_id=?")
    cur.execute(
        "SELECT * FROM model_run_history WHERE user_id=? AND project_id=? "
        f"AND {scope} ORDER BY ran_at DESC, history_id DESC LIMIT 1",
        (user_id, project_id, scenario_id),
    )
    row = cur.fetchone()
    return _decode_entry(row) if row is not None else None


def _restore_scenario_last_run(cur, *, ws, entry, record, base_params,
                               replay_metadata, now) -> None:
    """Promote the scenario's own newest canonical Run to the workspace Last Run.

    Provenance is restored VERBATIM from the immutable history row (run
    composite hash, run-bound identity payload, recorded scenario id — never
    rewritten, never a hybrid). Freshness is decided against the canonical
    composite identity assembled on THIS transaction's cursor: CURRENT only
    when it equals the run's hash, or — Base Case only — when the narrowly
    defined pre-scenario Base equivalence is positively proven
    (``app.workbook.runtime_authority.pre_scenario_base_equivalent``).
    The run-input snapshot is restorable only when the run is provably
    current; a stale restore carries none (history does not store it).
    """
    import json

    from app.workbook.registry import WORKBOOK
    from app.workbook.runtime_authority import pre_scenario_base_equivalent
    from app.workbook.workbook_identity import assemble_transactional

    draft_json = json.dumps(ws.draft_snapshot if ws.draft_snapshot is not None else {})
    identity = assemble_transactional(
        draft_snapshot_json=draft_json,
        project_id=ws.project_id, user_id=ws.user_id,
        active_scenario_id=record.scenario_id, active_scenario_name=record.scenario_name,
        cursor=cur, workbook_version=WORKBOOK.version,
    )
    is_current = bool(entry.composite_hash) and identity.composite_hash == entry.composite_hash
    if not is_current:
        is_current = pre_scenario_base_equivalent(
            cur, draft_snapshot_json=draft_json, project_id=ws.project_id,
            user_id=ws.user_id, scenario=record,
            last_runtime_scenario_id=entry.last_runtime_scenario_id,
            last_hash=entry.composite_hash)
    snapshot_json = (_workspace_state_to_json(ws.draft_snapshot) if is_current else "{}")
    dump = lambda v: json.dumps(v if v is not None else {}, sort_keys=True)  # noqa: E731
    cur.execute(
        """
        UPDATE workspace_states
        SET active_scenario_id=?, active_scenario_name=?,
            saved_snapshot_json=?,
            last_runtime_snapshot_json=?,
            last_runtime_summary_json=?,
            last_runtime_snapshot_id=?,
            last_runtime_origin=?,
            last_runtime_scenario_id=?,
            last_runtime_at=?,
            last_runtime_composite_hash=?,
            last_runtime_identity_json=?,
            last_financial_statements_json=?,
            last_debt_schedule_json=?,
            last_tax_schedule_json=?,
            last_distribution_schedule_json=?,
            last_sponsor_schedule_json=?,
            last_integrity_evidence_json=?,
            any_run_committed=1,
            dirty=?,
            replay_metadata_json=?,
            updated_at=?
        WHERE workspace_id=? AND user_id=?
        """,
        (
            *base_params,
            snapshot_json,
            dump(entry.runtime_summary),
            entry.runtime_snapshot_id,
            entry.runtime_origin,
            entry.last_runtime_scenario_id,
            entry.ran_at,
            entry.composite_hash,
            (dump(entry.last_runtime_identity)
             if entry.last_runtime_identity is not None else None),
            dump(entry.financial_statements),
            dump(entry.debt_schedule),
            dump(entry.tax_schedule),
            dump(entry.distribution_schedule),
            dump(entry.sponsor_schedule),
            dump(entry.integrity_evidence),
            0 if is_current else 1,
            dump(replay_metadata),
            now.isoformat(),
            ws.workspace_id,
            ws.user_id,
        ),
    )


def _workspace_state_to_json(value) -> str:
    """Local helper to serialise workspace snapshot fields."""
    import json
    return json.dumps(value if value is not None else {})


# ============================================================
# Group B high-risk write: save_scenario (Phase 53G-4)
# ============================================================


def save_scenario(
    user_id: str,
    project_id: str,
    scenario_name: str,
    project_code: str,
    source_project_template: str,
    snapshot: dict[str, Any],
    governance_state: Optional[dict[str, Any]] = None,
    last_run_summary: Optional[dict[str, Any]] = None,
    copied_from_scenario_id: Optional[str] = None,
    replay_metadata: Optional[dict[str, Any]] = None,
    full_inputs: Optional[dict[str, Any]] = None,  # V3-8
) -> "ScenarioRecord":
    from app.persistence.records import ScenarioRecord
    scenario_id = uuid.uuid4().hex[:16]
    now = _now_utc()
    governance_state = governance_state or {}
    last_run_summary = last_run_summary or {}
    replay_metadata = dict(replay_metadata or {})
    replay_metadata.setdefault("project_id", project_id)
    replay_metadata.setdefault("scenario_id", scenario_id)

    with get_cursor() as cur:
        _refuse_closed_storage(cur, project_id)
        cur.execute(
            """
            INSERT INTO scenarios (
                scenario_id, project_id, user_id, scenario_name, project_code,
                source_project_template, copied_from_scenario_id, archived,
                snapshot_json, governance_state_json, last_run_summary_json, replay_metadata_json,
                full_inputs_json, created_at, updated_at
            ) VALUES (?, ?, ?, ?, ?, ?, ?, 0, ?, ?, ?, ?, ?, ?, ?)
            """,
            (
                scenario_id,
                project_id,
                user_id,
                scenario_name,
                project_code,
                source_project_template,
                copied_from_scenario_id,
                _to_json(snapshot),
                _to_json(governance_state),
                _to_json(last_run_summary),
                _to_json(replay_metadata),
                _to_json(full_inputs) if full_inputs is not None else None,
                now.isoformat(),
                now.isoformat(),
            ),
        )

    return ScenarioRecord(
        scenario_id=scenario_id,
        project_id=project_id,
        user_id=user_id,
        scenario_name=scenario_name,
        project_code=project_code,
        source_project_template=source_project_template,
        copied_from_scenario_id=copied_from_scenario_id,
        archived=False,
        snapshot=snapshot,
        governance_state=governance_state,
        last_run_summary=last_run_summary,
        replay_metadata=replay_metadata,
        created_at=now,
        updated_at=now,
        full_inputs=full_inputs,
    )


# ============================================================
# Group B high-risk write: add_scenario (Phase 53G-5)
# ============================================================


def add_scenario(
    user_id: str,
    project_id: str,
    project_code: str,
    scenario_name: str,
    parent_scenario_id: str,
    base_input_set: dict[str, Any],
    overrides: Optional[dict[str, Any]] = None,
    governance_state: Optional[dict[str, Any]] = None,
    replay_metadata: Optional[dict[str, Any]] = None,
    full_inputs: Optional[dict[str, Any]] = None,  # V3-8
    reject_duplicate_name: bool = False,
) -> "Optional[ScenarioRecord]":
    """Add a non-base scenario inheriting from a parent (typically the Base Case).

    ``reject_duplicate_name`` makes the name check and the insert ONE transaction: a repeated submission raises
    :class:`DuplicateScenarioName` instead of creating a second scenario (off by default for existing callers).

    The new scenario starts with empty overrides, so its effective snapshot
    is identical to the parent's base_input_set.
    """
    from app.persistence.records import ScenarioRecord
    # Resolve effective snapshot = base_input_set merged with overrides
    resolved = resolve_scenario_snapshot(base_input_set, overrides or {})

    scenario_id = uuid.uuid4().hex[:16]
    now = _now_utc()
    governance_state = dict(governance_state or {})
    replay_metadata = dict(replay_metadata or {})
    replay_metadata.setdefault("scenario_id", scenario_id)
    replay_metadata["parent_scenario_id"] = parent_scenario_id
    replay_metadata["action"] = "add_scenario"

    with get_cursor() as cur:
        _refuse_closed_storage(cur, project_id)
        if reject_duplicate_name:
            cur.execute(
                "SELECT 1 FROM scenarios WHERE user_id=? AND project_id=? AND archived=0 AND is_base_case=0 "
                "AND lower(trim(scenario_name))=? LIMIT 1",
                (user_id, project_id, (scenario_name or "").strip().lower()))
            if cur.fetchone() is not None:
                raise DuplicateScenarioName(scenario_name)
        cur.execute(
            """
            INSERT INTO scenarios (
                scenario_id, project_id, user_id, scenario_name, project_code,
                source_project_template, copied_from_scenario_id, archived,
                is_base_case, parent_scenario_id,
                base_input_set_json, overrides_json,
                snapshot_json, governance_state_json,
                last_run_summary_json, replay_metadata_json,
                schema_version, full_inputs_json, created_at, updated_at
            ) VALUES (?, ?, ?, ?, ?, ?, NULL, 0, 0, ?, ?, ?, ?, ?, ?, ?, '1.0', ?, ?, ?)
            """,
            (
                scenario_id,
                project_id,
                user_id,
                scenario_name,
                project_code,
                "",
                parent_scenario_id,
                _to_json(dict(base_input_set)),
                _to_json(dict(overrides or {})),
                _to_json(resolved),
                _to_json(governance_state),
                _to_json({}),
                _to_json(replay_metadata),
                _to_json(full_inputs) if full_inputs is not None else None,
                now.isoformat(),
                now.isoformat(),
            ),
        )

    return ScenarioRecord(
        scenario_id=scenario_id,
        project_id=project_id,
        user_id=user_id,
        scenario_name=scenario_name,
        project_code=project_code,
        source_project_template="",
        copied_from_scenario_id=None,
        archived=False,
        is_base_case=False,
        parent_scenario_id=parent_scenario_id,
        base_input_set=dict(base_input_set),
        overrides=dict(overrides or {}),
        schema_version="1.0",
        snapshot=resolved,
        governance_state=governance_state,
        last_run_summary={},
        replay_metadata=replay_metadata,
        created_at=now,
        updated_at=now,
        full_inputs=full_inputs,
    )


# ============================================================
# Group B high-risk write: update_scenario_overrides (Phase 53G-6)
# ============================================================


def _store_scenario_override_edit(record, mutate):
    """Update an active scenario from its current values under the writer lock."""
    from app.persistence.records import ScenarioRecord

    with get_cursor() as cur:
        if not cur.connection.in_transaction:
            cur.execute("BEGIN IMMEDIATE")
        cur.execute(
            "SELECT * FROM scenarios WHERE scenario_id=? AND user_id=? AND archived=0 AND is_base_case=0",
            (record.scenario_id, record.user_id),
        )
        row = cur.fetchone()
        if row is None:
            return None
        current = ScenarioRecord.from_row(row)
        _refuse_closed_storage(cur, current.project_id)
        overrides = dict(current.overrides)
        mutate(overrides)
        resolved = resolve_scenario_snapshot(current.base_input_set, overrides)
        now = _now_utc()
        cur.execute(
            "UPDATE scenarios SET overrides_json=?, snapshot_json=?, updated_at=? WHERE scenario_id=? AND user_id=?",
            (_to_json(overrides), _to_json(resolved), now.isoformat(), current.scenario_id, current.user_id),
        )
    current.overrides = overrides
    current.snapshot = resolved
    current.updated_at = now
    return current


def update_scenario_overrides(
    user_id: str,
    scenario_id: str,
    overrides: dict[str, Any],
) -> "Optional[ScenarioRecord]":
    """Patch the overrides_json of a non-base scenario.

    Only keys in SCENARIO_INPUT_FIELDS are accepted; everything else is
    dropped (Phase 20B invariant).

    Phase 57A-9C additive extension: a second allowlist of
    **reserved keys** is consulted BEFORE the silent-drop
    check. Reserved keys (currently ``_capex_sub_line_overrides``
    and ``_capex_sub_line_overrides_metadata``) are accepted
    as opaque blobs and merged into ``overrides_json``
    alongside the flat-path entries. This is the scenario
    override surface for CAPEX user-added sub-lines.

    Returns the updated ScenarioRecord or None if the scenario doesn't exist.
    """
    from app.persistence.records import ScenarioRecord
    record = get_scenario(scenario_id, user_id)
    if record is None:
        return None
    if record.is_base_case:
        return None  # base-case overrides are stored in base_input_set; use Inputs tab

    # Phase 57A-9C: reserved-key allowlist. These keys are
    # opaque blobs (sub-line override maps + metadata). They
    # pass the allowlist check before the SCENARIO_INPUT_FIELDS
    # silent-drop rule fires, so callers can persist CAPEX
    # sub-line per-scenario amounts without that data being
    # dropped on the floor.
    _RESERVED_OVERRIDE_KEYS = frozenset(
        {"_capex_sub_line_overrides", "_capex_sub_line_overrides_metadata",
         "_contingency_pct_overrides"}
    )

    # Typed contingency authority override: {"capex": pct|None, "opex": pct|None}.
    # Validated strictly (0-100, finite) so malformed state can never reach Run.
    if "_contingency_pct_overrides" in overrides:
        from app.contingency_authority import validate_pct
        raw_cont = overrides["_contingency_pct_overrides"]
        if not isinstance(raw_cont, dict) or set(raw_cont) - {"capex", "opex"}:
            raise ValueError(
                "_contingency_pct_overrides must be a mapping with only 'capex'/'opex' keys"
            )
        for _k, _v in raw_cont.items():
            if _v is not None:
                validate_pct(_v)

    # R3/F05 — Validate _capex_sub_line_overrides before persistence.
    # Each amount value in the map must be a finite float.  NaN / +Inf / -Inf
    # are rejected here so they can never reach the DB.  The metadata key is
    # NOT subjected to amount-map validation.
    if "_capex_sub_line_overrides" in overrides:
        from app.workbook.numeric_guard import NumericGuardError, assert_finite_float
        raw_map = overrides["_capex_sub_line_overrides"]
        if isinstance(raw_map, dict):
            for sub_line_id, amount in raw_map.items():
                try:
                    v = float(amount)
                    assert_finite_float(v, label=f"Sub-line amount ({sub_line_id})")
                except (ValueError, TypeError, NumericGuardError) as exc:
                    raise ValueError(
                        f"_capex_sub_line_overrides: non-finite amount for "
                        f"sub_line_id {sub_line_id!r}: {exc}"
                    ) from exc

    from app.workbook.interest_tax_config import SNAPSHOT_KEY as interest_tax_key
    if interest_tax_key in overrides:
        raise ValueError("Use the Interest Tax editor to change this scenario's interest tax assumptions.")

    admitted = SCENARIO_INPUT_FIELDS | _RESERVED_OVERRIDE_KEYS
    edits = {key: value for key, value in overrides.items() if key in admitted}
    return _store_scenario_override_edit(record, lambda current: current.update(edits))


# ============================================================
# Group B high-risk write: remove_scenario_overrides (scenario-reset)
# ============================================================


def remove_scenario_overrides(
    user_id: str,
    scenario_id: str,
    keys_to_remove: "list[str]",
) -> "Optional[ScenarioRecord]":
    """Remove specific override keys from a non-base-case scenario.

    Semantics: deletes the named keys from overrides_json so the scenario
    inherits the Base Case value for those fields on the next run.

    Critical invariant (override-reset):
        override key absent              ≠  override key present with 0.0
    A genuine persisted zero (0.0) must not be interpreted as "remove".
    Only keys explicitly passed in keys_to_remove are deleted.

    Unknown keys in keys_to_remove are silently ignored (no-op).
    Base Case scenarios return None (their overrides live in base_input_set).
    Returns the updated ScenarioRecord, or None if the scenario does not exist.
    """
    record = get_scenario(scenario_id, user_id)
    if record is None:
        return None
    if record.is_base_case:
        return None  # base-case values live in base_input_set; not removable here

    from app.workbook.interest_tax_config import SNAPSHOT_KEY as interest_tax_key
    if interest_tax_key in keys_to_remove:
        raise ValueError("Use the Interest Tax editor to change this scenario's interest tax assumptions.")

    def remove_fields(current):
        for key in keys_to_remove:
            current.pop(key, None)

    return _store_scenario_override_edit(record, remove_fields)


# ============================================================
# Group B high-risk write: get_or_create_base_case_scenario (Phase 53G-7)
# ============================================================


def get_base_case_scenario(user_id: str, project_id: str) -> "Optional[ScenarioRecord]":
    """Return the non-archived Base Case scenario for a project, if present."""
    from app.persistence.records import ScenarioRecord
    with get_cursor() as cur:
        cur.execute(
            """
            SELECT * FROM scenarios
            WHERE user_id=? AND project_id=? AND is_base_case=1 AND archived=0
            LIMIT 1
            """,
            (user_id, project_id),
        )
        row = cur.fetchone()
    return ScenarioRecord.from_row(row) if row else None


def get_or_create_base_case_scenario(
    user_id: str,
    project_id: str,
    project_code: str,
    project_name: str,
    project_type: str,
    source_project_template: str,
    base_input_set: dict[str, Any],
    governance_state: dict[str, Any],
    replay_metadata: Optional[dict[str, Any]] = None,
    full_inputs: Optional[dict[str, Any]] = None,  # V3-8
) -> "ScenarioRecord":
    """Return the existing Base Case scenario for a project, or create one."""
    from app.persistence.records import ScenarioRecord
    with get_cursor() as cur:
        cur.execute(
            """
            SELECT * FROM scenarios
            WHERE user_id=? AND project_id=? AND is_base_case=1 AND archived=0
            LIMIT 1
            """,
            (user_id, project_id),
        )
        row = cur.fetchone()

    if row:
        return ScenarioRecord.from_row(row)

    scenario_id = uuid.uuid4().hex[:16]
    now = _now_utc()
    governance_state = dict(governance_state or {})
    rm = dict(replay_metadata or {})
    rm.setdefault("project_id", project_id)
    rm.setdefault("scenario_id", scenario_id)
    rm["is_base_case"] = True

    with get_cursor() as cur:
        cur.execute(
            """
            INSERT INTO scenarios (
                scenario_id, project_id, user_id, scenario_name, project_code,
                source_project_template, copied_from_scenario_id, archived,
                is_base_case, parent_scenario_id,
                base_input_set_json, overrides_json, schema_version,
                snapshot_json, governance_state_json, last_run_summary_json,
                replay_metadata_json, full_inputs_json, created_at, updated_at
            ) VALUES (?, ?, ?, ?, ?, ?, NULL, 0, 1, NULL, ?, ?, '1.0', ?, ?, ?, ?, ?, ?, ?)
            """,
            (
                scenario_id,
                project_id,
                user_id,
                project_name or "Base Case",
                project_code,
                source_project_template,
                _to_json(base_input_set),
                _to_json({}),  # overrides_json
                # SCENARIO-2 fix: snapshot_json must be base_input_set (not governance_state).
                # Original code had these two values swapped, causing Base Case snapshot to
                # contain only governance keys {g20, lender_ready, r99_r102} and therefore
                # child scenarios inherited governance keys instead of real assumptions.
                _to_json(base_input_set),  # snapshot_json = full input (base + empty overrides)
                _to_json(governance_state),  # governance_state_json
                _to_json({}),  # last_run_summary_json
                _to_json(rm),
                _to_json(full_inputs) if full_inputs is not None else None,
                now.isoformat(),
                now.isoformat(),
            ),
        )

    return ScenarioRecord(
        scenario_id=scenario_id,
        project_id=project_id,
        user_id=user_id,
        scenario_name=project_name or "Base Case",
        project_code=project_code,
        source_project_template=source_project_template,
        copied_from_scenario_id=None,
        archived=False,
        is_base_case=True,
        parent_scenario_id=None,
        base_input_set=base_input_set,
        overrides={},
        schema_version="1.0",
        snapshot=base_input_set,
        governance_state=governance_state,
        last_run_summary={},
        replay_metadata=rm,
        created_at=now,
        updated_at=now,
        full_inputs=full_inputs,
    )
