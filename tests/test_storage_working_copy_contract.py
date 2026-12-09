"""Storage working-copy runtime contract tests.

Verifies that the product contract is truthful and fail-closed:

CANONICAL REFERENCE SEPARATION
- CANONICAL_REFERENCE_TEMPLATE_SOURCES includes Solar, Wind, Storage
- CLONEABLE_TEMPLATE_SOURCES includes only Solar, Wind
- _is_canonical_reference(storage_ref) == True
- storage_ref.template_source not in CLONEABLE_TEMPLATE_SOURCES
- Non-reference source → canonical auth failure (not UnsupportedProjectRuntimeError)
- Bootstrap race: concurrent uniqueness conflict resolved to canonical winner

LIBRARY
- Solar/Wind references present "Create working copy"
- Storage reference is visible and presents "Working-copy runtime coming soon"
- Storage reference does NOT present "Create working copy"

BACKEND CLONE
- Solar/Wind clones succeed (200-series) and create a project row
- Storage direct clone returns 400 and creates ZERO project rows
- Storage reference is unchanged after a failed clone attempt

STORAGE REFERENCE GET
- GET /v2/workbook for Storage reference returns 200 (not 500)
- Response shows controlled reference-only surface
- Response does not invoke Solar/Wind economic materialization

EXISTING STORAGE WORKING COPY
- GET /v2/workbook returns no HTTP 500
- Response shows controlled unsupported-runtime surface
- Response does not contain Run Model button
- Response does not contain Save / Export actions

DIRECT RUN (HTMX and non-HTMX)
- POST /v2/workbook/run for Storage working copy returns 409 for both HTMX and non-HTMX
- Zero economic engine invocation (deterministic spy at canonical engine boundary)
- Zero Last-Run snapshot creation
- last_runtime_snapshot_id unchanged
- last_runtime_summary unchanged

SOLAR/WIND REGRESSION
- Solar and Wind working copies still open (200 OK) from /v2/workbook
"""
from __future__ import annotations

from tests.model_react_test_helpers import react_workbook_tokens, react_workspace_payload
from tests.run_clone_csrf import post_valid_csrf

import pytest
from starlette.testclient import TestClient


@pytest.fixture
def client_contract(tmp_path, monkeypatch):
    from app.persistence import db
    monkeypatch.setattr(db, "DB_PATH", str(tmp_path / "storage-contract.db"))
    import main_web
    from app.services.project_library_service import ensure_reference_models
    with TestClient(main_web.app, raise_server_exceptions=False) as client:
        ensure_reference_models()
        yield client


@pytest.fixture
def rolled_back(monkeypatch):
    """FINCO53G: these closure assertions are kept verbatim and hold after the documented Storage rollback (§11.4)."""
    from tests.bess_rollback import close_storage
    close_storage(monkeypatch)


def _cookie():
    from app.auth import DEMO_COOKIE_NAME, create_demo_session_token, new_demo_user_id
    user_id = new_demo_user_id()
    return user_id, {DEMO_COOKIE_NAME: create_demo_session_token(user_id)}


# ---------------------------------------------------------------------------
# Canonical reference separation
# ---------------------------------------------------------------------------

def test_canonical_reference_template_sources_includes_storage():
    from app.services.project_library_service import CANONICAL_REFERENCE_TEMPLATE_SOURCES
    assert "generic_storage_reference" in CANONICAL_REFERENCE_TEMPLATE_SOURCES
    assert "generic_solar_reference" in CANONICAL_REFERENCE_TEMPLATE_SOURCES
    assert "generic_wind_reference" in CANONICAL_REFERENCE_TEMPLATE_SOURCES


def test_cloneable_template_sources_excludes_storage():
    from app.services.project_library_service import CLONEABLE_TEMPLATE_SOURCES
    assert "generic_storage_reference" not in CLONEABLE_TEMPLATE_SOURCES
    assert "generic_solar_reference" in CLONEABLE_TEMPLATE_SOURCES
    assert "generic_wind_reference" in CLONEABLE_TEMPLATE_SOURCES


