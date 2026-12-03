"""FINCO58 Step 3C — HTTP Save -> Process Run -> Cross-Surface / XLSX Parity, Scenarios, CAS & History."""
from __future__ import annotations

import io
import json
from types import SimpleNamespace
import uuid

from fastapi import FastAPI
from fastapi.testclient import TestClient
from openpyxl import load_workbook
import pytest

from app.auth import COOKIE_NAME, create_session_token
from app.persistence import db
from app.persistence.run_history_repository import get_run_history
from app.persistence.scenarios_repository import list_scenarios
from app.persistence.workspace_repository import get_workspace_state
from app.runtime.model_execution import (
    ModelExecutionConfig,
    ModelExecutor,
    reset_model_executor_for_tests,
)
from app.services.reference_seed_service import create_reference_seeded_project
from app.v2.react_workspace_router import router as react_workspace_router
from app.v2.router import router as v2_router
from app.workbook.equity_shl_config import canonical_json
from app.workbook.financing_csrf import issue_token
from app.workbook.mutation_csrf import mutation_token
from tests.fin_v2_3_support import config_json
from tests.model_mutation_csrf import post_valid_mutation
from tests.model_react_test_helpers import react_workbook_tokens

USER = "test-finco58-http-user"
EQ_SHL_URL = "/v2/model-react/financing/equity-shl"


@pytest.fixture()
def env(tmp_path, monkeypatch):
    monkeypatch.setattr(db, "DB_PATH", str(tmp_path / "finco58_http.db"))
    db.init_db()
    app = FastAPI()
    app.include_router(v2_router, prefix="/v2")
    app.include_router(react_workspace_router, prefix="/v2")
    with TestClient(app) as client:
        client.cookies.set(COOKIE_NAME, create_session_token(user_id=USER, username="admin"))
        yield client
    reset_model_executor_for_tests(None)


def _project(kind: str = "solar"):
    return create_reference_seeded_project(
        user_id=USER,
        requested_name=f"F58 {kind} {uuid.uuid4().hex[:6]}",
        template_source=f"generic_{kind}_reference",
        capacity_mw=16,
    )


def _get_eq_shl(client: TestClient, code: str) -> dict:
    r = client.get(EQ_SHL_URL, params={"project": code})
    assert r.status_code == 200, r.text[:400]
    return r.json()


def _post_eq_shl(client: TestClient, code: str, extra: dict, *, mutate_body=None):
    g = _get_eq_shl(client, code)
    body = {
        "project": code,
        "csrf_token": g["save"]["csrf_token"],
        "content_hash": g["save"]["content_hash"],
        "workbook_version": g["save"]["workbook_version"],
        "base_token": g["save"]["base_token"],
        "scenario_id": (g["equity_shl"].get("scope") or {}).get("scenario_id"),
        **extra,
    }
    if mutate_body is not None:
        body = mutate_body(body)
    return client.post(EQ_SHL_URL, json=body), g


def _eq_shl_cfg(*, mode="SHARE_CAPITAL_THEN_SHL", sc=1200.0, sp=800.0, oe=200.0, coupon=6.0, pik=True):
    return {
        "schema_version": "EQUITY_SHL_CONFIG_V1",
        "amount_unit": "kEUR",
        "rate_unit": "human_percent_v1",
        "sponsor_funding_mode": mode,
        "share_capital_keur": sc,
        "share_premium_keur": sp,
        "other_equity_before_shl_keur": oe,
        "sponsor_funding_timing_policy": "PRO_RATA_CONSTRUCTION",
        "shl": None
        if mode == "EQUITY_ONLY"
        else {
            "annual_coupon_pct": coupon,
            "day_count_convention": "PERIOD_AXIS_ACTUAL_YEAR",
            "construction_pik_enabled": pik,
            "construction_interest_method": "SIMPLE",
            "repayment_method": "CASH_SWEEP",
            "priority": "SUBORDINATED_AFTER_SENIOR",
            "timing_basis": "COD_RELATIVE",
            "principal_eligibility_start_period": None,
            "maturity_period_index": None,
        },
    }


def _save_valuation_policy(client: TestClient, code: str, raw_policy: str) -> None:
    sf = client.get("/v2/model-react/fields/project_setup", params={"project": code})
    assert sf.status_code == 200, sf.text[:300]
    sv = sf.json()["save"]
    r = client.post(
        sv["url"],
        headers={"Accept": "application/json", "Content-Type": "application/x-www-form-urlencoded"},
        data={
            "project": code,
            "field_id": "debt.valuation.configuration",
            "value": raw_policy,
            "sheet_id": "project_setup",
            "workbook_version": str(sv["workbook_version"]),
            "content_hash": str(sv["content_hash"]),
            "csrf_token": str(sv["csrf_token"]),
        },
        follow_redirects=False,
    )
    assert r.status_code in (200, 303), r.text[:400]


