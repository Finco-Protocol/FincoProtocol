"""FINCO53 - canonical New Project creator -> React projection -> Save -> Run -> STALE -> re-run for standalone BESS.

The release switch and registry row are opened ONLY inside these tests (monkeypatch), exactly like the M7/FINCO42 suites; the
production literal stays False. Synthetic data only. No test-only writer: creation, Save and Run are the production routes.
"""
from copy import deepcopy
from dataclasses import replace
import json

import pytest

from tests.test_model_decision_workspace_v2 import env  # noqa: F401
from tests.test_model_financing_f2 import run

BASE = "/v2/model-react/new-project"
USER = "decision-user"


@pytest.fixture
def released(env, monkeypatch):
    """Open the one gate + registry row; real executor (thread mode) for the real Run worker."""
    from app import product_capability as pc
    from app.workbook import bess_config
    from app.runtime.model_execution import ModelExecutor, ModelExecutionConfig, reset_model_executor_for_tests
    rows = tuple(replace(c, runnable=True, cloneable=False, working_copy_editable=True, canonical_last_run=True,
                         api_available=False, export_available=False) if c.key == "storage" else c
                 for c in pc.PRODUCT_CAPABILITIES)
    monkeypatch.setattr(pc, "PRODUCT_CAPABILITIES", rows)
    monkeypatch.setattr(bess_config, "ACTIVATION_ENABLED", True)
    executor = ModelExecutor(ModelExecutionConfig(mode="thread"))
    reset_model_executor_for_tests(executor)
    yield env
    assert executor.shutdown_and_join() == []
    reset_model_executor_for_tests()


def _shorten(env, record):
    """Same compact horizon as the M7 suite so the real Run stays fast."""
    from app.persistence.workspace_repository import get_workspace_state, save_workspace_state
    ws = get_workspace_state(USER, record.project_id)
    snapshot = dict(ws.draft_snapshot)
    snapshot.update(cod_date="2028-01-01", construction_months="12", horizon_years="2", tariff_eur_mwh="0",
                    ppa_term_years="0", p50_hours="0", total_capex_keur="1000", opex_y1_keur="1",
                    gearing_pct="50", interest_rate_pct="5.5", tenor_years="2", target_dscr="1.2")
    save_workspace_state(user_id=USER, project_id=record.project_id, project_code=record.project_code,
                         draft_snapshot=snapshot, saved_snapshot=snapshot, last_runtime_snapshot={},
                         last_runtime_summary={}, governance_state={})


def _projection(env, record):
    return env.client.get("/v2/model-react/bess", params={"project": record.project_code}).json()


def _save(env, record, contract, projection=None):
    p = projection or _projection(env, record)
    s = p["save"]
    return env.client.post("/v2/workbook/bess/save", follow_redirects=False, data={
        "project": record.project_code, "content_hash": s["content_hash"], "csrf_token": s["csrf_token"],
        "workbook_version": s["workbook_version"], "configuration": json.dumps(contract),
        "contracts_base_token": s["contracts_base_token"]})


def _refusal_code(env, record, contract, projection):
    """Save via the React (JSON) client path and return (status, typed error code); nothing is saved on a refusal."""
    s = projection["save"]
    response = env.client.post("/v2/workbook/bess/save", follow_redirects=False, headers={"Accept": "application/json"}, data={
        "project": record.project_code, "content_hash": s["content_hash"], "csrf_token": s["csrf_token"],
        "workbook_version": s["workbook_version"], "configuration": json.dumps(contract),
        "contracts_base_token": s["contracts_base_token"]})
    body = response.json()
    assert "error" in body, body
    return response.status_code, str(body.get("error", "")).split(":", 1)[0].strip()


def test_closed_switch_hides_storage_and_refuses_create(env):
    options = env.client.get(f"{BASE}/options").json()
    storage = next(t for t in options["technologies"] if t["key"] == "storage")
    assert storage["creatable"] is False and "template_source" not in storage
    from app.persistence.projects_repository import list_project_records
    before = len(list_project_records(user_id=USER, include_archived=True))
    response = env.client.post(f"{BASE}/create", json={
        "request_id": options["request_id"], "csrf_token": options["csrf_token"], "name": "x", "technology": "storage",
        "country": "XC", "capacity_mw": 10, "acknowledge_preview": True})
    assert response.status_code == 422 and response.json()["code"] == "VALIDATION_FAILED"
    assert len(list_project_records(user_id=USER, include_archived=True)) == before


