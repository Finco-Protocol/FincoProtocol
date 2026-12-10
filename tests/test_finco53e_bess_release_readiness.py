"""FINCO53E - Storage release-readiness fixes (closed-flag candidate; the release switch stays literal False in Git).

1. Save All enforces horizon > Senior tenor for a Storage Senior structure (single/batch already did; Run refused it before).
   All equity has no Senior tenor constraint. Other verticals keep their existing Save All contract.
2. Fixed sources (Senior commitment + share capital) larger than total Uses is a typed, actionable Run refusal with the exact
   excess, for itemized AND total-only costs; nothing is plugged or re-sized; the previous Last Run stays intact. The actual
   boundary is proven with an all-equity pair (no Senior: the template share capital alone against Uses).
3. While ITEMIZED is active the generic CAPEX/OPEX grid rows are inactive (read-only, no amount, explicit reason), the generic
   writers refuse total-only cost inputs (no second mutable authority), and the raw cost document is never a generic field.
The switch is opened only inside the tests (``released`` fixture, as in FINCO53/53A-D). Synthetic data only.
"""
from __future__ import annotations

import re
from decimal import Decimal

import pytest

from tests.test_finco53_bess_creator_lifecycle import released, _projection, USER  # noqa: F401
from tests.test_model_decision_workspace_v2 import env  # noqa: F401
from tests.test_finco53d_bess_cost_categories import (
    _prepare, _save_costs, _doc, _n_periods, _history, _ws, _all_equity, _costs)
from tests.bess_run_confirmation import run_confirmed, run_storage as run

TEMPLATE_SHARE_CAPITAL = Decimal("500")


def _save_all(env, record, cells, request_id):
    from app.v2.save_all_commands import SaveAllInput, save_all
    from tests.test_model_financing_f2 import _workbook_tokens
    tokens = _workbook_tokens(env, record.project_code)
    return save_all(project_record=record, user_id=USER, data=SaveAllInput(
        request_id=request_id, workbook_version=tokens["workbook_version"], content_hash=tokens["content_hash"],
        scenario_id=None, cells=tuple(cells), contracts_json=None, contracts_base_token=None, profile_json=None,
        profile_base_token=None, opex_annual_exceptions_json=None, opex_annual_exceptions_base_token=None, cost_lines=()))


def _equal_profile(n):
    prof = [round(100.0 / n, 6)] * n
    prof[-1] = round(100.0 - sum(prof[:-1]), 6)
    return prof


def _itemized(env, record, total, opex=8):
    """One depreciable battery line of ``total`` kEUR paid evenly over construction, one fixed O&M line."""
    _save_costs(env, record, _doc({"battery": (total, "bess_cells", 12, _equal_profile(_n_periods(env, record)))},
                                  {"fixed_om": (opex, 2)}))


# ------------------------------------------------------------------------------------------------ 1. Save All horizon / tenor

def test_save_all_refuses_a_storage_senior_tenor_not_shorter_than_the_horizon_and_all_equity_is_exempt(released):
    env = released
    from app.workbook.update_service import FieldValidationError
    record = _prepare(env, "Save All tenor")                                   # horizon 6, tenor 5, Senior 60 %
    before = dict(_ws(record).draft_snapshot)
    for i, cells in enumerate(([("debt.senior.tenor_years", "6")], [("debt.senior.tenor_years", "9")],
                               [("project_setup.technical.horizon_years", "5")])):
        with pytest.raises(FieldValidationError, match="DEBT_TENOR_EXCEEDS_HORIZON"):
            _save_all(env, record, cells, f"tenor-refuse-{i:04d}")
        snap = _ws(record).draft_snapshot
        assert (snap["tenor_years"], snap["horizon_years"]) == (before["tenor_years"], before["horizon_years"])  # nothing written
    _save_all(env, record, [("debt.senior.tenor_years", "4")], "tenor-ok-00001")  # strictly shorter is accepted
    assert _ws(record).draft_snapshot["tenor_years"] == "4"
    # All equity: no Senior facility, so no Senior tenor constraint.
    _all_equity(env, record)
    _save_all(env, record, [("debt.senior.tenor_years", "9")], "tenor-ae-000001")
    assert _ws(record).draft_snapshot["tenor_years"] == "9"