def test_canonical_reference_separation(client_contract):
    """_is_canonical_reference(storage_ref) is True; template_source is NOT cloneable."""
    from app.persistence.projects_repository import get_reference_by_template_source
    from app.services.project_library_service import (
        _is_canonical_reference,
        CANONICAL_REFERENCE_TEMPLATE_SOURCES,
        CLONEABLE_TEMPLATE_SOURCES,
    )
    storage_ref = get_reference_by_template_source("generic_storage_reference")
    assert storage_ref is not None
    # Storage reference IS a canonical protected reference
    assert _is_canonical_reference(storage_ref) is True
    assert storage_ref.template_source in CANONICAL_REFERENCE_TEMPLATE_SOURCES
    # But it is NOT cloneable (runtime not yet supported)
    assert storage_ref.template_source not in CLONEABLE_TEMPLATE_SOURCES


def test_non_reference_source_raises_value_error_not_unsupported(client_contract):
    """An arbitrary user-owned Storage project must fail canonical auth — not UnsupportedProjectRuntimeError."""
    from app.persistence.projects_repository import save_project
    from app.services.project_library_service import (
        create_working_copy,
        UnsupportedProjectRuntimeError,
    )
    user_id, _ = _cookie()
    # Create a user-owned Storage project (not a reference)
    user_project = save_project(
        user_id=user_id,
        project_code="user-storage-proj",
        project_name="My Storage Project",
        source_project_template="generic_storage_reference",
        project_type="Storage",
        project_origin="user_created",
        template_source="generic_storage_reference",
        baseline_snapshot={},
        is_readonly=False,
        is_protected=False,
        project_role="working_copy",
    )
    other_user_id, _ = _cookie()
    with pytest.raises(ValueError) as exc_info:
        create_working_copy(
            user_id=other_user_id,
            source_reference_id=user_project.project_id,
        )
    # Must be canonical auth failure — NOT the "still available for viewing" message
    assert "not a canonical reference" in str(exc_info.value).lower()
    assert not isinstance(exc_info.value, UnsupportedProjectRuntimeError)


def test_canonical_storage_reference_raises_unsupported(rolled_back, client_contract):
    """Canonical Storage reference → UnsupportedProjectRuntimeError (after canonical auth passes)."""
    from app.persistence.projects_repository import get_reference_by_template_source
    from app.services.project_library_service import (
        create_working_copy,
        UnsupportedProjectRuntimeError,
    )
    storage_ref = get_reference_by_template_source("generic_storage_reference")
    assert storage_ref is not None
    user_id, _ = _cookie()
    with pytest.raises(UnsupportedProjectRuntimeError):
        create_working_copy(user_id=user_id, source_reference_id=storage_ref.project_id)


def test_bootstrap_race_storage_reference_canonical_winner(client_contract, monkeypatch):
    """Concurrent bootstrap conflict for Storage reference resolves to canonical winner."""
    from app.persistence.projects_repository import get_reference_by_template_source
    from app.services import project_library_service as service
    from app.services.project_library_service import (
        _is_canonical_reference,
        _ensure_reference_project,
        CLONEABLE_TEMPLATE_SOURCES,
    )
    defn = {
        "template_source": "generic_storage_reference",
        "project_type": "Storage",
        "display_name": "Generic Storage Reference",
        "project_code": "generic_storage_reference-reference",
        "factory": "create_generic_storage_reference",
    }
    winner = get_reference_by_template_source("generic_storage_reference")
    assert winner is not None

    # Exercise the actual conflict path: the first lookup observes no row, the
    # insert loses a uniqueness race, and the re-fetch returns the winner.
    lookups = iter((None, winner))
    monkeypatch.setattr(service, "get_reference_by_template_source", lambda _source: next(lookups))

    class IntegrityError(Exception):
        pass

    def lose_insert_race(**_kwargs):
        raise IntegrityError("simulated concurrent winner")

    monkeypatch.setattr(service, "save_project", lose_insert_race)
    winner = _ensure_reference_project(defn)
    assert winner is not None
    assert _is_canonical_reference(winner) is True
    assert winner.template_source not in CLONEABLE_TEMPLATE_SOURCES, (
        "Bootstrap winner must remain canonical but non-cloneable"
    )


# ---------------------------------------------------------------------------
# Library UI
# ---------------------------------------------------------------------------

@pytest.mark.parametrize("template_source,expect_clone_btn,expect_unavailable", [
    ("generic_solar_reference", True, False),
    ("generic_wind_reference", True, False),
    ("generic_storage_reference", False, True),
])
def test_library_reference_card_clone_state(rolled_back, client_contract, template_source, expect_clone_btn, expect_unavailable):
    _, cookies = _cookie()
    lib = client_contract.get("/v2/model-react/library", cookies=cookies).json()
    assert lib["ok"] is True
    by_tpl = {r["template_source"]: r for r in lib["references"]}
    assert template_source in by_tpl, f"Reference card {template_source} must be present"
    tier = by_tpl[template_source]["vertical"]["pilot_tier"]
    if expect_clone_btn:
        assert tier != "RELEASE_CLOSED"
    if expect_unavailable:
        assert tier == "RELEASE_CLOSED"


