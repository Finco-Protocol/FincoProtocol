"""FINCO49B — closure witnesses for the three reproduced defects.

C1F-A-1   React/legacy Import → Apply must not claim to save CAPEX/OPEX category scalars that active cost lines own.
P1-OPEX-02  Grid Save must agree with the (already guarded) single-field Save and Save-All.
C1-Q-10   Malformed requests to retained export/report routes answer a truthful bounded 4xx, never 500.

Every fixture is the canonical reference-seeded Solar working copy (20 MW → baseline total CAPEX 10312.5 kEUR);
refusals are asserted against a whole-database fingerprint so "no state change" is literal, and positive paths are
asserted by numbers (persisted scalar, Run output), never by status code alone.
"""
from __future__ import annotations

import hashlib
import json
import sqlite3
from types import SimpleNamespace

import pytest

from app.persistence.run_history_repository import get_run_history
from app.persistence.workspace_repository import get_workspace_state
from app.workbook.registry import WORKBOOK
from app.workbook.update_service import (
    BatchApplyError,
    WorkbookUpdateService,
    find_line_owned_cost_fields,
)
from tests.model_mutation_csrf import post_valid_mutation
from tests.model_react_test_helpers import react_grid_and_update_tokens, react_workbook_tokens
from tests.run_clone_csrf import post_valid_csrf

OWNER = "finco49b-owner"
OTHER = "finco49b-other"
HDR = {"X-Finco-React-Request": "1"}
BASELINE_CAPEX_KEUR = 10312.5
OWNED_CAPEX = "capex.C.grid_connection"
OWNED_OPEX = "opex.lines.insurance"
FREE_OPEX = "opex.lines.om_preventive"      # not shadowed by seeded lines on the Solar reference


# ── fixtures ────────────────────────────────────────────────────────────────
@pytest.fixture
def env(tmp_path, monkeypatch):
    from fastapi import FastAPI
    from fastapi.testclient import TestClient

    from app.auth import COOKIE_NAME, create_session_token
    from app.persistence import db
    from app.runtime.model_execution import reset_model_executor_for_tests
    from app.services.reference_seed_service import create_reference_seeded_project
    from app.v2.capex_router import capex_router
    from app.v2.grid_router import router as grid_router
    from app.v2.import_router import router as import_router
    from app.v2.react_import import router as react_import_router
    from app.v2.react_workspace_router import router as react_workspace_router
    from app.v2.router import router as v2_router

    db_path = str(tmp_path / "f49b.db")
    monkeypatch.setattr(db, "DB_PATH", db_path)
    monkeypatch.setenv("FINCO_MODEL_REACT_V1", "1")
    db.init_db()
    app = FastAPI()
    for r in (v2_router, import_router, react_import_router, react_workspace_router, grid_router):
        app.include_router(r, prefix="/v2")
    app.include_router(capex_router, prefix="/v2/capex")
    with TestClient(app, raise_server_exceptions=False) as client:
        client.cookies.set(COOKIE_NAME, create_session_token(user_id=OWNER, username="admin"))

        def create(name="F49B Solar", capacity=20.0):
            rec = create_reference_seeded_project(
                user_id=OWNER, requested_name=name, template_source="generic_solar_reference", capacity_mw=capacity)
            client.get("/v2/workbook", params={"project": rec.project_code})      # first render normalises stored types
            return rec

        yield SimpleNamespace(client=client, create=create, db_path=db_path, app=app, tmp=tmp_path)
    reset_model_executor_for_tests()


def _fingerprint(env) -> str:
    """Hash of every row of every table except volatile session/ratelimit bookkeeping (literal 'nothing changed')."""
    h = hashlib.sha256()
    with sqlite3.connect(env.db_path) as conn:
        tables = [r[0] for r in conn.execute(
            "SELECT name FROM sqlite_master WHERE type='table' AND name NOT LIKE 'sqlite_%' ORDER BY name")]
        for t in tables:
            if any(t.startswith(p) for p in ("rate_limit", "auth_session", "login_attempt")):
                continue
            h.update(t.encode())
            rows = conn.execute(f"SELECT * FROM {t}").fetchall()
            for row in sorted(repr(r) for r in rows):
                h.update(row.encode())
    return h.hexdigest()


