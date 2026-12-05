"""FINCO53A - `create_storage_project_once` failure recovery, retry/visibility, key reuse, foreign owner and reference immutability.

The creator writes sequentially (working copy row -> project record -> workspace -> COMPLETE marker). COMPLETE is last, so an interruption
at ANY step leaves a CREATING project that is hidden, unreadable through the Storage projection, never reported as created, and is
archived as ABANDONED after the lease with its request id consumed. Failures are injected at each step; nothing is mocked around them.
"""
from copy import deepcopy
import json

import pytest

from tests.test_finco53_bess_creator_lifecycle import BASE, USER, released  # noqa: F401  (fixtures)
from tests.test_model_decision_workspace_v2 import env  # noqa: F401

REQ = {"name": "Recover battery", "technology": "storage", "country": "XC", "capacity_mw": 5.0, "acknowledge_preview": True}


def _create(env, options=None, **override):
    options = options or env.client.get(f"{BASE}/options").json()     # the CSRF token is bound to this options' request id
    body = {**REQ, **override, "request_id": options["request_id"], "csrf_token": options["csrf_token"]}
    return env.client.post(f"{BASE}/create", json=body), options


def _records(user=USER):
    from app.persistence.projects_repository import list_project_records
    return list_project_records(user_id=user, include_archived=True)


def _library_codes(env):
    page = env.client.get("/v2/model-react/library").json()
    return {p["code"] for p in page.get("projects", [])}


@pytest.mark.parametrize("failing", ["update_project_record", "save_workspace_state", "complete"])
def test_interruption_at_every_step_is_hidden_unreadable_and_abandoned_after_the_lease(released, monkeypatch, failing):
    env = released
    from app.services import reference_seed_service as rss
    real_update, real_save = rss.update_project_record, rss.save_workspace_state
    if failing == "update_project_record":
        monkeypatch.setattr(rss, "update_project_record", lambda **kw: (_ for _ in ()).throw(RuntimeError("injected")))
    elif failing == "save_workspace_state":
        monkeypatch.setattr(rss, "save_workspace_state", lambda **kw: (_ for _ in ()).throw(RuntimeError("injected")))
    else:   # failure exactly at the COMPLETE marker: the workspace was fully written, the project must still not be "created"
        real_cursor = rss.get_cursor

        class Boom:
            def __enter__(self):
                raise RuntimeError("injected at COMPLETE")

            def __exit__(self, *a):
                return False
        calls = {"n": 0}

        def cursor_factory(*a, **k):
            calls["n"] += 1
            return Boom()
        monkeypatch.setattr(rss, "get_cursor", cursor_factory)
    before = {r.project_code for r in _records()}
    options = env.client.get(f"{BASE}/options").json()
    response, _ = _create(env, options)
    assert response.status_code == 500 and response.json()["code"] == "CREATE_OUTCOME_UNKNOWN"      # never "not created"
    monkeypatch.setattr(rss, "update_project_record", real_update)
    monkeypatch.setattr(rss, "save_workspace_state", real_save)
    if failing == "complete":
        monkeypatch.setattr(rss, "get_cursor", real_cursor)
    new = [r for r in _records() if r.project_code not in before]
    assert len(new) == 1
    ghost = new[0]
    assert ((ghost.replay_metadata or {}).get("create_request") or {}).get("state") == "CREATING"
    # Hidden from the library, unreadable through the Storage projection, status is never conclusive.
    assert ghost.project_code not in _library_codes(env)
    read = env.client.get("/v2/model-react/bess", params={"project": ghost.project_code})
    assert read.status_code == 409 and read.json()["code"] == "BESS_PROJECT_NOT_READY"
    status = env.client.get(f"{BASE}/status", params={"request_id": options["request_id"]}).json()
    assert status["created"] is False and status["conclusive"] is False
    # A retry with the same key never creates a second project and never claims success while the first is in flight.
    retry, _ = _create(env, options)
    assert retry.status_code == 503 and retry.json()["code"] == "CREATE_IN_FLIGHT_OR_UNKNOWN"
    assert len([r for r in _records() if r.project_code not in before]) == 1
    # After the lease the interrupted create is archived as ABANDONED and its id stays consumed.
    from app.services import project_library_service as pls
    monkeypatch.setattr(pls, "CREATE_INCOMPLETE_LEASE_SECONDS", -60)
    consumed, _ = _create(env, options)
    assert consumed.status_code == 503 and consumed.json()["code"] == "REQUEST_ID_CONSUMED"
    abandoned = [r for r in _records() if r.project_code == ghost.project_code][0]
    assert abandoned.archived and abandoned.replay_metadata["create_request"]["state"] == "ABANDONED"
    # A fresh request id then creates exactly one complete, usable project.
    fresh, _ = _create(env)
    assert fresh.status_code == 200 and fresh.json()["ok"] is True and fresh.json()["project"]["code"] != ghost.project_code
    assert env.client.get("/v2/model-react/bess", params={"project": fresh.json()["project"]["code"]}).status_code == 200