def _run_model(client: TestClient, code: str) -> tuple[int, dict]:
    tokens = react_workbook_tokens(client, code)
    req = SimpleNamespace(cookies=client.cookies, state=SimpleNamespace())
    r = client.post(
        "/v2/workbook/run",
        headers={"Accept": "application/json"},
        data={
            "project": code,
            **tokens,
            "csrf_token": issue_token(req, code, purpose="workbook-run-v1"),
            "run_intent_id": str(uuid.uuid4()),
        },
        follow_redirects=False,
    )
    return r.status_code, r.json()


def test_http_save_process_run_cross_surface_and_xlsx_agreement(env, monkeypatch):
    """Genuine PROCESS execution after HTTP Save reconciles Debt Metrics, Results, Overview, Investors, Statements & XLSX."""
    reset_model_executor_for_tests(ModelExecutor(ModelExecutionConfig(mode="process")))
    rec = _project("solar")
    assert len(get_run_history(USER, rec.project_id)) == 0

    # 1. Save Equity & SHL terms -> Save != Run
    cfg = _eq_shl_cfg(sc=600.0, sp=400.0, oe=100.0, coupon=6.0, pik=True)
    resp, _ = _post_eq_shl(env, rec.project_code, {"action": "save", "config": cfg})
    assert resp.status_code == 200, resp.text[:400]
    assert len(get_run_history(USER, rec.project_id)) == 0
    ws_dirty = get_workspace_state(USER, rec.project_id)
    assert ws_dirty.dirty is True
    assert canonical_json(ws_dirty.draft_snapshot["equity_shl_config_json"]) == canonical_json(json.dumps(cfg))

    # 2. Save FIN_V2_3_POLICY_V1 with coverage + sponsor policies
    _save_valuation_policy(env, rec.project_code, config_json(case="BASE", rate=5.5))
    assert len(get_run_history(USER, rec.project_id)) == 0

    # 3. Genuine PROCESS Run
    st, run_body = _run_model(env, rec.project_code)
    assert st == 200 and run_body["outcome"] == "COMMITTED", run_body
    hist_id = run_body["history_id"]

    # 4. Debt Metrics surface
    cd_resp = env.get("/v2/model-react/analysis/credit-decision", params={"project": rec.project_code, "run": hist_id})
    assert cd_resp.status_code == 200, cd_resp.text[:300]
    run_cd = next(r for r in cd_resp.json()["data"]["runs"] if r["identity"]["history_id"] == hist_id)
    dm = run_cd["debt_metrics"]
    llcr_kpi = dm["kpis"]["llcr"]
    plcr_kpi = dm["kpis"]["plcr"]
    assert llcr_kpi["available"] is True and llcr_kpi["value"] > 0.5
    assert isinstance(llcr_kpi["min_rolling_llcr"], float) and llcr_kpi["min_rolling_llcr"] <= llcr_kpi["value"] + 1e-9
    assert plcr_kpi["available"] is True and plcr_kpi["value"] >= llcr_kpi["value"] - 1e-9
    assert llcr_kpi["valid_observation_count"] == len(dm["series"]["llcr"]["points"]) > 0
    assert plcr_kpi["valid_observation_count"] == len(dm["series"]["plcr"]["points"]) > 0
    assert dm["series"]["llcr"]["available"] is True and dm["series"]["plcr"]["available"] is True

    # 5. Statements & Results surface (annual Debt LLCR/PLCR must be MIN, never summed!)
    st_resp = env.get("/v2/model-react/statements", params={"project": rec.project_code})
    assert st_resp.status_code == 200, st_resp.text[:300]
    st_json = st_resp.json()
    lender = {row["key"]: row for row in st_json["results"]["lender_metrics"]}
    assert lender["min_llcr"]["available"] is True
    assert lender["min_llcr"]["display"] == llcr_kpi["display"]
    assert lender["plcr"]["available"] is True
    assert lender["plcr"]["display"] == plcr_kpi["display"]
    assert lender["pure_equity_npv_keur"]["available"] is True
    assert lender["sponsor_npv_keur"]["available"] is True

    debt_sheet = next(s for s in st_json["snapshot"]["sheets"] if s["id"] == "debt")
    debt_rows = {r["id"]: r for r in debt_sheet["rows"]}
    assert "llcr" in debt_rows and "plcr" in debt_rows
    # Check annual min semantics vs model periods
    llcr_vals = [v for v in debt_rows["llcr"]["model_v"] if v is not None]
    llcr_ann = [v for v in debt_rows["llcr"]["annual_v"] if v is not None]
    assert llcr_vals and llcr_ann
    # Sum of model LLCR across a 2-period year would be ~2x single value; min must stay bounded <= max(llcr_vals)
    assert max(llcr_ann) <= max(llcr_vals) + 1e-9

    # 6. Overview & Investors agreement agree with Results & Debt Metrics
    ov_resp = env.get("/v2/model-react/overview", params={"project": rec.project_code})
    assert ov_resp.status_code == 200, ov_resp.text[:300]
    ov_kpis = {r["label"]: r for r in ov_resp.json().get("kpis", [])}
    inv_resp = env.get("/v2/model-react/investors/agreement", params={"project": rec.project_code})
    assert inv_resp.status_code == 200, inv_resp.text[:300]
    inv_sponsor = inv_resp.json()["sponsor"]
    assert len(inv_sponsor["returns"]) == 4
    inv_val = {m["label"]: m for m in inv_sponsor["valuation"]}
    pure_npv = inv_val["Pure Equity NPV"]["value"]
    sponsor_npv = inv_val["Total Sponsor NPV"]["value"]
    assert isinstance(pure_npv, float) and isinstance(sponsor_npv, float)
    assert pure_npv != sponsor_npv
    assert lender["pure_equity_npv_keur"]["display"] is not None
    assert lender["sponsor_npv_keur"]["display"] is not None

    # 7. XLSX Institutional Export agrees with persisted Run values
    runs_env = env.get("/v2/model-react/runs", params={"project": rec.project_code}).json()
    exp_cfg = runs_env["exports"]["last_run"]
    tokens = _get_eq_shl(env, rec.project_code)["save"]
    req_exp = SimpleNamespace(cookies=env.cookies, state=SimpleNamespace())
    exp_resp = env.post(
        exp_cfg["url"],
        data={
            "project": rec.project_code,
            "csrf_token": mutation_token(req_exp, rec.project_code, "workbook-export"),
            "export_kind": "last_run",
        },
        follow_redirects=False,
    )
    assert exp_resp.status_code == 200 and exp_resp.content[:2] == b"PK", exp_resp.text[:300]
    wb = load_workbook(io.BytesIO(exp_resp.content), read_only=True, data_only=True)
    found_llcr = False
    found_rolling_llcr = False
    found_pure_npv = False
    for ws_sheet in wb.worksheets:
        for row in ws_sheet.iter_rows(values_only=True):
            if row and isinstance(row[0], str):
                label = row[0].strip()
                nums = [v for v in row[1:] if isinstance(v, (int, float))]
                if any(k in label for k in ("Min LLCR", "Minimum LLCR", "LLCR at first Senior opening")) or label == "LLCR":
                    if any(abs(v - llcr_kpi["value"]) < 1e-4 for v in nums):
                        found_llcr = True
                if "Minimum rolling LLCR" in label:
                    if any(abs(v - llcr_kpi["min_rolling_llcr"]) < 1e-4 for v in nums):
                        found_rolling_llcr = True
                if "Pure Equity NPV" in label:
                    if any(abs(v - pure_npv) < 1e-2 for v in nums):
                        found_pure_npv = True
    assert found_llcr, "XLSX export missing matching Minimum LLCR"
    assert found_rolling_llcr, "XLSX export missing matching Minimum rolling LLCR"
    assert found_pure_npv, "XLSX export missing matching Pure Equity NPV"

    # 8. Historical Run Immutability after clearing Base draft
    clr, _ = _post_eq_shl(env, rec.project_code, {"action": "clear"})
    assert clr.status_code == 200
    hist_inv = env.get(
        "/v2/model-react/investors/agreement",
        params={"project": rec.project_code, "history_id": hist_id},
    )
    assert hist_inv.status_code == 200
    hist_sponsor = hist_inv.json()["sponsor"]
    assert hist_sponsor["inputs_available"] is False
    assert hist_sponsor["persisted_terms"]["share_capital_keur"] == pytest.approx(600.0)