def _count(env, table, rec) -> int:
    with sqlite3.connect(env.db_path) as conn:
        return conn.execute(f"SELECT COUNT(*) FROM {table} WHERE project_id=?", (rec.project_id,)).fetchone()[0]


def _snapshot(rec) -> dict:
    return dict(get_workspace_state(OWNER, rec.project_id).draft_snapshot)


def _composite(rec) -> str:
    from app.workbook.workbook_identity import assemble_consistent_for_get
    return assemble_consistent_for_get(OWNER, rec.project_id, WORKBOOK.version).composite_hash


def _run(env, rec):
    toks = react_workbook_tokens(env.client, rec.project_code)
    r = post_valid_csrf(env.client, "/v2/workbook/run", data=dict(project=rec.project_code, **toks))
    assert r.status_code == 200, r.text[:300]
    hist = get_run_history(OWNER, rec.project_id)
    return max(hist, key=lambda e: (e.ran_at, e.history_id)), len(hist)


def _numbers(entry) -> dict:
    """Top-level numeric outputs of a Run (ids/timestamps/nested evidence excluded) — the economic result."""
    return {k: v for k, v in entry.runtime_summary.items()
            if isinstance(v, (int, float)) and not isinstance(v, bool)}


def _import_csv(env, rec, rows: list[tuple[str, str]], *, keep=None, targets=None):
    """Drive the real React import routes. Returns (preview, confirm, apply) responses (apply None if refused earlier)."""
    code = rec.project_code
    csrf = env.client.get("/v2/model-react/import/context", params={"project": code}).json()["csrf_token"]
    body = "Assumption,Value,Unit\n" + "".join(f"{f},{v},kEUR\n" for f, v in rows)
    prev = env.client.post("/v2/model-react/import/preview", params={"project": code}, headers=HDR,
                           data={"project": code, "csrf_token": csrf, "encoding": "utf-8-sig"},
                           files={"upload": ("x.csv", body.encode(), "text/csv")})
    assert prev.status_code == 200, prev.text[:300]
    pb = prev.json()
    form = {"project": code, "csrf_token": csrf, "preview_ticket": pb["preview_ticket"]}
    for row in pb["rows"]:
        if keep is None or row["field_id"] in keep:
            form[f"keep_{row['id']}"] = "on"
            form[f"field_{row['id']}"] = (targets or {}).get(row["field_id"], row["field_id"])
    conf = env.client.post("/v2/model-react/import/confirm", params={"project": code}, headers=HDR, data=form)
    if conf.status_code != 200:
        return pb, conf, None
    ap = env.client.post("/v2/model-react/import/apply", params={"project": code}, headers=HDR,
                         data={"project": code, "csrf_token": csrf, "approved_ticket": conf.json()["approved_ticket"]})
    return pb, conf, ap


def _grid_tokens(env, rec):
    return react_grid_and_update_tokens(env.client, rec.project_code)


def _grid_save(env, rec, cells, tokens=None, **over):
    t = tokens or _grid_tokens(env, rec)
    body = {"project": rec.project_code, "csrf_token": t["grid_csrf"], "content_hash": t["grid_hash"],
            "workbook_version": t["workbook_version"], "scenario_id": None, "cells": cells}
    body.update(over)
    return env.client.post("/v2/workbook/grid/save", json=body)


def _grid_validate(env, rec, cells, tokens=None):
    t = tokens or _grid_tokens(env, rec)
    body = {"project": rec.project_code, "csrf_token": t["grid_csrf"], "content_hash": t["grid_hash"],
            "workbook_version": t["workbook_version"], "scenario_id": None, "cells": cells}
    return env.client.post("/v2/workbook/grid/validate", json=body)


# ═════════════════════════ C1F-A-1 — Import → Apply must not claim line-owned saves ═════════════════════════
def test_c1fa1_baseline_fixture_is_line_owned_with_known_capex(env):
    rec = env.create()
    owned = find_line_owned_cost_fields(rec.project_id, [OWNED_CAPEX, OWNED_OPEX, FREE_OPEX])
    assert OWNED_CAPEX in owned and OWNED_OPEX in owned and FREE_OPEX not in owned
    entry, _ = _run(env, rec)
    assert entry.runtime_summary["total_capex_keur"] == pytest.approx(BASELINE_CAPEX_KEUR)


