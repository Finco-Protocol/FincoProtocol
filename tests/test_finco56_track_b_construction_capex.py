"""FINCO56 Track B — ENG-01 calendar binding, ENG-03 Unused CAPEX & B.13/C.13 contingency, and TB-01/02/03 statements/debt."""
from __future__ import annotations

from datetime import date
from decimal import Decimal
from types import SimpleNamespace

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from app import project_factories as pf
from app.api.project_runner import _serialize_debt_schedule, _serialize_financial_statements
from app.capex_profiles.binding import month_grid
from app.cost_line_ledger.ledger import LEDGER_SHA256
from app.export.clean_statements_adapter import serialize_clean_statements
from app.input_adapter import _apply_scalar_capex, build_projectinputs_from_snapshot
from app.persistence import db
from app.persistence.capex_sub_lines import get_active_sub_lines_for_project
from app.services.production_financial_authority import run_clean_production
from app.services.reference_seed_service import create_reference_seeded_project
from app.v2.output_workspace_projection import build_output_workspace
from app.workbook.runtime_projection import FS_BS_ROW_DEFS, build_runtime_projection_bundle
from tests.run_clone_csrf import post_valid_csrf


@pytest.fixture()
def finco56_app(tmp_path, monkeypatch):
    monkeypatch.setattr(db, "DB_PATH", str(tmp_path / "finco56-track-b.db"))
    monkeypatch.setenv("FINCO_MODEL_REACT_V1", "1")
    db.init_db()
    from app.auth import COOKIE_NAME, create_session_token
    from app.persistence.projects_repository import get_reference_by_template_source
    from app.runtime.model_execution import reset_model_executor_for_tests
    from app.services.project_library_service import ensure_reference_models
    from app.v2.capex_router import capex_router
    from app.v2.grid_router import router as grid_router
    from app.v2.react_workspace_router import router as react_router
    from app.v2.router import router as v2_router

    app = FastAPI()
    app.include_router(v2_router, prefix="/v2")
    app.include_router(grid_router, prefix="/v2")
    app.include_router(react_router, prefix="/v2")
    app.include_router(capex_router, prefix="/v2/capex")

    ensure_reference_models()
    ref_rec = get_reference_by_template_source("generic_wind_reference")
    assert ref_rec is not None

    with TestClient(app) as client:
        client.cookies.set(COOKIE_NAME, create_session_token(user_id="finco56-u1", username="admin"))
        yield SimpleNamespace(app=app, client=client, ref_code=ref_rec.project_code)
    reset_model_executor_for_tests()


# ── 1. ENG-01: monthly CAPEX binding on non-month-end COD & 31st-day clamping ─

def test_eng01_non_month_end_cod_and_day31_clamping():
    import dataclasses
    from datetime import timedelta

    from app.capex_profiles.binding import BindingUnsupported
    from financial_engine.financing.generic_product_policy import derive_construction_financing

    for fc, cod, months in (
        (date(2028, 6, 30), date(2029, 12, 30), 18),  # <7d Dec31 COD roll
        (date(2027, 12, 31), date(2029, 1, 31), 13),  # 31 -> 30 clamping across Jun
        (date(2028, 8, 31), date(2029, 8, 31), 12),   # 31 -> Feb 28 clamping then canonical 31st recovery
        (date(2028, 2, 29), date(2029, 2, 28), 12),   # leap day to non-leap day
        (date(2027, 12, 31), date(2029, 6, 30), 18),  # clean 18m baseline
    ):
        base = pf.create_generic_wind_reference()
        pi = dataclasses.replace(
            base,
            info=dataclasses.replace(base.info, financial_close=fc, cod_date=cod, construction_months=months),
        )
        grid = month_grid(derive_construction_financing(pi), months)
        assert len(grid.starts) == months and len(grid.ends) == months
        assert grid.starts[0] == fc
        for s0, e0, s1 in zip(grid.starts, grid.ends, grid.starts[1:]):
            assert s0 <= e0 and (s1 - e0).days == 1

    # Real mismatch (17 months on an 18-month timeline) still refuses cleanly
    base = pf.create_generic_wind_reference()
    bad_pi = dataclasses.replace(
        base,
        info=dataclasses.replace(base.info, financial_close=date(2028, 6, 30), cod_date=date(2029, 12, 30), construction_months=18),
    )
    with pytest.raises(BindingUnsupported):
        month_grid(derive_construction_financing(bad_pi), 17)

    # Arbitrary non-PeriodEngine end shifts (-1d / +1d / -2d on a clean 12m grid) must fail closed
    clean_con = derive_construction_financing(
        dataclasses.replace(
            base,
            info=dataclasses.replace(base.info, financial_close=date(2028, 1, 15), cod_date=date(2029, 1, 15), construction_months=12),
        )
    )
    for shift in (-5, -2, -1, 1, 2):
        altered_last = dataclasses.replace(
            clean_con.periods[-1], end_date=clean_con.periods[-1].end_date + timedelta(days=shift)
        )
        irregular = dataclasses.replace(clean_con, periods=(*clean_con.periods[:-1], altered_last))
        with pytest.raises(BindingUnsupported, match="CAPEX_BINDING_AXIS_MISALIGNED"):
            month_grid(irregular, 12)


