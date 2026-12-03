"""FINCO57 — canonical HTTP contract for the Solar/Wind annual merchant & CO2 schedule editor.

GET/POST /v2/model-react/revenue/curves -> POST /v2/workbook/run -> persisted Run evidence.
Synthetic values only.
"""
from __future__ import annotations

import json
import uuid
from types import SimpleNamespace

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from app.auth import COOKIE_NAME, create_session_token
from app.persistence import db
from app.persistence.run_history_repository import get_run_history
from app.persistence.workspace_repository import get_workspace_state
from app.services.reference_seed_service import create_reference_seeded_project
from app.v2.react_workspace_router import router as react_workspace_router
from app.v2.router import router as v2_router
from app.workbook.financing_csrf import issue_token
from tests.model_react_test_helpers import react_workbook_tokens

URL = "/v2/model-react/revenue/curves"
USER = "test-finco57-user"


@pytest.fixture()
def env(tmp_path):
    db.DB_PATH = str(tmp_path / "finco57.db")
    db.init_db()
    app = FastAPI()
    app.include_router(v2_router, prefix="/v2")
    app.include_router(react_workspace_router, prefix="/v2")
    with TestClient(app) as client:
        client.cookies.set(COOKIE_NAME, create_session_token(user_id=USER, username="admin"))
        yield client


def _project(kind: str = "solar"):
    return create_reference_seeded_project(
        user_id=USER, requested_name=f"F57 {kind} {uuid.uuid4().hex[:6]}",
        template_source=f"generic_{kind}_reference", capacity_mw=16,
    )


def _get(client, code):
    r = client.get(URL, params={"project": code})
    assert r.status_code == 200, r.text[:400]
    return r.json()


def _points(years, fn):
    return [{"year": y, "price_eur_mwh": fn(y)} for y in years]


def _post(client, code, body_extra, *, payload=None):
    g = _get(client, code)
    body = {
        "project": code,
        "csrf_token": g["save"]["csrf_token"],
        "content_hash": g["save"]["content_hash"],
        "workbook_version": g["save"]["workbook_version"],
        "base_token": g["save"]["base_token"],
        **body_extra,
    }
    if payload is not None:
        body = payload(body)
    return client.post(URL, json=body), g


def _run(client, code):
    tokens = react_workbook_tokens(client, code)
    req = SimpleNamespace(cookies=client.cookies, state=SimpleNamespace())
    r = client.post(
        "/v2/workbook/run",
        headers={"Accept": "application/json"},
        data={"project": code, **tokens,
              "csrf_token": issue_token(req, code, purpose="workbook-run-v1"),
              "run_intent_id": str(uuid.uuid4())},
        follow_redirects=False,
    )
    return r.status_code, r.json()


def _history_entry(rec, history_id):
    hist = get_run_history(USER, rec.project_id)
    entry = next(x for x in hist if x.history_id == history_id).to_dict()
    for k, v in list(entry.items()):
        if isinstance(v, str) and v[:1] in "[{":
            try:
                entry[k] = json.loads(v)
            except Exception:
                pass
    return entry


def _find_breakdown(obj):
    if isinstance(obj, dict):
        if obj.get("schema") == "finco-revenue-breakdown-v1":
            return obj
        for v in obj.values():
            hit = _find_breakdown(v)
            if hit is not None:
                return hit
    elif isinstance(obj, list):
        for v in obj:
            hit = _find_breakdown(v)
            if hit is not None:
                return hit
    return None


@pytest.mark.parametrize("kind", ["solar", "wind"])
def test_projection_reports_server_authoritative_years_and_phases(env, kind):
    rec = _project(kind)
    g = _get(env, rec.project_code)
    c = g["curves"]
    assert c["applicable"] is True and g["save"]["url"] == URL
    rows = c["rows"]
    assert rows and [r["year"] for r in rows] == sorted(r["year"] for r in rows)
    phases = {r["phase"] for r in rows}
    assert phases <= {"pre_ppa", "ppa_only", "ppa_and_residual_merchant", "post_ppa_merchant"}
    assert "post_ppa_merchant" in phases
    assert c["co2"]["mode"] in ("scalar", "annual_schedule")