def test_the_storage_save_all_tenor_rule_does_not_touch_other_verticals():
    from app.workbook.bess_config import validate_proposed_storage_financing
    for vertical in ("Solar", "Wind", "Data Center", "EV Charging"):
        validate_proposed_storage_financing({"project_type": vertical, "horizon_years": "5", "tenor_years": "10",
                                             "gearing_pct": "60"})                     # existing contract: unchanged here


# ------------------------------------------------------------------------- 2. fixed sources > Uses: typed refusal + boundary

def _excess(text):
    m = re.search(r"exceed total project Uses by ([0-9,]+\.[0-9]{2}) kEUR", text)
    return Decimal(m.group(1).replace(",", "")) if m else None


def _refused_run(env, record):
    response = run_confirmed(env, record.project_code)
    assert "G2A_FIXED_SOURCES_EXCEED_TOTAL_PROJECT_USES" in response.text, response.text[:1500]
    assert "Nothing was reduced or re-sized automatically" in response.text
    assert "integrity checks stopped" not in response.text                     # never the generic fail-closed sentence
    return response


def test_small_itemized_uses_under_senior_are_a_typed_refusal_and_keep_the_previous_last_run(released):
    env = released
    record = _prepare(env, "Fixed sources itemized", gearing="60", cit="25")
    _itemized(env, record, 5000)
    ws1, _ = run(env, record)
    summary = dict(ws1.last_runtime_summary)
    # The committed case satisfies the stack identity the refusal enforces: Uses - Senior - share capital >= 0.
    k = summary.get("kpis") or summary
    uses = Decimal(str(k.get("total_project_uses_keur") or summary.get("total_project_uses_keur")))
    senior = Decimal(str(k.get("senior_debt_keur") or summary.get("senior_debt_keur")))
    assert uses - senior - TEMPLATE_SHARE_CAPITAL >= 0, (uses, senior)
    _itemized(env, record, 850)                                                   # 60 % Senior + 500 fixed > ~850 Uses
    response = _refused_run(env, record)
    assert _excess(response.text) is not None and _excess(response.text) > 0
    assert _history(record) == 1 and _ws(record).last_runtime_summary == summary  # previous Last Run untouched


def test_small_total_only_uses_under_senior_are_the_same_typed_refusal(released):
    env = released
    from app.persistence.workspace_repository import save_workspace_state
    record = _prepare(env, "Fixed sources total-only", gearing="60", cit="25")
    w = _ws(record)
    snap = dict(w.draft_snapshot, capex_production_units_keur="500", capex_epc_other_keur="350",
                capex_epc_contract_keur="0", capex_ops_prep_keur="0")
    # FINCO53N: each side keeps the rate lineage exactly as stored (the draft holds it JSON-encoded by input_set,
    # the saved snapshot as a dict); a raw copy of one into the other is a lineage replacement and is refused.
    saved_snap = dict(snap)
    if "_finval_interest_rate_origin" in w.saved_snapshot:
        saved_snap["_finval_interest_rate_origin"] = w.saved_snapshot["_finval_interest_rate_origin"]
    save_workspace_state(user_id=USER, project_id=record.project_id, project_code=record.project_code, draft_snapshot=snap,
                         saved_snapshot=saved_snap, last_runtime_snapshot={}, last_runtime_summary={}, governance_state={})
    _, costs = _costs(env, record)
    assert costs["mode"] == "TOTAL_ONLY" and costs["effective"]["hard_capex_total_keur"] == 850.0, costs["effective"]
    _refused_run(env, record)
    assert _history(record) == 0


def test_the_boundary_is_share_capital_against_uses_without_senior_debt(released):
    """All equity (no Senior): refusal iff the fixed 500 kEUR share capital exceeds Uses; the reported excess is exact."""
    env = released
    ok = _prepare(env, "Boundary above", gearing="60", cit="25")
    _all_equity(env, ok)
    _itemized(env, ok, 600, opex=1)
    ws_ok, _ = run(env, ok)
    k = ws_ok.last_runtime_summary.get("kpis") or ws_ok.last_runtime_summary
    uses_ok = Decimal(str(k.get("total_project_uses_keur") or ws_ok.last_runtime_summary.get("total_project_uses_keur")))
    non_capex_uses = uses_ok - Decimal("600")                                     # identical for the twin (same dates/fees)
    assert uses_ok >= TEMPLATE_SHARE_CAPITAL
    low = _prepare(env, "Boundary below", gearing="60", cit="25")
    _all_equity(env, low)
    _itemized(env, low, 400, opex=1)
    response = _refused_run(env, low)
    oracle = TEMPLATE_SHARE_CAPITAL - (Decimal("400") + non_capex_uses)
    assert oracle > 0 and abs(_excess(response.text) - oracle) <= Decimal("0.01"), (_excess(response.text), oracle)
    assert _history(low) == 0