def test_c1fa1_import_of_line_owned_capex_scalar_is_refused_with_no_state_change(env):
    rec = env.create()
    base_entry, runs_before = _run(env, rec)
    fp_before, cas_before, snap_before = _fingerprint(env), _composite(rec), _snapshot(rec)
    receipts_before = _count(env, "model_import_receipts", rec)

    pb, conf, ap = _import_csv(env, rec, [(OWNED_CAPEX, "5000")])
    row = pb["rows"][0]
    # preview already identifies the mapping as blocked and says why (no checkbox-able "ready" row)
    assert row["status"] == "unsupported_for_apply"
    assert "cost lines" in " ".join(row.get("explanation") or []).lower() or "COST_CATEGORY_LINE_OWNED" in json.dumps(row)
    # confirm refuses with the typed error, HTTP 422, naming the field and the remedy
    assert conf.status_code == 422 and ap is None
    body = conf.json()
    assert body["ok"] is False and body["code"] == "COST_CATEGORY_LINE_OWNED"
    assert body["fields"] == [OWNED_CAPEX]
    assert "cost lines" in body["message"].lower() and "Nothing was changed" in body["message"]
    assert "Traceback" not in conf.text and env.db_path not in conf.text
    # nothing moved: DB bytes-equivalent, CAS identity, scalar, receipts, history
    assert _fingerprint(env) == fp_before
    assert _composite(rec) == cas_before and _snapshot(rec) == snap_before
    assert _count(env, "model_import_receipts", rec) == receipts_before == 0
    assert len(get_run_history(OWNER, rec.project_id)) == runs_before
    # an explicit Run afterwards still produces the unchanged CAPEX total (nothing hidden happened)
    after_entry, _ = _run(env, rec)
    assert after_entry.runtime_summary["total_capex_keur"] == pytest.approx(BASELINE_CAPEX_KEUR)
    assert _numbers(after_entry) == _numbers(base_entry)


def test_c1fa1_line_owned_opex_scalar_import_is_refused(env):
    rec = env.create()
    _run(env, rec)
    fp = _fingerprint(env)
    pb, conf, ap = _import_csv(env, rec, [(OWNED_OPEX, "123")])
    assert pb["rows"][0]["status"] == "unsupported_for_apply"
    assert conf.status_code == 422 and conf.json()["code"] == "COST_CATEGORY_LINE_OWNED"
    assert conf.json()["fields"] == [OWNED_OPEX]
    assert _fingerprint(env) == fp


def test_c1fa1_mixed_batch_is_all_or_none_and_names_every_blocked_field(env):
    rec = env.create()
    _run(env, rec)
    fp, cas = _fingerprint(env), _composite(rec)
    pb, conf, ap = _import_csv(env, rec, [(FREE_OPEX, "40"), (OWNED_CAPEX, "5000"), (OWNED_OPEX, "9")])
    assert conf.status_code == 422 and ap is None
    assert conf.json()["code"] == "COST_CATEGORY_LINE_OWNED"
    assert conf.json()["fields"] == sorted([OWNED_CAPEX, OWNED_OPEX])      # the valid row is NOT silently applied
    assert _fingerprint(env) == fp and _composite(rec) == cas
    assert _snapshot(rec).get(WORKBOOK.field(FREE_OPEX).snapshot_key) != 40


def test_c1fa1_user_chosen_line_owned_target_is_refused_at_confirm(env):
    """A free row re-targeted by the user to a line-owned field must be refused just like a mapped one."""
    rec = env.create()
    _run(env, rec)
    fp = _fingerprint(env)
    pb, conf, ap = _import_csv(env, rec, [(FREE_OPEX, "40")], targets={FREE_OPEX: OWNED_CAPEX})
    assert conf.status_code in (422, 400), conf.text[:300]
    assert _fingerprint(env) == fp


def test_c1fa1_apply_revalidates_even_if_ticket_predates_the_ownership_change(env, monkeypatch):
    """Final enforcement is inside the exclusive transaction: a stale ownership view upstream cannot slip through."""
    from app.workbook import update_service as us

    rec = env.create()
    _run(env, rec)
    fp = _fingerprint(env)
    # blind the two upstream (confirm/pre-transaction) checks: only the in-transaction guard remains
    real = us.assert_no_line_owned_cost_fields
    calls = {"upstream": 0}

    def blind(project_id, field_ids, *, cur=None, draft_snapshot=None):
        if cur is None:
            calls["upstream"] += 1
            return None
        return real(project_id, field_ids, cur=cur, draft_snapshot=draft_snapshot)

    monkeypatch.setattr(us, "assert_no_line_owned_cost_fields", blind)
    pb, conf, ap = _import_csv(env, rec, [(OWNED_CAPEX, "5000")])
    assert conf.status_code == 200, conf.text[:300]         # upstream was blinded → ticket sealed
    assert calls["upstream"] >= 1
    assert ap.status_code == 422 and ap.json()["code"] == "COST_CATEGORY_LINE_OWNED"
    assert _fingerprint(env) == fp                          # atomic: no receipt, no scalar, no identity change