def test_library_storage_reference_view_link_present(client_contract):
    _, cookies = _cookie()
    lib = client_contract.get("/v2/model-react/library", cookies=cookies).json()
    assert any(r["code"] == "generic_storage_reference-reference" for r in lib["references"])


def test_library_solar_wind_clone_buttons_present(rolled_back, client_contract):
    _, cookies = _cookie()
    lib = client_contract.get("/v2/model-react/library", cookies=cookies).json()
    # Solar + Wind + Data Center + EV Charging cloneable (Storage is canonical-only).
    cloneable = [r["template_source"] for r in lib["references"] if r["vertical"]["pilot_tier"] != "RELEASE_CLOSED"]
    assert len(cloneable) == 4
    assert "generic_solar_reference" in cloneable
    assert "generic_wind_reference" in cloneable


# ---------------------------------------------------------------------------
# Backend clone contract
# ---------------------------------------------------------------------------

@pytest.mark.parametrize("source", ["generic_solar_reference", "generic_wind_reference"])
def test_solar_wind_clone_succeeds(client_contract, source):
    from app.persistence.db import get_connection
    from app.persistence.projects_repository import get_reference_by_template_source
    reference = get_reference_by_template_source(source)
    user_id, cookies = _cookie()
    response = post_valid_csrf(client_contract,
        f"/library/clone/{reference.project_id}",
        cookies=cookies,
        follow_redirects=False,
    )
    assert response.status_code == 303
    with get_connection() as conn:
        copy = conn.execute("SELECT * FROM projects WHERE user_id=?", (user_id,)).fetchone()
    assert copy is not None
    assert copy["project_role"] == "working_copy"


@pytest.mark.parametrize("htmx", [False, True])
def test_storage_clone_returns_400_zero_rows(client_contract, htmx):
    from app.persistence.db import get_connection
    from app.persistence.projects_repository import get_reference_by_template_source
    reference = get_reference_by_template_source("generic_storage_reference")
    assert reference is not None
    user_id, cookies = _cookie()
    response = post_valid_csrf(client_contract,
        f"/library/clone/{reference.project_id}",
        cookies=cookies,
        headers={"HX-Request": "true"} if htmx else {},
        follow_redirects=False,
    )
    assert response.status_code == 400
    assert "Storage" in response.text
    with get_connection() as conn:
        rows = conn.execute(
            "SELECT * FROM projects WHERE user_id=? AND project_role='working_copy'",
            (user_id,),
        ).fetchall()
    assert len(rows) == 0, "Storage clone must create zero working-copy rows"


def test_storage_clone_leaves_reference_unchanged(client_contract):
    from app.persistence.db import get_connection
    from app.persistence.projects_repository import get_reference_by_template_source
    reference = get_reference_by_template_source("generic_storage_reference")
    _, cookies = _cookie()
    post_valid_csrf(client_contract,
        f"/library/clone/{reference.project_id}",
        cookies=cookies,
        follow_redirects=False,
    )
    with get_connection() as conn:
        original = conn.execute(
            "SELECT * FROM projects WHERE project_id=?",
            (reference.project_id,),
        ).fetchone()
    assert original["user_id"] == "__reference__"
    assert original["is_protected"] == 1
    assert original["project_role"] == "reference"


# ---------------------------------------------------------------------------
# Storage Reference GET — controlled reference surface
# ---------------------------------------------------------------------------

def test_storage_reference_get_no_500(client_contract):
    """GET /v2/model-react/workspace and /v2/workbook for protected Storage reference must NOT return 500."""
    from app.persistence.projects_repository import get_reference_by_template_source
    reference = get_reference_by_template_source("generic_storage_reference")
    assert reference is not None
    _, cookies = _cookie()
    assert client_contract.get(
        f"/v2/workbook?project={reference.project_code}",
        cookies=cookies,
    ).status_code == 200
    response = client_contract.get(
        f"/v2/model-react/workspace?project={reference.project_code}",
        cookies=cookies,
    )
    assert response.status_code == 200