def test_eng01_full_clean_run_with_cod_2029_12_30_18m():
    import dataclasses

    from app.capex_profiles.runtime import bind_inputs

    base = pf.create_generic_wind_reference()
    info = dataclasses.replace(
        base.info,
        financial_close=date(2028, 6, 30),
        cod_date=date(2029, 12, 30),
        construction_months=18,
    )
    financing = dataclasses.replace(
        base.financing,
        shl_maturity_period_index=3 + int(base.info.horizon_years) * 2 - 1,
    )
    pi = dataclasses.replace(base, info=info, financing=financing)
    unprofiled = run_clean_production(pi, scenario="Base", project_type="Generic Wind Reference")
    binding = bind_inputs(
        pi,
        {"version": 1, "profiles": [{"item_key": "base:epc_contract", "shape": "UNIFORM", "explicit_percent": [], "milestone_month": None}]},
        project_id="",
    )
    assert binding.bound is not None
    assert len(binding.evidence.grid.starts) == 18
    run = run_clean_production(binding.inputs, scenario="Base", project_type="Generic Wind Reference")
    assert run.financial_statements_result.balance_sheet_periods
    assert abs(float(run.g2c_result.financing_result.construction_financing.sources_uses_residual_keur)) <= 1e-6
    last_bs = run.financial_statements_result.balance_sheet_periods[-1]
    unp_last_bs = unprofiled.financial_statements_result.balance_sheet_periods[-1]
    assert abs(float(last_bs.balance_check_keur) - float(unp_last_bs.balance_check_keur)) <= 0.02


# ── 2. ENG-03: Unused CAPEX C.04..C.16 + Contingency API (Save != Run) ────────