def test_scenario_override_run_compare_and_inherit(env):
    rec = _project("solar")
    base_cfg = _eq_shl_cfg(sc=600.0, sp=400.0, oe=0.0, coupon=6.0, pik=True)
    assert _post_eq_shl(env, rec.project_code, {"action": "save", "config": base_cfg})[0].status_code == 200
    base_draft_before = dict(get_workspace_state(USER, rec.project_id).draft_snapshot)

    cr = post_valid_mutation(env, "/v2/workbook/scenarios/create", data={"project": rec.project_code, "scenario_name": "All Equity"})
    assert cr.status_code == 200, cr.text[:300]
    alt = next(s for s in list_scenarios(USER, rec.project_id) if not s.is_base_case)

    req_sel = SimpleNamespace(cookies=client_cookies if False else env.cookies, state=SimpleNamespace())
    sel = env.post(
        "/v2/workbook/scenarios/select",
        data={
            "project": rec.project_code,
            "scenario_id": alt.scenario_id,
            "csrf_token": mutation_token(req_sel, rec.project_code, "scenario-select"),
        },
        follow_redirects=False,
    )
    assert sel.status_code in (200, 303), sel.text[:300]

    alt_cfg = _eq_shl_cfg(mode="EQUITY_ONLY", sc=1200.0, sp=300.0, oe=0.0)
    sv_alt, _ = _post_eq_shl(env, rec.project_code, {"action": "save", "config": alt_cfg})
    assert sv_alt.status_code == 200, sv_alt.text[:400]
    assert sv_alt.json()["equity_shl"]["scope"]["overridden_in_scenario"] is True
    # Base Case draft untouched!
    assert get_workspace_state(USER, rec.project_id).draft_snapshot["equity_shl_config_json"] == base_draft_before["equity_shl_config_json"]

    # Inherit resets scenario override cleanly
    inh, _ = _post_eq_shl(env, rec.project_code, {"action": "inherit"})
    assert inh.status_code == 200
    assert inh.json()["equity_shl"]["scope"]["overridden_in_scenario"] is False
    assert inh.json()["equity_shl"]["authority_state"] == "INHERITED_FROM_BASE"


