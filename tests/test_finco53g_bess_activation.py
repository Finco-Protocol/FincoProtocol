"""FINCO53G — limited standalone grid-merchant Storage V1 activation (owner decision 2026-12-05).

Release posture on the literal switch (no monkeypatch opens it here), the D7 Storage-only operating envelope (horizon and
process-local Storage admission lane, limit and limit + 1), and the rollback-guard gaps recorded in the decision packet
§10.3: the legacy ``/run`` and ``/save-run`` paths driven PAST their unsaved-edits gate, and the CAPEX spending-profile Save
on a closed Storage project (was an unhandled 500). Every refusal is typed and writes nothing.
"""
from __future__ import annotations

import threading
import time
from dataclasses import replace

import pytest

from tests.test_finco53_bess_creator_lifecycle import released, USER, _projection, _save, BASE  # noqa: F401
from tests.test_finco53a_bess_export import _project as _created


def _project(env, name):
    """Wizard-created Storage project (compact horizon, explicit CIT) with its contract saved: ready for the confirmation."""
    record = _created(env, name=name)
    p = _projection(env, record)
    assert _save(env, record, p["contract"], p).status_code == 303
    return record
from tests.test_model_decision_workspace_v2 import env  # noqa: F401
from tests.bess_run_confirmation import run_storage as run


# ------------------------------------------------------------------------------------------------ release posture

def test_storage_release_posture_is_literal_and_exact():
    from app import product_capability as pc
    from app.v2.react_workspace_router import _PILOT_TIER
    from app.workbook import bess_config
    assert bess_config.ACTIVATION_ENABLED is True
    storage = pc.capability_by_key("storage")
    assert (storage.status, storage.runnable, storage.working_copy_editable, storage.canonical_last_run,
            storage.export_available, storage.reference_available, storage.public_visible) == (
        pc.ProductStatus.LIVE, True, True, True, True, True, True)
    assert storage.cloneable is False and storage.api_available is False
    assert "storage" in pc.LIVE_KEYS and "storage" not in pc.API_AVAILABLE_KEYS
    assert "Limited release" in storage.status_note
    joined = " ".join(storage.limitations)
    for phrase in ("negative prices", "augmentation", "LCOS", "shareholder loans", "all-equity", "entered corporate income tax",
                   "final operating day", "operating envelope", "cannot be cloned"):
        assert phrase in joined, phrase
    assert _PILOT_TIER["storage"] == "LIVE"          # presentation only: every capability above is unchanged
    # the other Storage switches stay closed
    from app.services import m7_bess_authority
    from app.bess_commercial_candidate import contracts as commercial
    from app.v2 import bess_candidate_router
    assert m7_bess_authority.ACTIVATION_ENABLED is False and commercial.ACTIVATION_ENABLED is False
    assert bess_candidate_router.CANDIDATE_UI_ENABLED is False


def test_envelope_constants_match_the_approved_smallest_row():
    from app.workbook import bess_config
    assert bess_config.STORAGE_MAX_HORIZON_YEARS == 25
    assert bess_config.STORAGE_MAX_CONCURRENT_RUNS_PER_PROCESS == 1
    assert bess_config.STORAGE_REQUIRED_HEADROOM_GB_PER_PROCESS == 0.5         # decision packet §12
    assert 0.376 * 1.25 <= bess_config.STORAGE_REQUIRED_HEADROOM_GB_PER_PROCESS        # measured 0.376 GB + 25 %, rounded up
    from domain.bess.contracts import MAX_HOURS
    assert MAX_HOURS == 300_000                                                # native ceiling unchanged
    lane = bess_config.storage_run_lane()
    assert lane is bess_config.storage_run_lane() and lane.limit == 1 and lane.name == "storage"


# ------------------------------------------------------------------------------------------------ D7 horizon

class _Inputs:
    def __init__(self, years):
        self.info = type("Info", (), {"horizon_years": years})()


@pytest.mark.parametrize("years", [1, 2, 24, 25])
def test_horizon_envelope_accepts_up_to_the_limit(years):
    from app.workbook import bess_config
    bess_config.require_storage_envelope(_Inputs(years))


@pytest.mark.parametrize("years", [26, 34, 50, None, True, 25.0, "25"])
def test_horizon_envelope_refuses_limit_plus_one_and_non_integers(years):
    from app.workbook import bess_config
    with pytest.raises(ValueError, match="^BESS_STORAGE_HORIZON_ENVELOPE_EXCEEDED"):
        bess_config.require_storage_envelope(_Inputs(years))