def test_save_is_not_run_and_full_cycle_reconciles(env):
    rec = _project("solar")
    g = _get(env, rec.project_code)
    rows = g["curves"]["rows"]
    req_years = [r["year"] for r in rows if r.get("merchant_required")]
    all_years = [r["year"] for r in rows]
    st0, b0 = _run(env, rec.project_code)
    assert st0 == 200 and b0["outcome"] == "COMMITTED"
    prior = _history_entry(rec, b0["history_id"])
    n_hist = len(get_run_history(USER, rec.project_id))

    r, _ = _post(env, rec.project_code, {"target": "merchant", "action": "save",
                                         "points": _points(req_years, lambda y: 30.0 + (y - req_years[0]))})
    assert r.status_code == 200, r.text[:400]
    r, _ = _post(env, rec.project_code, {"target": "co2", "action": "save", "co2_enabled": True,
                                         "co2_mode": "annual_schedule",
                                         "points": _points(all_years, lambda y: 0.0 if y == all_years[0] else 2.5)})
    assert r.status_code == 200, r.text[:400]
    assert len(get_run_history(USER, rec.project_id)) == n_hist  # Save != Run
    ws = get_workspace_state(USER, rec.project_id)
    assert ws.draft_snapshot["rev_co2_enabled"] in ("true", True)
    assert json.loads(ws.draft_snapshot["rev_co2_price_curve_json"])[0]["price_eur_mwh"] == 0.0

    st1, b1 = _run(env, rec.project_code)
    assert st1 == 200 and b1["outcome"] == "COMMITTED", b1
    entry = _history_entry(rec, b1["history_id"])
    rb = _find_breakdown(entry)
    assert rb is not None, "Run must persist finco-revenue-breakdown-v1"
    assert rb["merchant_mode"] == "calendar_year_schedule" and rb["co2_mode"] == "annual_schedule"
    t = rb["totals"]
    assert t["co2_certificate_revenue_keur"] > 0
    assert t["net_revenue_keur"] == pytest.approx(
        t["ppa_revenue_keur"] + t["gross_merchant_revenue_keur"] + t["co2_certificate_revenue_keur"] - t["balancing_cost_keur"], abs=1e-6)
    for p in rb["periods"]:
        if p["is_operation"]:
            assert p["co2_certificate_revenue_keur"] == pytest.approx(p["generation_mwh"] * p["co2_eur_mwh"] / 1000, abs=1e-6)

    # Clear CO2 and save a different merchant curve: historical Run is immutable
    r, _ = _post(env, rec.project_code, {"target": "co2", "action": "clear"})
    assert r.status_code == 200, r.text[:400]
    again = _history_entry(rec, b1["history_id"])
    assert _find_breakdown(again) == rb
    assert _history_entry(rec, b0["history_id"]) == prior

    st2, b2 = _run(env, rec.project_code)
    assert st2 == 200 and b2["outcome"] == "COMMITTED"
    rb2 = _find_breakdown(_history_entry(rec, b2["history_id"]))
    assert rb2["co2_enabled"] is False and rb2["totals"]["co2_certificate_revenue_keur"] == 0.0


@pytest.mark.parametrize(
    "extra, status, code",
    [
        ({"target": "merchant", "action": "save", "points": [{"year": 2040, "price_eur_mwh": True}]}, 422, None),
        ({"target": "merchant", "action": "save", "points": "nope"}, 422, "MERCHANT_POINTS_INVALID"),
        ({"target": "co2", "action": "save", "co2_enabled": "yes", "co2_mode": "scalar", "co2_scalar_eur_mwh": 1}, 422, "CO2_ENABLED_INVALID"),
        ({"target": "co2", "action": "save", "co2_enabled": True, "co2_mode": "scalar", "co2_scalar_eur_mwh": -1}, 422, None),
        ({"target": "co2", "action": "save", "co2_enabled": True, "co2_mode": "weird"}, 422, "CO2_MODE_INVALID"),
        ({"target": "bogus", "action": "save"}, 422, "INVALID_TARGET"),
        ({"target": "merchant", "action": "inherit"}, 422, "BASE_CANNOT_INHERIT"),
    ],
)
def test_invalid_payloads_rejected_atomically(env, extra, status, code):
    rec = _project("wind")
    before = dict(get_workspace_state(USER, rec.project_id).draft_snapshot)
    r, _ = _post(env, rec.project_code, extra)
    assert r.status_code == status, r.text[:300]
    if code:
        assert r.json()["code"] == code
    assert dict(get_workspace_state(USER, rec.project_id).draft_snapshot) == before