def test_storage_reference_get_shows_reference_surface(rolled_back, client_contract):
    """Storage reference GET returns controlled reference-only surface (not working-copy surface)."""
    from app.persistence.projects_repository import get_reference_by_template_source
    reference = get_reference_by_template_source("generic_storage_reference")
    _, cookies = _cookie()
    payload = client_contract.get(
        f"/v2/model-react/workspace?project={reference.project_code}",
        cookies=cookies,
    ).json()
    assert payload["ok"] is True
    assert payload["project"]["protected_reference"] is True
    vertical = payload["vertical"]
    assert vertical["key"] == "storage"
    assert vertical["registry_status"] == "PREVIEW"
    assert vertical["runnable"] is False
    assert vertical["pilot_tier"] == "RELEASE_CLOSED"
    assert "not released" in vertical["status_note"].lower()
    assert isinstance(vertical.get("limitations"), list)


def test_storage_reference_get_stops_before_materialization(client_contract, monkeypatch):
    """The actual Storage reference route must return before every runtime resolver boundary."""
    from app.persistence.projects_repository import get_reference_by_template_source
    from app.services import revenue_backfill
    from app.v2 import router as v2_router
    from app.workbook.service import WorkbookService

    calls = []

    def forbidden(name):
        def _raise(*_args, **_kwargs):
            calls.append(name)
            raise AssertionError(f"Storage reference reached forbidden boundary: {name}")
        return _raise

    monkeypatch.setattr(revenue_backfill, "persist_revenue_backfill", forbidden("revenue_backfill"))
    monkeypatch.setattr(v2_router, "_build_pis_with_composite_identity", forbidden("project_input_set"))
    monkeypatch.setattr(WorkbookService, "to_projectinputs", forbidden("input_adapter"))
    monkeypatch.setattr(v2_router, "build_capex_view_model", forbidden("capex"))
    monkeypatch.setattr(v2_router, "build_opex_view_model", forbidden("opex"))

    reference = get_reference_by_template_source("generic_storage_reference")
    _, cookies = _cookie()
    response = client_contract.get(
        f"/v2/model-react/workspace?project={reference.project_code}", cookies=cookies
    )
    assert response.status_code == 200
    assert calls == []


def test_storage_reference_get_no_run_or_export(rolled_back, client_contract):
    """Storage reference GET must not present Run / Save / Export."""
    from app.persistence.projects_repository import get_reference_by_template_source
    reference = get_reference_by_template_source("generic_storage_reference")
    _, cookies = _cookie()
    payload = client_contract.get(
        f"/v2/model-react/workspace?project={reference.project_code}",
        cookies=cookies,
    ).json()
    assert payload["vertical"]["runnable"] is False
    assert "run" not in payload or payload["run"] is None
    assert "sheets" not in payload or not payload["sheets"]
    assert payload["project"]["protected_reference"] is True


def test_storage_reference_row_unchanged_after_get(client_contract):
    """GET /v2/workbook for Storage reference must not mutate the reference row."""
    from app.persistence.db import get_connection
    from app.persistence.projects_repository import get_reference_by_template_source
    reference = get_reference_by_template_source("generic_storage_reference")
    _, cookies = _cookie()
    with get_connection() as conn:
        row_before = dict(conn.execute(
            "SELECT * FROM projects WHERE project_id=?",
            (reference.project_id,),
        ).fetchone())
        ws_before = dict(conn.execute(
            "SELECT * FROM workspace_states WHERE project_id=?",
            (reference.project_id,),
        ).fetchone())
    client_contract.get(
        f"/v2/workbook?project={reference.project_code}", cookies=cookies
    )
    with get_connection() as conn:
        row_after = dict(conn.execute(
            "SELECT * FROM projects WHERE project_id=?",
            (reference.project_id,),
        ).fetchone())
        ws_after = dict(conn.execute(
            "SELECT * FROM workspace_states WHERE project_id=?",
            (reference.project_id,),
        ).fetchone())
    assert row_after == row_before
    assert ws_after == ws_before


# ---------------------------------------------------------------------------
# Existing Storage working copy GET
# ---------------------------------------------------------------------------