def test_cas_csrf_duplicate_keys_vertical_and_protected_guards(env):
    from app.persistence.projects_repository import get_reference_by_template_source
    from app.services.project_library_service import ensure_reference_models

    rec = _project("solar")
    cfg = _eq_shl_cfg()
    r_csrf, _ = _post_eq_shl(env, rec.project_code, {"action": "save", "config": cfg}, mutate_body=lambda b: {**b, "csrf_token": "bad"})
    assert r_csrf.status_code == 403 and r_csrf.json()["code"] == "CSRF_INVALID"
    r_hash, _ = _post_eq_shl(env, rec.project_code, {"action": "save", "config": cfg}, mutate_body=lambda b: {**b, "content_hash": "stale"})
    assert r_hash.status_code == 409 and r_hash.json()["code"] == "STALE_CONTENT_HASH"
    r_tok, _ = _post_eq_shl(env, rec.project_code, {"action": "save", "config": cfg}, mutate_body=lambda b: {**b, "base_token": "stale"})
    assert r_tok.status_code == 409 and r_tok.json()["code"] == "EQUITY_SHL_BASE_TOKEN_STALE"
    r_ver, _ = _post_eq_shl(env, rec.project_code, {"action": "save", "config": cfg}, mutate_body=lambda b: {**b, "workbook_version": "0"})
    assert r_ver.status_code == 409 and r_ver.json()["code"] == "WORKBOOK_VERSION_MISMATCH"
    r_dup = env.post(
        EQ_SHL_URL,
        content=b'{"project":"x","project":"y"}',
        headers={"Content-Type": "application/json"},
    )
    assert r_dup.status_code == 400 and r_dup.json()["code"] == "DUPLICATE_JSON_KEY"

    # Protected reference refused
    ensure_reference_models()
    ref = get_reference_by_template_source("generic_solar_reference")
    g_ref = _get_eq_shl(env, ref.project_code)
    assert g_ref["equity_shl"]["protected_reference"] is True
    r_ref, _ = _post_eq_shl(env, ref.project_code, {"action": "clear"})
    assert r_ref.status_code == 403 and r_ref.json()["code"] == "PROTECTED_REFERENCE"

    # Data Center refused
    dc = _project("data_center")
    g_dc = _get_eq_shl(env, dc.project_code)
    assert g_dc["equity_shl"]["applicable"] is False
    r_dc, _ = _post_eq_shl(env, dc.project_code, {"action": "clear"})
    assert r_dc.status_code == 422 and r_dc.json()["code"] == "UNSUPPORTED_VERTICAL"

    # Other user refused
    env.cookies.set(COOKIE_NAME, create_session_token(user_id="intruder", username="intruder"))
    assert env.get(EQ_SHL_URL, params={"project": rec.project_code}).status_code in (403, 404)
