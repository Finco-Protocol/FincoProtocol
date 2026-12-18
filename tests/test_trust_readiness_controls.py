"""WF-10A: each control and known gap in the trust registry is proven (or pinned) here.

The registry cites these test names as evidence, so a rename here fails the registry tests.
Controls assert behaviour that exists today. ``test_known_gap_*`` tests pin a deviation that
is documented as a gap: when someone closes the gap the test fails, which forces the
registry (and the published pages) to be updated in the same change.
"""
from __future__ import annotations

import json
import os
import re
import sqlite3
from datetime import datetime, timedelta, timezone
from pathlib import Path
from types import SimpleNamespace

import pytest
from fastapi.testclient import TestClient

ROOT = Path(__file__).resolve().parent.parent


@pytest.fixture(scope="module")
def client():
    import main_web

    return TestClient(main_web.app)


@pytest.fixture
def temp_db(tmp_path, monkeypatch):
    from app.persistence import backup_restore, db

    path = str(tmp_path / "trust.db")
    monkeypatch.setattr(db, "DB_PATH", path)
    monkeypatch.setattr(backup_restore, "DB_PATH", path)
    monkeypatch.setattr(backup_restore, "BACKUP_DIR", str(tmp_path / "backups"))
    db.get_connection().close()
    return path


def _insert_project(path: str, user_id: str, code: str, updated_at: str) -> str:
    pid = f"p_{user_id}_{code}"
    conn = sqlite3.connect(path)
    conn.execute(
        "INSERT INTO projects (project_id, user_id, project_code, project_name, "
        "source_project_template, governance_state_json, last_run_summary_json, created_at, updated_at) "
        "VALUES (?,?,?,?,?,?,?,?,?)",
        (pid, user_id, code, code, "t", "{}", "{}", updated_at, updated_at),
    )
    conn.commit()
    conn.close()
    return pid


# ── Access control ──────────────────────────────────────────────────────────

def test_operator_password_is_bcrypt_hashed():
    from app import auth

    hashed = auth._hash_password("a-test-password")
    assert hashed.startswith(b"$2") and b"$12$" in hashed[:8]
    assert auth._verify_password("a-test-password", hashed)
    assert not auth._verify_password("another-password", hashed)


def test_session_cookie_flags_are_hardened():
    from app import auth

    for cookie in (auth.make_session_cookie("t"), auth.make_demo_cookie("t")):
        assert cookie["httponly"] is True
        assert cookie["samesite"].lower() in {"lax", "strict"}
        assert cookie["path"] == "/"
        assert "secure" in cookie and cookie["max_age"] > 0


def test_login_rate_limit_locks_out_after_repeated_failures(monkeypatch):
    from app import auth

    auth._shared_limits.reset_for_tests()
    for _ in range(auth.MAX_LOGIN_FAILURES):
        auth._record_failed_login("203.0.113.9")
    allowed, wait = auth._check_rate_limit("203.0.113.9")
    assert allowed is False and wait > 0
    assert auth._check_rate_limit("203.0.113.10") == (True, 0)


def test_login_requires_valid_csrf_token(client, monkeypatch):
    from app import auth

    auth._shared_limits.reset_for_tests()
    bad = client.post("/login", data={"username": "x", "password": "y", "csrf_token": "forged"},
                      follow_redirects=False)
    assert bad.status_code == 403
    page = client.get("/login", follow_redirects=False)
    token = re.search(r'name="csrf_token"\s+value="([^"]+)"', page.text)
    assert token, "login form must carry a CSRF token"
    wrong_password = client.post(
        "/login", data={"username": "x", "password": "y", "csrf_token": token.group(1)},
        follow_redirects=False)
    assert wrong_password.status_code == 401  # token accepted, credentials rejected


def test_rate_limit_counters_are_shared_and_stale_ones_are_purged(monkeypatch):
    """FINCO45C (C1-Q-08): counters live in the shared SQLite store used by every worker; stale ones are purged."""
    import time

    from app import auth
    from app.persistence import rate_limit_store as store

    store.reset_for_tests()
    now = time.time()
    monkeypatch.setattr(store, "_clock", lambda: now - 3 * 3600)
    assert auth.check_demo_rate_limit("demo_stale", "model_run") == (True, 0)
    monkeypatch.setattr(store, "_clock", lambda: now)
    assert auth.check_demo_rate_limit("demo_fresh", "model_run") == (True, 0)
    assert store.counts()["operation_events"] == 2
    auth.purge_expired_demo_rate_entries()
    assert store.counts()["operation_events"] == 1                     # only the fresh event survives
    assert not hasattr(auth, "_demo_op_store") and not hasattr(auth, "_rate_limit_store")   # no process memory