@pytest.fixture
def storage_working_copy(client_contract, tmp_path):
    """Simulate a previously-created Storage working copy (pre-contract fix)."""
    from app.persistence.projects_repository import (
        get_reference_by_template_source,
        save_project,
    )
    from app.persistence.workspace_repository import save_workspace_state
    from app.persistence.scenarios_repository import get_or_create_base_case_scenario
    from app.auth import DEMO_COOKIE_NAME, create_demo_session_token, new_demo_user_id

    user_id = new_demo_user_id()
    cookies = {DEMO_COOKIE_NAME: create_demo_session_token(user_id)}
    reference = get_reference_by_template_source("generic_storage_reference")
    snapshot = {
        "project_type": "Storage",
        "project_origin": "user_created",
        "project_name": "My Storage Working Copy",
        "active_project": "my-storage-working-copy",
        "template_source": "generic_storage_reference",
    }
    record = save_project(
        user_id=user_id,
        project_code="my-storage-working-copy",
        project_name="My Storage Working Copy",
        source_project_template="generic_storage_reference",
        project_type="Storage",
        project_origin="user_created",
        template_source="generic_storage_reference",
        baseline_snapshot=snapshot,
        is_readonly=False,
        is_protected=False,
        project_role="working_copy",
        source_project_id=reference.project_id if reference else None,
    )
    save_workspace_state(
        user_id=user_id,
        project_id=record.project_id,
        project_code="my-storage-working-copy",
        draft_snapshot=snapshot,
        saved_snapshot=snapshot,
        last_runtime_snapshot={},
        last_runtime_summary={},
        governance_state={},
    )
    get_or_create_base_case_scenario(
        user_id, record.project_id, "my-storage-working-copy",
        "My Storage Working Copy", "Storage", "generic_storage_reference",
        snapshot, {},
    )
    return user_id, cookies, record


def test_storage_working_copy_get_no_500(client_contract, storage_working_copy):
    user_id, cookies, record = storage_working_copy
    assert client_contract.get(
        f"/v2/workbook?project={record.project_code}",
        cookies=cookies,
        follow_redirects=False,
    ).status_code in (200, 302)
    response = client_contract.get(
        f"/v2/model-react/workspace?project={record.project_code}",
        cookies=cookies,
        follow_redirects=False,
    )
    assert response.status_code == 200


def test_storage_working_copy_shows_unsupported_runtime_surface(rolled_back, client_contract, storage_working_copy):
    user_id, cookies, record = storage_working_copy
    payload = client_contract.get(
        f"/v2/model-react/workspace?project={record.project_code}",
        cookies=cookies,
    ).json()
    assert payload["ok"] is True
    assert payload["project"]["protected_reference"] is False
    vertical = payload["vertical"]
    assert vertical["key"] == "storage"
    assert vertical["runnable"] is False
    assert vertical["pilot_tier"] == "RELEASE_CLOSED"
    assert "not released" in vertical["status_note"].lower()


def test_storage_working_copy_no_run_model_button(rolled_back, client_contract, storage_working_copy):
    user_id, cookies, record = storage_working_copy
    payload = client_contract.get(
        f"/v2/model-react/workspace?project={record.project_code}",
        cookies=cookies,
    ).json()
    assert payload["vertical"]["runnable"] is False
    assert "run" not in payload or payload["run"] is None


def test_storage_working_copy_no_save_export(rolled_back, client_contract, storage_working_copy):
    user_id, cookies, record = storage_working_copy
    payload = client_contract.get(
        f"/v2/model-react/workspace?project={record.project_code}",
        cookies=cookies,
    ).json()
    assert payload["vertical"]["runnable"] is False
    assert "sheets" not in payload or not payload["sheets"]
    assert "run" not in payload or payload["run"] is None


def test_storage_working_copy_project_row_unchanged(client_contract, storage_working_copy):
    from app.persistence.db import get_connection
    user_id, cookies, record = storage_working_copy
    with get_connection() as conn:
        row_before = dict(conn.execute(
            "SELECT * FROM projects WHERE project_id=?",
            (record.project_id,),
        ).fetchone())
        ws_before = dict(conn.execute(
            "SELECT * FROM workspace_states WHERE project_id=?",
            (record.project_id,),
        ).fetchone())
    client_contract.get(
        f"/v2/workbook?project={record.project_code}", cookies=cookies
    )
    with get_connection() as conn:
        row_after = dict(conn.execute(
            "SELECT * FROM projects WHERE project_id=?",
            (record.project_id,),
        ).fetchone())
        ws_after = dict(conn.execute(
            "SELECT * FROM workspace_states WHERE project_id=?",
            (record.project_id,),
        ).fetchone())
    assert row_after == row_before
    assert ws_after == ws_before


