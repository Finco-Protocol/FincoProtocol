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
    from app.capex_profiles.binding import BindingUnsupported
    from financial_engine.financing.generic_product_policy import derive_construction_financing

    for fc, cod, months in (
        (date(2028, 6, 30), date(2029, 12, 30), 18),  # <7d Dec31 COD roll
        (date(2027, 12, 31), date(2029, 1, 31), 13),  # 31 -> 30 clamping across Jun
        (date(2028, 2, 29), date(2029, 2, 28), 12),   # leap day to non-leap day
        (date(2027, 12, 31), date(2029, 6, 30), 18),  # clean 18m baseline
    ):
        base = pf.create_generic_wind_reference()
        import dataclasses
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
    import dataclasses
    base = pf.create_generic_wind_reference()
    bad_pi = dataclasses.replace(
        base,
        info=dataclasses.replace(base.info, financial_close=date(2028, 6, 30), cod_date=date(2029, 12, 30), construction_months=18),
    )
    with pytest.raises(BindingUnsupported):
        month_grid(derive_construction_financing(bad_pi), 17)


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
    assert LEDGER_SHA256 == "b5406e61502edb48bfc29efbe396331f7f2c3bd9d46c38abd0e013e2906c6c6b"
    client = finco56_app.client

    # Scalar helper activates multiple Unused slots cleanly
    wind_pi = pf.create_generic_wind_reference()
    scalar_pi = _apply_scalar_capex(wind_pi, {"ops_prep": 120.0, "insurances": 240.0, "lease_tax": 180.0})
    names = {getattr(scalar_pi.capex, k).name for k in ("ops_prep", "insurances", "lease_tax")}
    assert "Unused" not in names and len(names) == 3

    # Full HTTP edit + save + run on seeded Wind project across Unused categories C.04, C.06, C.07, C.09, C.14
    rec = create_reference_seeded_project(
        user_id="finco56-u1",
        requested_name="Wind Unused Check",
        capacity_mw=20,
        template_source="generic_wind_reference",
    )
    cl = client.get("/v2/model-react/costlines", params={"sheet": "capex", "project": rec.project_code}).json()
    assert cl["ok"] is True
    by_cat = {ln["category"]: ln for ln in cl["lines"] if ln["active"]}
    edits = []
    for cat, amt in (("C.04", "110"), ("C.06", "220"), ("C.07", "330"), ("C.09", "440"), ("C.14", "150")):
        ln = by_cat[cat]
        edits.append({
            "kind": "capex",
            "sub_line_id": ln["sub_line_id"],
            "label": ln["label"],
            "amount_keur": amt,
            "row_version": ln["row_version"],
        })

    import json as _json
    save_r = client.post(
        cl["save"]["url"],
        data={
            "project": rec.project_code,
            "sheet": "capex",
            "csrf_token": cl["save"]["csrf_token"],
            "content_hash": cl["save"]["content_hash"],
            "workbook_version": cl["save"]["workbook_version"],
            "payload": _json.dumps(edits),
        },
        headers={"Accept": "application/json"},
    )
    assert save_r.status_code == 200
    cl_after = client.get("/v2/model-react/costlines", params={"sheet": "capex", "project": rec.project_code}).json()
    by_cat_after = {ln["category"]: ln for ln in cl_after["lines"] if ln["active"]}
    assert by_cat_after["C.06"]["amount_keur"] == pytest.approx(220.0)

    wb = client.get("/v2/model-react/workspace", params={"project": rec.project_code}).json()["workbook"]
    run_r = post_valid_csrf(
        client,
        "/v2/workbook/run",
        headers={"HX-Request": "true"},
        data={"project": rec.project_code, "content_hash": wb["composite_hash"], "workbook_version": wb["version"]},
    )
    assert run_r.status_code == 200 and run_r.headers.get("X-Finco-Run-Outcome") != "FAILED"

    stmts = client.get("/v2/model-react/statements", params={"project": rec.project_code}).json()
    assert stmts["state"] == "CURRENT"


