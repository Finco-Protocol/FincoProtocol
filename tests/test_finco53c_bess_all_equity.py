"""FINCO53C - explicit all-equity (no Senior facility) Storage financing candidate (release switch stays literal False).

The switch is opened only inside these tests (``released`` fixture, as in FINCO53/53A). Save goes through the canonical typed
field services, Run through the production route. The structure is an explicit typed selection
(``project_setup.bess.financing_mode = ALL_EQUITY``) saved together with an explicit 0 % gearing; it is never inferred from a
missing gearing, an unselected 0 % or a failed Senior sizing (``NO_DEBT_CAPACITY`` stays a refusal).
"""
import json
from datetime import date
from decimal import Decimal

import pytest

from tests.test_finco53_bess_creator_lifecycle import released, _projection, _save, USER  # noqa: F401
from tests.test_finco53a_bess_export import _project
from tests.test_finco53a_bess_independent_oracle import xirr
from tests.test_model_decision_workspace_v2 import env  # noqa: F401
from tests.test_model_financing_f2 import save as save_field, _workbook_tokens
from tests.bess_run_confirmation import run_storage as run, run_confirmed, refusal_digest, save_confirmation

MODE = "project_setup.bess.financing_mode"
GEARING = "debt.senior.gearing_pct"
NA = "NOT_APPLICABLE_NO_SENIOR_DEBT"


def _prepare(env, name, *, price_multiplier=3.0, gearing="60", horizon="6", tenor="5"):
    record = _project(env, name)
    from app.persistence.workspace_repository import get_workspace_state, save_workspace_state
    ws = get_workspace_state(USER, record.project_id)
    snap = dict(ws.draft_snapshot)
    snap.update(cod_date="2028-01-01", construction_months="12", horizon_years=horizon, tariff_eur_mwh="0", ppa_term_years="0",
                p50_hours="0", opex_y1_keur="20", gearing_pct=gearing, interest_rate_pct="5.5", tenor_years=tenor,
                target_dscr="1.3", tax_corporate_rate_pct="25")     # D2-M: explicit CIT (template default is refused)
    save_workspace_state(user_id=USER, project_id=record.project_id, project_code=record.project_code, draft_snapshot=snap,
                         saved_snapshot=snap, last_runtime_snapshot={}, last_runtime_summary={}, governance_state={})
    p = _projection(env, record)
    for row in p["contract"]["configuration"]["dispatch"]:
        row["sell_price_eur_mwh"] = float(row["sell_price_eur_mwh"]) * price_multiplier
    p["contract"]["variable_om_eur_per_dc_mwh"] = 0.25
    assert _save(env, record, p["contract"], p).status_code == 303
    return record


def _batch(env, record, updates):
    """Canonical typed batch Save (the Changes drawer / Save All service), CAS and scenario pinned."""
    from app.persistence.workspace_repository import get_workspace_state
    from app.persistence.projects_repository import get_project_by_code
    from app.workbook.update_service import WorkbookUpdateService
    from app.workbook.registry import WORKBOOK
    ws = get_workspace_state(USER, record.project_id)
    tokens = _workbook_tokens(env, record.project_code)
    return WorkbookUpdateService.apply_batch_draft_update(
        ws=ws, updates=updates, content_hash=tokens["content_hash"], workbook_version=WORKBOOK.version,
        expected_scenario_id=ws.active_scenario_id, project_record=get_project_by_code(USER, record.project_code),
        actor_user_id=USER)


def _draft(record):
    from app.persistence.workspace_repository import get_workspace_state
    return dict(get_workspace_state(USER, record.project_id).draft_snapshot)


def _all_equity(env, record):
    _batch(env, record, [(MODE, "ALL_EQUITY"), (GEARING, "0")])
    draft = _draft(record)
    assert draft["bess_financing_mode"] == "ALL_EQUITY" and float(draft["gearing_pct"]) == 0.0


