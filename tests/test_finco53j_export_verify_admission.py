"""Model work in legacy XLSX export and Verify shares the workbook admission gate."""
import asyncio
from concurrent.futures import ThreadPoolExecutor
from html import unescape
import json
import multiprocessing
from threading import Event
from types import SimpleNamespace

import httpx
import pytest

from app.runtime import model_execution as me
from tests.run_clone_csrf import post_valid_csrf
from tests.test_revenue_v2_advanced_route import _commercial_request, _hold_model_job, _rev_tokens


REFERENCE = "/verify/reference/solar-reference-a"


@pytest.fixture
def web(tmp_path, monkeypatch):
    from app.auth import COOKIE_NAME, create_session_token
    from app.persistence import db
    from app.services.reference_seed_service import create_reference_seeded_project
    from fastapi.testclient import TestClient
    import main_web

    database = tmp_path / "synthetic.db"
    monkeypatch.setattr(db, "DB_PATH", str(database))
    monkeypatch.setenv("FINCO_DB_PATH", str(database))
    db.init_db()
    client = TestClient(main_web.app, base_url="https://testserver")
    client.cookies.set(COOKIE_NAME, create_session_token(user_id="decision-user", username="admin"))
    def create(name):
        return create_reference_seeded_project(
            user_id="decision-user", requested_name=name,
            template_source="generic_solar_reference", capacity_mw=16)
    try:
        yield SimpleNamespace(client=client, create=create, database=database)
    finally:
        client.close()
        assert me.reset_model_executor_for_tests() == []


def _post_download(client):
    return client.post("/download", data={
        "active_project": "generic_solar", "project_type": "Solar", "scenario": "Base",
    })


@pytest.mark.parametrize("occupants", ["run_and_export", "stress_and_verify", "post_export_and_verify"])
def test_workbook_export_and_verify_routes_share_the_live_gate(web, monkeypatch, occupants):
    client = web.client
    run_code = web.create("Run fixture").project_code
    stress = _commercial_request(web, web.create("Stress fixture"))
    run = {"project": run_code, **_rev_tokens(client, run_code)}
    stress_path = "/v2/workbook/revenue/stress"
    executor = me.ModelExecutor(me.ModelExecutionConfig(concurrency=2, mode="process"))
    assert me.reset_model_executor_for_tests(executor) == []
    submit = executor._submit

    with multiprocessing.get_context("spawn").Manager() as events, ThreadPoolExecutor(2) as requests:
        entered, release = events.Queue(), events.Event()

        def held_submit(kind, function, args, kwargs):
            return submit(kind, _hold_model_job, (function, entered, release, *args), kwargs)

        monkeypatch.setattr(executor, "_submit", held_submit)
        if occupants == "run_and_export":
            pending = [
                requests.submit(post_valid_csrf, client, "/v2/workbook/run", data=run, headers={"HX-Request": "true"}),
                requests.submit(client.get, "/download"),
            ]
        elif occupants == "post_export_and_verify":
            pending = [
                requests.submit(_post_download, client),
                requests.submit(client.get, "/verify"),
            ]
        else:
            pending = [
                requests.submit(client.post, stress_path, data=stress),
                requests.submit(client.get, REFERENCE + "/assumptions.json"),
            ]
        try:
            entered.get(timeout=15)
            entered.get(timeout=15)
            assert executor.stats()["active"] == 2
            before = web.database.read_bytes()
            for resource in ("certificate", "assumptions", "outputs", "signature"):
                refused = client.get(f"{REFERENCE}/{resource}.json")
                assert refused.status_code == 429
                assert refused.headers["Retry-After"] == "5"
                body = refused.json()
                assert body["state"] == me.BUSY_CODE
                assert body["error"] == f"{'certificate' if resource == 'signature' else resource}_unavailable"
            corpus = client.get("/verify")
            assert corpus.status_code == 429 and corpus.headers["Retry-After"] == "5"
            assert me.BUSY_MESSAGE in unescape(corpus.text)
            for refused in (client.get("/download"), client.post(stress_path, data=stress)):
                assert refused.status_code == 429, refused.text[:250]
                assert refused.headers["Retry-After"] == "5"
                assert refused.json()["state"] == me.BUSY_CODE
            assert client.get(REFERENCE).status_code == 200
            assert client.get(REFERENCE + "/verify.py").status_code == 200
            assert executor.stats()["admitted"] == 2
            assert web.database.read_bytes() == before
            # FINCO53K: legacy POST /download is refused at the engine call too. Its pre-existing workspace
            # resolution (``_ensure_workspace_for_project``) still runs before admission, so the check here is
            # no engine start and no export audit rather than byte-identical DB.
            exports = _export_rows()
            post_refused = _post_download(client)
            assert post_refused.status_code == 429, post_refused.text[:250]
            assert post_refused.headers["Retry-After"] == "5"
            assert post_refused.json()["state"] == me.BUSY_CODE
            assert executor.stats()["admitted"] == 2 and _export_rows() == exports
        finally:
            release.set()
        for request in pending:
            assert request.result(timeout=20).status_code == 200
        stats = executor.stats()
        assert (stats["admitted"], stats["completed"], stats["busy_rejected"], stats["active"]) == (2, 2, 8, 0)