def test_incomplete_early_and_trailing_coverage_fail_closed(env):
    rec = _project("solar")
    g = _get(env, rec.project_code)
    req = [r["year"] for r in g["curves"]["rows"] if r.get("merchant_required")]
    for pts in (req[1:], req[:-1]):
        r, _ = _post(env, rec.project_code, {"target": "merchant", "action": "save", "points": _points(pts, lambda y: 50.0)})
        assert r.status_code == 422 and r.json()["code"] == "MERCHANT_CURVE_INCOMPLETE_COVERAGE", r.text[:300]
    all_years = [r["year"] for r in g["curves"]["rows"]]
    r, _ = _post(env, rec.project_code, {"target": "co2", "action": "save", "co2_enabled": True,
                                         "co2_mode": "annual_schedule", "points": _points(all_years[:-1], lambda y: 1.0)})
    assert r.status_code == 422 and r.json()["code"] == "CO2_SCHEDULE_INCOMPLETE_COVERAGE"


def test_csrf_cas_version_token_and_size_guards(env):
    rec = _project("solar")
    ok = {"target": "co2", "action": "save", "co2_enabled": True, "co2_mode": "scalar", "co2_scalar_eur_mwh": 0}
    r, _ = _post(env, rec.project_code, ok, payload=lambda b: {**b, "csrf_token": "bad"})
    assert r.status_code == 403
    r, _ = _post(env, rec.project_code, ok, payload=lambda b: {**b, "content_hash": "stale"})
    assert r.status_code == 409 and r.json()["code"] == "STALE_CONTENT_HASH"
    r, _ = _post(env, rec.project_code, ok, payload=lambda b: {**b, "workbook_version": "0"})
    assert r.status_code == 409 and r.json()["code"] == "WORKBOOK_VERSION_MISMATCH"
    r, _ = _post(env, rec.project_code, ok, payload=lambda b: {**b, "base_token": "stale"})
    assert r.status_code == 409 and r.json()["code"] == "CURVES_BASE_TOKEN_STALE"
    r = env.post(URL, content=b"{" + b" " * 70_000 + b"}", headers={"Content-Type": "application/json"})
    assert r.status_code == 413
    # Valid explicit zero scalar saves
    r, _ = _post(env, rec.project_code, ok)
    assert r.status_code == 200, r.text[:300]
    assert get_workspace_state(USER, rec.project_id).draft_snapshot["rev_co2_price_eur_mwh"] in ("0.0", 0.0)


def test_other_user_cannot_read_or_write(env):
    rec = _project("wind")
    g = _get(env, rec.project_code)
    env.cookies.set(COOKIE_NAME, create_session_token(user_id="intruder", username="intruder"))
    assert env.get(URL, params={"project": rec.project_code}).status_code in (403, 404)
    r = env.post(URL, json={"project": rec.project_code, "csrf_token": g["save"]["csrf_token"],
                            "content_hash": g["save"]["content_hash"], "workbook_version": g["save"]["workbook_version"],
                            "target": "co2", "action": "clear"})
    assert r.status_code in (403, 404)