def test_eng03_ledger_sha_unchanged_and_unused_capex_runs_cleanly(finco56_app):
    import json as _json
    import sqlite3

    from app.capex_profiles.service import save_profiles
    from app.contingency_authority import CAPEX_ELIGIBLE_FIELDS, capex_basis_keur

    assert LEDGER_SHA256 == "b5406e61502edb48bfc29efbe396331f7f2c3bd9d46c38abd0e013e2906c6c6b"
    client = finco56_app.client

    # Scalar helper activates multiple Unused slots strictly identifier-only (timing untouched)
    wind_pi = pf.create_generic_wind_reference()
    scalar_pi = _apply_scalar_capex(wind_pi, {"ops_prep": 120.0, "insurances": 240.0, "lease_tax": 180.0})
    for k in ("ops_prep", "insurances", "lease_tax"):
        orig = getattr(wind_pi.capex, k)
        item = getattr(scalar_pi.capex, k)
        assert item.name != "Unused"
        assert item.y0_share == orig.y0_share == 0.0
        assert item.spending_profile == orig.spending_profile == ()
        assert item.asset_class == orig.asset_class
        assert item.useful_life_override == orig.useful_life_override

    def _create_wind(name):
        return create_reference_seeded_project(
            user_id="finco56-u1",
            requested_name=name,
            capacity_mw=20,
            template_source="generic_wind_reference",
        )

    def _run_and_read(rec):
        wb = client.get("/v2/model-react/workspace", params={"project": rec.project_code}).json()["workbook"]
        run_r = post_valid_csrf(
            client,
            "/v2/workbook/run",
            headers={"HX-Request": "true"},
            data={"project": rec.project_code, "content_hash": wb["composite_hash"], "workbook_version": wb["version"]},
        )
        return run_r, client.get("/v2/model-react/statements", params={"project": rec.project_code}).json()

    # 0) Default baseline untouched
    base_rec = _create_wind("Wind Baseline")
    r_base, st_base = _run_and_read(base_rec)
    assert r_base.status_code == 200 and r_base.headers.get("X-Finco-Run-Outcome") != "FAILED"
    assert st_base["state"] == "CURRENT"

    # 1) Populated Unused category WITHOUT explicit monthly timing must fail closed (never fabricate timing)
    unprof_rec = _create_wind("Wind Unprofiled Refused")
    cl_u = client.get("/v2/model-react/costlines", params={"sheet": "capex", "project": unprof_rec.project_code}).json()
    ln_c06 = next(ln for ln in cl_u["lines"] if ln["active"] and ln["category"] == "C.06")
    s_u = client.post(
        cl_u["save"]["url"],
        data={
            "project": unprof_rec.project_code,
            "sheet": "capex",
            "csrf_token": cl_u["save"]["csrf_token"],
            "content_hash": cl_u["save"]["content_hash"],
            "workbook_version": cl_u["save"]["workbook_version"],
            "payload": _json.dumps([{
                "kind": "capex",
                "sub_line_id": ln_c06["sub_line_id"],
                "label": ln_c06["label"],
                "amount_keur": "220",
                "row_version": ln_c06["row_version"],
            }]),
        },
        headers={"Accept": "application/json"},
    )
    assert s_u.status_code == 200
    r_fail, _ = _run_and_read(unprof_rec)
    assert r_fail.status_code == 422 or r_fail.headers.get("X-Finco-Run-Outcome") == "FAILED"

    # 2) Assigning explicit monthly timing (front vs back milestone) binds cleanly at the construction boundary
    def _setup_profiled_wind(name, edits_in_order, shape="MILESTONE", month=1):
        rec = _create_wind(name)
        for cat, amt in edits_in_order:
            cl = client.get("/v2/model-react/costlines", params={"sheet": "capex", "project": rec.project_code}).json()
            ln = next(l for l in cl["lines"] if l["active"] and l["category"] == cat)
            sr = client.post(
                cl["save"]["url"],
                data={
                    "project": rec.project_code,
                    "sheet": "capex",
                    "csrf_token": cl["save"]["csrf_token"],
                    "content_hash": cl["save"]["content_hash"],
                    "workbook_version": cl["save"]["workbook_version"],
                    "payload": _json.dumps([{
                        "kind": "capex",
                        "sub_line_id": ln["sub_line_id"],
                        "label": ln["label"],
                        "amount_keur": amt,
                        "row_version": ln["row_version"],
                    }]),
                },
                headers={"Accept": "application/json"},
            )
            assert sr.status_code == 200
        cl_now = client.get("/v2/model-react/costlines", params={"sheet": "capex", "project": rec.project_code}).json()
        ws_now = client.get("/v2/model-react/workspace", params={"project": rec.project_code}).json()["workbook"]
        profs = [
            {"item_key": pl["finco_display_code"], "shape": shape, "explicit_percent": [], "milestone_month": month}
            for pl in cl_now["projection"]["lines"]
            if pl["category"] in {c for c, _ in edits_in_order} and pl["active"] and float(pl["amount_keur"] or 0) > 0
        ]
        save_profiles(
            owner="finco56-u1",
            project_id=rec.project_id,
            expected_hash=cl_now["save"]["content_hash"],
            expected_scenario_id=ws_now["scenario_id"] or "",
            raw=_json.dumps({"version": 1, "profiles": profs}),
        )
        run_r, st = _run_and_read(rec)
        assert run_r.status_code == 200 and run_r.headers.get("X-Finco-Run-Outcome") != "FAILED"
        assert st["state"] == "CURRENT"
        return rec, st

    rec_front, st_front = _setup_profiled_wind("Wind Profile Front", [("C.06", "220"), ("C.07", "330")], "MILESTONE", 1)
    rec_perm, st_perm = _setup_profiled_wind("Wind Profile Perm", [("C.07", "330"), ("C.06", "220")], "MILESTONE", 1)
    rec_back, st_back = _setup_profiled_wind("Wind Profile Back", [("C.06", "220"), ("C.07", "330")], "MILESTONE", 18)

    # Order-independence: permuting category edit order gives bit-identical financial results & IDC
    assert st_front["results"]["metrics"] == st_perm["results"]["metrics"]
    assert st_front["results"]["senior_debt"]["value_keur"] == st_perm["results"]["senior_debt"]["value_keur"]

    # Front-loaded vs back-loaded monthly payment timing alters IDC while preserving Sources == Uses
    from app.persistence.run_history_repository import get_run_history
    front_cb = get_run_history("finco56-u1", rec_front.project_id)[0].financial_statements["construction_bridge"]
    back_cb = get_run_history("finco56-u1", rec_back.project_id)[0].financial_statements["construction_bridge"]
    idc_front = sum(float(p["senior_idc_accrual_keur"] or 0.0) for p in front_cb["periods"])
    idc_back = sum(float(p["senior_idc_accrual_keur"] or 0.0) for p in back_cb["periods"])
    assert idc_front > idc_back
    assert abs(float(front_cb["summary"]["sources_uses_residual_keur"])) <= 1e-6
    assert abs(float(back_cb["summary"]["sources_uses_residual_keur"])) <= 1e-6

    # Reversal: zeroing C.06 & C.07 and clearing profiles restores default funding & IDC bit-identically
    cl_rev = client.get("/v2/model-react/costlines", params={"sheet": "capex", "project": rec_front.project_code}).json()
    rev_edits = [
        {"kind": "capex", "sub_line_id": ln["sub_line_id"], "label": ln["label"], "amount_keur": "0", "row_version": ln["row_version"]}
        for ln in cl_rev["lines"]
        if ln["active"] and ln["category"] in ("C.06", "C.07")
    ]
    assert client.post(
        cl_rev["save"]["url"],
        data={
            "project": rec_front.project_code,
            "sheet": "capex",
            "csrf_token": cl_rev["save"]["csrf_token"],
            "content_hash": cl_rev["save"]["content_hash"],
            "workbook_version": cl_rev["save"]["workbook_version"],
            "payload": _json.dumps(rev_edits),
        },
        headers={"Accept": "application/json"},
    ).status_code == 200
    cl_rev2 = client.get("/v2/model-react/costlines", params={"sheet": "capex", "project": rec_front.project_code}).json()
    ws_rev = client.get("/v2/model-react/workspace", params={"project": rec_front.project_code}).json()["workbook"]
    save_profiles(
        owner="finco56-u1",
        project_id=rec_front.project_id,
        expected_hash=cl_rev2["save"]["content_hash"],
        expected_scenario_id=ws_rev["scenario_id"] or "",
        raw=_json.dumps({"version": 1, "profiles": []}),
    )
    r_rev, st_rev = _run_and_read(rec_front)
    assert r_rev.status_code == 200
    assert st_rev["results"]["metrics"] == st_base["results"]["metrics"]
    assert st_rev["results"]["senior_debt"]["value_keur"] == st_base["results"]["senior_debt"]["value_keur"]

    # Shared C.08/C.11 authority + custom child row + C.13 percentage basis (never double counted)
    rec_mix = _create_wind("Wind Mixed C08 C11 C13")
    cl_m = client.get("/v2/model-react/costlines", params={"sheet": "capex", "project": rec_mix.project_code}).json()
    from tests.model_mutation_csrf import post_valid_mutation
    assert post_valid_mutation(client, "/v2/capex/line/add", data={
        "project": rec_mix.project_code,
        "parent_category_code": "C.11",
        "label": "Custom Shared Advisory",
        "amount_keur": "150",
        "notes": "",
        "csrf_token": cl_m["line_management"]["csrf_tokens"]["add"],
        "content_hash": cl_m["save"]["content_hash"],
        "workbook_version": cl_m["save"]["workbook_version"],
    }, follow_redirects=False).status_code in (200, 303)
    cl_m2 = client.get("/v2/model-react/costlines", params={"sheet": "capex", "project": rec_mix.project_code}).json()
    assert client.post(
        cl_m2["save"]["contingency"]["url"],
        data={
            "project": rec_mix.project_code,
            "kind": "capex",
            "contingency_pct": "10",
            "clear": "false",
            "csrf_token": cl_m2["save"]["contingency"]["csrf_token"],
            "content_hash": cl_m2["save"]["content_hash"],
            "workbook_version": cl_m2["save"]["workbook_version"],
        },
    ).status_code == 200
    r_mix, st_mix = _run_and_read(rec_mix)
    assert r_mix.status_code == 200 and st_mix["state"] == "CURRENT"
    # Verify C.13 uses eligible sum once (excluding C.13 itself and financing/DSRA)
    assert len(CAPEX_ELIGIBLE_FIELDS) == 14
    expected_elig_basis = float(cl_m2["projection"]["saved_total_keur"])
    assert expected_elig_basis == pytest.approx(float(client.get("/v2/model-react/costlines", params={"sheet": "capex", "project": rec_mix.project_code}).json()["projection"]["saved_total_keur"]))
    mix_cb = get_run_history("finco56-u1", rec_mix.project_id)[0].financial_statements["construction_bridge"]
    hard_capex_mix = sum(float(p["hard_capex_uses_keur"] or 0.0) for p in mix_cb["periods"])
    assert hard_capex_mix == pytest.approx(expected_elig_basis * 1.10, abs=0.05)