def _history_count(record):
    from app.persistence.run_history_repository import get_run_history
    return len(get_run_history(USER, record.project_id))


def _workspace_row(record):
    from app.persistence.db import get_cursor
    with get_cursor() as cur:
        cur.execute("SELECT * FROM workspace_states WHERE project_id=?", (record.project_id,))
        return [tuple(r) for r in cur.fetchall()]


def _set_horizon(env, record, years):
    """Set the horizon BEFORE the first contract Save, so the starting contract covers the full canonical horizon."""
    from app.persistence.workspace_repository import get_workspace_state, save_workspace_state
    ws = get_workspace_state(USER, record.project_id)
    snap = dict(ws.draft_snapshot)
    snap.update(horizon_years=str(years), tenor_years="15")
    save_workspace_state(user_id=USER, project_id=record.project_id, project_code=record.project_code, draft_snapshot=snap,
                         saved_snapshot=snap, last_runtime_snapshot={}, last_runtime_summary={}, governance_state={})
    p = _projection(env, record)
    assert _save(env, record, p["contract"], p).status_code == 303      # contract re-derived for the full horizon


def test_run_refuses_a_horizon_above_the_envelope_before_any_reservation_or_write(released):
    env = released
    record = _created(env, name="Envelope 26y")
    _set_horizon(env, record, 26)
    from tests.run_clone_csrf import post_valid_csrf
    from tests.test_model_financing_f2 import _workbook_tokens
    before = _workspace_row(record)
    for headers in ({"Accept": "application/json"}, {"HX-Request": "true"}):
        response = post_valid_csrf(env.client, "/v2/workbook/run", headers=headers, follow_redirects=False,
                                   data=dict(project=record.project_code, **_workbook_tokens(env, record.project_code)))
        assert "BESS_STORAGE_HORIZON_ENVELOPE_EXCEEDED" in response.text and "25 years" in response.text
        if "Accept" in headers:
            assert response.status_code == 409 and response.json()["error_code"] == "BESS_STORAGE_HORIZON_ENVELOPE_EXCEEDED"
            assert "bess_run_confirmation" not in response.json()
    assert _history_count(record) == 0 and _workspace_row(record) == before
    # the product shows the selected maximum and reason before Run
    envelope = _projection(env, record)["run_inputs"]["envelope"]
    assert envelope == {"id": "D7_25Y_1_PER_PROCESS", "max_horizon_years": 25, "max_concurrent_storage_runs_per_process": 1,
                        "disclosure": envelope["disclosure"]}
    assert "memory capacity safety" in envelope["disclosure"]


# ------------------------------------------------------------------------------------------------ D7 admission lane

def test_lane_limit_plus_one_is_the_typed_busy_refusal_and_never_consumes_the_global_gate():
    import asyncio
    from app.runtime.model_execution import (AdmissionLane, ModelExecutionBusy, ModelExecutionConfig, ModelExecutor,
                                             ModelExecutionTimeout, admission_lane)
    executor = ModelExecutor(ModelExecutionConfig(concurrency=2, mode="thread", timeout_seconds=1))
    lane = AdmissionLane("storage", 1)
    release = threading.Event()

    def slow():
        release.wait(10)
        return 7

    async def scenario():
        with admission_lane(lane):
            first = asyncio.ensure_future(executor.run_process(slow))
            await asyncio.sleep(0.05)
            assert lane.active == 1 and executor.stats()["active"] == 1
            with pytest.raises(ModelExecutionBusy):                       # limit + 1 inside the lane
                await executor.run_process(slow)
            assert lane.busy_rejected == 1 and executor.stats()["active"] == 1   # the refusal took no global slot
        # outside the lane another vertical still has the remaining global slot
        other = asyncio.ensure_future(executor.run_process(lambda: 3))
        assert await other == 3
        # the caller stops waiting (timeout) but the calculation is still running: the lane slot stays HELD
        with pytest.raises(ModelExecutionTimeout):
            await first
        assert lane.active == 1
        with admission_lane(lane), pytest.raises(ModelExecutionBusy):
            await executor.run_process(slow)
        release.set()
        for _ in range(100):
            if lane.active == 0:
                break
            await asyncio.sleep(0.02)
        assert lane.active == 0                                           # freed only when the calculation ended
        with admission_lane(lane):
            assert await executor.run_process(lambda: 5) == 5
        assert lane.active == 0

    asyncio.run(scenario())
    assert executor.shutdown_and_join() == []