def _assert_applicable_balance_checks(periods):
    assert any(not row["is_construction"] for row in periods), "no operating balance-sheet periods"
    for row in periods:
        residual = row["balance_check_keur"]
        if row["is_construction"] and residual is None:
            continue  # legitimately unposted construction period
        assert isinstance(residual, (int, float)) and not isinstance(residual, bool), row["period_index"]
        assert abs(residual) <= 0.006, (row["period_index"], residual)


def test_all_equity_balance_check_requires_present_operating_residual():
    rows = [{"period_index": 1, "is_construction": True, "balance_check_keur": None},
            {"period_index": 2, "is_construction": False, "balance_check_keur": 0.0}]
    _assert_applicable_balance_checks(rows)
    for bad in (None, float("nan"), 0.02, -0.02):
        rows[-1]["balance_check_keur"] = bad
        with pytest.raises(AssertionError):
            _assert_applicable_balance_checks(rows)


def _assert_all_equity_run(ws):
    rs = ws.last_runtime_summary
    structure = rs["bess_financing_structure"]
    assert structure["mode"] == "ALL_EQUITY" and structure["senior_facility"] == "NONE"
    for key in ("min_dscr", "avg_dscr", "min_llcr", "plcr", "target_dscr", "min_rolling_llcr", "llcr_contractual_maturity"):
        assert rs[key] is None and structure["metric_status"][key] == NA, key      # never 0, inf or "compliant"
    assert rs["senior_debt_keur"] == 0.0 and rs["total_senior_ds_keur"] == 0.0
    fe = rs["financing_evidence"]
    uses = rs["total_project_uses_keur"]
    assert rs["sponsor_equity_sources_keur"] == pytest.approx(uses, abs=1e-6)        # 100 % ordinary equity
    for row in fe["construction_funding"]["periods"]:
        assert row["senior_draw_keur"] == 0.0 and row["shl_cash_draw_keur"] == 0.0
        assert row["sources_uses_difference_keur"] == 0.0                              # no plug
    assert rs["derived_shl_cash_keur"] in (0, 0.0, None)
    for row in ws.last_debt_schedule["periods"]:
        if row["is_operation"]:
            # zero inside the (unused) tenor window, explicitly absent (None) after it - never a non-zero value
            for key in ("senior_balance_keur", "senior_ds_keur", "senior_interest_keur", "senior_principal_keur", "dsra_balance_keur"):
                assert row[key] in (0.0, None), (row["period"], key, row[key])
            assert row["dscr"] is None
    _assert_applicable_balance_checks(ws.last_financial_statements["balance_sheet"]["periods"])
    for row in ws.last_financial_statements["balance_sheet"]["periods"]:
        assert float(row.get("senior_balance_keur") or 0) == 0.0
    for row in ws.last_financial_statements["pnl"]["periods"]:
        assert float(row.get("senior_interest_expense_keur") or 0) == 0.0
    summary = ws.last_sponsor_schedule["summary"]
    assert summary["terminal_financial_state"]["senior"]["status"] == "NOT_APPLICABLE"
    flows = sorted((date.fromisoformat(str(r["date"])), float(r["total_sponsor_net_cashflow_keur"]))
                   for r in ws.last_sponsor_schedule["periods"] if float(r["total_sponsor_net_cashflow_keur"]) != 0)
    assert abs(Decimal(str(round(xirr(flows), 9))) - Decimal(str(summary["total_sponsor_xirr"]))) <= Decimal("1e-6")
    contributed = -sum(f for _, f in flows if f < 0)
    assert contributed == pytest.approx(uses, abs=0.01)                               # dated equity injections = uses