# ── Tenant isolation ────────────────────────────────────────────────────────

def test_project_resolution_never_crosses_tenants(temp_db):
    from app.persistence.projects_repository import resolve_accessible_project

    now = datetime.now(timezone.utc).isoformat()
    _insert_project(temp_db, "demo_alice", "alice_only", now)
    own, owner = resolve_accessible_project("demo_alice", "alice_only")
    assert own is not None and owner == "demo_alice"
    other, _ = resolve_accessible_project("demo_bob", "alice_only")
    assert other is None


def test_every_persisted_table_is_tenant_keyed_and_classified(temp_db):
    from app.trust_readiness.registry import DATA_STORES

    conn = sqlite3.connect(temp_db)
    tables = {r[0] for r in conn.execute(
        "SELECT name FROM sqlite_master WHERE type='table' AND name NOT LIKE 'sqlite_%'")}
    columns = {t: {r[1] for r in conn.execute(f"PRAGMA table_info({t})")} for t in tables}
    conn.close()
    classified = [t for d in DATA_STORES for t in d.tables]
    assert sorted(classified) == sorted(set(classified)), "a table is listed in two entries"
    assert set(classified) == tables, f"unclassified or stale tables: {set(classified) ^ tables}"
    for table, cols in columns.items():
        assert "user_id" in cols or "project_id" in cols, f"{table} has no tenant key"


# ── Security controls ───────────────────────────────────────────────────────

def test_security_headers_are_present_on_every_response(client):
    from app.middleware.security_headers import SecurityHeadersMiddleware

    for path in ("/trust", "/login", "/does-not-exist-xyz"):
        h = client.get(path, follow_redirects=False).headers
        assert h["x-frame-options"] == "DENY", path
        assert h["x-content-type-options"] == "nosniff", path
        assert "frame-ancestors 'none'" in h["content-security-policy"], path
        assert h["referrer-policy"] == "same-origin", path
    # Known gap pinned here: the policy still allows inline scripts and styles.
    assert "'unsafe-inline'" in SecurityHeadersMiddleware.CSP


def test_request_log_contains_no_cookie_or_body(client, caplog):
    import logging

    with caplog.at_level(logging.INFO, logger="finco.requests"):
        client.get("/trust/security", headers={"cookie": "finco_demo=SECRET-COOKIE-VALUE"})
    text = " ".join(r.getMessage() for r in caplog.records)
    assert "path=/trust/security" in text and "status=200" in text
    assert "SECRET-COOKIE-VALUE" not in text


def test_templates_load_no_external_resources():
    files = list((ROOT / "app" / "templates" / "trust").glob("*.html")) + [ROOT / "static" / "trust_readiness.css"]
    assert files
    for f in files:
        text = f.read_text(encoding="utf-8")
        assert not re.search(r"""(?:src|href|url\()\s*=?\s*["']?(?:https?:)?//""", text), f.name


def test_model_import_never_writes_uploads_to_disk():
    src = (ROOT / "app" / "model_import" / "intake.py").read_text(encoding="utf-8")
    for needle in ("open(", ".write(", "tempfile", "NamedTemporaryFile", "extractall(", "shutil"):
        assert needle not in src, needle


def test_sqlite_backup_roundtrip_and_prune(temp_db, tmp_path):
    from app.persistence import backup_restore as br

    meta = br.create_sqlite_backup()
    ok, _ = br.validate_sqlite_backup(meta.backup_path)
    assert ok
    backups = Path(br.get_backup_dir())
    manual = next(backups.glob("finco_runs_*.db"))
    for i in range(12):
        f = backups / f"auto_finco_runs_{i:02d}.db"
        f.write_bytes(manual.read_bytes())
        os.utime(f, (1_000_000 + i, 1_000_000 + i))
    assert br.prune_auto_backups(10) == 2
    assert len(list(backups.glob("auto_finco_runs_*.db"))) == 10
    assert manual.exists(), "manual backups are never pruned"


# ── Known gaps (pinned) ─────────────────────────────────────────────────────