def test_protected_reference_and_non_sw_vertical_refused(env):
    from app.persistence.projects_repository import get_reference_by_template_source
    from app.services.project_library_service import ensure_reference_models

    ensure_reference_models()
    ref = get_reference_by_template_source("generic_solar_reference")
    assert ref is not None
    g = _get(env, ref.project_code)
    assert g["curves"]["protected_reference"] is True
    r, _ = _post(env, ref.project_code, {"target": "co2", "action": "clear"})
    assert r.status_code == 409 and r.json()["code"] == "PROTECTED_REFERENCE"

    dc = create_reference_seeded_project(
        user_id=USER,
        requested_name=f"F57 DC {uuid.uuid4().hex[:6]}",
        template_source="generic_data_center_reference",
        capacity_mw=16,
    )
    g_dc = _get(env, dc.project_code)
    assert g_dc["curves"]["applicable"] is False
    r_dc, _ = _post(env, dc.project_code, {"target": "co2", "action": "clear"})
    assert r_dc.status_code == 422 and r_dc.json()["code"] == "UNSUPPORTED_VERTICAL"


def test_scenario_override_compare_inherit_and_readonly_stress(env):
    from app.auth import generate_csrf_token
    from app.persistence.run_history_repository import get_run_history
    from app.persistence.scenarios_repository import list_scenarios
    from tests.model_mutation_csrf import post_valid_mutation

    rec = _project("solar")
    g = _get(env, rec.project_code)
    rows = g["curves"]["rows"]
    req = [r["year"] for r in rows if r.get("merchant_required")]
    allyrs = [r["year"] for r in rows]

    # Save Base curve & CO2 scalar, run Base
    assert _post(env, rec.project_code, {"target": "merchant", "action": "save",
                                          "points": _points(req, lambda y: 40.0)})[0].status_code == 200
    assert _post(env, rec.project_code, {"target": "co2", "action": "save", "co2_enabled": True,
                                          "co2_mode": "scalar", "co2_scalar_eur_mwh": 1.0})[0].status_code == 200
    st0, b0 = _run(env, rec.project_code)
    assert st0 == 200 and b0["outcome"] == "COMMITTED"
    base_rb = _find_breakdown(_history_entry(rec, b0["history_id"]))

    # Read-only sensitivity on Base with saved curves never mutates draft or Run history
    hist_before = len(get_run_history(USER, rec.project_id))
    draft_before = dict(get_workspace_state(USER, rec.project_id).draft_snapshot)
    s_resp = env.post(
        "/v2/workbook/scenarios/sensitivity/run",
        data={"project": rec.project_code, "driver": "tariff"},
    )
    assert s_resp.status_code == 200, s_resp.text[:300]
    assert len(get_run_history(USER, rec.project_id)) == hist_before
    assert dict(get_workspace_state(USER, rec.project_id).draft_snapshot) == draft_before

    # Create & select alt scenario; override merchant + CO2 annual schedule
    cr = post_valid_mutation(env, "/v2/workbook/scenarios/create",
                             data={"project": rec.project_code, "scenario_name": "Upside Curves"})
    assert cr.status_code == 200
    sc = next(s for s in list_scenarios(USER, rec.project_id) if not s.is_base_case)
    assert _post(env, rec.project_code, {"target": "merchant", "action": "save", "scenario_id": sc.scenario_id,
                                          "points": _points(req, lambda y: 80.0)})[0].status_code == 200
    assert _post(env, rec.project_code, {"target": "co2", "action": "save", "scenario_id": sc.scenario_id,
                                          "co2_enabled": True, "co2_mode": "annual_schedule",
                                          "points": _points(allyrs, lambda y: 4.5)})[0].status_code == 200
    # Base draft snapshot unchanged
    assert dict(get_workspace_state(USER, rec.project_id).draft_snapshot) == draft_before

    # Scenario compare sees effective overrides
    cmp_r = env.get("/v2/model-react/scenario-compare",
                    params={"project": rec.project_code, "scenario_id": sc.scenario_id})
    assert cmp_r.status_code == 200, cmp_r.text[:300]
    diff_keys = {d["field_id"] for d in cmp_r.json()["differences"]}
    assert "rev_merchant_price_curve_json" in diff_keys
    assert "rev_co2_price_curve_json" in diff_keys

    # Run alt scenario -> higher merchant + higher CO2
    st1, b1 = _run(env, rec.project_code)
    assert st1 == 200 and b1["outcome"] == "COMMITTED"
    alt_rb = _find_breakdown(_history_entry(rec, b1["history_id"]))
    assert alt_rb["totals"]["gross_merchant_revenue_keur"] > base_rb["totals"]["gross_merchant_revenue_keur"]
    assert alt_rb["totals"]["co2_certificate_revenue_keur"] > base_rb["totals"]["co2_certificate_revenue_keur"]

    # Inherit from Base restores Base merchant curve
    inh_r, _ = _post(env, rec.project_code, {"target": "merchant", "action": "inherit", "scenario_id": sc.scenario_id})
    assert inh_r.status_code == 200 and inh_r.json()["curves"]["scope"]["merchant_overridden"] is False