def test_all_equity_profitable_run_and_same_project_leveraged(released):
    env = released
    leveraged = _prepare(env, "Levered battery")
    lev_ws, _ = run(env, leveraged)
    assert lev_ws.last_runtime_summary["senior_debt_keur"] > 0
    assert lev_ws.last_runtime_summary["bess_financing_structure"]["mode"] == "SENIOR_DEBT"

    equity = _prepare(env, "Equity battery")
    _all_equity(env, equity)
    ws, _ = run(env, equity)
    _assert_all_equity_run(ws)
    rs, lev = ws.last_runtime_summary, lev_ws.last_runtime_summary
    # Unlevered project flows do not depend on the financing structure; uses differ only by IDC/lender fees.
    assert rs["project_irr"] == pytest.approx(lev["project_irr"], abs=1e-9)
    assert rs["total_capex_keur"] == lev["total_capex_keur"]
    assert lev["total_project_uses_keur"] > rs["total_project_uses_keur"] == pytest.approx(rs["total_capex_keur"], abs=1e-6)
    assert rs["total_ebitda_keur"] == pytest.approx(lev["total_ebitda_keur"], abs=1e-6)


def test_no_facility_storage_run_does_not_depend_on_unused_tenor(released):
    """FIN-001: the official Save/confirm/Run path must not size a nonexistent loan."""
    env = released
    observed = []
    for tenor in ("2", "15"):
        record = _prepare(env, f"Three-year all-equity {tenor}", horizon="3", tenor=tenor)
        _all_equity(env, record)  # real typed Save admits both, without altering the unused field
        assert float(_draft(record)["tenor_years"]) == float(tenor)
        assert _history(record) == 0
        ws, _ = run(env, record)  # confirmation and explicit Run must preserve the same raw input
        assert _history(record) == 1
        assert float(_draft(record)["tenor_years"]) == float(tenor)
        _assert_all_equity_run(ws)
        assert ws.last_sponsor_schedule["summary"]["terminal_financial_state"]["senior"]["contractual_maturity_date"] is None
        observed.append((
            ws.last_financial_statements["pnl"]["periods"],
            ws.last_financial_statements["pf_cash_waterfall"]["periods"],
            [(p["date"], p["total_sponsor_net_cashflow_keur"]) for p in ws.last_sponsor_schedule["periods"]],
            ws.last_runtime_summary["project_irr"],
            ws.last_runtime_summary["equity_irr"],
        ))
    assert observed[0] == observed[1]
    # The same 15-year input becomes relevant on an explicit switch back to real debt.
    from app.workbook.update_service import FieldValidationError
    with pytest.raises(FieldValidationError, match="DEBT_TENOR_EXCEEDS_HORIZON"):
        _batch(env, record, [(MODE, "SENIOR_DEBT"), (GEARING, "60")])
    assert _draft(record)["bess_financing_mode"] == "ALL_EQUITY"
    assert _history(record) == 1


def test_loss_making_all_equity_run_is_not_a_debt_sizing_refusal(released):
    env = released
    record = _prepare(env, "Loss equity battery", price_multiplier=1.6)
    _all_equity(env, record)
    ws, _ = run(env, record)
    _assert_all_equity_run(ws)
    assert ws.last_runtime_summary["project_irr"] < 0


def test_failed_senior_sizing_stays_a_refusal_and_never_becomes_all_equity(released):
    env = released
    record = _prepare(env, "No capacity battery", price_multiplier=0.2)
    from app.persistence.run_history_repository import get_run_history
    before = len(get_run_history(USER, record.project_id))
    from tests.run_clone_csrf import post_valid_csrf
    response = run_confirmed(env, record.project_code, post=lambda: post_valid_csrf(
        env.client, "/v2/workbook/run", headers={"HX-Request": "true"},
        data=dict(project=record.project_code, **_workbook_tokens(env, record.project_code))))
    from app.persistence.workspace_repository import get_workspace_state
    ws = get_workspace_state(USER, record.project_id)
    assert not ws.last_runtime_summary and len(get_run_history(USER, record.project_id)) == before
    assert "Last Run is unchanged" in response.text or "previous Last Run is unchanged" in response.text
    assert _draft(record).get("bess_financing_mode") in (None, "")                    # nothing was switched to all-equity