def test_replay_reused_key_and_foreign_owner(released):
    env = released
    first, options = _create(env)
    assert first.status_code == 200 and first.json()["replayed"] is False
    code = first.json()["project"]["code"]
    again, _ = _create(env, options)
    assert again.status_code == 200 and again.json()["replayed"] is True and again.json()["project"]["code"] == code
    reused, _ = _create(env, options, capacity_mw=6.0)                       # same key, different inputs
    assert reused.status_code == 409 and reused.json()["code"] == "REQUEST_ID_REUSED"
    assert len([r for r in _records() if r.project_code == code]) == 1
    # A foreign owner can neither read the project nor replay its key into a project of theirs that aliases it.
    from app.services.reference_seed_service import create_storage_project_once
    other_record, other_outcome = create_storage_project_once(
        user_id="stranger", requested_name="Stranger battery", capacity_mw=5.0, country_market="XC", create_request_id=options["request_id"])
    assert other_outcome == "created" and other_record.user_id == "stranger" and other_record.project_id != [
        r.project_id for r in _records() if r.project_code == code][0]
    assert other_record.project_id not in {r.project_id for r in _records()}                          # not in USER's namespace
    assert env.client.get("/v2/model-react/bess", params={"project": other_record.project_code}).status_code == 404


def test_closed_switch_and_invalid_inputs_write_nothing(env, monkeypatch):
    from tests.bess_rollback import close_storage
    close_storage(monkeypatch)        # FINCO53G rollback rehearsal: the original closed-posture expectation, driven explicitly
    from app.services.reference_seed_service import create_storage_project_once
    before = len(_records()), len(_records("__reference__"))
    with pytest.raises(ValueError, match="BESS_FINANCIAL_ACTIVATION_RELEASE_CLOSED"):
        create_storage_project_once(user_id=USER, requested_name="x", capacity_mw=5.0, country_market="XC", create_request_id="req-closed-0001")
    assert (len(_records()), len(_records("__reference__"))) == before


def test_invalid_inputs_with_switch_open_write_nothing(released):
    from app.services.reference_seed_service import create_storage_project_once
    before = len(_records())
    for name, cap in (("", 5.0), ("ok", 0), ("ok", -1), ("ok", float("nan")), ("ok", float("inf")), ("ok", True and "5")):
        with pytest.raises(ValueError):
            create_storage_project_once(user_id=USER, requested_name=name, capacity_mw=cap, country_market="XC",
                                        create_request_id="req-invalid-0001")
    assert len(_records()) == before


def test_new_storage_project_stays_on_the_legacy_contractual_calendar(released):
    """Parity with `stamp_new_project_date_authority`: Storage is not eligible and BESS is refused by OD-TIME-01/v1, so the creator
    must not select a dated calendar; the contractual (legacy) calendar governs the native BESS axis."""
    env = released
    response, _ = _create(env)
    code = response.json()["project"]["code"]
    from app.persistence.workspace_repository import get_workspace_state
    from app.services.new_project_calendar import SNAPSHOT_KEY, stamp_new_project_date_authority
    record = [r for r in _records() if r.project_code == code][0]
    snapshot = get_workspace_state(USER, record.project_id).draft_snapshot
    assert not str(snapshot.get(SNAPSHOT_KEY) or "").strip()
    assert stamp_new_project_date_authority(snapshot, template_source="generic_storage_reference", names=(record.project_name,)) == snapshot
    assert stamp_new_project_date_authority(dict(snapshot, project_type="Storage"), project_type="Storage") == dict(snapshot, project_type="Storage")