def test_wizard_creates_isolated_storage_project_and_full_lifecycle(released):
    env = released
    from app.persistence.projects_repository import get_reference_by_template_source, list_project_records, get_project_by_id
    from app.persistence.workspace_repository import get_workspace_state
    from app.services.project_library_service import ensure_reference_models
    ensure_reference_models()
    reference_before = deepcopy(get_reference_by_template_source("generic_storage_reference").baseline_snapshot)

    options = env.client.get(f"{BASE}/options").json()
    storage = next(t for t in options["technologies"] if t["key"] == "storage")
    assert storage["creatable"] is True and storage["preview_acknowledgement_required"] is True
    assert storage["capacity_label"] == "Discharge power (MW)"
    body = {"request_id": options["request_id"], "csrf_token": options["csrf_token"], "name": "Battery One",
            "technology": "storage", "country": "XC", "capacity_mw": 10.0, "acknowledge_preview": True}
    # Acknowledgement is mandatory (limited release).
    refused = env.client.post(f"{BASE}/create", json={**body, "acknowledge_preview": False})
    assert refused.status_code == 409 and refused.json()["code"] == "PREVIEW_ACKNOWLEDGEMENT_REQUIRED"
    created = env.client.post(f"{BASE}/create", json=body)
    assert created.status_code == 200, created.text
    code = created.json()["project"]["code"]
    # Idempotent replay: same id + inputs -> same project, no second row.
    replay = env.client.post(f"{BASE}/create", json=body)
    assert replay.status_code == 200 and replay.json()["replayed"] is True and replay.json()["project"]["code"] == code
    # Same id, different inputs -> conflict, nothing created.
    assert env.client.post(f"{BASE}/create", json={**body, "capacity_mw": 11.0}).status_code == 409
    mine = [r for r in list_project_records(user_id=USER, include_archived=True) if r.project_type.lower() == "storage"
            and r.project_role == "working_copy"]
    assert len(mine) == 1
    record = mine[0]
    assert record.project_code == code and record.source_project_id == get_reference_by_template_source("generic_storage_reference").project_id
    assert get_reference_by_template_source("generic_storage_reference").baseline_snapshot == reference_before
    ws = get_workspace_state(USER, record.project_id)
    assert ws.draft_snapshot["capacity_mw"] == "10" and ws.draft_snapshot["country_market"] == "XC"
    assert "bess_native_config_json" not in ws.draft_snapshot      # no hidden economic default is persisted

    _shorten(env, record)
    # Run is refused until the owner explicitly Saves a native contract (no starting-value Run).
    from tests.run_clone_csrf import post_valid_csrf
    from tests.test_model_financing_f2 import _workbook_tokens
    attempt = post_valid_csrf(env.client, "/v2/workbook/run", headers={"HX-Request": "true"},
                              data=dict(project=record.project_code, **_workbook_tokens(env, record.project_code)))
    assert not get_workspace_state(USER, record.project_id).last_runtime_summary, attempt.text[:300]

    first = _projection(env, record)
    assert first["starting_values"] is True
    battery = first["contract"]["configuration"]["battery"]
    assert battery["discharge_power_mw"] == pytest.approx(10.0)      # sized by the declared 10 MW, review-only until Saved
    assert _save(env, record, first["contract"], first).status_code == 303
    saved = _projection(env, record)
    assert saved["starting_values"] is False

    ran, _ = run(env, record)
    assert ran.last_runtime_summary["bess_operating_audit"]
    from app.workbook.runtime_authority import resolve_runtime_freshness
    current = _projection(env, record)
    assert current["evidence"]["present"] and current["evidence"]["input_contract_matches_saved"]

    # Edit -> STALE (old Run untouched) -> re-run -> CURRENT.
    edited = deepcopy(current["contract"])
    edited["configuration"]["dispatch"][20]["sell_price_eur_mwh"] = 120
    assert _save(env, record, edited, current).status_code == 303
    stale = get_workspace_state(USER, record.project_id)
    assert stale.dirty and stale.last_runtime_summary == ran.last_runtime_summary
    assert _projection(env, record)["evidence"]["input_contract_matches_saved"] is False
    second, _ = run(env, record)
    assert second.last_runtime_summary["bess_input_contract"] != ran.last_runtime_summary["bess_input_contract"]
    from app.persistence.run_history_repository import get_run_history
    assert len(get_run_history(USER, record.project_id)) >= 2
    assert get_project_by_id(record.project_id).project_type.lower() == "storage"