def test_save_gates_explicit_selection_and_zero_gearing(released):
    env = released
    record = _prepare(env, "Gate battery")
    from app.workbook.update_service import FieldValidationError
    before = _draft(record)
    # Unselected 0 % gearing keeps the existing refusal.
    with pytest.raises(FieldValidationError, match="ZERO_SENIOR_GEARING_NOT_SUPPORTED"):
        _batch(env, record, [(GEARING, "0")])
    # ALL_EQUITY with a positive gearing, or alone over the saved 60 %, is contradictory.
    with pytest.raises(FieldValidationError, match="BESS_ALL_EQUITY_REQUIRES_ZERO_GEARING"):
        _batch(env, record, [(MODE, "ALL_EQUITY"), (GEARING, "40")])
    with pytest.raises(FieldValidationError, match="BESS_ALL_EQUITY_REQUIRES_ZERO_GEARING"):
        _batch(env, record, [(MODE, "ALL_EQUITY")])
    r = save_field(env, record, "ALL_EQUITY", field=MODE)
    assert "BESS_ALL_EQUITY_REQUIRES_ZERO_GEARING" in r.text + r.headers.get("hx-trigger", "")
    assert _draft(record) == before                                                    # nothing written
    _all_equity(env, record)
    # Back to Senior + equity needs a positive gearing in the same Save.
    with pytest.raises(FieldValidationError, match="ZERO_SENIOR_GEARING_NOT_SUPPORTED"):
        _batch(env, record, [(MODE, "SENIOR_DEBT")])
    _batch(env, record, [(MODE, "SENIOR_DEBT"), (GEARING, "60")])
    assert _draft(record)["bess_financing_mode"] == "SENIOR_DEBT"


def test_run_refuses_an_all_equity_snapshot_with_positive_gearing(released):
    """A snapshot that bypassed Save (legacy/import) with ALL_EQUITY + gearing > 0 is refused at Run, never coerced."""
    env = released
    record = _prepare(env, "Contradiction battery")
    from app.persistence.workspace_repository import get_workspace_state, save_workspace_state
    ws = get_workspace_state(USER, record.project_id)
    snap = dict(ws.draft_snapshot, bess_financing_mode="ALL_EQUITY")
    save_workspace_state(user_id=USER, project_id=record.project_id, project_code=record.project_code, draft_snapshot=snap,
                         saved_snapshot=snap, last_runtime_snapshot={}, last_runtime_summary={}, governance_state={})
    from tests.run_clone_csrf import post_valid_csrf
    response = post_valid_csrf(env.client, "/v2/workbook/run", headers={"HX-Request": "true"},
                               data=dict(project=record.project_code, **_workbook_tokens(env, record.project_code)))
    assert "BESS_ALL_EQUITY_REQUIRES_ZERO_GEARING" in response.text          # this refusal, not the confirmation gate
    assert "BESS_RUN_CONFIRMATION_" not in response.text
    assert not get_workspace_state(USER, record.project_id).last_runtime_summary


def test_closed_switch_and_other_verticals_refuse_all_equity(env, monkeypatch):
    from app.workbook.bess_config import validate_proposed_financing_mode, financing_mode
    from app.workbook.update_service import FieldValidationError
    # FINCO53G: released - Storage accepts the explicit all-equity selection (the 0 % gearing rule is checked elsewhere) ...
    assert validate_proposed_financing_mode({"project_type": "Storage", "bess_financing_mode": "ALL_EQUITY"}) is True
    with monkeypatch.context() as closed:          # ... and refuses it after a rollback
        from tests.bess_rollback import close_storage
        close_storage(closed)
        with pytest.raises(FieldValidationError, match="BESS_FINANCIAL_ACTIVATION_RELEASE_CLOSED"):
            validate_proposed_financing_mode({"project_type": "Storage", "bess_financing_mode": "ALL_EQUITY"})
    for project_type in ("Solar", "Wind", "Data Center", "EV Charging"):
        with pytest.raises(FieldValidationError, match="BESS_FINANCING_MODE_STORAGE_ONLY"):
            validate_proposed_financing_mode({"project_type": project_type, "bess_financing_mode": "ALL_EQUITY"})
    assert validate_proposed_financing_mode({"project_type": "Solar"}) is False
    assert financing_mode({}) == financing_mode({"bess_financing_mode": "SENIOR_DEBT"}) == "SENIOR_DEBT"
    with pytest.raises(ValueError, match="BESS_FINANCING_MODE_INVALID"):
        financing_mode({"bess_financing_mode": "EQUITY_ONLY"})