def test_engine_failure_message_is_typed_for_the_storage_fixed_sources_case_only():
    from app.v2.router import _engine_failure_message
    err = ValueError(
        "PR8_CLEAN_ENGINE_FAIL_CLOSED: ValueError: G2A_FIXED_SOURCES_EXCEED_TOTAL_PROJECT_USES: funding excess=160.000000000 kEUR")
    text = _engine_failure_message(err, storage=True)
    assert "by 160.00 kEUR" in text and "(Reference: G2A_FIXED_SOURCES_EXCEED_TOTAL_PROJECT_USES)" in text
    assert "share capital is a fixed template amount" in text
    # Other verticals keep their existing (generic fail-closed) presentation; the Storage wording never leaks to them.
    assert _engine_failure_message(err) == _engine_failure_message(ValueError("PR8_CLEAN_ENGINE_FAIL_CLOSED: other"))
    assert "template amount" not in _engine_failure_message(err)
    assert _engine_failure_message(ValueError("PR8_CLEAN_ENGINE_FAIL_CLOSED: other")).startswith("The model's integrity checks")


# ------------------------------------------------------------------------- 3. inactive generic grid + no second authority

def _grid(env, record):
    body = env.client.get("/v2/model-react/inputs", params={"project": record.project_code}).json()
    assert body.get("ok") is True, body
    return {s["section_id"]: s for s in body["grid"]["sections"]}


def _rows(section):
    return [r for c in section["categories"] for r in c["rows"]]


def test_itemized_marks_the_generic_cost_grid_inactive_and_refuses_total_only_writes(released):
    env = released
    from tests.test_model_financing_f2 import save as save_any
    from app.workbook.update_service import FieldValidationError
    record = _prepare(env, "Inactive grid")
    grid = _grid(env, record)
    assert any(r["editable"] for r in _rows(grid["capex"]))                     # total-only: generic cost rows are the authority
    fields = env.client.get("/v2/model-react/fields/project_setup", params={"project": record.project_code}).json()["fields"]
    assert "project_setup.bess.cost_items" not in {f["field_id"] for f in fields}  # the raw document is never a generic field
    _itemized(env, record, 5000)
    grid = _grid(env, record)
    for sid in ("capex", "opex"):
        cats = grid[sid]["categories"]
        inactive = [c for c in cats if c["total_display"] == "Inactive"]
        model = [c for c in cats if c["total_display"] != "Inactive"]
        assert inactive, cats[:3]
        for c in inactive:                       # input-owned slots the itemized lines replace: no amount, no editor, explicit reason
            assert all(not r["editable"] and r["value"] == "" and r["field_id"] == "" for r in c["rows"]), c
            assert all(r["reason"].startswith("Inactive: itemized Storage cost lines") for r in c["rows"])
        for c in model:                          # engine-calculated rows (IDC, fees, reserves) are still used by the Run
            assert all(r["reason"] == "Calculated by the model" and not r["editable"] for r in c["rows"]), c
    capex_model = [c for c in grid["capex"]["categories"] if c["total_display"] != "Inactive"]
    assert capex_model, "financing / reserve rows must stay visible as model-calculated values"
    before = dict(_ws(record).draft_snapshot)
    single = save_any(env, record, "999", field="capex.C.production_units")
    assert "BESS_COST_TOTAL_ONLY_INACTIVE" in single.text, single.text[:600]
    with pytest.raises(FieldValidationError, match="BESS_COST_TOTAL_ONLY_INACTIVE"):
        _save_all(env, record, [("capex.C.production_units", "1")], "inactive-cost-01")
    after = _ws(record).draft_snapshot
    assert (after.get("opex_y1_keur"), after.get("capex_production_units_keur")) == (
        before.get("opex_y1_keur"), before.get("capex_production_units_keur"))
    # Back to total-only (explicit preview + acknowledgment): the generic rows are the authority again and writable.
    _save_costs(env, record, _doc(mode="TOTAL_ONLY"))
    assert any(r["editable"] for r in _rows(_grid(env, record)["capex"]))
    _save_all(env, record, [("capex.C.production_units", "3100")], "inactive-cost-02")
    assert float(_ws(record).draft_snapshot["capex_production_units_keur"]) == 3100.0
