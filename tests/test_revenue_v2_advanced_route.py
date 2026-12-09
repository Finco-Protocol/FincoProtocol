"""Authenticated Revenue stress route guard tests.

No financial mock is used to claim numerical correctness: these cases prove
rejected requests never reach the production financial runner. The actual
read-only Solar/Wind run is tested in test_revenue_v2_advanced_curves.py.
"""
from __future__ import annotations

from tests.model_mutation_csrf import post_valid_mutation

import asyncio
import json
import multiprocessing
from concurrent.futures import ThreadPoolExecutor
from dataclasses import replace
from pathlib import Path
from threading import Event

import httpx
import pytest

from tests.test_model_decision_workspace_v2 import env
from tests.test_wf07_revenue_multistream import contracts


@pytest.fixture(autouse=True)
def isolate_worker_database(env, monkeypatch):
    from app.persistence import db

    monkeypatch.setenv("FINCO_DB_PATH", db.DB_PATH)


def _hold_model_job(function, started, release, *args, **kwargs):
    started.put(None)
    if not release.wait(25):
        raise RuntimeError("Test did not release the admitted job")
    return function(*args, **kwargs)


def _commercial_request(env, record, *, merchant_price=70):
    from app.persistence.workspace_repository import get_workspace_state
    from app.workbook.service import WorkbookService

    ws = get_workspace_state("decision-user", record.project_id)
    inputs = WorkbookService.build_draft_input_set_from_workspace(ws).to_projectinputs()
    project = {"project": record.project_code}
    book = contracts(inputs, merchant_price=merchant_price)
    response = env.client.post("/v2/workbook/revenue/contracts", data={
        **project, **_rev_tokens(env.client, record.project_code), "contracts": json.dumps(book)})
    assert response.status_code in (200, 303), response.text[:500]
    return {**project, **_rev_tokens(env.client, record.project_code),
            "shock": "merchant_down", "amount_pct": "10"}


def _rev_tokens(client, project_code: str) -> dict[str, str]:
    res = client.get("/v2/model-react/revenue", params={"project": project_code})
    assert res.status_code == 200, res.text[:500]
    save = res.json()["save"]
    return {
        "csrf_token": save["csrf_token"],
        "content_hash": save["content_hash"],
        "workbook_version": save["workbook_version"],
    }


@pytest.mark.parametrize("invalid", [
    "unauthenticated", "csrf", "stale_cas", "other_owner", "protected",
    "unsupported_vertical", "unknown_driver",
])
def test_readonly_commercial_stress_fails_closed_without_financial_run(env, monkeypatch, invalid):
    from app.auth import COOKIE_NAME, create_session_token
    from app.persistence.db import get_connection
    from app.persistence.workspace_repository import get_workspace_state
    from app.workbook.service import WorkbookService

    if invalid == "unsupported_vertical":
        record = env.create("data_center")
        response = env.client.post("/v2/workbook/revenue/stress", data={
            "project": record.project_code, "csrf_token": _rev_tokens(env.client, record.project_code)["csrf_token"]})
        assert response.status_code == 422
        assert response.json() == {"error": "REVENUE_STRESS_UNSUPPORTED_VERTICAL"}
        return
    record = env.create()
    ws = get_workspace_state("decision-user", record.project_id)
    payload = contracts(WorkbookService.build_draft_input_set_from_workspace(ws).to_projectinputs())
    tokens = _rev_tokens(env.client, record.project_code)
    saved = env.client.post("/v2/workbook/revenue/contracts", data={
        "project": record.project_code, **tokens, "contracts": json.dumps(payload)})
    assert saved.status_code == 303 or saved.status_code == 200
    refreshed = _rev_tokens(env.client, record.project_code)
    data = {"project": record.project_code, **refreshed,
            "shock": "merchant_down", "amount_pct": "10", "expiry_date": ""}
    if invalid == "unauthenticated":
        env.client.cookies.clear()
        expected = 401
    elif invalid == "csrf":
        data["csrf_token"] = "forged"
        expected = 403
    elif invalid == "stale_cas":
        data["content_hash"] = "0" * 64
        expected = 409
    elif invalid == "other_owner":
        env.client.cookies.set(COOKIE_NAME, create_session_token(
            user_id="foreign-revenue-stress", username="foreign"))
        expected = 404
    elif invalid == "protected":
        conn = get_connection()
        try:
            conn.execute("UPDATE projects SET is_readonly=1, is_protected=1, "
                         "project_role='reference' WHERE project_id=?", (record.project_id,))
            conn.commit()
        finally:
            conn.close()
        expected = 409
    else:
        data["shock"] = "bank_price_override"
        expected = 422

    def forbidden(*args, **kwargs):
        pytest.fail("Denied request must not execute any canonical model")
    monkeypatch.setattr("app.services.sensitivity_service._run_once", forbidden)
    before = get_workspace_state("decision-user", record.project_id)
    reply = env.client.post("/v2/workbook/revenue/stress", data=data)
    assert reply.status_code == expected, reply.text[:2000]
    assert get_workspace_state("decision-user", record.project_id) == before