def test_engine_mode_requires_exact_zero_gearing():
    from dataclasses import replace
    from app.project_factories import create_default_bess_project
    from finco_core.inputs._models import DebtSizingMode, GearingBasisMode
    from financial_engine.senior_debt.project_adapter import build_senior_debt_contract_from_project_inputs
    project = create_default_bess_project()
    bad = replace(project, financing=replace(project.financing, debt_sizing_mode=DebtSizingMode.NO_SENIOR_FACILITY,
                                             gearing_basis_mode=GearingBasisMode.TOTAL_PROJECT_USES, gearing_ratio=0.0001))
    with pytest.raises(ValueError, match="NO_SENIOR_FACILITY_REQUIRES_ZERO_GEARING"):
        build_senior_debt_contract_from_project_inputs(bad, ())


# ── FINCO53C D2/D4: explicit confirmation of the exact effective CAPEX / fixed OPEX / CIT inputs before a Storage Run ──

CONF = "project_setup.bess.run_confirmation"


def _history(record):
    from app.persistence.run_history_repository import get_run_history
    return len(get_run_history(USER, record.project_id))


def _post(env, record):
    from tests.bess_run_confirmation import post_storage_run
    return post_storage_run(env, record.project_code)


def test_storage_run_refused_until_exact_costs_and_tax_are_confirmed(released):
    env = released
    record = _prepare(env, "Confirm battery")
    response = _post(env, record)
    digest = refusal_digest(response.text)
    assert digest and "BESS_RUN_CONFIRMATION_REQUIRED" in response.text
    assert "CIT 25 %" in response.text and "hard CAPEX 5,000.000 kEUR" in response.text   # the effective values are shown
    assert "Generic tax template" in response.text and "Not a statutory" in response.text
    from app.persistence.workspace_repository import get_workspace_state
    assert not get_workspace_state(USER, record.project_id).last_runtime_summary and _history(record) == 0
    # A malformed or wrong confirmation is never accepted.
    from app.workbook.update_service import FieldValidationError
    with pytest.raises(FieldValidationError, match="BESS_RUN_CONFIRMATION_SCHEMA"):
        save_confirmation(env, record.project_code, "not-a-digest")
    with pytest.raises(FieldValidationError, match="BESS_RUN_CONFIRMATION_SCHEMA"):     # duplicate keys / old v1 shape
        save_confirmation(env, record.project_code, "", raw='{"version": 1, "digest": "' + "a" * 64 + '"}')
    save_confirmation(env, record.project_code, "0" * 64)
    stale = _post(env, record)
    assert "BESS_RUN_CONFIRMATION_STALE" in stale.text and _history(record) == 0
    assert refusal_digest(stale.text) == digest                       # same inputs, same digest (deterministic)
    save_confirmation(env, record.project_code, digest)
    ws, _ = run(env, record)
    conf = ws.last_runtime_summary["bess_run_confirmation"]
    assert conf["digest"] == digest and conf["cit_rate_pct"] == 25 and conf["hard_capex_total_keur"] == pytest.approx(5000.0)
    assert _history(record) == 1