def test_demo_history_is_removed_only_with_expired_owned_session(temp_db):
    from app.demo_cleanup import _TABLES_WITH_USER_ID, cleanup_expired_demo_data

    old = (datetime.now(timezone.utc) - timedelta(hours=72)).isoformat()
    pid = _insert_project(temp_db, "demo_expired", "old_project", old)
    permanent_pid = _insert_project(temp_db, "user_permanent", "permanent_project", old)
    fresh_pid = _insert_project(temp_db, "demo_fresh_history", "fresh_project", old)
    conn = sqlite3.connect(temp_db)
    conn.execute(
        "INSERT INTO model_run_history (history_id, user_id, project_id, project_code, "
        "runtime_snapshot_id, ran_at, runtime_summary_json, financial_statements_json, "
        "debt_schedule_json, tax_schedule_json, distribution_schedule_json, sponsor_schedule_json, "
        "created_at) VALUES ('h1','demo_expired',?,?,?,?,'{}','{}','{}','{}','{}','{}',?)",
        (pid, "old_project", "s1", old, old),
    )
    for history_id, owner, project_id, code, timestamp in (
        ("h2", "user_permanent", permanent_pid, "permanent_project", old),
        ("h3", "demo_fresh_history", fresh_pid, "fresh_project", datetime.now(timezone.utc).isoformat()),
    ):
        conn.execute(
            "INSERT INTO model_run_history (history_id, user_id, project_id, project_code, "
            "runtime_snapshot_id, ran_at, runtime_summary_json, financial_statements_json, "
            "debt_schedule_json, tax_schedule_json, distribution_schedule_json, sponsor_schedule_json, "
            "created_at) VALUES (?,?,?,?,?,?,'{}','{}','{}','{}','{}','{}',?)",
            (history_id, owner, project_id, code, history_id, timestamp, timestamp),
        )
    preserved = conn.execute("SELECT * FROM model_run_history WHERE history_id IN ('h2','h3') ORDER BY history_id").fetchall()
    conn.commit()
    conn.close()

    assert "model_run_history" in _TABLES_WITH_USER_ID
    cleanup_expired_demo_data(ttl_hours=24)

    conn = sqlite3.connect(temp_db)
    assert conn.execute("SELECT COUNT(*) FROM projects WHERE project_id=?", (pid,)).fetchone()[0] == 0
    assert conn.execute("SELECT * FROM model_run_history ORDER BY history_id").fetchall() == preserved
    assert conn.execute("SELECT COUNT(*) FROM projects WHERE project_id IN (?,?)", (permanent_pid, fresh_pid)).fetchone()[0] == 2
    conn.execute("PRAGMA foreign_keys=ON")
    assert conn.execute("PRAGMA foreign_key_check").fetchall() == []
    conn.close()


def test_known_gap_no_product_route_deletes_user_data(client):
    import main_web

    for route in main_web.app.routes:
        methods = getattr(route, "methods", None) or set()
        path = route.path
        if path.startswith("/yield"):
            continue  # Yield is outside the FINCO Model pack
        assert "DELETE" not in methods, path
        assert not re.search(r"/(delete|erase|purge|forget)(/|$)", path), path
    source = (ROOT / "main_web.py").read_text(encoding="utf-8")
    assert len(re.findall(r"\bdelete_run\b", source)) == 1, "delete_run is imported but must have no caller"


def test_known_gap_readyz_discloses_server_paths(client, monkeypatch, tmp_path):
    monkeypatch.setenv("FINCO_DB_PATH", str(tmp_path / "secret-location.db"))
    r = client.get("/readyz")
    assert r.status_code in (200, 503)
    assert "secret-location.db" in r.text


def test_other_public_pages_still_provision_demo_session(client):
    fresh = TestClient(client.app)
    assert "finco_demo" in (fresh.get("/roadmap").headers.get("set-cookie") or "")
    assert fresh.get("/trust", headers={"cookie": ""}).headers.get("set-cookie") is None


def test_known_gap_sessions_are_stateless_and_not_revocable():
    src = (ROOT / "app" / "auth.py").read_text(encoding="utf-8")
    assert "Server-side session data (no DB, no Redis)" in src
    assert not re.search(r"revoke|revocation|session_store|blocklist", src, re.IGNORECASE)


# Current CSRF call-site inventory (replaces the successor-gated inventory retired with CI governance V4/V5).
# Any added OR removed validate_csrf_token caller fails until this list is updated in a reviewed change (CODEOWNERS on tests/).
CSRF_CALL_SITES = frozenset({
    "app/crypto_ui.py", "app/library/router.py", "app/services/project_lifecycle_service.py",
    "app/v2/acquisition_router.py", "app/v2/bess_candidate_router.py", "app/v2/bess_setup_router.py",
    "app/v2/bess_workspace_router.py", "app/v2/capex_profile_router.py", "app/v2/developer_decision_router.py",
    "app/v2/grid_router.py", "app/v2/import_router.py", "app/v2/investor_f4_router.py",
    "app/v2/quarterly_calendar_router.py", "app/v2/react_goal_seek.py", "app/v2/react_new_project.py",
    "app/v2/router.py", "app/v2/solar_stack_review.py", "app/workbook/mutation_csrf.py", "main_web.py",
})
V2_ROUTER_CSRF_HANDLERS = frozenset({"v2_revenue_commercial_stress", "v2_revenue_contracts", "v2_workbook_run", "v2_workbook_update"})