def test_c1fa1_atomic_writer_refuses_line_owned_without_any_write(env):
    from app.persistence.workspace_repository import v2_atomic_batch_draft_update

    rec = env.create()
    _run(env, rec)
    fp = _fingerprint(env)
    ws = get_workspace_state(OWNER, rec.project_id)
    with pytest.raises(BatchApplyError) as exc:
        WorkbookUpdateService.apply_batch_draft_update(
            ws=ws, updates=[(OWNED_CAPEX, "5000")], content_hash=_composite(rec), workbook_version=WORKBOOK.version,
            expected_scenario_id=None, project_record=rec, actor_user_id=OWNER, reject_line_owned=True)
    assert exc.value.code == "COST_CATEGORY_LINE_OWNED" and exc.value.fields == (OWNED_CAPEX,)
    assert _fingerprint(env) == fp
    assert callable(v2_atomic_batch_draft_update)


def test_c1fa1_stale_and_cross_owner_tickets_are_still_denied(env):
    rec = env.create()
    _run(env, rec)
    code = rec.project_code
    # permitted import → ticket → a different edit lands first → apply must be stale-refused (CAS intact)
    csrf = env.client.get("/v2/model-react/import/context", params={"project": code}).json()["csrf_token"]
    body = f"Assumption,Value,Unit\n{FREE_OPEX},321,kEUR\n"
    pb = env.client.post("/v2/model-react/import/preview", params={"project": code}, headers=HDR,
                         data={"project": code, "csrf_token": csrf, "encoding": "utf-8-sig"},
                         files={"upload": ("x.csv", body.encode(), "text/csv")}).json()
    row = pb["rows"][0]
    conf = env.client.post("/v2/model-react/import/confirm", params={"project": code}, headers=HDR,
                           data={"project": code, "csrf_token": csrf, "preview_ticket": pb["preview_ticket"],
                                 f"keep_{row['id']}": "on", f"field_{row['id']}": row["field_id"]})
    assert conf.status_code == 200, conf.text[:300]
    ticket = conf.json()["approved_ticket"]
    # tampered ticket
    bad = env.client.post("/v2/model-react/import/apply", params={"project": code}, headers=HDR,
                          data={"project": code, "csrf_token": csrf, "approved_ticket": ticket[:-4] + ("AAAA" if ticket[-4:] != "AAAA" else "BBBB")})
    assert bad.status_code in (400, 403, 409, 422) and bad.json().get("ok") is False
    # cross-owner: another user's session cannot apply it
    from fastapi.testclient import TestClient

    from app.auth import COOKIE_NAME, create_session_token
    with TestClient(env.app, raise_server_exceptions=False) as other:
        other.cookies.set(COOKIE_NAME, create_session_token(user_id=OTHER, username="admin"))
        resp = other.post("/v2/model-react/import/apply", params={"project": code}, headers=HDR,
                          data={"project": code, "csrf_token": csrf, "approved_ticket": ticket})
        assert resp.status_code in (400, 401, 403, 404, 409, 422) and resp.status_code != 200
    assert _snapshot(rec).get(WORKBOOK.field(FREE_OPEX).snapshot_key) != 321