def test_protected_reference_is_never_run_cloned_or_mutated_even_when_user_storage_is_released(released):
    env = released
    from app.services.reference_seed_service import get_reference_by_template_source, ensure_reference_models
    ensure_reference_models()
    reference = get_reference_by_template_source("generic_storage_reference")
    from app.persistence.workspace_repository import get_workspace_state
    before = deepcopy(get_workspace_state(reference.user_id, reference.project_id))
    # Projection is read-only for the reference.
    projection = env.client.get("/v2/model-react/bess", params={"project": reference.project_code})
    assert projection.status_code == 200, projection.text[:300]
    assert projection.json()["project"]["read_only"] is True and projection.json()["project"]["protected_reference"] is True
    s = projection.json()["save"]
    saved = env.client.post("/v2/workbook/bess/save", follow_redirects=False, headers={"Accept": "application/json"}, data={
        "project": reference.project_code, "content_hash": s["content_hash"], "csrf_token": s["csrf_token"],
        "workbook_version": s["workbook_version"], "configuration": json.dumps(projection.json()["contract"]),
        "contracts_base_token": s["contracts_base_token"]})
    assert saved.status_code >= 400 and saved.json().get("ok") is not True
    # Run on the reference is refused.
    from tests.test_finco53_bess_creator_lifecycle import _post_run
    run = _post_run(env, reference)
    assert "protected reference model and cannot be run" in run.text
    after = get_workspace_state(reference.user_id, reference.project_id)
    assert after.draft_snapshot == before.draft_snapshot and after.last_runtime_summary == before.last_runtime_summary
    # Cloning the reference is refused (Storage stays canonical-but-not-cloneable) and writes nothing.
    from types import SimpleNamespace
    from app.library.router import router as library_router
    from app.workbook.financing_csrf import issue_token
    env.client.app.include_router(library_router)
    n = len(_records())
    token = issue_token(SimpleNamespace(cookies=dict(env.client.cookies), state=SimpleNamespace()), "", purpose="library-clone-v1")
    clone = env.client.post(f"/library/clone/{reference.project_id}", data={"requested_name": "Clone attempt", "csrf_token": token})
    assert clone.status_code == 400 and len(_records()) == n


def test_interrupted_create_visibility_predicate_is_scoped_to_storage_and_leaves_other_verticals_listed():
    """Pins the shared list/recent predicate: only Storage rows in CREATING/ABANDONED are hidden; other verticals are unchanged."""
    import sqlite3
    from app.persistence.projects_repository import _CREATE_VISIBLE_SQL
    conn = sqlite3.connect(":memory:")
    conn.execute("CREATE TABLE projects (project_id TEXT, project_type TEXT, replay_metadata_json TEXT)")
    def meta(state):
        return json.dumps({"create_request": {"state": state}}) if state else "{}"
    rows = [("s_creating", "Storage", meta("CREATING")), ("s_abandoned", "Storage", meta("ABANDONED")),
            ("s_complete", "Storage", meta("COMPLETE")), ("s_legacy", "Storage", "{}"), ("s_bad_json", "Storage", "not json"),
            ("w_creating", "Wind", meta("CREATING")), ("w_abandoned", "Wind", meta("ABANDONED")), ("p_creating", "Solar", meta("CREATING")),
            ("n_creating", None, meta("CREATING"))]
    conn.executemany("INSERT INTO projects VALUES (?,?,?)", rows)
    visible = {r[0] for r in conn.execute(f"SELECT project_id FROM projects WHERE {_CREATE_VISIBLE_SQL}")}
    assert visible == {"s_complete", "s_legacy", "s_bad_json", "w_creating", "w_abandoned", "p_creating", "n_creating"}