def test_stale_cas_unsupported_and_invalid_saves_leave_state_untouched(released):
    env = released
    options = env.client.get(f"{BASE}/options").json()
    created = env.client.post(f"{BASE}/create", json={
        "request_id": options["request_id"], "csrf_token": options["csrf_token"], "name": "Battery Two", "technology": "storage",
        "country": "XC", "capacity_mw": 5.0, "acknowledge_preview": True}).json()
    from app.persistence.projects_repository import get_project_by_code
    from app.persistence.workspace_repository import get_workspace_state
    record = get_project_by_code(USER, created["project"]["code"])
    _shorten(env, record)
    p = _projection(env, record)
    assert _save(env, record, p["contract"], p).status_code == 303
    stale = _save(env, record, p["contract"], p)               # same (now outdated) CAS identity
    assert stale.status_code == 409
    fresh = _projection(env, record)
    before = deepcopy(get_workspace_state(USER, record.project_id).draft_snapshot)
    cases = {}
    aug = deepcopy(fresh["contract"]); aug["configuration"]["events"] = [{
        "at": "2029-01-01T00:00:00Z", "kind": "AUGMENT", "cost_keur": 100, "installed_energy_mwh": 21, "usable_energy_mwh": 19,
        "useful_life_years": 2, "source_ref": "synthetic-fixture", "tax_book_policy": "UNRESOLVED"}]
    inv = deepcopy(fresh["contract"]); inv["configuration"]["battery"]["initial_energy_mwh"] = 1
    neg = deepcopy(fresh["contract"]); neg["configuration"]["dispatch"][2]["buy_price_eur_mwh"] = -5
    short = deepcopy(fresh["contract"]); short["configuration"]["end"] = "2028-06-01T00:00:00Z"
    expected = {"augmentation": "BESS_POST_COD_ACCOUNTING_RELEASE_CLOSED", "inventory": "BESS_INVENTORY_FINANCIAL_BASIS_UNRESOLVED",
                "negative_price": "BESS_NUMBER", "incomplete_horizon": "BESS_FINANCE_AXIS"}
    for name, contract in {"augmentation": aug, "inventory": inv, "negative_price": neg, "incomplete_horizon": short}.items():
        status, code = _refusal_code(env, record, contract, fresh)
        cases[name] = (status, code)
        assert status in (409, 422) and code == expected[name], (name, status, code)
    assert get_workspace_state(USER, record.project_id).draft_snapshot == before