def test_known_gap_state_changing_posts_have_no_csrf_token():
    """Known gap (registry gap.csrf_login_only): CSRF tokens cover only the listed call sites; other state-changing
    requests rely on SameSite cookies. The exact inventory keeps the gap description honest and makes any removal
    of an existing CSRF check fail."""
    import ast
    users = set()
    for path in list(ROOT.joinpath("app").rglob("*.py")) + [ROOT / "main_web.py"]:
        rel = path.relative_to(ROOT).as_posix()
        if rel.startswith("app/trust_readiness/"):
            continue
        if re.search(r"(?<!def )validate_csrf_token\(", path.read_text(encoding="utf-8", errors="ignore")):
            users.add(rel)
    assert users == CSRF_CALL_SITES
    tree = ast.parse((ROOT / "app/v2/router.py").read_text(encoding="utf-8"))
    protected = {
        node.name for node in tree.body if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef))
        and any(isinstance(call, ast.Call) and isinstance(call.func, ast.Name)
                and call.func.id == "validate_csrf_token" for call in ast.walk(node))
    }
    assert protected == V2_ROUTER_CSRF_HANDLERS
    update = next(node for node in tree.body if isinstance(node, ast.AsyncFunctionDef) and node.name == "v2_workbook_update")
    gate = next(node for node in update.body if isinstance(node, ast.If)
                and ast.unparse(node.test) == "field_id == 'debt.financing.instruments'")
    assert any(isinstance(call, ast.Call) and isinstance(call.func, ast.Name)
               and call.func.id == "validate_csrf_token" for call in ast.walk(gate))


def test_solar_preview_post_checks_its_bound_token_before_reading_the_workbook(monkeypatch):
    """The new inventoried caller protects a read-only POST, not an additional workbook writer."""
    from fastapi import FastAPI
    from app import auth
    from app.persistence import projects_repository
    from app.v2.post_run_context import PostRunContextChanged, PostRunRequestContext
    from app.v2.react_financing import router
    from app.v2.solar_stack_review import review_token
    from app.workbook import financing_csrf

    owner = "review-owner"
    record = SimpleNamespace(project_id="test-solar-project", project_code="solar-review")
    monkeypatch.setattr(projects_repository, "resolve_accessible_project",
                        lambda user, project: (record, owner) if (user, project) == (owner, record.project_code) else (None, None))
    checked = []

    def stop_after_csrf(*, owner_id, project_id):
        checked.append((owner_id, project_id))
        raise PostRunContextChanged()

    monkeypatch.setattr(PostRunRequestContext, "capture", staticmethod(stop_after_csrf))
    app = FastAPI()
    app.include_router(router, prefix="/v2")
    cookie = auth.create_session_token(user_id=owner, username="preview-session")
    request = SimpleNamespace(cookies={auth.COOKIE_NAME: cookie}, state=SimpleNamespace())
    other_cookie = auth.create_session_token(user_id=owner, username="other-session")
    other_request = SimpleNamespace(cookies={auth.COOKIE_NAME: other_cookie}, state=SimpleNamespace())
    route = "/v2/model-react/financing/solar-stack-review"
    payload = dict(project=record.project_code, content_hash="0" * 64, workbook_version="test", terms={})

    with TestClient(app) as client:
        client.cookies.set(auth.COOKIE_NAME, cookie)
        for token in (
            auth.generate_csrf_token(),
            financing_csrf.issue_token(request, record.project_code, purpose="workbook-run-v1"),
            review_token(request, "other-solar-project"),
            review_token(other_request, record.project_code),
        ):
            response = client.post(route, json=dict(payload, csrf_token=token))
            assert response.status_code == 403
            assert response.json()["code"] == "SOLAR_REVIEW_CSRF_INVALID"
        assert checked == []

        response = client.post(route, json=dict(payload, csrf_token=review_token(request, record.project_code)))
        assert response.status_code == 409 and response.json()["code"] == "SOLAR_REVIEW_STALE"
        assert checked == [(owner, record.project_id)]