def test_lane_rejects_invalid_limits():
    from app.runtime.model_execution import AdmissionLane, ModelExecutionConfigError
    for bad in (0, -1, 9, True, 1.0):
        with pytest.raises(ModelExecutionConfigError):
            AdmissionLane("x", bad)


def test_storage_run_at_limit_plus_one_is_busy_with_no_history_and_runs_after_release(released):
    env = released
    record = _project(env, name="Lane battery")
    from app.workbook import bess_config
    from tests.bess_run_confirmation import confirm_through_offer, post_storage_run
    from app.persistence.workspace_repository import get_workspace_state
    confirm_through_offer(env, record.project_code)
    lane = bess_config.storage_run_lane()
    lane.acquire()                                    # another Storage Run holds the only slot of this process
    try:
        before_summary = get_workspace_state(USER, record.project_id).last_runtime_summary
        response = post_storage_run(env, record.project_code)
        assert response.status_code == 429 and response.headers.get("Retry-After") == "5"
        assert _history_count(record) == 0
        assert get_workspace_state(USER, record.project_id).last_runtime_summary == before_summary
        assert lane.busy_rejected >= 1
        # a Solar/Wind Run is not limited by the Storage lane
    finally:
        lane.release()
    ws, _ = run(env, record)
    assert ws.last_runtime_summary and _history_count(record) == 1 and lane.active == 0


# ------------------------------------------------------------------------------------------------ legacy /run and /save-run

def _legacy_client(monkeypatch):
    from app.auth import COOKIE_NAME, create_session_token
    from starlette.testclient import TestClient
    monkeypatch.setenv("FINCO_APP_MODE", "development")
    import main_web
    client = TestClient(main_web.app, base_url="https://legacy-run.local", raise_server_exceptions=False)
    client.cookies.set(COOKIE_NAME, create_session_token(user_id=USER, username="admin"))
    return client, main_web


def _past_the_gate(record, main_web):
    """A clean workspace whose saved snapshot equals what the legacy form collects, so the unsaved-edits gate ALLOWS the
    Run: only the Storage refusal can stop it (the guard's ``allowed`` is asserted here)."""
    from app.auth import generate_csrf_token
    from app.persistence.workspace_repository import get_workspace_state, save_workspace_state
    ws = get_workspace_state(USER, record.project_id)
    raw = {k: ("" if v is None else str(v)) for k, v in (ws.saved_snapshot or {}).items() if not isinstance(v, (dict, list))}
    raw["active_project"] = record.project_code.lower()
    collected = {k: v for k, v in main_web._collect_form_snapshot(raw).items() if v != ""}
    # FINCO53N: a new Storage working copy now carries the verified rate contract like every other vertical; the save below
    # re-applies it (workspace_repository.preserve_rate_provenance), so the snapshot under test must carry it too.
    from app.input_adapter import RATE_UNIT_KEY
    for key in (RATE_UNIT_KEY, "_finval_interest_rate_origin"):
        if key in (ws.saved_snapshot or {}):
            collected[key] = ws.saved_snapshot[key]
    save_workspace_state(user_id=USER, project_id=record.project_id, project_code=record.project_code,
                         draft_snapshot=ws.draft_snapshot, saved_snapshot=collected,
                         last_runtime_snapshot=ws.last_runtime_snapshot, last_runtime_summary=ws.last_runtime_summary,
                         governance_state={})
    from app.persistence.repository import runtime_guard_for_snapshot
    allowed, _origin, message = runtime_guard_for_snapshot(get_workspace_state(USER, record.project_id), collected)
    assert allowed, message
    return dict(collected, csrf_token=generate_csrf_token())


def _fingerprint(record):
    from app.persistence.db import get_cursor
    with get_cursor() as cur:
        cur.execute("SELECT * FROM workspace_states WHERE project_id=?", (record.project_id,))
        ws = [tuple(r) for r in cur.fetchall()]
        cur.execute("SELECT * FROM projects WHERE project_id=?", (record.project_id,))
        project = [tuple(r) for r in cur.fetchall()]
        cur.execute("SELECT * FROM scenarios WHERE project_id=? ORDER BY scenario_id", (record.project_id,))
        scenarios = [tuple(r) for r in cur.fetchall()]
        cur.execute("SELECT COUNT(*) FROM projects")
        projects = cur.fetchone()[0]
    return ws, project, scenarios, projects, _history_count(record)