def test_25_year_horizon_period_arithmetic_matches_independent_decimal_oracle(released):
    """Practical 10 MW / 25-year (219 000 physical hours) Run vs an independent Decimal recomputation of every period.

    The oracle shares no code with ``domain.bess``: per period, legs = (hours / 24) x sum over the 24 plan rows. Exact equality
    (tolerance 1e-9 kEUR on 40-digit Decimal) for sales, each purchase/fee leg, grid MWh and variable O&M; energy residual == 0.
    """
    from decimal import Decimal, localcontext
    env = released
    options = env.client.get(f"{BASE}/options").json()
    created = env.client.post(f"{BASE}/create", json={
        "request_id": options["request_id"], "csrf_token": options["csrf_token"], "name": "Battery 25y", "technology": "storage",
        "country": "XC", "capacity_mw": 10.0, "acknowledge_preview": True}).json()
    from app.persistence.projects_repository import get_project_by_code
    from app.persistence.workspace_repository import get_workspace_state, save_workspace_state
    record = get_project_by_code(USER, created["project"]["code"])
    ws = get_workspace_state(USER, record.project_id)
    snapshot = dict(ws.draft_snapshot)
    snapshot.update(cod_date="2028-01-01", construction_months="12", horizon_years="25", tariff_eur_mwh="0",
                    ppa_term_years="0", p50_hours="0", total_capex_keur="30000", opex_y1_keur="100",
                    gearing_pct="50", interest_rate_pct="5.5", tenor_years="15", target_dscr="1.2")
    save_workspace_state(user_id=USER, project_id=record.project_id, project_code=record.project_code,
                         draft_snapshot=snapshot, saved_snapshot=snapshot, last_runtime_snapshot={},
                         last_runtime_summary={}, governance_state={})
    p = _projection(env, record)
    p["contract"]["variable_om_eur_per_dc_mwh"] = 0.25         # non-zero so the variable O&M leg is genuinely checked
    assert _save(env, record, p["contract"], p).status_code == 303
    ran, _ = run(env, record)
    audit = ran.last_runtime_summary["bess_operating_audit"]
    assert sum(Decimal(str(a["variable_om_keur"])) for a in audit) > 0
    contract = _projection(env, record)["contract"]
    rows, vom = contract["configuration"]["dispatch"], Decimal(str(contract["variable_om_eur_per_dc_mwh"]))
    # contiguous end-exclusive periods: first start 2028-01-01, last end_date 2052-12-31 -> 9131 point-to-point days
    assert len(audit) == 50 and sum(a["hours"] for a in audit) == 24 * 9131
    with localcontext() as ctx:
        ctx.prec = 40
        d = lambda v: Decimal(str(v))
        for a in audit:
            days = Decimal(a["hours"]) / 24
            sale = sum(d(r["discharge_mw"]) * d(r["sell_price_eur_mwh"]) for r in rows) * days / 1000
            charge = sum(d(r["charge_mw"]) * d(r["buy_price_eur_mwh"]) for r in rows) * days / 1000
            aux = sum(d(r["auxiliary_grid_mw"]) * d(r["buy_price_eur_mwh"]) for r in rows) * days / 1000
            imp_mwh = sum(d(r["charge_mw"]) + d(r["auxiliary_grid_mw"]) for r in rows) * days
            exp_mwh = sum(d(r["discharge_mw"]) for r in rows) * days
            imp = sum((d(r["charge_mw"]) + d(r["auxiliary_grid_mw"])) * d(r["import_charge_eur_mwh"]) for r in rows) * days / 1000
            exp = sum(d(r["discharge_mw"]) * d(r["export_charge_eur_mwh"]) for r in rows) * days / 1000
            tol = Decimal("1e-9")
            for key, expected in (("gross_sale_revenue_keur", sale), ("charging_purchase_cost_keur", charge),
                                  ("auxiliary_purchase_cost_keur", aux), ("grid_import_charge_keur", imp),
                                  ("grid_export_charge_keur", exp), ("grid_import_mwh", imp_mwh), ("grid_export_mwh", exp_mwh)):
                assert abs(d(a[key]) - expected) <= tol, (a["period_index"], key, a[key], expected)
            assert d(a["max_energy_residual_mwh"]) == 0, a["period_index"]
            assert abs(d(a["variable_om_keur"]) - d(a["dc_throughput_mwh"]) * vom / 1000) <= tol
    # Last Run payload stays bounded: no hourly arrays are shipped.
    import json
    assert len(json.dumps(ran.last_runtime_summary)) < 400_000


def _post_run(env, record):
    from tests.run_clone_csrf import post_valid_csrf
    from tests.test_model_financing_f2 import _workbook_tokens
    return post_valid_csrf(env.client, "/v2/workbook/run", headers={"HX-Request": "true"},
                           data=dict(project=record.project_code, **_workbook_tokens(env, record.project_code)))