def test_c1fa1_permitted_scalar_import_still_applies_and_changes_results_only_after_explicit_run(env):
    rec = env.create()
    base_entry, runs_before = _run(env, rec)
    key = WORKBOOK.field(FREE_OPEX).snapshot_key
    before_val = _snapshot(rec).get(key)
    pb, conf, ap = _import_csv(env, rec, [(FREE_OPEX, "40")])
    assert pb["rows"][0]["status"] != "unsupported_for_apply"
    assert conf.status_code == 200 and ap.status_code == 200 and ap.json().get("ok") is True, ap.text[:300]
    assert float(_snapshot(rec)[key]) == 40.0 and before_val != 40.0
    assert _count(env, "model_import_receipts", rec) == 1                       # durable receipt for a real save
    assert len(get_run_history(OWNER, rec.project_id)) == runs_before            # no hidden Run
    new_entry, runs_after = _run(env, rec)                                       # explicit Run
    assert runs_after == runs_before + 1
    assert _numbers(new_entry) != _numbers(base_entry)                           # the saved value is effective
    assert new_entry.runtime_summary["total_capex_keur"] == pytest.approx(BASELINE_CAPEX_KEUR)


def test_c1fa1_cost_line_edit_is_the_effective_route_and_changes_capex(env):
    from app.persistence.capex_sub_lines import get_active_sub_lines_for_project

    rec = env.create()
    base_entry, _ = _run(env, rec)
    lines = get_active_sub_lines_for_project(rec.project_id)
    line = next(l for l in lines if l.amount_keur > 0)
    cost = env.client.get("/v2/model-react/costlines", params={"sheet": "capex", "project": rec.project_code}).json()
    save = cost["save"]
    form = {"project": rec.project_code, "sub_line_id": line.sub_line_id, "row_version": line.updated_at,
            "workbook_version": str(save["workbook_version"]), "content_hash": save["content_hash"],
            "label": line.label, "amount_keur": str(line.amount_keur + 100.0)}
    resp = post_valid_mutation(env.client, "/v2/capex/line/update", data=form, headers={"HX-Request": "true"},
                               follow_redirects=False)
    assert resp.status_code == 200, resp.text[:300]
    new_entry, _ = _run(env, rec)
    assert new_entry.runtime_summary["total_capex_keur"] == pytest.approx(BASELINE_CAPEX_KEUR + 100.0)


# ═════════════════════════ P1-OPEX-02 — grid Save agrees with single Save / Save-All ═════════════════════════
def _verdicts(resp):
    return {c["field_id"]: c for c in resp.json().get("cells", [])}


@pytest.mark.parametrize("field,value", [(OWNED_CAPEX, "5000"), (OWNED_OPEX, "123")])
def test_p1opex02_grid_validate_and_save_agree_and_refuse_line_owned(env, field, value):
    rec = env.create()
    _run(env, rec)
    tokens = _grid_tokens(env, rec)
    fp = _fingerprint(env)
    v = _grid_validate(env, rec, [{"field_id": field, "value": value}], tokens)
    s = _grid_save(env, rec, [{"field_id": field, "value": value}], tokens)
    assert v.status_code == 200 and v.json()["ok"] is False        # validate is advisory: 200 + per-cell verdicts
    assert s.status_code == 422
    for resp in (v, s):
        cells = _verdicts(resp)
        assert cells[field]["ok"] is False and cells[field]["code"] == "COST_CATEGORY_LINE_OWNED"
        assert "cost lines" in cells[field]["message"].lower()      # actionable text, per cell
    assert s.json()["ok"] is False
    assert _fingerprint(env) == fp                                    # no partial write, identity unchanged


def test_p1opex02_mixed_batch_is_atomic_with_per_cell_attribution(env):
    rec = env.create()
    _run(env, rec)
    tokens = _grid_tokens(env, rec)
    fp, key = _fingerprint(env), WORKBOOK.field(FREE_OPEX).snapshot_key
    cells = [{"field_id": FREE_OPEX, "value": "40"}, {"field_id": OWNED_CAPEX, "value": "5000"}]
    s = _grid_save(env, rec, cells, tokens)
    assert s.status_code == 422
    verdicts = _verdicts(s)
    assert verdicts[OWNED_CAPEX]["code"] == "COST_CATEGORY_LINE_OWNED"
    assert verdicts[FREE_OPEX]["ok"] is True                           # attribution names only the blocked cell
    assert _fingerprint(env) == fp and _snapshot(rec).get(key) != 40  # the valid cell was NOT partially written