@pytest.mark.parametrize("rate", ["0", "10", "25"])
def test_cit_change_invalidates_the_confirmation_and_binds_at_run(released, rate):
    env = released
    record = _prepare(env, f"CIT {rate} battery")
    run(env, record)                                                   # confirmed at the template 25 %
    from tests.test_model_financing_f2 import save as save_any
    assert save_any(env, record, "17", field="tax.assumptions.cit_rate_pct").status_code == 200
    changed = _post(env, record)
    assert "BESS_RUN_CONFIRMATION_STALE" in changed.text and "CIT 17 %" in changed.text and _history(record) == 1
    assert save_any(env, record, rate, field="tax.assumptions.cit_rate_pct").status_code == 200
    ws, rr = run(env, record)
    assert ws.last_runtime_summary["bess_run_confirmation"]["cit_rate_pct"] == float(rate)
    rows = ws.last_runtime_summary["financing_evidence"]["financial_core_v1"]["tax_provenance_v1"]["periods"]
    accrual = sum(float(r["cit_accrual_audit_keur"]) for r in rows)
    assert (accrual == 0.0) if rate == "0" else (accrual > 0.0)        # the confirmed rate is the rate the engine applied
    from app.persistence.workspace_repository import get_workspace_state
    assert float(get_workspace_state(USER, record.project_id).draft_snapshot["tax_corporate_rate_pct"]) == float(rate)   # persisted / reloads


def test_capex_change_invalidates_the_confirmation(released):
    env = released
    record = _prepare(env, "Capex battery")
    first, _ = run(env, record)
    from tests.test_model_financing_f2 import save as save_any
    assert save_any(env, record, "123", field="capex.C.grid_connection").status_code == 200
    changed = _post(env, record)
    assert "BESS_RUN_CONFIRMATION_STALE" in changed.text and _history(record) == 1
    assert refusal_digest(changed.text) != first.last_runtime_summary["bess_run_confirmation"]["digest"]


def test_variable_om_change_invalidates_the_confirmation(released):
    env = released
    record = _prepare(env, "Variable O&M battery")
    first, _ = run(env, record)
    assert first.last_runtime_summary["bess_run_confirmation"]["variable_om_eur_per_dc_mwh"] == pytest.approx(0.25)
    p = _projection(env, record)
    p["contract"]["variable_om_eur_per_dc_mwh"] = 40.0
    assert _save(env, record, p["contract"], p).status_code == 303
    changed = _post(env, record)
    import html
    assert "BESS_RUN_CONFIRMATION_STALE" in changed.text and "variable O&M 40 EUR/DC-MWh" in html.unescape(changed.text)
    assert _history(record) == 1
    ws, _ = run(env, record)
    assert ws.last_runtime_summary["bess_run_confirmation"]["variable_om_eur_per_dc_mwh"] == pytest.approx(40.0)


def test_run_confirmation_field_is_closed_with_the_release_switch(monkeypatch):
    from app.workbook import bess_config
    from app.workbook.update_service import WorkbookUpdateService
    from tests.bess_rollback import close_storage
    close_storage(monkeypatch)        # FINCO53G rollback rehearsal: the original closed-posture expectation, driven explicitly
    assert bess_config.ACTIVATION_ENABLED is False
    result = WorkbookUpdateService.validate_field_update(CONF, '{"version": 2, "scopes": {"base": "' + "a" * 64 + '"}}')
    assert result.error == "BESS_FINANCIAL_ACTIVATION_RELEASE_CLOSED" and result.typed_value is None


def test_confirmation_digest_covers_every_cost_and_tax_input():
    from app.project_factories import create_default_bess_project
    from dataclasses import replace
    from app.workbook.bess_config import run_confirmation_values, run_confirmation_digest
    base = create_default_bess_project()
    d0 = run_confirmation_digest(run_confirmation_values(base))
    assert d0 == run_confirmation_digest(run_confirmation_values(base))
    assert d0 != run_confirmation_digest(run_confirmation_values(replace(base, tax=replace(base.tax, corporate_rate=0.0))))
    assert d0 != run_confirmation_digest(run_confirmation_values(replace(base, tax=replace(base.tax, loss_carryforward_years=4))))
    item = base.capex.capex_items()[0]
    assert d0 != run_confirmation_digest(run_confirmation_values(replace(base, capex=_replace_item(base.capex, item, amount_keur=item.amount_keur + 1))))
    assert d0 != run_confirmation_digest(run_confirmation_values(replace(base, capex=_replace_item(base.capex, item, useful_life_override=7))))
    if base.opex:
        o = base.opex[0]
        assert d0 != run_confirmation_digest(run_confirmation_values(replace(base, opex=(replace(o, y1_amount_keur=o.y1_amount_keur + 1),) + tuple(base.opex[1:]))))