def test_readonly_stress_form_reuses_existing_csrf_and_composite_identity(env):
    record = env.create()
    ws_tokens = env.client.get("/v2/model-react/workspace", params={"project": record.project_code}).json()["workbook"]
    rev_save = env.client.get("/v2/model-react/revenue", params={"project": record.project_code}).json()["save"]
    assert rev_save["csrf_token"]
    assert ws_tokens["composite_hash"] == rev_save["content_hash"]
    assert rev_save["url"] == "/v2/workbook/revenue/contracts"


@pytest.mark.parametrize("mode", ["process", "thread"])
def test_stress_financial_authority_refusal_matches_in_both_modes(env, monkeypatch, mode):
    from app.persistence import db
    from app.runtime import model_execution as me

    data = _commercial_request(env, env.create())
    database = Path(db.DB_PATH)
    before = database.read_bytes()
    executor = me.ModelExecutor(me.ModelExecutionConfig(concurrency=1, mode=mode))
    assert me.reset_model_executor_for_tests(executor) == []
    submit = executor._submit

    def submit_unpromoted_input(kind, function, args, kwargs):
        project, = args
        unpromoted = replace(project, tax=replace(project.tax, clean_cash_tax_timing_enabled=False))
        return submit(kind, function, (unpromoted,), kwargs)

    monkeypatch.setattr(executor, "_submit", submit_unpromoted_input)
    response = env.client.post("/v2/workbook/revenue/stress", data=data)
    assert response.status_code == 422
    assert "UNAVAILABLE: canonical financial comparison failed; no saved state changed." in response.text
    assert "CLEAN_RUNTIME_TAX_POLICY_NOT_READY" not in response.text
    assert "rc-stress-table" not in response.text
    assert executor.stats()["failed"] == 1
    assert database.read_bytes() == before