def test_eng03_contingency_react_api_guards_and_save_not_run(finco56_app):
    import sqlite3
    from app.cost_line_ledger import assert_no_source_provenance

    client = finco56_app.client
    # Check full response of GET /costlines across all four {capex,opex}-{solar,wind} pairs is provenance-free
    for tmpl, nm in (("generic_solar_reference", "Solar Guard"), ("generic_wind_reference", "Wind Contingency")):
        rec_pair = create_reference_seeded_project(user_id="finco56-u1", requested_name=nm, capacity_mw=20, template_source=tmpl)
        for sh in ("capex", "opex"):
            p = client.get("/v2/model-react/costlines", params={"sheet": sh, "project": rec_pair.project_code}).json()
            assert_no_source_provenance({k: v for k, v in p.items() if k != "save"})
            assert "workbook_version" not in (p.get("contingency") or {})
        if tmpl == "generic_wind_reference":
            rec = rec_pair

    opex_cl = client.get("/v2/model-react/costlines", params={"sheet": "opex", "project": rec.project_code}).json()
    cont = opex_cl["contingency"]
    save_env = opex_cl["save"]
    cont_cmd = save_env["contingency"]
    assert cont["target"] == "B.13"
    assert cont["source"] == "reference_amount"
    assert cont["editable"] is True
    assert cont["reference_pct"] == pytest.approx(6.0)

    # Protected reference rejected (403)
    ref_cl = client.get("/v2/model-react/costlines", params={"sheet": "opex", "project": finco56_app.ref_code}).json()
    assert ref_cl["contingency"]["editable"] is False
    ref_post = client.post(
        cont_cmd["url"],
        data={
            "project": finco56_app.ref_code,
            "kind": "opex",
            "contingency_pct": "5",
            "csrf_token": ref_cl["save"]["contingency"]["csrf_token"],
            "content_hash": ref_cl["save"]["content_hash"],
            "workbook_version": ref_cl["save"]["workbook_version"],
        },
    )
    assert ref_post.status_code == 403

    # Unsupported vertical rejected (422)
    dc_rec = create_reference_seeded_project(user_id="finco56-u1", requested_name="DC Unsupported", capacity_mw=20, template_source="generic_data_center_reference")
    dc_cl = client.get("/v2/model-react/costlines", params={"sheet": "opex", "project": dc_rec.project_code}).json()
    assert dc_cl["contingency"] is None
    dc_post = client.post(
        cont_cmd["url"],
        data={
            "project": dc_rec.project_code,
            "kind": "opex",
            "contingency_pct": "5",
            "csrf_token": cont_cmd["csrf_token"],
            "content_hash": dc_cl["save"]["content_hash"],
            "workbook_version": dc_cl["save"]["workbook_version"],
        },
    )
    assert dc_post.status_code in (403, 422)

    # Unauthenticated -> 401
    with TestClient(finco56_app.app) as anon:
        r401 = anon.post(cont_cmd["url"], data={"project": rec.project_code, "kind": "opex", "contingency_pct": "5"})
        assert r401.status_code == 401

    # Bad CSRF -> 403
    r_csrf = client.post(
        cont_cmd["url"],
        data={
            "project": rec.project_code,
            "kind": "opex",
            "contingency_pct": "5",
            "csrf_token": "bad-token",
            "content_hash": save_env["content_hash"],
            "workbook_version": save_env["workbook_version"],
        },
    )
    assert r_csrf.status_code == 403

    # Invalid percentage / blank without explicit clear -> 422
    for bad in ("-1", "105", "abc", "NaN", "inf", ""):
        r_bad = client.post(
            cont_cmd["url"],
            data={
                "project": rec.project_code,
                "kind": "opex",
                "contingency_pct": bad,
                "clear": "false",
                "csrf_token": cont_cmd["csrf_token"],
                "content_hash": save_env["content_hash"],
                "workbook_version": save_env["workbook_version"],
            },
        )
        assert r_bad.status_code == 422

    # First run baseline before setting B.13
    wb = client.get("/v2/model-react/workspace", params={"project": rec.project_code}).json()["workbook"]
    r0 = post_valid_csrf(
        client,
        "/v2/workbook/run",
        headers={"HX-Request": "true"},
        data={"project": rec.project_code, "content_hash": wb["composite_hash"], "workbook_version": wb["version"]},
    )
    assert r0.status_code == 200 and r0.headers.get("X-Finco-Run-Outcome") != "FAILED"

    # Explicit 0% sets project=0.0 (distinct from clear=true) and marks STALE without running
    opex_z = client.get("/v2/model-react/costlines", params={"sheet": "opex", "project": rec.project_code}).json()
    saved_zero = client.post(
        opex_z["save"]["contingency"]["url"],
        data={
            "project": rec.project_code,
            "kind": "opex",
            "contingency_pct": "0",
            "clear": "false",
            "csrf_token": opex_z["save"]["contingency"]["csrf_token"],
            "content_hash": opex_z["save"]["content_hash"],
            "workbook_version": opex_z["save"]["workbook_version"],
        },
    )
    assert saved_zero.status_code == 200
    assert saved_zero.json()["contingency"]["pct"] == 0.0
    assert saved_zero.json()["contingency"]["source"] == "project"

    # Set OPEX B.13 = 8.5%: rotates CAS hash, marks Run STALE (Save != Run)
    opex2 = client.get("/v2/model-react/costlines", params={"sheet": "opex", "project": rec.project_code}).json()
    saved = client.post(
        opex2["save"]["contingency"]["url"],
        data={
            "project": rec.project_code,
            "kind": "opex",
            "contingency_pct": "8.5",
            "clear": "false",
            "csrf_token": opex2["save"]["contingency"]["csrf_token"],
            "content_hash": opex2["save"]["content_hash"],
            "workbook_version": opex2["save"]["workbook_version"],
        },
    )
    assert saved.status_code == 200
    body = saved.json()
    assert body["contingency"]["pct"] == pytest.approx(8.5)
    assert body["contingency"]["source"] == "project"
    assert body["save"]["content_hash"] != opex2["save"]["content_hash"]

    # Stale old CAS hash rejected (409)
    r_stale = client.post(
        opex2["save"]["contingency"]["url"],
        data={
            "project": rec.project_code,
            "kind": "opex",
            "contingency_pct": "4.0",
            "clear": "false",
            "csrf_token": opex2["save"]["contingency"]["csrf_token"],
            "content_hash": opex2["save"]["content_hash"],
            "workbook_version": opex2["save"]["workbook_version"],
        },
    )
    assert r_stale.status_code == 409

    # Statements still STALE until explicit Run
    assert client.get("/v2/model-react/statements", params={"project": rec.project_code}).json()["state"] == "STALE"

    # Explicit Run makes statements CURRENT with updated authority
    wb3 = client.get("/v2/model-react/workspace", params={"project": rec.project_code}).json()["workbook"]
    r1 = post_valid_csrf(
        client,
        "/v2/workbook/run",
        headers={"HX-Request": "true"},
        data={"project": rec.project_code, "content_hash": wb3["composite_hash"], "workbook_version": wb3["version"]},
    )
    assert r1.status_code == 200 and r1.headers.get("X-Finco-Run-Outcome") != "FAILED"
    assert client.get("/v2/model-react/statements", params={"project": rec.project_code}).json()["state"] == "CURRENT"

    # Clear reverts cleanly back to reference_amount
    opex3 = client.get("/v2/model-react/costlines", params={"sheet": "opex", "project": rec.project_code}).json()
    cleared = client.post(
        opex3["save"]["contingency"]["url"],
        data={
            "project": rec.project_code,
            "kind": "opex",
            "clear": "true",
            "csrf_token": opex3["save"]["contingency"]["csrf_token"],
            "content_hash": opex3["save"]["content_hash"],
            "workbook_version": opex3["save"]["workbook_version"],
        },
    )
    assert cleared.status_code == 200
    assert cleared.json()["contingency"]["pct"] is None
    assert cleared.json()["contingency"]["source"] == "reference_amount"

    # Scenario override active blocks project-level mutation (409) and sets editable=False
    ws = client.get("/v2/model-react/workspace", params={"project": rec.project_code}).json()["workbook"]
    scen_id = ws["scenario_id"]
    if scen_id:
        with sqlite3.connect(db.DB_PATH) as conn:
            conn.execute(
                "UPDATE project_scenarios SET overrides_json=? WHERE project_id=? AND scenario_id=?",
                ('{"_contingency_pct_overrides": {"opex": 4.5}}', rec.project_id, scen_id),
            )
            conn.commit()
        opex_sc = client.get("/v2/model-react/costlines", params={"sheet": "opex", "project": rec.project_code}).json()
        assert opex_sc["contingency"]["source"] == "scenario_override" and opex_sc["contingency"]["editable"] is False
        r_ov = client.post(
            opex_sc["save"]["contingency"]["url"],
            data={
                "project": rec.project_code,
                "kind": "opex",
                "contingency_pct": "9.0",
                "clear": "false",
                "csrf_token": opex_sc["save"]["contingency"]["csrf_token"],
                "content_hash": opex_sc["save"]["content_hash"],
                "workbook_version": opex_sc["save"]["workbook_version"],
            },
        )
        assert r_ov.status_code == 409