def _replace_item(capex, item, **changes):
    from dataclasses import fields, replace
    for f in fields(capex):
        if getattr(capex, f.name) is item:
            return replace(capex, **{f.name: replace(item, **changes)})
    raise AssertionError("capex item not found")


def test_all_equity_not_applicable_on_every_downstream_surface_and_history_is_immutable(released):
    """Persisted evidence, Debt metrics / credit decision, XLSX and History show N/A with the reason; the leveraged twin is unchanged."""
    env = released
    import io
    import openpyxl
    from tests.model_mutation_csrf import post_valid_mutation
    from app.export.bess_reporting import SHEET_BESS_ASSUMPTIONS
    from app.persistence.run_history_repository import get_run_history
    lev = _prepare(env, "Twin levered")
    lev_ws, _ = run(env, lev)
    assert lev_ws.last_runtime_summary["financing_evidence"]["bankability"]["dscr_debt_capacity_keur"] > 0
    assert lev_ws.last_debt_schedule["summary"]["target_dscr"] == 1.3
    record = _prepare(env, "Twin equity")
    _all_equity(env, record)
    ws, _ = run(env, record)
    bank = ws.last_runtime_summary["financing_evidence"]["bankability"]
    assert bank["dscr_debt_capacity_keur"] is None and bank["gearing_debt_capacity_keur"] is None
    assert bank["status"] == NA and bank["senior_facility"] == "NONE" and bank["binding_senior_constraint"] is None
    assert ws.last_debt_schedule["summary"]["target_dscr"] is None and ws.last_debt_schedule["summary"]["status"] == NA
    assert ws.last_debt_schedule["summary"]["periods_in_lockup"] is None
    decision = env.client.get("/v2/model-react/analysis/credit-decision", params={"project": record.project_code}).json()
    blob = json.dumps(decision)
    assert "NOT_APPLICABLE_NO_SENIOR_DEBT" in blob and '"sizing_target_dscr": 1.3' not in blob
    book = openpyxl.load_workbook(io.BytesIO(post_valid_mutation(env.client, "/v2/workbook/export",
                                                                 data={"project": record.project_code}).content), data_only=True)
    sheet = book[SHEET_BESS_ASSUMPTIONS]
    cells = {str(r[0].value): [c.value for c in r[1:4]] for r in sheet.iter_rows() if r[0].value}
    assert cells["Financing structure"][0] == "ALL_EQUITY -- no Senior facility"
    assert cells["min_dscr (coverage / lender metric)"][:2] == ["n/a", NA]
    lender = {str(r[0].value): r[1].value for r in book["Lender_Overview"].iter_rows() if r[0].value}
    assert lender["DSCR debt capacity"] == "n/a" and lender["Target DSCR (sizing)"] == "n/a"
    assert lender["Minimum DSCR"] == "n/a"
    # Model Quality: Senior checks are NOT_APPLICABLE with the reason (review finding: they read PASS / DSCR missing).
    from app.model_quality.projection import evaluate_workspace
    checks = {c.check_id: c for c in evaluate_workspace(ws, current_composite_hash=None).checks}
    for cid in ("QM-SD-005", "QM-SD-006", "QM-SD-007"):
        assert checks[cid].status.value == "NOT_APPLICABLE" and checks[cid].reason_code == NA, (cid, checks[cid])
    lev_checks = {c.check_id: c for c in evaluate_workspace(lev_ws, current_composite_hash=None).checks}
    assert lev_checks["QM-SD-005"].status.value == "PASS"                               # the leveraged twin is unaffected
    # History readback is immutable: a later draft change does not alter the committed Run.
    history = get_run_history(USER, record.project_id)
    frozen = json.dumps(history[0].runtime_summary, sort_keys=True, default=str)
    _batch(env, record, [(MODE, "SENIOR_DEBT"), (GEARING, "60")])
    assert json.dumps(get_run_history(USER, record.project_id)[0].runtime_summary, sort_keys=True, default=str) == frozen