def test_p1opex02_single_save_and_grid_save_give_the_same_refusal_class(env):
    rec = env.create()
    _run(env, rec)
    toks = react_grid_and_update_tokens(env.client, rec.project_code)
    data = {"project": rec.project_code, "field_id": OWNED_CAPEX, "value": "5000",
            "content_hash": toks["content_hash"], "workbook_version": toks["workbook_version"],
            "csrf_token": toks["update_csrf"]}
    single = env.client.post("/v2/workbook/update", headers={"HX-Request": "true"}, data=data)
    grid = _grid_save(env, rec, [{"field_id": OWNED_CAPEX, "value": "5000"}], _grid_tokens(env, rec))
    assert "COST_CATEGORY_LINE_OWNED" in single.text and single.status_code == 422
    assert grid.status_code == 422 and _verdicts(grid)[OWNED_CAPEX]["code"] == "COST_CATEGORY_LINE_OWNED"


def test_p1opex02_race_inside_the_transaction_is_typed_and_atomic(env, monkeypatch):
    """Validate passed (ownership unseen), the in-tx writer still refuses: typed 422 listing the cell, no write."""
    import app.v2.grid_router as gr

    rec = env.create()
    _run(env, rec)
    tokens = _grid_tokens(env, rec)
    fp = _fingerprint(env)
    monkeypatch.setattr(gr, "find_line_owned_cost_fields", lambda *a, **k: {})      # validate-time view: not owned
    s = _grid_save(env, rec, [{"field_id": OWNED_CAPEX, "value": "5000"}], tokens)
    assert s.status_code == 422, s.text[:300]
    body = s.json()
    assert body["ok"] is False and "Nothing was saved" in body["message"]
    assert any(c["field_id"] == OWNED_CAPEX and c["code"] == "COST_CATEGORY_LINE_OWNED" for c in body["cells"])
    assert _fingerprint(env) == fp


def test_p1opex02_stale_cas_is_still_refused_before_ownership_matters(env):
    rec = env.create()
    _run(env, rec)
    tokens = dict(_grid_tokens(env, rec))
    tokens["grid_hash"] = "0" * 64
    s = _grid_save(env, rec, [{"field_id": FREE_OPEX, "value": "40"}], tokens)
    assert s.status_code in (409, 422) and s.json()["ok"] is False
    assert _snapshot(rec).get(WORKBOOK.field(FREE_OPEX).snapshot_key) != 40


def test_p1opex02_valid_grid_edit_persists_and_changes_run_only_after_explicit_run(env):
    rec = env.create()
    base_entry, runs_before = _run(env, rec)
    key = WORKBOOK.field(FREE_OPEX).snapshot_key
    s = _grid_save(env, rec, [{"field_id": FREE_OPEX, "value": "40"}])
    assert s.status_code == 200 and s.json()["ok"] is True, s.text[:300]
    assert float(_snapshot(rec)[key]) == 40.0
    assert len(get_run_history(OWNER, rec.project_id)) == runs_before       # saving never Runs
    new_entry, _ = _run(env, rec)
    assert _numbers(new_entry) != _numbers(base_entry)
    assert new_entry.runtime_summary["total_capex_keur"] == pytest.approx(BASELINE_CAPEX_KEUR)


def test_p1opex02_line_free_project_still_accepts_scalar_capex_through_grid(env):
    """Genuinely scalar-owned CAPEX (no active lines) is not over-blocked, and the saved scalar is effective."""
    rec = env.create()
    with sqlite3.connect(env.db_path) as conn:
        conn.execute("DELETE FROM capex_sub_lines WHERE project_id=?", (rec.project_id,))
    assert OWNED_CAPEX not in find_line_owned_cost_fields(rec.project_id, [OWNED_CAPEX])
    key = WORKBOOK.field(OWNED_CAPEX).snapshot_key
    s = _grid_save(env, rec, [{"field_id": OWNED_CAPEX, "value": "5000"}])
    assert s.status_code == 200, s.text[:300]
    assert float(_snapshot(rec)[key]) == 5000.0
    first, _ = _run(env, rec)
    s = _grid_save(env, rec, [{"field_id": OWNED_CAPEX, "value": "6000"}])
    assert s.status_code == 200, s.text[:300]
    second, _ = _run(env, rec)
    # the scalar is the effective authority here: +1000 kEUR on the field is exactly +1000 kEUR of CAPEX
    assert second.runtime_summary["total_capex_keur"] - first.runtime_summary["total_capex_keur"] == pytest.approx(1000.0)