# ── 3. TB-01 / TB-02 / TB-03 Persistence, Decimal Checks & Legacy Compatibility

@pytest.mark.parametrize("kind", ["solar", "wind", "data_center", "ev_charging"])
def test_tb01_tb02_tb03_complete_serialization_reconciliation_and_flag_closure(kind):
    import app.v2.bess_candidate_router as bess_ui
    import app.workbook.bess_config as bess_cfg
    from app.services.clean_presentation_adapter import build_clean_waterfall_view

    # FINCO53G: Storage V1 is released on its literal switch (owner decision 2026-12-05); the BESS candidate UI stays closed and
    # the Solar/Wind/DC/EV serialization below must be unaffected by the Storage release.
    assert bess_cfg.ACTIVATION_ENABLED is True
    assert bess_ui.CANDIDATE_UI_ENABLED is False
    factories = {
        "solar": pf.create_generic_solar_reference,
        "wind": pf.create_generic_wind_reference,
        "data_center": pf.create_generic_data_center_reference,
        "ev_charging": pf.create_generic_ev_charging_reference,
    }
    ptypes = {
        "solar": "Generic Solar Reference",
        "wind": "Generic Wind Reference",
        "data_center": "Generic Data Center Reference",
        "ev_charging": "Generic EV Charging Reference",
    }
    pi = factories[kind]()
    clean_run = run_clean_production(pi, scenario="Base", project_type=ptypes[kind])
    wf_view = build_clean_waterfall_view(clean_run)

    fs_payload = _serialize_financial_statements(clean_run.financial_statements_result, clean_run=clean_run)
    debt_payload = _serialize_debt_schedule(wf_view, clean_run=clean_run)

    # TB-02: all full Balance Sheet components + complete operating totals (Decimal exact within rounding)
    bs_periods = fs_payload["balance_sheet"]["periods"]
    required_bs_keys = {k for k, _, _, _ in FS_BS_ROW_DEFS}
    assert any(not p["is_construction"] for p in bs_periods)
    for bp in bs_periods:
        assert required_bs_keys <= set(bp.keys())
        if bp["is_construction"]:
            if bp.get("balance_check_keur") is None:
                assert bp["total_assets_keur"] is None and bp["total_liabilities_equity_keur"] is None
        else:
            ta = Decimal(str(bp["total_assets_keur"]))
            tle = Decimal(str(bp["total_liabilities_equity_keur"]))
            assert abs(ta - tle) <= Decimal("0.02")

            # Verify component reconstruction with negative net_cit_payable_keur treated as tax asset
            net_cit = Decimal(str(bp["net_cit_payable_keur"]))
            cit_asset = -net_cit if net_cit < 0 else Decimal("0")
            cit_liab = net_cit if net_cit > 0 else Decimal("0")
            calc_ta = (
                Decimal(str(bp["net_fixed_assets_keur"]))
                + Decimal(str(bp["dsra_balance_keur"]))
                + Decimal(str(bp["distribution_account_keur"]))
                + Decimal(str(bp["cash_keur"]))
                + cit_asset
            )
            calc_le = (
                Decimal(str(bp["share_capital_keur"]))
                + Decimal(str(bp["share_premium_keur"]))
                + Decimal(str(bp["additional_equity_keur"]))
                + Decimal(str(bp["legal_reserve_keur"]))
                + Decimal(str(bp["retained_earnings_keur"]))
                + Decimal(str(bp["shl_balance_keur"]))
                + Decimal(str(bp["senior_balance_keur"]))
                + cit_liab
                + (Decimal(str(bp["junior_balance_keur"])) if "junior_balance_keur" in bp and bp["junior_balance_keur"] is not None else Decimal("0"))
            )
            assert abs(calc_ta - ta) <= Decimal("0.05")
            assert abs(calc_le - tle) <= Decimal("0.05")

    # Export adapter agrees on BS complete totals
    clean_view = serialize_clean_statements(clean_run.financial_statements_result)
    assert len(clean_view.balance_sheet.periods) == len(bs_periods)

    # TB-01: construction_bridge persisted cleanly on CONSTRUCTION axis; S&U residual == 0
    bridge = fs_payload["construction_bridge"]
    assert bridge["axis"] == "CONSTRUCTION"
    assert abs(Decimal(str(bridge["summary"]["sources_uses_residual_keur"]))) <= Decimal("0.01")
    for cp in bridge["periods"]:
        assert abs(Decimal(str(cp["period_sources_uses_residual_keur"]))) <= Decimal("0.02")

    # TB-03: Senior opening balance & construction+COD DSRA -> operating opening bridge
    assert len(debt_payload["construction_periods"]) == len(bridge["periods"])
    cod_bridge = debt_payload["cod_fc_funding"]
    assert abs(Decimal(str(cod_bridge["bridge_residual_keur"]))) <= Decimal("0.02")
    con_periods = [p for p in debt_payload["periods"] if not p["is_operation"]]
    op_periods = [p for p in debt_payload["periods"] if p["is_operation"]]
    assert all(p["senior_opening_keur"] is None and p["axis"] == "CONSTRUCTION" for p in con_periods)
    assert op_periods[0]["senior_opening_keur"] is not None
    assert op_periods[0]["axis"] == "OPERATING"
    # Post-maturity gap openings (beyond Senior tenor) stay None, never 0
    assert op_periods[-1]["senior_opening_keur"] is None