@pytest.mark.parametrize("closed", [False, True], ids=["released", "rolled-back"])
def test_legacy_run_and_save_run_never_compute_a_storage_project_past_the_unsaved_edits_gate(released, monkeypatch, closed):
    env = released
    record = _project(env, name="Legacy run battery")
    run(env, record)                                   # a committed canonical Run exists (history 1)
    client, main_web = _legacy_client(monkeypatch)
    form = _past_the_gate(record, main_web)
    if closed:
        from app import product_capability as capabilities
        from app.workbook import bess_config
        monkeypatch.setattr(capabilities, "PRODUCT_CAPABILITIES", tuple(
            replace(c, status=capabilities.ProductStatus.PREVIEW, runnable=False, working_copy_editable=False,
                    canonical_last_run=False, export_available=False) if c.key == "storage" else c
            for c in capabilities.PRODUCT_CAPABILITIES))
        monkeypatch.setattr(bess_config, "ACTIVATION_ENABLED", False)
    expected = "BESS_FINANCIAL_ACTIVATION_RELEASE_CLOSED" if closed else "LEGACY_RUN_STORAGE_UNSUPPORTED"
    before = _fingerprint(record)
    assert before[-1] == 1
    for url in ("/run", "/save-run"):
        response = client.post(url, data=form)
        assert response.status_code == 409, (url, response.status_code, response.text[:300])
        assert expected in response.text, (url, response.text[:300])
        assert _fingerprint(record) == before, url


def test_legacy_storage_refusal_helper_is_storage_only():
    from types import SimpleNamespace
    from app.workbook import bess_config
    assert bess_config.legacy_run_refusal(SimpleNamespace(project_type="Solar")) is None
    assert bess_config.legacy_run_refusal(SimpleNamespace(project_type="Wind")) is None
    assert bess_config.legacy_run_refusal(SimpleNamespace(project_type=" storage ")).startswith("LEGACY_RUN_STORAGE_UNSUPPORTED")


# ------------------------------------------------------------------------------------------------ CAPEX spending profile

def test_capex_spending_profile_save_on_a_closed_storage_project_is_a_typed_refusal_not_a_500(released, monkeypatch):
    env = released
    from app.v2.capex_router import capex_router
    if not any(getattr(r, "path", "") == "/v2/capex/spending-profiles/save" for r in env.client.app.routes):
        env.client.app.include_router(capex_router, prefix="/v2/capex")
    record = _project(env, name="Profile battery")
    run(env, record)
    page = env.client.get("/v2/model-react/capex/profiles", params={"project": record.project_code})
    assert page.status_code == 200, page.text[:300]
    data = page.json()
    keys = [i["item_key"] for i in data["items"] if i["amount_keur"] > 0]
    assert keys
    fields = {"project": record.project_code, "csrf_token": data["save"]["csrf_token"],
              "content_hash": data["save"]["content_hash"], "action": "save"}
    for index, key in enumerate(keys):
        fields.update({f"key_{index}": key, f"shape_{index}": "FRONT_LOADED", f"explicit_{index}": "", f"milestone_{index}": ""})
    from app import product_capability as capabilities
    from app.workbook import bess_config
    monkeypatch.setattr(capabilities, "PRODUCT_CAPABILITIES", tuple(
        replace(c, status=capabilities.ProductStatus.PREVIEW, runnable=False, working_copy_editable=False,
                canonical_last_run=False, export_available=False) if c.key == "storage" else c
        for c in capabilities.PRODUCT_CAPABILITIES))
    monkeypatch.setattr(bess_config, "ACTIVATION_ENABLED", False)
    from starlette.testclient import TestClient
    client = TestClient(env.client.app, base_url=str(env.client.base_url), raise_server_exceptions=False)
    client.cookies.update(env.client.cookies)
    before = _fingerprint(record)
    for method, url, body in (("post", "/v2/capex/spending-profiles/save", fields),
                              ("post", "/v2/capex/spending-profiles/preview", fields),
                              ("get", "/v2/capex/spending-profiles", None)):
        response = (client.post(url, data=body, follow_redirects=False) if method == "post"
                    else client.get(url, params={"project": record.project_code}, follow_redirects=False))
        assert response.status_code == 409, (url, response.status_code, response.text[:300])
        assert "BESS_FINANCIAL_ACTIVATION_RELEASE_CLOSED" in response.text, url
        assert _fingerprint(record) == before, url
    # the React CAPEX profile read and preview are the same typed refusal (were an unhandled 500)
    for url in ("/v2/model-react/capex/profiles", "/v2/model-react/capex/preview"):
        response = client.get(url, params={"project": record.project_code}, headers={"x-finco-react-request": "1"})
        assert response.status_code == 409 and response.json()["code"] == "BESS_FINANCIAL_ACTIVATION_RELEASE_CLOSED", (url, response.text[:300])
        assert _fingerprint(record) == before, url
    # the committed project stays readable through the canonical surfaces
    assert client.get("/v2/model-react/runs", params={"project": record.project_code}).status_code == 200