def test_multistream_active_blocks_merchant_curve_mutation(env):
    from app.auth import generate_csrf_token
    from app.persistence.workspace_repository import get_workspace_state
    from app.workbook.service import WorkbookService
    from tests.model_react_test_helpers import react_revenue_save_contract
    from tests.test_wf07_revenue_multistream import contracts

    rec = _project("solar")
    ws = get_workspace_state(USER, rec.project_id)
    pi = WorkbookService.build_draft_input_set_from_workspace(ws).to_projectinputs()
    payload = contracts(pi, "solar", price=85, merchant_price=70)
    contract = react_revenue_save_contract(env, rec.project_code)
    r_ms = env.post(
        "/v2/workbook/revenue/contracts",
        headers={"HX-Request": "true"},
        data={"project": rec.project_code, "csrf_token": generate_csrf_token(),
              "content_hash": contract["content_hash"], "workbook_version": contract["workbook_version"],
              "contracts": json.dumps(payload)},
    )
    assert r_ms.status_code == 200, r_ms.text[:300]
    g = _get(env, rec.project_code)
    assert g["curves"]["multistream_active"] is True
    req = [r["year"] for r in g["curves"]["rows"] if r.get("merchant_required")]
    r_blk, _ = _post(env, rec.project_code, {"target": "merchant", "action": "save",
                                              "points": _points(req, lambda y: 55.0)})
    assert r_blk.status_code == 422 and r_blk.json()["code"] == "REVENUE_V2_PRICING_AUTHORITY"


def test_process_execution_mode_persists_breakdown(env, monkeypatch):
    monkeypatch.setenv("FINCO_MODEL_EXECUTION_MODE", "process")
    rec = _project("wind")
    g = _get(env, rec.project_code)
    rows = g["curves"]["rows"]
    req = [r["year"] for r in rows if r.get("merchant_required")]
    allyrs = [r["year"] for r in rows]
    assert _post(env, rec.project_code, {"target": "merchant", "action": "save",
                                          "points": _points(req, lambda y: 52.0)})[0].status_code == 200
    assert _post(env, rec.project_code, {"target": "co2", "action": "save", "co2_enabled": True,
                                          "co2_mode": "annual_schedule", "points": _points(allyrs, lambda y: 2.0)})[0].status_code == 200
    st, body = _run(env, rec.project_code)
    assert st == 200 and body["outcome"] == "COMMITTED", body
    rb = _find_breakdown(_history_entry(rec, body["history_id"]))
    assert rb is not None and rb["co2_mode"] == "annual_schedule" and rb["totals"]["co2_certificate_revenue_keur"] > 0