def test_contradictory_engine_structure_evidence_is_a_typed_refusal_and_closes_the_reservation(released, monkeypatch):
    """Review finding (FINCO53C-B): the post-engine structure checks raised outside any handler (untyped 500, open
    reservation). Now: typed refusal, nothing committed, and the next Run is not blocked by a dangling reservation."""
    env = released
    record = _prepare(env, "Anomaly equity")
    _all_equity(env, record)
    from tests.bess_run_confirmation import confirm_through_offer, post_storage_run
    confirm_through_offer(env, record.project_code)
    from app.workbook import bess_config
    real = bess_config.run_financing_structure
    def anomaly(project, kpis):
        raise ValueError("NO_SENIOR_FACILITY_SENIOR_RESULT_NOT_ZERO:senior_debt_keur")
    monkeypatch.setattr(bess_config, "run_financing_structure", anomaly)
    refused = post_storage_run(env, record.project_code)
    assert "BESS_FINANCING_STRUCTURE_EVIDENCE_INVALID" in refused.text and refused.status_code < 500
    assert _history(record) == 0
    monkeypatch.setattr(bess_config, "run_financing_structure", real)
    ws, _ = run(env, record)
    assert ws.last_runtime_summary["bess_financing_structure"]["mode"] == "ALL_EQUITY" and _history(record) == 1


@pytest.mark.parametrize("change, code", [
    ({"capex": {"bank_fees_keur": 5.0}}, "BESS_ALL_EQUITY_LENDER_COSTS_NOT_SUPPORTED:bank_fees_keur"),
    ({"capex": {"idc_keur": 1.0, "commitment_fees_keur": 0.5}}, "BESS_ALL_EQUITY_LENDER_COSTS_NOT_SUPPORTED:idc_keur,commitment_fees_keur"),
    ({"capex": {"vat_costs_keur": 2.0}}, "BESS_ALL_EQUITY_LENDER_COSTS_NOT_SUPPORTED:vat_costs_keur"),
    ({"financing": {"junior_or_other_project_funding_keur": 100.0}}, "BESS_ALL_EQUITY_OTHER_DEBT_FUNDING_NOT_SUPPORTED"),
    ({"financing": {"sponsor_funding_mode": "SHARE_CAPITAL_THEN_SHL"}}, "BESS_ALL_EQUITY_SHL_OR_DSRA_NOT_SUPPORTED"),
])
def test_all_equity_refuses_lender_costs_and_debt_like_funding_instead_of_dropping_them(released, change, code):
    from app.workbook import bess_config
    """FINCO53C-C review hardening (Low): 'no fees / no other debt' held only by default values; now a guard."""
    from dataclasses import replace
    from app.persistence.workspace_repository import get_workspace_state
    from app.workbook.service import WorkbookService
    from finco_core.inputs._models import SponsorFundingMode
    env = released
    record = _prepare(env, "Guard equity")
    _all_equity(env, record)
    ws = get_workspace_state(USER, record.project_id)
    project = WorkbookService.build_draft_input_set_from_workspace(ws).to_projectinputs()
    raw = (ws.draft_snapshot or {})[bess_config.SNAPSHOT_KEY]
    assert bess_config.apply_config(project, raw, bess_config.ALL_EQUITY).financing.debt_sizing_mode.name == "NO_SENIOR_FACILITY"
    for part, values in change.items():
        values = {k: (SponsorFundingMode[v] if k == "sponsor_funding_mode" else v) for k, v in values.items()}
        project = replace(project, **{part: replace(getattr(project, part), **values)})
    with pytest.raises(ValueError, match=code):
        bess_config.apply_config(project, raw, bess_config.ALL_EQUITY)