def test_timed_out_download_retains_slot_until_real_work_finishes(web, monkeypatch):
    executor = me.ModelExecutor(me.ModelExecutionConfig(concurrency=1, mode="process", timeout_seconds=1))
    assert me.reset_model_executor_for_tests(executor) == []
    from app.services import production_waterfall_seam

    compute = production_waterfall_seam.execute_production_demo
    started, release, done = Event(), Event(), Event()

    def hold(*args, **kwargs):
        started.set()
        assert release.wait(15)
        return compute(*args, **kwargs)

    submit = executor._submit

    def observed_submit(*args, **kwargs):
        future = submit(*args, **kwargs)
        future.add_done_callback(lambda _: done.set())
        return future

    monkeypatch.setattr(production_waterfall_seam, "execute_production_demo", hold)
    monkeypatch.setattr(executor, "_submit", observed_submit)
    before = web.database.read_bytes()
    try:
        timed_out = web.client.get("/download")
        assert timed_out.status_code == 503
        assert timed_out.json()["state"] == me.TIMEOUT_CODE
        assert started.is_set() and executor.stats()["active"] == 1
        busy = web.client.get(REFERENCE + "/certificate.json")
        assert busy.status_code == 429 and busy.json()["state"] == me.BUSY_CODE
        assert web.database.read_bytes() == before
    finally:
        release.set()
    assert done.wait(15)
    assert executor.stats()["active"] == 0
    assert executor.stats()["completed"] == 1
    assert web.database.read_bytes() == before

    executor.config.timeout_seconds = me.DEFAULT_TIMEOUT_SECONDS
    retried = web.client.get("/download")
    assert retried.status_code == 200
    assert retried.content.startswith(b"PK")
    assert executor.stats()["completed"] == 2


def test_reference_model_failure_preserves_json_contract(web, monkeypatch):
    from app.verify import reference_certificate

    def refused():
        raise reference_certificate.ReferenceCertificateUnavailableError("Reference unavailable", "RUN_FAILURE")

    monkeypatch.setattr(reference_certificate, "build_solar_reference_package", refused)
    before = web.database.read_bytes()
    response = web.client.get(REFERENCE + "/certificate.json")
    assert response.status_code == 503
    assert response.json() == {"error": "certificate_unavailable", "reason": "Reference unavailable"}
    assert web.database.read_bytes() == before


@pytest.mark.asyncio
async def test_cancelled_reference_holds_its_slot_and_never_replays(web, monkeypatch):
    from app.verify import reference_certificate

    executor = me.ModelExecutor(me.ModelExecutionConfig(concurrency=1, mode="process"))
    assert me.reset_model_executor_for_tests(executor) == []
    build = reference_certificate.build_solar_reference_package
    started, release, completed = Event(), Event(), Event()
    submit = executor._submit

    def held_reference():
        started.set()
        assert release.wait(15)
        return build()

    def observed_submit(*args, **kwargs):
        future = submit(*args, **kwargs)
        future.add_done_callback(lambda _: completed.set())
        return future

    monkeypatch.setattr(reference_certificate, "build_solar_reference_package", held_reference)
    monkeypatch.setattr(executor, "_submit", observed_submit)
    before = web.database.read_bytes()
    async with httpx.AsyncClient(transport=httpx.ASGITransport(app=web.client.app),
                                 base_url="https://testserver") as client:
        pending = asyncio.create_task(client.get(REFERENCE + "/assumptions.json"))
        try:
            assert await asyncio.to_thread(started.wait, 10)
            pending.cancel()
            with pytest.raises(asyncio.CancelledError):
                await pending
            assert executor.stats()["active"] == 1
            refused = await client.get(REFERENCE + "/outputs.json")
            assert refused.status_code == 429
            assert executor.stats()["admitted"] == 1
        finally:
            release.set()
            await asyncio.gather(pending, return_exceptions=True)
        assert await asyncio.to_thread(completed.wait, 15)
        assert executor.stats()["active"] == 0
        assert executor.stats()["completed"] == executor.stats()["admitted"] == 1
        assert (await client.get(REFERENCE + "/outputs.json")).status_code == 200
    assert web.database.read_bytes() == before