@pytest.mark.parametrize("project_role", ["user_project", "legacy_editable"])
def test_all_user_owned_storage_roles_fail_closed(rolled_back, client_contract, project_role, monkeypatch):
    """Historical editable role labels share the same unsupported Storage capability boundary."""
    from app.api import project_runner
    from app.auth import DEMO_COOKIE_NAME, create_demo_session_token, new_demo_user_id
    from app.persistence.projects_repository import save_project
    from app.persistence.workspace_repository import save_workspace_state

    user_id = new_demo_user_id()
    cookies = {DEMO_COOKIE_NAME: create_demo_session_token(user_id)}
    code = f"storage-{project_role.replace('_', '-')}"
    snapshot = {"project_type": "Storage", "active_project": code}
    record = save_project(
        user_id=user_id,
        project_code=code,
        project_name="Historical Storage Project",
        source_project_template="generic_storage_reference",
        project_type="Storage",
        project_origin="user_created",
        template_source="generic_storage_reference",
        baseline_snapshot=snapshot,
        is_readonly=False,
        is_protected=False,
        project_role=project_role,
    )
    save_workspace_state(
        user_id=user_id,
        project_id=record.project_id,
        project_code=code,
        draft_snapshot=snapshot,
        saved_snapshot=snapshot,
        last_runtime_snapshot={},
        last_runtime_summary={},
        governance_state={},
    )
    calls = []
    monkeypatch.setattr(project_runner, "run_project", lambda *_a, **_k: calls.append(True))

    get_response = client_contract.get(f"/v2/model-react/workspace?project={code}", cookies=cookies)
    assert get_response.status_code == 200
    assert get_response.json()["vertical"]["runnable"] is False
    run_response = post_valid_csrf(client_contract,
        "/v2/workbook/run",
        cookies=cookies,
        data={"project": code, "content_hash": "0" * 64, "workbook_version": "2"},
        follow_redirects=False,
    )
    assert run_response.status_code == 409
    assert calls == []


# ---------------------------------------------------------------------------
# Direct run must fail closed — non-HTMX and HTMX
# ---------------------------------------------------------------------------

@pytest.mark.parametrize("htmx", [False, True])
def test_storage_working_copy_run_returns_409(rolled_back, client_contract, storage_working_copy, htmx):
    """POST /v2/workbook/run for Storage working copy returns 409 for both HTMX and non-HTMX."""
    user_id, cookies, record = storage_working_copy
    response = post_valid_csrf(client_contract,
        "/v2/workbook/run",
        cookies=cookies,
        headers={"HX-Request": "true"} if htmx else {},
        data={
            "project": record.project_code,
            "content_hash": "0" * 64,
            "workbook_version": "2",
        },
        follow_redirects=False,
    )
    assert response.status_code == 409, (
        f"Expected 409 for {'HTMX' if htmx else 'non-HTMX'} run on Storage working copy, "
        f"got {response.status_code}"
    )
    # Non-HTMX: JSON error body must reference Storage and not-yet-supported
    if not htmx:
        assert "Storage" in response.text
        assert "not yet" in response.text.lower() or "not supported" in response.text.lower()


def test_storage_working_copy_run_zero_engine_invocations(client_contract, storage_working_copy, monkeypatch):
    """POST /v2/workbook/run must invoke the economic engine ZERO times for Storage."""
    from app.api import project_runner
    engine_calls = []

    def spy_run_project(*args, **kwargs):
        engine_calls.append({"args": args, "kwargs": kwargs})
        raise AssertionError("Engine must not be invoked for a Storage working copy run")

    monkeypatch.setattr(project_runner, "run_project", spy_run_project)
    user_id, cookies, record = storage_working_copy
    post_valid_csrf(client_contract,
        "/v2/workbook/run",
        cookies=cookies,
        data={
            "project": record.project_code,
            "content_hash": "0" * 64,
            "workbook_version": "2",
        },
        follow_redirects=False,
    )
    assert len(engine_calls) == 0, f"Engine was invoked {len(engine_calls)} time(s) — must be zero"