@pytest.mark.parametrize(("vertical", "selected_scenario"), [
    ("solar", "base"), ("wind", "base"), ("solar", "child"),
])
def test_successful_readonly_stress_preserves_working_copy_history_and_scenario(
        env, vertical, selected_scenario):
    """Run the actual comparison over HTTP in a spawned model worker."""
    from copy import deepcopy
    from app.persistence import db
    from app.persistence.workspace_repository import get_workspace_state
    from app.persistence.run_history_repository import get_run_history
    from app.persistence.scenarios_repository import get_scenario
    from app.persistence.records import ScenarioRecord
    from app.runtime.model_execution import (
        ModelExecutionConfig, ModelExecutor, reset_model_executor_for_tests,
    )
    from app.workbook.service import WorkbookService

    def persisted_scenario_snapshot(record):
        """Value snapshot of every persisted ScenarioRecord slot, not object identity."""
        assert isinstance(record, ScenarioRecord)
        slots = ScenarioRecord.__slots__
        assert len(slots) == 20 and len(set(slots)) == len(slots)
        return {name: deepcopy(getattr(record, name)) for name in slots}

    owner = "decision-user"
    record = env.create(vertical)
    project = {"project": record.project_code}

    def tokens_now():
        return _rev_tokens(env.client, record.project_code)

    def state():
        return get_workspace_state(owner, record.project_id)

    payload = contracts(WorkbookService.build_draft_input_set_from_workspace(
        state()).to_projectinputs(), technology=vertical, price=90, merchant_price=80)
    response = env.client.post("/v2/workbook/revenue/contracts", data={
        **project, **tokens_now(), "contracts": json.dumps(payload)})
    assert response.status_code in (200, 303), response.text[:500]

    if selected_scenario == "child":
        created = post_valid_mutation(env.client, "/v2/workbook/scenarios/create",
            data={**project, "scenario_name": "Synthetic Commercial Child"})
        assert created.status_code == 200
        active = state().active_scenario_id
        assert active is not None
        selection_before = persisted_scenario_snapshot(
            get_scenario(scenario_id=active, user_id=owner))
    else:
        selection_before = None

    original_ws = deepcopy(state())
    original_history = deepcopy(get_run_history(owner, record.project_id))
    data = {**project, **tokens_now(), "shock": "merchant_down",
            "amount_pct": "10", "expiry_date": ""}
    database = Path(db.DB_PATH)
    before_bytes = database.read_bytes()
    executor = ModelExecutor(ModelExecutionConfig(concurrency=1, mode="process"))
    assert reset_model_executor_for_tests(executor) == []
    result = env.client.post("/v2/workbook/revenue/stress", data=data)
    assert result.status_code == 200, result.text[:1500]
    assert "revenue-stress-results" in result.text
    assert "Bank-specific case: UNAVAILABLE" in result.text
    stats = executor.stats()
    assert (stats["pools_created"], stats["admitted"], stats["completed"], stats["active"]) == (1, 1, 1, 0)
    refused = env.client.post("/v2/workbook/revenue/stress", data={**data, "shock": "bank_price_override"})
    assert refused.status_code == 422
    assert "STRESS_UNSUPPORTED: unrecognized commercial stress" in refused.text
    assert executor.stats()["failed"] == 1
    assert database.read_bytes() == before_bytes
    assert state() == original_ws  # Includes Working Copy, Last Run and selected scenario
    assert state().active_scenario_id == original_ws.active_scenario_id
    assert get_run_history(owner, record.project_id) == original_history
    if selection_before is not None:
        persisted_after = persisted_scenario_snapshot(
            get_scenario(scenario_id=original_ws.active_scenario_id, user_id=owner))
        assert persisted_after == selection_before  # Every persisted slot, recursively and by value


@pytest.mark.parametrize("mode", ["process", "thread"])
def test_stress_run_and_sensitivity_share_admission_and_stress_rechecks_cas(env, monkeypatch, mode):
    from app.persistence import db
    from app.runtime import model_execution as me
    from tests.run_clone_csrf import post_valid_csrf

    run_project = env.create()
    stress_project = env.create()
    stress = _commercial_request(env, stress_project)
    run = {"project": run_project.project_code, **_rev_tokens(env.client, run_project.project_code)}
    executor = me.ModelExecutor(me.ModelExecutionConfig(concurrency=2, mode=mode))
    assert me.reset_model_executor_for_tests(executor) == []
    submit = executor._submit

    with multiprocessing.get_context("spawn").Manager() as events, ThreadPoolExecutor(4) as requests:
        started = events.Queue()
        release = events.Event()

        def held_submit(kind, function, args, kwargs):
            return submit(kind, _hold_model_job, (function, started, release, *args), kwargs)

        monkeypatch.setattr(executor, "_submit", held_submit)
        busy_headers = {"HX-Request": "true"}
        stress_path = "/v2/workbook/revenue/stress"
        pending_stress = requests.submit(env.client.post, stress_path, data=stress)
        pending_run = requests.submit(
            post_valid_csrf, env.client, "/v2/workbook/run", data=run, headers=busy_headers)
        try:
            for _ in range(2):
                started.get(timeout=15)
            assert executor.stats()["active"] == 2
            database = Path(db.DB_PATH)
            before = database.read_bytes()
            busy_json = requests.submit(env.client.post, stress_path, data=stress)
            busy_htmx = requests.submit(env.client.post, stress_path, data=stress, headers=busy_headers)
            sensitivity = env.client.post("/v2/workbook/scenarios/sensitivity/run",
                                          data={"project": stress["project"], "driver": "gearing"},
                                          headers=busy_headers)
            goal_seek = env.client.post("/v2/workbook/goal-seek/run",
                                        data={"project": run["project"], "target_metric": "project_irr", "target_value": "8"},
                                        headers=busy_headers)
            plain, fragment = busy_json.result(timeout=10), busy_htmx.result(timeout=10)
            for response in (plain, fragment, sensitivity, goal_seek):
                assert response.status_code == 429, response.text[:1000]
                assert response.headers["Retry-After"] == "5"
            assert plain.json() == {"state": me.BUSY_CODE, "message": me.BUSY_MESSAGE}
            assert fragment.headers["X-Finco-Model-Busy"] == "1"
            assert fragment.headers["X-Finco-Revenue-Stress-Fragment"] == "1"
            assert me.BUSY_MESSAGE in fragment.text
            assert executor.stats()["admitted"] == 2
            assert database.read_bytes() == before

            assert _commercial_request(env, stress_project, merchant_price=75)["content_hash"] != stress["content_hash"]
        finally:
            release.set()
        stale = pending_stress.result(timeout=20)
        assert stale.status_code == 409, stale.text[:1000]
        assert stale.json()["error"] == "REVENUE_STRESS_STALE_CAS: inputs changed during comparison"
        assert pending_run.result(timeout=20).status_code == 200
        stats = executor.stats()
        assert (stats["admitted"], stats["busy_rejected"], stats["completed"], stats["active"]) == (2, 4, 2, 0)