def test_capex_profile_reads_of_the_storage_reference_after_rollback_are_typed_refusals_not_500(released, monkeypatch):
    """The protected Storage reference (not wizard-created) under the documented rollback: the React and the legacy CAPEX
    profile reads refuse with the typed code instead of the pre-FINCO53G unhandled 500 (SnapshotInputError)."""
    env = released
    from app.v2.capex_router import capex_router
    if not any(getattr(r, "path", "") == "/v2/capex/spending-profiles" for r in env.client.app.routes):
        env.client.app.include_router(capex_router, prefix="/v2/capex")
    from app.services.project_library_service import ensure_reference_models
    from app.persistence.projects_repository import get_reference_by_template_source
    from tests.bess_rollback import close_storage
    ensure_reference_models()
    reference = get_reference_by_template_source("generic_storage_reference")
    close_storage(monkeypatch)
    from starlette.testclient import TestClient
    client = TestClient(env.client.app, base_url=str(env.client.base_url), raise_server_exceptions=False)
    client.cookies.update(env.client.cookies)
    for url in ("/v2/model-react/capex/profiles", "/v2/model-react/capex/preview", "/v2/capex/spending-profiles"):
        response = client.get(url, params={"project": reference.project_code}, headers={"x-finco-react-request": "1"},
                              follow_redirects=False)
        assert response.status_code == 409, (url, response.status_code, response.text[:300])
        assert "BESS_FINANCIAL_ACTIVATION_RELEASE_CLOSED" in response.text, url


# ------------------------------------------------------------------------------------------------ D6: dedicated Create only

def _project_rows():
    from app.persistence.db import get_cursor
    with get_cursor() as cur:
        cur.execute("SELECT project_code, project_type, template_source, project_role FROM projects WHERE user_id=? ORDER BY project_code",
                    (USER,))
        return [tuple(r) for r in cur.fetchall()]


@pytest.mark.parametrize("closed", [False, True])
def test_legacy_run_and_save_run_with_a_storage_form_write_no_project(released, monkeypatch, closed):
    """Independent-review finding: a Storage form naming no existing project used to make the legacy helper WRITE a Storage project
    (seeded from a generic default) before the refusal. It is now refused before any write: no project row, no workspace."""
    from app.auth import generate_csrf_token
    client, _main_web = _legacy_client(monkeypatch)
    if closed:
        from tests.bess_rollback import close_storage
        close_storage(monkeypatch)
    before = _project_rows()
    for url in ("/run", "/save-run"):
        for kind in ("Storage", "bess", " STORAGE "):
            response = client.post(url, data={"project_type": kind, "active_project": "legacy-form-battery",
                                              "project_name": "Legacy form battery", "csrf_token": generate_csrf_token()})
            assert response.status_code == 409, (url, kind, response.status_code, response.text[:300])
            assert "LEGACY_RUN_STORAGE_UNSUPPORTED" in response.text or "BESS_FINANCIAL_ACTIVATION_RELEASE_CLOSED" in response.text
            assert _project_rows() == before, (url, kind)