def _poison_epc(env, rec, value="-1"):
    with sqlite3.connect(env.db_path) as conn:
        raw = conn.execute("SELECT draft_snapshot_json FROM workspace_states WHERE project_id=?", (rec.project_id,)).fetchone()[0]
        snap = json.loads(raw)
        snap["capex_epc_contract_keur"] = value
        conn.execute("UPDATE workspace_states SET draft_snapshot_json=? WHERE project_id=?", (json.dumps(snap), rec.project_id))


def test_p1opex02_grid_keeps_the_single_save_recovery_exception_only_for_a_diagnosed_corrupt_value(env):
    """A stored value that is itself diagnosed invalid may be REPAIRED through the grid (single-Save parity, React recovery flow);
    a healthy line-owned value never is, and only the corrupt field is exempt."""
    rec = env.create()
    _poison_epc(env, rec)
    recovery = env.client.get("/v2/model-react/inputs", params={"project": rec.project_code})
    assert recovery.status_code == 409 and recovery.json()["code"] == "WORKING_COPY_RECOVERY_REQUIRED"
    save = recovery.json()["save"]

    def post(cells):
        return env.client.post(save["url"], json={"project": rec.project_code, "csrf_token": save["csrf_token"],
                                                  "content_hash": save["content_hash"], "workbook_version": save["workbook_version"],
                                                  "scenario_id": save["scenario_id"], "cells": cells})

    other = post([{"field_id": OWNED_CAPEX, "value": "5000"}])                 # healthy line-owned field in a corrupt draft: no bypass
    assert other.status_code == 422 and _verdicts(other)[OWNED_CAPEX]["code"] == "COST_CATEGORY_LINE_OWNED"
    mixed = post([{"field_id": "capex.C.epc_contract", "value": "10"}, {"field_id": OWNED_CAPEX, "value": "5000"}])
    assert mixed.status_code == 422                                              # all-or-none: the repair is not applied either
    assert _snapshot(rec)["capex_epc_contract_keur"] == "-1"
    repaired = post([{"field_id": "capex.C.epc_contract", "value": "10"}])
    assert repaired.status_code == 200 and float(_snapshot(rec)["capex_epc_contract_keur"]) == 10.0


def test_c1fa1_import_apply_has_no_recovery_exception_but_the_grid_flag_does(env):
    """Import policy is 'refuse': even against a diagnosed-corrupt stored value the batch writer refuses unless the caller (grid) opts in."""
    rec = env.create()
    _poison_epc(env, rec)
    ws = get_workspace_state(OWNER, rec.project_id)
    kw = dict(ws=ws, updates=[("capex.C.epc_contract", "10")], content_hash=_composite(rec), workbook_version=WORKBOOK.version,
              expected_scenario_id=None, project_record=rec, actor_user_id=OWNER, reject_line_owned=True)
    fp = _fingerprint(env)
    with pytest.raises(BatchApplyError) as exc:
        WorkbookUpdateService.apply_batch_draft_update(**kw)
    assert exc.value.code == "COST_CATEGORY_LINE_OWNED"
    assert _fingerprint(env) == fp
    WorkbookUpdateService.apply_batch_draft_update(**kw, legacy_repair_exempt=True)
    assert float(_snapshot(rec)["capex_epc_contract_keur"]) == 10.0


def test_assert_helper_is_a_noop_for_non_cost_and_unowned_fields(env):
    from app.workbook.update_service import assert_no_line_owned_cost_fields

    rec = env.create()
    assert_no_line_owned_cost_fields(rec.project_id, [FREE_OPEX, "project_setup.identity.project_name"])
    with pytest.raises(BatchApplyError) as exc:
        assert_no_line_owned_cost_fields(rec.project_id, [OWNED_OPEX, OWNED_CAPEX, FREE_OPEX])
    assert exc.value.fields == tuple(sorted([OWNED_CAPEX, OWNED_OPEX]))


# ═════════════════════════ C1-Q-10 — malformed requests: truthful bounded 4xx ═════════════════════════
@pytest.fixture
def web(tmp_path, monkeypatch):
    import re

    from starlette.testclient import TestClient

    monkeypatch.setenv("FINCO_DB_PATH", str(tmp_path / "q10.db"))
    monkeypatch.setenv("FINCO_APP_MODE", "development")
    monkeypatch.setenv("FINCO_RATE_LIMIT_DB_PATH", str(tmp_path / "rl.sqlite"))
    from app.persistence import db
    monkeypatch.setattr(db, "DB_PATH", str(tmp_path / "q10.db"))
    import main_web
    with TestClient(main_web.app, base_url="https://probe.local", raise_server_exceptions=False) as c:
        tok = re.search(r'name="csrf_token" value="([^"]+)"', c.get("/login").text).group(1)
        c.post("/login", data={"username": "admin", "password": "FINCO Model2026!", "csrf_token": tok},
               follow_redirects=False)
        yield c