@pytest.mark.asyncio
@pytest.mark.parametrize("stop_waiting", ["timeout", "cancellation"])
async def test_stress_retains_process_slot_after_the_request_stops_waiting(
        env, monkeypatch, stop_waiting):
    from app.persistence import db
    from app.runtime import model_execution as me

    data = _commercial_request(env, env.create())
    database = Path(db.DB_PATH)
    before = database.read_bytes()
    executor = me.ModelExecutor(me.ModelExecutionConfig(concurrency=1, mode="process"))
    assert me.reset_model_executor_for_tests(executor) == []
    assert executor.warm_up()["warm"]
    submit = executor._submit
    finished = Event()
    path = "/v2/workbook/revenue/stress"

    with multiprocessing.get_context("spawn").Manager() as events:
        started = events.Queue()
        release = events.Event()

        def held_submit(kind, function, args, kwargs):
            future = submit(kind, _hold_model_job, (function, started, release, *args), kwargs)
            future.add_done_callback(lambda _: finished.set())
            return future

        monkeypatch.setattr(executor, "_submit", held_submit)
        if stop_waiting == "timeout":
            executor.config.timeout_seconds = 1
        cookie = env.client.build_request("POST", path).headers["cookie"]
        async with httpx.AsyncClient(
            transport=httpx.ASGITransport(app=env.client.app), base_url="http://testserver",
            headers={"Cookie": cookie},
        ) as client:
            pending = asyncio.create_task(client.post(path, data=data))
            ready = asyncio.create_task(asyncio.to_thread(started.get, True, 15))
            try:
                done, _ = await asyncio.wait((pending, ready), return_when=asyncio.FIRST_COMPLETED)
                assert ready in done, (pending.result().status_code, pending.result().text[:200])
                await ready
                if stop_waiting == "timeout":
                    timed_out = await asyncio.wait_for(pending, timeout=5)
                    assert timed_out.status_code == 503
                    assert timed_out.json()["state"] == me.TIMEOUT_CODE
                else:
                    pending.cancel()
                    with pytest.raises(asyncio.CancelledError):
                        await pending
                assert executor.stats()["active"] == 1
                busy = await client.post(path, data=data)
                assert busy.status_code == 429
                assert busy.json()["state"] == me.BUSY_CODE
                assert executor.stats()["admitted"] == 1
            finally:
                release.set()
                await asyncio.gather(pending, ready, return_exceptions=True)
            assert await asyncio.to_thread(finished.wait, 20)
            assert executor.stats()["active"] == 0
            assert executor.stats()["completed"] == 1
            executor.config.timeout_seconds = me.DEFAULT_TIMEOUT_SECONDS
            recovered = await client.post(path, data=data)
            assert recovered.status_code == 200
            assert executor.stats()["completed"] == 2
            executor.shutdown()
            unavailable = await client.post(path, data=data)
            assert unavailable.status_code == 503
            assert unavailable.json()["state"] == me.FAILED_CODE
            assert database.read_bytes() == before