def test_a_storage_row_not_made_by_the_creator_is_inert_when_released(released):
    """A user-owned Storage row without the creator's COMPLETE request-keyed provenance (legacy helpers, historical copies) is
    readable but never edited or run: contract Save, cost/confirmation writers and Run are typed CREATOR_REQUIRED refusals,
    the Storage read model is read-only, and nothing is written."""
    env = released
    from app.persistence.projects_repository import save_project
    from app.persistence.workspace_repository import save_workspace_state
    from app.v2.grid_router import router as grid_router
    from app.workbook import bess_config
    from app.persistence.workspace_repository import get_workspace_state
    from tests.model_mutation_csrf import post_valid_mutation

    env.client.app.include_router(grid_router, prefix="/v2")
    creator = _project(env, name="Creator battery")                 # the canonical creator's project: provenance holds
    assert bess_config.storage_creator_provenance(creator)
    snapshot = dict(get_workspace_state(USER, creator.project_id).saved_snapshot)
    snapshot.update(active_project="stray-battery", project_name="Stray battery")
    stray = save_project(user_id=USER, project_code="stray-battery", project_name="Stray battery",
                         source_project_template="generic_storage_reference", project_type="Storage",
                         project_origin="user_created", template_source="generic_storage_reference",
                         baseline_snapshot=snapshot, is_readonly=False, is_protected=False, project_role="user_project")
    save_workspace_state(user_id=USER, project_id=stray.project_id, project_code=stray.project_code, draft_snapshot=snapshot,
                         saved_snapshot=snapshot, last_runtime_snapshot={}, last_runtime_summary={}, governance_state={})
    assert not bess_config.storage_creator_provenance(stray)
    before = _fingerprint(stray)
    view = env.client.get("/v2/model-react/bess", params={"project": stray.project_code}).json()
    assert view["project"]["read_only"] is True
    p = _projection(env, stray)
    saved = _save(env, stray, p["contract"], p)
    assert saved.status_code == 409 and bess_config.CREATOR_REQUIRED in saved.text, saved.text[:300]
    tokens = env.client.get("/v2/model-react/workspace", params={"project": stray.project_code}).json()
    assert tokens["save_all"]["available"] is False
    project = {"project": stray.project_code}
    inputs = env.client.get("/v2/model-react/inputs", params=project).json()
    assert inputs["ok"] and not inputs["save"]["csrf_token"]
    revenue = env.client.get("/v2/model-react/revenue", params=project).json()
    assert revenue["ok"] and not revenue["save"]["csrf_token"]
    from app.auth import generate_csrf_token
    refused = env.client.post("/v2/workbook/revenue/contracts", data={
        **project, **revenue["save"], "csrf_token": generate_csrf_token(), "contracts": "",
    }, follow_redirects=False)
    assert refused.status_code == 409 and refused.json()["code"] == bess_config.CREATOR_REQUIRED
    scenarios = env.client.get("/v2/model-react/scenarios", params=project).json()
    assert scenarios["ok"] and all(not item["csrf_token"] for item in scenarios["mutations"].values()
                                   if isinstance(item, dict) and "csrf_token" in item)
    refused = post_valid_mutation(env.client, "/v2/workbook/scenarios/create",
                                 data={**project, "scenario_name": "Unavailable scenario"}, follow_redirects=False)
    assert refused.status_code == 409 and refused.json()["code"] == bess_config.CREATOR_REQUIRED
    identity = tokens["workbook"]
    tax = {"field_id": "tax.assumptions.cit_rate_pct", "value": "31"}
    edit = {**project, "content_hash": identity["composite_hash"], "workbook_version": identity["version"]}
    refused = post_valid_mutation(env.client, "/v2/workbook/grid/save",
                                 json={**edit, "scenario_id": identity["scenario_id"], "cells": [tax]})
    assert refused.status_code == 422 and bess_config.CREATOR_REQUIRED in refused.text
    refused = post_valid_mutation(env.client, "/v2/workbook/update",
                                 data={**edit, **tax}, follow_redirects=False)
    assert refused.status_code == 303 and bess_config.CREATOR_REQUIRED in refused.headers["location"]
    from tests.run_clone_csrf import post_valid_csrf
    response = post_valid_csrf(env.client, "/v2/workbook/run",
                               data={"project": stray.project_code, "workbook_version": "2",
                                     "content_hash": tokens.get("save", {}).get("content_hash", "0" * 64)},
                               headers={"accept": "application/json"})
    assert response.status_code == 409 and response.json()["error_code"] == bess_config.CREATOR_REQUIRED, response.text[:300]
    assert _fingerprint(stray) == before


def test_the_service_clone_of_the_storage_reference_is_refused_unless_creator_keyed(released):
    from app.services.project_library_service import ensure_reference_models, create_working_copy, UnsupportedProjectRuntimeError
    from app.persistence.projects_repository import get_reference_by_template_source
    from app.workbook import bess_config
    ensure_reference_models()
    reference = get_reference_by_template_source("generic_storage_reference")
    assert bess_config.ACTIVATION_ENABLED is True
    before = _project_rows()
    with pytest.raises(UnsupportedProjectRuntimeError):
        create_working_copy(user_id=USER, source_reference_id=reference.project_id, requested_name="Plain clone")
    from app.services import project_library_service as pls
    with pytest.raises(UnsupportedProjectRuntimeError):
        pls._create_working_copy(USER, reference.project_id, "Server keyed",
                                 {"request_id": "server-" + "0" * 32, "params_digest": "", "purpose": "unkeyed-server-generated"})
    assert _project_rows() == before