BAD_QS = {"project": "zz-nonexistent", "scenario_id": "-1", "page": "abc", "run_id": "x"}


def _bounded(resp, *, forbidden=("Traceback", "KeyError", "zz-nonexistent", ".py", "sqlite")):
    assert len(resp.content) < 2000
    for token in forbidden:
        assert token not in resp.text, token


def test_c1q10_unknown_project_institutional_export_is_404_not_500(web):
    r = web.get("/exports/institutional-workbook.xlsx", params=BAD_QS, follow_redirects=False)
    assert r.status_code == 404 and not r.headers.get("content-type", "").startswith("application/vnd")
    _bounded(r)


def test_c1q10_report_export_without_project_is_422_not_500(web):
    r = web.get("/scenarios/report/export", follow_redirects=False)
    assert r.status_code == 422
    assert r.json()["state"] == "REPORT_PROJECT_REQUIRED" and "no-store" in r.headers.get("cache-control", "")
    _bounded(r)


def test_c1q10_report_export_unknown_project_is_4xx_not_500(web):
    r = web.get("/scenarios/report/export", params=BAD_QS, follow_redirects=False)
    assert r.status_code in (404, 422, 403, 409)
    assert r.json()["state"] and "no-store" in r.headers.get("cache-control", "")
    _bounded(r)


def test_c1q10_invalid_requests_persist_nothing(web, tmp_path):
    before = _db_fingerprint(tmp_path / "q10.db")
    for url, qs in (("/exports/institutional-workbook.xlsx", BAD_QS), ("/scenarios/report/export", {}),
                    ("/scenarios/report/export", BAD_QS)):
        assert web.get(url, params=qs, follow_redirects=False).status_code < 500
    assert _db_fingerprint(tmp_path / "q10.db") == before


def _db_fingerprint(path) -> str:
    h = hashlib.sha256()
    with sqlite3.connect(str(path)) as conn:
        for (t,) in conn.execute("SELECT name FROM sqlite_master WHERE type='table' ORDER BY name").fetchall():
            if t.startswith(("sqlite_", "rate_limit", "auth_session", "login_attempt")):
                continue
            h.update(t.encode())
            for row in sorted(repr(r) for r in conn.execute(f"SELECT * FROM {t}")):
                h.update(row.encode())
    return h.hexdigest()


def test_c1q10_valid_requests_still_work(web):
    ok = web.get("/exports/institutional-workbook.xlsx", params={"project": "generic_solar_reference"},
                 follow_redirects=False)
    assert ok.status_code == 200 and ok.content[:2] == b"PK"            # real xlsx container
    assert "spreadsheetml" in ok.headers.get("content-type", "")


def test_c1q10_genuine_server_faults_are_not_masked(web, monkeypatch):
    """The fix is typed, not a catch-all: an unexpected internal fault still answers 500 (and leaks nothing)."""
    import main_web

    def boom(*a, **k):
        raise RuntimeError("genuine internal fault /srv/secret.py")

    monkeypatch.setattr(main_web, "_resolve_report_project", boom)
    r = web.get("/scenarios/report/export", params={"project": "generic_solar_reference"}, follow_redirects=False)
    assert r.status_code == 500
    assert "genuine internal fault" not in r.text and "secret.py" not in r.text


def test_c1q10_export_guard_only_answers_not_found_when_there_is_no_project_record(tmp_path, monkeypatch):
    from app.persistence import db
    from app.services.export_service import build_institutional_workbook_export

    monkeypatch.setattr(db, "DB_PATH", str(tmp_path / "q10b.db"))
    db.init_db()
    missing = build_institutional_workbook_export("zz-nonexistent", project_record=None, user_id="nobody")
    assert missing.status_code == 404 and "zz-nonexistent" not in (missing.error_content or "")
    known = build_institutional_workbook_export("Generic_Solar_Reference ", project_record=None, user_id="nobody")
    assert known.status_code != 404                      # the factory key is normalised exactly like the workbook builder