def test_run_refusal_matrix_preserves_last_run_and_history(released):
    """Every unsupported/infeasible case is a typed refusal at Save or Run; the committed Last Run and History never move."""
    env = released
    options = env.client.get(f"{BASE}/options").json()
    created = env.client.post(f"{BASE}/create", json={
        "request_id": options["request_id"], "csrf_token": options["csrf_token"], "name": "Battery refusals", "technology": "storage",
        "country": "XC", "capacity_mw": 10.0, "acknowledge_preview": True}).json()
    from app.persistence.projects_repository import get_project_by_code
    from app.persistence.run_history_repository import get_run_history
    from app.persistence.workspace_repository import get_workspace_state
    record = get_project_by_code(USER, created["project"]["code"])
    _shorten(env, record)
    good = _projection(env, record)
    assert _save(env, record, good["contract"], good).status_code == 303
    first, _ = run(env, record)
    history = deepcopy(get_run_history(USER, record.project_id))

    infeasible = deepcopy(good["contract"])
    infeasible["configuration"]["dispatch"][0]["discharge_mw"] = 9      # discharge before any charge: SOC/energy infeasible
    zero = deepcopy(good["contract"])
    for row in zero["configuration"]["dispatch"]:
        row["charge_mw"] = row["discharge_mw"] = 0                       # zero dispatch -> zero revenue -> no debt capacity
    for name, contract in {"infeasible_dispatch": infeasible, "zero_dispatch_no_debt_capacity": zero}.items():
        fresh = _projection(env, record)
        assert _save(env, record, contract, fresh).status_code == 303, name   # schema-valid: refusal is the engine's, at Run
        response = _post_run(env, record)
        after = get_workspace_state(USER, record.project_id)
        assert after.last_runtime_summary == first.last_runtime_summary, name
        assert after.last_runtime_snapshot_id == first.last_runtime_snapshot_id, name
        assert len(get_run_history(USER, record.project_id)) == len(history), name
        assert after.dirty, name
        assert "role=\"alert\"" in response.text and "Last Run" in response.text, (name, response.text[:400])
        assert _projection(env, record)["evidence"]["input_contract_matches_saved"] is False, name

    # Unsupported policies are refused atomically at Save (draft untouched).
    fresh = _projection(env, record)
    before = deepcopy(get_workspace_state(USER, record.project_id).draft_snapshot)
    hybrid_like = deepcopy(fresh["contract"]); hybrid_like["configuration"]["technology"] = "HYBRID_PV_BESS"
    inventory = deepcopy(fresh["contract"]); inventory["configuration"]["battery"]["terminal_energy_mwh"] = 1
    for contract in (hybrid_like, inventory):
        status, code = _refusal_code(env, record, contract, fresh)
        assert status in (409, 422) and code.startswith("BESS_"), (status, code)
    assert get_workspace_state(USER, record.project_id).draft_snapshot == before

    # Legacy/mixed revenue authority: certificates/multistream are refused; a stray snapshot PPA is neutralised to ZERO before the
    # engine (no PPA revenue is ever added beside the battery) and the engine independently rejects any PPA that reaches it.
    from app.workbook.bess_config import apply_config
    from app.workbook.input_set import ProjectInputSet
    from financial_engine.bess import require_native_separation
    pis = ProjectInputSet.from_snapshot(before).to_projectinputs()
    with pytest.raises(ValueError, match="BESS_DUPLICATE_REVENUE_AUTHORITY"):
        apply_config(replace(pis, revenue=replace(pis.revenue, co2_enabled=True)), json.dumps(fresh["contract"]))
    mixed = replace(pis, revenue=replace(pis.revenue, ppa_base_tariff=50, ppa_term_years=10, ppa_production_share=1))
    applied = apply_config(mixed, json.dumps(fresh["contract"]))
    assert (applied.revenue.ppa_base_tariff, applied.revenue.ppa_term_years, applied.revenue.ppa_production_share) == (0, 0, 0)
    from financial_engine.adapters.project_inputs import from_project_inputs
    clean = from_project_inputs(applied)
    require_native_separation(clean)
    with pytest.raises(ValueError, match="BESS_DUPLICATE_REVENUE_AUTHORITY"):
        require_native_separation(replace(clean, revenue=replace(clean.revenue, ppa_base_tariff_eur_mwh=50)))


def test_storage_last_run_export_stays_refused_until_a_reviewed_bess_workbook_exists(released):
    """Boundary lock: the institutional workbook builder has no Storage vertical (a probe with the factory key added produced a
    workbook labelled 'Technology: Wind' with template revenue rows), so a Storage Run must not be exportable yet."""
    env = released
    options = env.client.get(f"{BASE}/options").json()
    created = env.client.post(f"{BASE}/create", json={
        "request_id": options["request_id"], "csrf_token": options["csrf_token"], "name": "Battery export", "technology": "storage",
        "country": "XC", "capacity_mw": 10.0, "acknowledge_preview": True}).json()
    from app.persistence.projects_repository import get_project_by_code
    record = get_project_by_code(USER, created["project"]["code"])
    _shorten(env, record)
    p = _projection(env, record)
    assert _save(env, record, p["contract"], p).status_code == 303
    run(env, record)
    from tests.model_mutation_csrf import post_valid_mutation
    response = post_valid_mutation(env.client, "/v2/workbook/export", data={"project": record.project_code})
    assert response.status_code == 400 and "spreadsheetml" not in response.headers.get("content-type", "")