def test_legacy_pre_finco56_persisted_payload_stays_compatible_missing_not_zero():
    """Runs persisted before FINCO56 lack construction_periods and new BS keys; must render '—' cleanly."""
    legacy_rr = SimpleNamespace(
        snapshot_id="legacy-snap-1",
        ran_at="2026-01-01T00:00:00Z",
        financial_statements={
            "pnl": {"periods": [{"period": 1, "date": "2030-12-31", "revenues_keur": 100.0}]},
            "balance_sheet": {"periods": [{
                "period_index": 1, "date": "2030-12-31",
                "net_fixed_assets_keur": 500.0, "dsra_balance_keur": 10.0, "cash_keur": 20.0,
                "total_assets_keur": None, "share_capital_keur": 100.0, "retained_earnings_keur": 30.0,
                "shl_balance_keur": 100.0, "senior_balance_keur": 300.0,
                "total_liabilities_equity_keur": None, "balance_check_keur": 0.0,
            }]},
            "pf_cash_waterfall": {"periods": [{
                "period_index": 1, "date": "2030-12-31",
                "revenue_cash_keur": 100.0, "opex_cash_keur": -20.0, "ebitda_cash_keur": 80.0,
                "cash_tax_keur": 0.0, "fcf_banks_keur": 80.0, "senior_total_ds_keur": 40.0,
                "dsra_funding_keur": 0.0, "dsra_release_keur": 0.0,
                "fcf_junior_keur": 40.0, "fcf_for_distribution_keur": 40.0, "net_dividends_keur": 40.0,
            }]},
        },
        debt_schedule={
            "periods": [{"period": 1, "date": "2030-12-31", "is_operation": True,
                         "senior_balance_keur": 300.0, "senior_principal_keur": 30.0,
                         "senior_interest_keur": 10.0, "senior_ds_keur": 40.0, "dscr": 2.0,
                         "dsra_balance_keur": 10.0, "dsra_contribution_keur": 0.0}],
            "summary": {"total_senior_ds_keur": 40.0},
        },
        tax_schedule={"periods": []},
        distribution_schedule={"periods": []},
        sponsor_schedule={"periods": [], "summary": {}},
        runtime_summary={},
    )
    bundle = build_runtime_projection_bundle(legacy_rr, is_dirty=False)
    bs_by_key = {r["key"]: r for r in bundle.fs.bs_rows}
    for missing_key in ("distribution_account_keur", "share_premium_keur", "additional_equity_keur", "legal_reserve_keur", "net_cit_payable_keur", "total_assets_keur", "total_liabilities_equity_keur"):
        assert bs_by_key[missing_key]["values"] == [None]

    ws = SimpleNamespace(last_runtime_identity={}, last_runtime_composite_hash="h1", last_integrity_evidence={}, replay_metadata={})
    freshness = SimpleNamespace(state=SimpleNamespace(value="CURRENT"))
    outputs = build_output_workspace(runtime_result=legacy_rr, workspace=ws, freshness=freshness, last_run_scenario="Base")
    assert outputs["debt"]["mode"] == "AGGREGATE_SENIOR"
    assert outputs["debt"]["facilities"][0]["construction"]["available"] is False
    assert outputs["construction_bridge"] is None