def test_eng03_contingency_react_api_guards_and_save_not_run(finco56_app):
    client = finco56_app.client
    rec = create_reference_seeded_project(
        user_id="finco56-u1",
        requested_name="Wind Contingency",
        capacity_mw=20,
        template_source="generic_wind_reference",
    )

    opex_cl = client.get("/v2/model-react/costlines", params={"sheet": "opex", "project": rec.project_code}).json()
    cont = opex_cl["contingency"]
    assert cont["target"] == "B.13"
    assert cont["source"] == "reference_amount"
    assert cont["editable"] is True
    assert cont["reference_pct"] == pytest.approx(6.0)

    # Protected reference rejected (403)
    ref_cl = client.get("/v2/model-react/costlines", params={"sheet": "opex", "project": finco56_app.ref_code}).json()
    assert ref_cl["contingency"]["editable"] is False
    ref_post = client.post(
        "/v2/model-react/costlines/contingency",
        data={
            "project": finco56_app.ref_code,
            "kind": "opex",
            "contingency_pct": "5",
            "csrf_token": ref_cl["contingency"]["csrf_token"],
            "content_hash": ref_cl["contingency"]["content_hash"],
            "workbook_version": ref_cl["contingency"]["workbook_version"],
        },
    )
    assert ref_post.status_code == 403

    # Unauthenticated -> 401
    with TestClient(finco56_app.app) as anon:
        r401 = anon.post("/v2/model-react/costlines/contingency", data={"project": rec.project_code, "kind": "opex", "contingency_pct": "5"})
        assert r401.status_code == 401

    # Bad CSRF -> 403
    r_csrf = client.post(
        "/v2/model-react/costlines/contingency",
        data={
            "project": rec.project_code,
            "kind": "opex",
            "contingency_pct": "5",
            "csrf_token": "bad-token",
            "content_hash": cont["content_hash"],
            "workbook_version": cont["workbook_version"],
        },
    )
    assert r_csrf.status_code == 403

    # Invalid percentage -> 422
    for bad in ("-1", "105", "abc"):
        r_bad = client.post(
            "/v2/model-react/costlines/contingency",
            data={
                "project": rec.project_code,
                "kind": "opex",
                "contingency_pct": bad,
                "csrf_token": cont["csrf_token"],
                "content_hash": cont["content_hash"],
                "workbook_version": cont["workbook_version"],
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

    # Re-fetch tokens and set OPEX B.13 = 8.5%: rotates CAS hash, marks Run STALE (Save != Run)
    opex2 = client.get("/v2/model-react/costlines", params={"sheet": "opex", "project": rec.project_code}).json()
    cont2 = opex2["contingency"]
    saved = client.post(
        "/v2/model-react/costlines/contingency",
        data={
            "project": rec.project_code,
            "kind": "opex",
            "contingency_pct": "8.5",
            "csrf_token": cont2["csrf_token"],
            "content_hash": cont2["content_hash"],
            "workbook_version": cont2["workbook_version"],
        },
    )
    assert saved.status_code == 200
    body = saved.json()
    assert body["contingency"]["pct"] == pytest.approx(8.5)
    assert body["contingency"]["source"] == "project"
    assert body["content_hash"] != cont2["content_hash"]

    # Stale old CAS hash rejected (409)
    r_stale = client.post(
        "/v2/model-react/costlines/contingency",
        data={
            "project": rec.project_code,
            "kind": "opex",
            "contingency_pct": "4.0",
            "csrf_token": cont2["csrf_token"],
            "content_hash": cont2["content_hash"],
            "workbook_version": cont2["workbook_version"],
        },
    )
    assert r_stale.status_code == 409

    # Statements still STALE until explicit Run
    stmts_before = client.get("/v2/model-react/statements", params={"project": rec.project_code}).json()
    assert stmts_before["state"] == "STALE"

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
        "/v2/model-react/costlines/contingency",
        data={
            "project": rec.project_code,
            "kind": "opex",
            "clear": "true",
            "csrf_token": opex3["contingency"]["csrf_token"],
            "content_hash": opex3["contingency"]["content_hash"],
            "workbook_version": opex3["contingency"]["workbook_version"],
        },
    )
    assert cleared.status_code == 200
    assert cleared.json()["contingency"]["pct"] is None
    assert cleared.json()["contingency"]["source"] == "reference_amount"


# ── 3. TB-01 / TB-02 / TB-03 Persistence, Decimal Checks & Legacy Compatibility

@pytest.mark.parametrize("kind", ["solar", "wind", "data_center", "ev_charging"])
def test_tb01_tb02_tb03_complete_serialization_reconciliation_and_flag_closure(kind):
    import app.v2.bess_candidate_router as bess_ui
    import app.workbook.bess_config as bess_cfg
    from app.services.clean_presentation_adapter import build_clean_waterfall_view

    assert bess_cfg.ACTIVATION_ENABLED is False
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