def test_storage_working_copy_run_creates_no_last_run_snapshot(client_contract, storage_working_copy):
    from app.persistence.db import get_connection
    user_id, cookies, record = storage_working_copy
    # Capture initial workspace state
    with get_connection() as conn:
        ws_before = conn.execute(
            "SELECT last_runtime_snapshot_id, last_runtime_summary_json FROM workspace_states WHERE project_id=?",
            (record.project_id,),
        ).fetchone()
    post_valid_csrf(client_contract,
        "/v2/workbook/run",
        cookies=cookies,
        data={
            "project": record.project_code,
            "content_hash": "0" * 64,
            "workbook_version": "2",
        },
        follow_redirects=False,
    )
    with get_connection() as conn:
        ws_after = conn.execute(
            "SELECT last_runtime_snapshot_id, last_runtime_summary_json FROM workspace_states WHERE project_id=?",
            (record.project_id,),
        ).fetchone()
    assert not ws_after["last_runtime_snapshot_id"], "Storage run must create zero Last-Run snapshots"
    assert ws_after["last_runtime_snapshot_id"] == ws_before["last_runtime_snapshot_id"]
    assert ws_after["last_runtime_summary_json"] == ws_before["last_runtime_summary_json"]


# ---------------------------------------------------------------------------
# Solar / Wind regression
# ---------------------------------------------------------------------------

@pytest.mark.parametrize("source", ["generic_solar_reference", "generic_wind_reference"])
def test_solar_wind_workbook_opens_without_regression(client_contract, source):
    from app.persistence.projects_repository import get_reference_by_template_source
    reference = get_reference_by_template_source(source)
    assert reference is not None
    _, cookies = _cookie()
    # Clone to a working copy first
    clone_resp = post_valid_csrf(client_contract,
        f"/library/clone/{reference.project_id}",
        cookies=cookies,
        follow_redirects=False,
    )
    assert clone_resp.status_code == 303
    dest = clone_resp.headers["Location"]
    # Extract project code from redirect URL
    import urllib.parse
    project_code = urllib.parse.parse_qs(urllib.parse.urlparse(dest).query).get("project", [None])[0]
    assert project_code is not None
    response = client_contract.get(dest, cookies=cookies)
    assert response.status_code == 200
    ws_payload = react_workspace_payload(client_contract, project_code, cookies=cookies)
    assert ws_payload["vertical"]["runnable"] is True

    # Exercise the normal canonical run path with the identity emitted by React workspace.
    tokens = react_workbook_tokens(client_contract, project_code, cookies=cookies)
    run_response = post_valid_csrf(client_contract,
        "/v2/workbook/run",
        cookies=cookies,
        data={
            "project": project_code,
            **tokens,
        },
        follow_redirects=False,
    )
    assert run_response.status_code == 303


# ---------------------------------------------------------------------------
# FINCO53G — enabled counterparts (limited standalone merchant Storage V1 released on the literal switch)
# ---------------------------------------------------------------------------

def test_released_storage_reference_is_still_never_cloneable_through_any_user_route(client_contract):
    """The protected reference stays canonical-only: the registry says not cloneable, the cloneable source set excludes it, and
    the user clone route refuses it whatever the switch (no working-copy row). New Storage projects come only from New project."""
    from app.product_capability import capability_by_key
    from app.services.project_library_service import CLONEABLE_TEMPLATE_SOURCES
    from app.workbook import bess_config
    assert bess_config.ACTIVATION_ENABLED is True
    assert capability_by_key("storage").cloneable is False
    assert "generic_storage_reference" not in CLONEABLE_TEMPLATE_SOURCES
    _, cookies = _cookie()
    lib = client_contract.get("/v2/model-react/library", cookies=cookies).json()
    tiers = {r["template_source"]: r["vertical"]["pilot_tier"] for r in lib["references"]}
    assert tiers["generic_storage_reference"] == "PREVIEW"
    assert all(t != "RELEASE_CLOSED" for t in tiers.values())
    cloneable = sorted(t for t in tiers if t in CLONEABLE_TEMPLATE_SOURCES)
    assert cloneable == ["generic_data_center_reference", "generic_ev_charging_reference",
                         "generic_solar_reference", "generic_wind_reference"]


def test_released_storage_reference_get_is_the_protected_limited_release_surface(client_contract):
    from app.persistence.projects_repository import get_reference_by_template_source
    reference = get_reference_by_template_source("generic_storage_reference")
    _, cookies = _cookie()
    payload = client_contract.get(f"/v2/model-react/workspace?project={reference.project_code}", cookies=cookies).json()
    assert payload["ok"] is True and payload["project"]["protected_reference"] is True
    vertical = payload["vertical"]
    assert (vertical["key"], vertical["registry_status"], vertical["runnable"], vertical["pilot_tier"]) == (
        "storage", "LIVE", True, "PREVIEW")
    assert "limited release" in vertical["status_note"].lower()
    assert any("cannot be cloned" in item for item in vertical["limitations"])
    # the protected reference itself is never run or exported: no Last Run is seeded for it
    assert "sheets" not in payload or not payload["sheets"]