def test_legacy_downloads_keep_workbooks_and_export_audit(web):
    from app.persistence.db import get_cursor

    for response in (web.client.get("/download"), _post_download(web.client)):
        assert response.status_code == 200, response.text[:250]
        assert response.content.startswith(b"PK")
        assert response.headers["content-disposition"].endswith('finco_model_solar_base.xlsx"')
    with get_cursor() as cursor:
        rows = cursor.execute(
            "SELECT export_type, project_id, scenario_id, replay_metadata_json "
            "FROM scenario_exports WHERE user_id = ?", ("decision-user",),
        ).fetchall()
    assert len(rows) == 2
    assert {row["export_type"] for row in rows} == {"excel_model_export"}
    assert sum(row["project_id"] is None for row in rows) == 1
    assert all(row["scenario_id"] is None for row in rows)
    assert {json.loads(row["replay_metadata_json"])["runtime_origin"] for row in rows} == {"factory_base_runtime"}


def _export_rows():
    from app.persistence.db import get_cursor

    with get_cursor() as cursor:
        return cursor.execute("SELECT COUNT(*) AS n FROM scenario_exports").fetchone()["n"]


def test_timed_out_post_download_retains_slot_and_writes_no_audit(web, monkeypatch):
    """FINCO53K: legacy POST /download admits its engine call; a caller timeout keeps the slot held."""
    executor = me.ModelExecutor(me.ModelExecutionConfig(concurrency=1, mode="process", timeout_seconds=1))
    assert me.reset_model_executor_for_tests(executor) == []
    from app.services import production_waterfall_seam

    compute = production_waterfall_seam.execute_production_demo
    started, release, done = Event(), Event(), Event()
    calls = []

    def hold(*args, **kwargs):
        calls.append((args, sorted(kwargs)))
        started.set()
        assert release.wait(15)
        return compute(*args, **kwargs)

    submit = executor._submit

    def observed_submit(*args, **kwargs):
        future = submit(*args, **kwargs)
        future.add_done_callback(lambda _: done.set())
        return future

    monkeypatch.setattr(production_waterfall_seam, "execute_production_demo", hold)
    monkeypatch.setattr(executor, "_submit", observed_submit)
    try:
        timed_out = _post_download(web.client)
        assert timed_out.status_code == 503, timed_out.text[:250]
        assert timed_out.json()["state"] == me.TIMEOUT_CODE
        assert started.is_set() and executor.stats()["active"] == 1
        busy = _post_download(web.client)
        assert busy.status_code == 429 and busy.headers["Retry-After"] == "5"
        assert busy.json()["state"] == me.BUSY_CODE
        assert len(calls) == 1                          # limit + 1 never started the engine
        assert _export_rows() == 0                      # no workbook audit on refusal or timeout
    finally:
        release.set()
    assert done.wait(15)
    assert executor.stats()["active"] == 0 and executor.stats()["completed"] == 1
    assert _export_rows() == 0

    executor.config.timeout_seconds = me.DEFAULT_TIMEOUT_SECONDS
    retried = _post_download(web.client)                # explicit user retry, no hidden retry
    assert retried.status_code == 200
    assert retried.content.startswith(b"PK")
    assert len(calls) == 2 and calls[1][1] == ["project_inputs_override"]
    assert executor.stats()["completed"] == 2
    assert _export_rows() == 1


@pytest.mark.parametrize("message, status, marker", [
    ("SHL_MATURITY_RESIDUAL_FAILS_CLOSED: synthetic", 400, "SHL_MATURITY_RESIDUAL_FAILS_CLOSED"),
    ("synthetic engine failure", 500, None),
])
def test_post_download_model_failure_keeps_inline_error_contract(web, monkeypatch, message, status, marker):
    executor = me.ModelExecutor(me.ModelExecutionConfig(concurrency=1, mode="process"))
    assert me.reset_model_executor_for_tests(executor) == []
    from app.services import production_waterfall_seam

    def fail(*_args, **_kwargs):
        raise RuntimeError(message)

    monkeypatch.setattr(production_waterfall_seam, "execute_production_demo", fail)
    response = _post_download(web.client)
    assert response.status_code == status
    assert response.headers["content-type"].startswith("text/html")
    if marker:
        assert marker in response.text
    stats = executor.stats()
    assert (stats["admitted"], stats["active"]) == (1, 0)    # admitted, slot released after the failure
    assert _export_rows() == 0