def test_base_token_mandatory_race_streaming_limit_and_duplicate_json_keys(env):
    rec = _project("solar")
    g = _get(env, rec.project_code)
    save = g["save"]
    ok_scalar = {"target": "co2", "action": "save", "co2_enabled": True, "co2_mode": "scalar", "co2_scalar_eur_mwh": 2.5}

    # 1) Missing, empty, whitespace, wrong-scenario/malformed base_token all fail closed before mutation
    draft_before = dict(get_workspace_state(USER, rec.project_id).draft_snapshot)
    for bad_tok in (None, "", "   ", "wrong-token"):
        body = {
            "project": rec.project_code,
            "csrf_token": save["csrf_token"],
            "content_hash": save["content_hash"],
            "workbook_version": save["workbook_version"],
            **ok_scalar,
        }
        if bad_tok is not None:
            body["base_token"] = bad_tok
        r_bad = env.post(URL, json=body)
        assert r_bad.status_code == 409, (bad_tok, r_bad.status_code, r_bad.text[:300])
        assert r_bad.json()["code"] in ("CURVES_BASE_TOKEN_REQUIRED", "CURVES_BASE_TOKEN_STALE")
        assert dict(get_workspace_state(USER, rec.project_id).draft_snapshot) == draft_before

    # 2) Same composite CAS? Negative control: even if a base curve changed elsewhere, stale base_token refuses
    from app.persistence.scenarios_repository import list_scenarios
    from app.workbook.revenue_curves import curves_document_token, stored_curves_scope_and_state
    from tests.model_mutation_csrf import post_valid_mutation

    # Concurrent race: two GET callers obtain identical tokens; 1st wins, 2nd fails 409 with zero overwrite
    r_win = env.post(URL, json={
        "project": rec.project_code,
        "csrf_token": save["csrf_token"],
        "content_hash": save["content_hash"],
        "workbook_version": save["workbook_version"],
        "base_token": save["base_token"],
        **ok_scalar,
    })
    assert r_win.status_code == 200, r_win.text[:300]
    r_lose = env.post(URL, json={
        "project": rec.project_code,
        "csrf_token": save["csrf_token"],
        "content_hash": save["content_hash"],
        "workbook_version": save["workbook_version"],
        "base_token": save["base_token"],
        "target": "co2", "action": "save", "co2_enabled": True, "co2_mode": "scalar", "co2_scalar_eur_mwh": 9.9,
    })
    assert r_lose.status_code == 409
    assert float(get_workspace_state(USER, rec.project_id).draft_snapshot["rev_co2_price_eur_mwh"]) == 2.5

    # Even with fresh composite content_hash, passing stale base_token fails closed
    g_fresh = _get(env, rec.project_code)
    r_stale_doc = env.post(URL, json={
        "project": rec.project_code,
        "csrf_token": g_fresh["save"]["csrf_token"],
        "content_hash": g_fresh["save"]["content_hash"],
        "workbook_version": g_fresh["save"]["workbook_version"],
        "base_token": save["base_token"],
        "target": "co2", "action": "save", "co2_enabled": True, "co2_mode": "scalar", "co2_scalar_eur_mwh": 7.7,
    })
    assert r_stale_doc.status_code == 409 and r_stale_doc.json()["code"] == "CURVES_BASE_TOKEN_STALE"

    # 3) Duplicate JSON keys rejected cleanly (400 DUPLICATE_JSON_KEY)
    dup_raw = (
        f'{{"project":"{rec.project_code}","csrf_token":"{g_fresh["save"]["csrf_token"]}",'
        f'"content_hash":"{g_fresh["save"]["content_hash"]}","workbook_version":"{g_fresh["save"]["workbook_version"]}",'
        f'"base_token":"{g_fresh["save"]["base_token"]}","target":"co2","target":"co2","action":"clear"}}'
    ).encode("utf-8")
    r_dup = env.post(URL, content=dup_raw, headers={"Content-Type": "application/json"})
    assert r_dup.status_code == 400 and r_dup.json()["code"] == "DUPLICATE_JSON_KEY"

    # 4) Streaming body > MAX_CURVE_BYTES rejected with 413 without Content-Length header
    def _chunk_stream():
        for _ in range(10):
            yield b" " * 8000

    r_stream = env.post(URL, content=_chunk_stream(), headers={"Content-Type": "application/json"})
    assert r_stream.status_code == 413

    # 5) Non-base CO2 clear after Base scalar sets co2_scalar_eur_mwh == 0.0 (no 1.5 legacy fallback leak)
    cr = post_valid_mutation(env, "/v2/workbook/scenarios/create",
                             data={"project": rec.project_code, "scenario_name": "Clear CO2 Test"})
    assert cr.status_code == 200
    sc = next(s for s in list_scenarios(USER, rec.project_id) if not s.is_base_case)
    g_sc = _get(env, rec.project_code)
    assert g_sc["curves"]["scope"]["scenario_id"] == sc.scenario_id
    r_clr = env.post(URL, json={
        "project": rec.project_code,
        "csrf_token": g_sc["save"]["csrf_token"],
        "content_hash": g_sc["save"]["content_hash"],
        "workbook_version": g_sc["save"]["workbook_version"],
        "scenario_id": sc.scenario_id,
        "base_token": g_sc["save"]["base_token"],
        "target": "co2",
        "action": "clear",
    })
    assert r_clr.status_code == 200, r_clr.text[:300]
    co2_after = r_clr.json()["curves"]["co2"]
    assert co2_after["enabled"] is False and co2_after["scalar_eur_mwh"] == 0.0
    st_clr, b_clr = _run(env, rec.project_code)
    assert st_clr == 200 and b_clr["outcome"] == "COMMITTED"
    clr_entry = _history_entry(rec, b_clr["history_id"])
    clr_rb = _find_breakdown(clr_entry)
    assert clr_rb is not None
    assert clr_rb["co2_enabled"] is False
    assert clr_rb["totals"]["co2_certificate_revenue_keur"] == 0.0
    sc_after = next(s for s in list_scenarios(USER, rec.project_id) if s.scenario_id == sc.scenario_id)
    assert sc_after.overrides.get("rev_co2_price_eur_mwh") == "0.0"