def test_released_historical_storage_working_copy_is_the_limited_release_surface(client_contract, storage_working_copy):
    user_id, cookies, record = storage_working_copy
    payload = client_contract.get(f"/v2/model-react/workspace?project={record.project_code}", cookies=cookies).json()
    assert payload["ok"] is True and payload["project"]["protected_reference"] is False
    vertical = payload["vertical"]
    assert (vertical["key"], vertical["runnable"], vertical["pilot_tier"]) == ("storage", True, "PREVIEW")
    assert "limited release" in vertical["status_note"].lower()


@pytest.mark.parametrize("project_role", ["user_project", "legacy_editable"])
def test_released_historical_storage_roles_are_inert_and_never_reach_the_engine(client_contract, project_role, monkeypatch):
    """Released: a historical user-owned Storage project (no Storage contract, no confirmation) is typed-refused on Run; the
    engine is never called and nothing is written."""
    from app.api import project_runner
    from app.auth import DEMO_COOKIE_NAME, create_demo_session_token, new_demo_user_id
    from app.persistence.projects_repository import save_project
    from app.persistence.workspace_repository import save_workspace_state, get_workspace_state
    user_id = new_demo_user_id()
    cookies = {DEMO_COOKIE_NAME: create_demo_session_token(user_id)}
    code = f"storage-{project_role.replace('_', '-')}"
    snapshot = {"project_type": "Storage", "active_project": code}
    record = save_project(user_id=user_id, project_code=code, project_name="Historical Storage Project",
                          source_project_template="generic_storage_reference", project_type="Storage",
                          project_origin="user_created", template_source="generic_storage_reference",
                          baseline_snapshot=snapshot, is_readonly=False, is_protected=False, project_role=project_role)
    save_workspace_state(user_id=user_id, project_id=record.project_id, project_code=code, draft_snapshot=snapshot,
                         saved_snapshot=snapshot, last_runtime_snapshot={}, last_runtime_summary={}, governance_state={})
    calls = []
    monkeypatch.setattr(project_runner, "run_project", lambda *_a, **_k: calls.append(True))
    assert client_contract.get(f"/v2/model-react/workspace?project={code}", cookies=cookies).json()["vertical"]["runnable"] is True
    run_response = post_valid_csrf(client_contract, "/v2/workbook/run", cookies=cookies,
                                   data={"project": code, "content_hash": "0" * 64, "workbook_version": "2"},
                                   follow_redirects=False)
    assert run_response.status_code == 409
    assert run_response.json()["error_code"] == "BESS_STORAGE_CREATOR_REQUIRED"     # D6: not made by New project -> inert
    assert calls == []
    ws = get_workspace_state(user_id, record.project_id)
    assert not ws.last_runtime_summary and not getattr(ws, "last_runtime_snapshot_id", None)


@pytest.mark.parametrize("htmx", [False, True])
def test_released_storage_working_copy_not_made_by_the_creator_run_is_a_typed_409(client_contract, storage_working_copy, htmx, monkeypatch):
    """Released counterpart: the historical working copy (no creator provenance) is refused with the typed
    BESS_STORAGE_CREATOR_REQUIRED 409 for HTMX and non-HTMX callers; the engine is never called and no Last Run is written."""
    from app.api import project_runner
    from app.persistence.workspace_repository import get_workspace_state
    user_id, cookies, record = storage_working_copy
    calls = []
    monkeypatch.setattr(project_runner, "run_project", lambda *_a, **_k: calls.append(True))
    response = post_valid_csrf(client_contract, "/v2/workbook/run", cookies=cookies,
                               headers={"HX-Request": "true"} if htmx else {},
                               data={"project": record.project_code, "content_hash": "0" * 64, "workbook_version": "2"},
                               follow_redirects=False)
    assert response.status_code == 409
    assert "BESS_STORAGE_CREATOR_REQUIRED" in response.text
    if not htmx:
        assert response.json()["error_code"] == "BESS_STORAGE_CREATOR_REQUIRED"
    assert calls == []
    ws = get_workspace_state(user_id, record.project_id)
    assert not ws.last_runtime_summary and not getattr(ws, "last_runtime_snapshot_id", None)