def test_eng03_explicit_only_bind_edge_cases_and_c13_basis(finco56_app):
    """FINCO56B: verify bind_inputs / apply_snapshot_profiles fail-closed edge cases and temporary zero-copy isolation."""
    import dataclasses
    import json as _json

    from app.capex_profiles.runtime import CapexProfileBindingError, apply_snapshot_profiles, bind_inputs
    from app.persistence.run_history_repository import get_run_history
    from app.persistence.workspace_repository import get_workspace_state
    from app.services.capex_sub_lines_integration import apply_user_sub_lines_replacing_base
    from app.workbook.service import WorkbookService
    from financial_engine.financing.generic_product_policy import derive_construction_financing
    from tests.model_mutation_csrf import post_valid_mutation

    client = finco56_app.client

    def _create_wind(name):
        return create_reference_seeded_project(
            user_id="finco56-u1",
            requested_name=name,
            capacity_mw=20,
            template_source="generic_wind_reference",
        )

    def _effective_pi(rec):
        ws = get_workspace_state("finco56-u1", rec.project_id)
        pis = WorkbookService.build_draft_input_set_from_workspace(ws)
        pi = WorkbookService.to_projectinputs(pis)
        folded = apply_user_sub_lines_replacing_base(pi.capex, project_id=rec.project_id, scenario_overrides=None)
        if folded is not pi.capex:
            pi = dataclasses.replace(pi, capex=folded)
        return pis, pi

    # Baseline valid run (legacy unprofiled run remains untouched)
    base_rec = _create_wind("Wind Edge Baseline")
    wb_base = client.get("/v2/model-react/workspace", params={"project": base_rec.project_code}).json()["workbook"]
    r_base = post_valid_csrf(
        client,
        "/v2/workbook/run",
        headers={"HX-Request": "true"},
        data={"project": base_rec.project_code, "content_hash": wb_base["composite_hash"], "workbook_version": wb_base["version"]},
    )
    assert r_base.status_code == 200 and r_base.headers.get("X-Finco-Run-Outcome") != "FAILED"
    base_bs_op = next(
        p for p in get_run_history("finco56-u1", base_rec.project_id)[0].financial_statements["balance_sheet"]["periods"]
        if not p["is_construction"]
    )
    base_gfa = float(base_bs_op["gross_fixed_assets_keur"])

    # Populate zero-timing placeholder C.06 (220) + a second active sub-line in C.06 (100) + C.13 = 10%
    rec = _create_wind("Wind Edge Explicit Only")
    cl0 = client.get("/v2/model-react/costlines", params={"sheet": "capex", "project": rec.project_code}).json()
    ln_c06_base = next(ln for ln in cl0["lines"] if ln["active"] and ln["category"] == "C.06")
    ln_c01_base = next(ln for ln in cl0["lines"] if ln["active"] and ln["category"] == "C.01")
    assert client.post(
        cl0["save"]["url"],
        data={
            "project": rec.project_code,
            "sheet": "capex",
            "csrf_token": cl0["save"]["csrf_token"],
            "content_hash": cl0["save"]["content_hash"],
            "workbook_version": cl0["save"]["workbook_version"],
            "payload": _json.dumps([{
                "kind": "capex",
                "sub_line_id": ln_c06_base["sub_line_id"],
                "label": ln_c06_base["label"],
                "amount_keur": "220",
                "row_version": ln_c06_base["row_version"],
            }]),
        },
        headers={"Accept": "application/json"},
    ).status_code == 200

    # 1) No-profile early returns leave inputs unchanged and fail closed canonically
    pis0, pi0 = _effective_pi(rec)
    assert pi0.capex.insurances.amount_keur == 220.0
    assert apply_snapshot_profiles(pi0, pis0.snapshot_origin, project_id=rec.project_id) is pi0
    assert bind_inputs(pi0, "", project_id=rec.project_id).inputs is pi0
    assert bind_inputs(pi0, {"version": 1, "profiles": []}, project_id=rec.project_id).inputs is pi0
    with pytest.raises(ValueError, match="PR9_CAPEX_WEIGHTS_SUM"):
        derive_construction_financing(pi0)

    # Add second sub-line under C.06 (100 kEUR) and set C.13 = 10%
    cl1 = client.get("/v2/model-react/costlines", params={"sheet": "capex", "project": rec.project_code}).json()
    assert post_valid_mutation(client, "/v2/capex/line/add", data={
        "project": rec.project_code,
        "parent_category_code": "C.06",
        "label": "Secondary Pre-Ops Readiness",
        "amount_keur": "100",
        "notes": "",
        "csrf_token": cl1["line_management"]["csrf_tokens"]["add"],
        "content_hash": cl1["save"]["content_hash"],
        "workbook_version": cl1["save"]["workbook_version"],
    }, follow_redirects=False).status_code in (200, 303)

    cl2 = client.get("/v2/model-react/costlines", params={"sheet": "capex", "project": rec.project_code}).json()
    assert client.post(
        cl2["save"]["contingency"]["url"],
        data={
            "project": rec.project_code,
            "kind": "capex",
            "contingency_pct": "10",
            "clear": "false",
            "csrf_token": cl2["save"]["contingency"]["csrf_token"],
            "content_hash": cl2["save"]["content_hash"],
            "workbook_version": cl2["save"]["workbook_version"],
        },
    ).status_code == 200

    cl3 = client.get("/v2/model-react/costlines", params={"sheet": "capex", "project": rec.project_code}).json()
    c06_lines = [pl for pl in cl3["projection"]["lines"] if pl["category"] == "C.06" and pl["active"] and float(pl["amount_keur"] or 0) > 0]
    c01_line = next(pl for pl in cl3["projection"]["lines"] if pl["sub_line_id"] == ln_c01_base["sub_line_id"])
    assert len(c06_lines) == 2
    expected_elig_basis = float(cl3["projection"]["saved_total_keur"])

    _, pi_full = _effective_pi(rec)
    assert pi_full.capex.insurances.amount_keur == 320.0
    assert pi_full.capex.contingencies.amount_keur == pytest.approx(expected_elig_basis * 0.10)

    # 2a) Partially profiled positive leaves in C.06 fail closed
    partial_doc = {"version": 1, "profiles": [{"item_key": c06_lines[0]["finco_display_code"], "shape": "MILESTONE", "explicit_percent": [], "milestone_month": 1}]}
    with pytest.raises(CapexProfileBindingError) as exc_partial:
        bind_inputs(pi_full, partial_doc, project_id=rec.project_id)
    assert exc_partial.value.code == "CAPEX_PLACEHOLDER_EXPLICIT_TIMING_REQUIRED"

    # 2b) Profiling only normal category C.01 while C.06 > 0 is unprofiled also fails closed
    normal_only_doc = {"version": 1, "profiles": [{"item_key": c01_line["finco_display_code"], "shape": "MILESTONE", "explicit_percent": [], "milestone_month": 1}]}
    with pytest.raises(CapexProfileBindingError) as exc_normal:
        bind_inputs(pi_full, normal_only_doc, project_id=rec.project_id)
    assert exc_normal.value.code == "CAPEX_PLACEHOLDER_EXPLICIT_TIMING_REQUIRED"

    # 3) All positive C.06 leaves explicitly profiled + C.13 = 10%: temporary zero copy never leaks
    complete_doc = {
        "version": 1,
        "profiles": [
            {"item_key": pl["finco_display_code"], "shape": "MILESTONE", "explicit_percent": [], "milestone_month": idx + 1}
            for idx, pl in enumerate(c06_lines)
        ],
    }
    expected_dates = derive_construction_financing(
        dataclasses.replace(pi_full, capex=dataclasses.replace(pi_full.capex, insurances=dataclasses.replace(pi_full.capex.insurances, amount_keur=0.0)))
    )
    bound_res = bind_inputs(pi_full, complete_doc, project_id=rec.project_id)
    assert bound_res.inputs.capex.insurances.amount_keur == 320.0
    assert bound_res.inputs.capex.contingencies.amount_keur == pytest.approx(expected_elig_basis * 0.10)
    grid = bound_res.bound.evidence.grid
    assert grid.starts[0] == expected_dates.periods[0].start_date
    for p_idx, sem_period in enumerate(expected_dates.periods):
        first_m = next(k for k, p in enumerate(grid.month_to_period) if p == p_idx)
        assert grid.starts[first_m] == sem_period.start_date
        assert grid.ends[grid.period_last_month[p_idx]] == sem_period.end_date

    from app.capex_profiles.service import save_profiles
    ws3 = client.get("/v2/model-react/workspace", params={"project": rec.project_code}).json()["workbook"]
    save_profiles(
        owner="finco56-u1",
        project_id=rec.project_id,
        expected_hash=cl3["save"]["content_hash"],
        expected_scenario_id=ws3["scenario_id"] or "",
        raw=_json.dumps(complete_doc),
    )
    wb3 = client.get("/v2/model-react/workspace", params={"project": rec.project_code}).json()["workbook"]
    r_ok = post_valid_csrf(
        client,
        "/v2/workbook/run",
        headers={"HX-Request": "true"},
        data={"project": rec.project_code, "content_hash": wb3["composite_hash"], "workbook_version": wb3["version"]},
    )
    assert r_ok.status_code == 200 and r_ok.headers.get("X-Finco-Run-Outcome") != "FAILED"
    rr_ok = get_run_history("finco56-u1", rec.project_id)[0]
    cb = rr_ok.financial_statements["construction_bridge"]
    assert abs(float(cb["summary"]["sources_uses_residual_keur"])) <= 1e-6
    hard_capex = sum(float(p["hard_capex_uses_keur"] or 0.0) for p in cb["periods"])
    assert hard_capex == pytest.approx(expected_elig_basis * 1.10, abs=0.05)
    op_bs = next(p for p in rr_ok.financial_statements["balance_sheet"]["periods"] if not p["is_construction"])
    # Gross fixed assets must reflect full C.06 + C.13 (temporary pi_for_derive zero copy never reaches asset/tax base)
    assert float(op_bs["gross_fixed_assets_keur"]) > base_gfa + 320.0

    # 4) Clearing the profile while C.06 > 0 fails closed again
    ws4 = client.get("/v2/model-react/workspace", params={"project": rec.project_code}).json()["workbook"]
    cl4 = client.get("/v2/model-react/costlines", params={"sheet": "capex", "project": rec.project_code}).json()
    save_profiles(
        owner="finco56-u1",
        project_id=rec.project_id,
        expected_hash=cl4["save"]["content_hash"],
        expected_scenario_id=ws4["scenario_id"] or "",
        raw=_json.dumps({"version": 1, "profiles": []}),
    )
    wb4 = client.get("/v2/model-react/workspace", params={"project": rec.project_code}).json()["workbook"]
    r_cleared = post_valid_csrf(
        client,
        "/v2/workbook/run",
        headers={"HX-Request": "true"},
        data={"project": rec.project_code, "content_hash": wb4["composite_hash"], "workbook_version": wb4["version"]},
    )
    assert r_cleared.status_code == 422 or r_cleared.headers.get("X-Finco-Run-Outcome") == "FAILED"