def test_horizon_extension_after_saved_co2_curve_does_not_wedge_get_or_post(env):
    from app.persistence import db

    rec = _project("solar")
    g0 = _get(env, rec.project_code)
    years0 = [r["year"] for r in g0["curves"]["rows"]]
    r_save, _ = _post(env, rec.project_code, {
        "target": "co2", "action": "save",
        "co2_enabled": True, "co2_mode": "annual_schedule",
        "points": _points(years0, lambda y: 3.0),
    })
    assert r_save.status_code == 200, r_save.text[:300]

    # Extend horizon_years in stored draft snapshot so existing CO2 curve is short of end year
    ws = get_workspace_state(USER, rec.project_id)
    snap = dict(ws.draft_snapshot)
    h0 = int(float(snap["horizon_years"]))
    snap["horizon_years"] = str(h0 + 2)
    with db.get_cursor() as cur:
        cur.execute("UPDATE workspace_states SET draft_snapshot_json=? WHERE project_id=?", (json.dumps(snap), rec.project_id))

    # GET must still succeed (200) and surface the two newly extended operating calendar years
    g1 = _get(env, rec.project_code)
    years1 = [r["year"] for r in g1["curves"]["rows"]]
    assert years1 == years0 + [years0[-1] + 1, years0[-1] + 2]

    # POST must be able to save the newly extended complete CO2 annual schedule
    r_ext, _ = _post(env, rec.project_code, {
        "target": "co2", "action": "save",
        "co2_enabled": True, "co2_mode": "annual_schedule",
        "points": _points(years1, lambda y: 2.5),
    })
    assert r_ext.status_code == 200, r_ext.text[:300]

    # Extend horizon_years again and verify POST action="clear" also succeeds cleanly
    ws2 = get_workspace_state(USER, rec.project_id)
    snap2 = dict(ws2.draft_snapshot)
    snap2["horizon_years"] = str(h0 + 3)
    with db.get_cursor() as cur:
        cur.execute("UPDATE workspace_states SET draft_snapshot_json=? WHERE project_id=?", (json.dumps(snap2), rec.project_id))

    g2 = _get(env, rec.project_code)
    assert [r["year"] for r in g2["curves"]["rows"]] == years1 + [years1[-1] + 1]
    r_clr, _ = _post(env, rec.project_code, {"target": "co2", "action": "clear"})
    assert r_clr.status_code == 200, r_clr.text[:300]
    assert r_clr.json()["curves"]["co2"]["enabled"] is False
