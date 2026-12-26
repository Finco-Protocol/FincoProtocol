"""The same cover until the last date (``SAME_COVER_FULL_TERM_V2``): closed by default; checked with arithmetic of its own."""
from __future__ import annotations

import json
from dataclasses import replace
from datetime import date
from functools import lru_cache

import pytest

from app import project_factories as pf
from app.services import production_financial_authority as pfa
from app.services.production_waterfall_seam import execute_production_waterfall
from app.workbook import calculation_methods as methods
from app.workbook.bankability_config import FULL_TERM_CLOSED, apply_config, assert_materialized_fee_authority, build_view, parse_config
from financial_engine.financing.generic_product_policy import build_sources_and_uses
from finco_core.inputs import DebtSizingMode, GearingBasisMode, GearingCapRepaymentMethod, SponsorFundingMode

FULL = json.dumps({"version": 1, "repayment": "same_cover_full_term"})


def _fin(project, **change):
    return replace(project, financing=replace(project.financing, **change))


def _targets(project):
    n = project.financing.senior_tenor_years * 2
    return _fin(project, senior_sculpting_config=replace(
        project.financing.senior_sculpting_config, target_dscr_schedule=tuple(1.2 + 0.01 * i for i in range(n))))


PROJECTS = {
    "solar": ("solar", pf.create_generic_solar_reference),
    "wind": ("wind", pf.create_generic_wind_reference),
    "solar-cover-by-period": ("solar", lambda: _targets(pf.create_generic_solar_reference())),
    "solar-two-year-construction": ("solar", lambda: replace(pf.create_generic_solar_reference(), info=replace(
        pf.create_generic_solar_reference().info, financial_close=date(2029, 3, 1), construction_months=24))),
    "wind-equity-only-60": ("wind", lambda: _fin(
        pf.create_generic_wind_reference(), sponsor_funding_mode=SponsorFundingMode.EQUITY_ONLY, gearing_ratio=.6)),
    "wind-12-years-no-reserve": ("wind", lambda: _fin(pf.create_generic_wind_reference(), senior_tenor_years=12, dsra_months=0)),
    "solar-cover-sets-the-loan": ("solar", lambda: _fin(pf.create_generic_solar_reference(), target_dscr=1.9)),
}
BY_GEARING = [n for n in PROJECTS if n != "solar-cover-sets-the-loan"]


def _run(kind, project, raw=None):
    with pytest.MonkeyPatch.context() as patch:
        patch.setattr(methods, "FULL_TERM_REPAYMENT_ACTIVATION_ENABLED", True)
        return pfa.run_clean_production(apply_config(project, raw, project_type=kind.title()), project_type=kind)


@lru_cache(maxsize=None)
def _usual(name):
    kind, build = PROJECTS[name]
    return _run(kind, build())


@lru_cache(maxsize=None)
def _full(name):
    kind, build = PROJECTS[name]
    return _run(kind, build(), FULL)


def _own_plan(clean, cover_of):
    """Payment = lender cash / cover. Interest by days. Returns the balance after the last date and the payments."""
    model, fin = clean.g2c_result.financing_result.project_model_result, clean.base_project_inputs.financing
    senior = model.senior_debt
    cash = dict(zip(model.debt_sizing.period_indices, model.debt_sizing.bank_cfads_keur))
    periods = {p.period_index: p for p in model.periods}
    rates = fin.senior_debt_interest_config.rate_schedule.explicit_all_in_rates
    basis = 360 if fin.senior_debt_interest_config.day_count.value == "act_360" else 365
    balance, payments = senior.debt_size_keur, []
    for n, i in enumerate(senior.period_indices):
        days = (periods[i].period_end - periods[i].period_start).days
        interest = senior.senior_interest_keur[n] / senior.senior_debt_opening_keur[n] * balance
        assert interest == pytest.approx(balance * rates[n] * days / basis, rel=.02)      # the engine's own day count of partial periods
        payments.append(cash[i] / cover_of(n))
        balance -= payments[-1] - interest
    return balance, payments


@pytest.mark.parametrize("name", BY_GEARING)
def test_a_loan_set_by_gearing_is_repaid_with_one_cover_until_its_last_date(name):
    usual, full = _usual(name), _full(name)
    fin, note = usual.base_project_inputs.financing, full.authority_metadata["loan_repayment"]
    before, after = (r.g2c_result.financing_result for r in (usual, full))
    old, new = before.project_model_result.senior_debt, after.project_model_result.senior_debt
    assert "loan_repayment" not in usual.authority_metadata and note["method_id"] == "SAME_COVER_FULL_TERM_V2" and note["limit"] == "GEARING"
    # the usual plan ends early, this one on the contractual date, exactly
    assert old.senior_principal_keur[-1] == 0.0 and new.period_indices == old.period_indices
    assert min(new.senior_principal_keur) > 0.0 and new.senior_debt_closing_keur[-1] == 0.0
    # one label everywhere: gearing set the loan; the cash could carry more at the cover the lender asks for
    assert (new.binding_constraint, after.binding_senior_constraint, new.diagnostics["binding_constraint"]) == ("GEARING",) * 3
    assert after.dscr_debt_capacity_keur == new.diagnostics["dscr_debt_capacity_keur"] == note["capacity_at_required_cover_keur"]
    # one common factor on what the lender asks for, never below it
    asked = fin.senior_sculpting_config.target_dscr_schedule or (fin.target_dscr,) * len(new.period_indices)
    assert note["cover_factor"] > 1.0 and (note["required_cover"], note["required_cover_highest"]) == (min(asked), max(asked))
    assert (note["cover_used"], note["cover_used_highest"]) == pytest.approx((min(asked) * note["cover_factor"], max(asked) * note["cover_factor"]))
    left, payments = _own_plan(full, lambda n: asked[n] * note["cover_factor"])
    assert left == pytest.approx(0.0, abs=1e-3) and payments == pytest.approx(new.senior_debt_service_keur, abs=1e-3)
    assert _own_plan(full, lambda n: asked[n] * note["cover_factor"] * 1.001)[0] > 1.0          # a higher cover leaves something unpaid
    # the size is still the gearing limit on the new uses; every use is paid for
    assert new.debt_size_keur == pytest.approx(fin.gearing_ratio * after.gearing_basis_keur, abs=1e-3)
    assert after.final_senior_commitment_keur == new.debt_size_keur
    assert note["capacity_at_required_cover_keur"] > new.debt_size_keur
    money = build_sources_and_uses(after)
    assert money.difference_keur == pytest.approx(0.0, abs=1e-6) and money.senior_debt_keur == pytest.approx(new.debt_size_keur, abs=1e-4)
    # reserve: the largest coming payment, funded once; nothing without a reserve
    months = usual.base_project_inputs.financing.dsra_months
    assert full.authority_metadata["initial_dsra_funding_keur"] == pytest.approx(
        max(new.senior_debt_service_keur[1:]) * 2 * months / 12, abs=1e-5)
    # the project itself does not change; the owners' money comes back earlier
    assert full.g2c_result.return_summary.project.project_xirr == usual.g2c_result.return_summary.project.project_xirr
    assert full.g2c_result.total_sponsor_xirr > usual.g2c_result.total_sponsor_xirr
    assert (after.derived_shl_cash_principal_keur > 0) == (before.derived_shl_cash_principal_keur > 0) == (name != "wind-equity-only-60")
    assert full.financial_statements_result is not None


def _config(**more):
    return json.dumps({"version": 1, "repayment": "same_cover_full_term", **more})


FIXED = {"mode": "cash_fixed", "months": 0, "requirement_keur": 900.0, "commitment_keur": 0.0, "fee_pct": 0.0}
MORE = {
    "solar-no-reserve": (dict(dsra_months=0), _config()),
    "solar-no-reserve-74": (dict(dsra_months=0, gearing_ratio=.74), _config()),
    "solar-fixed-reserve": ({}, _config(reserve=FIXED)),
    "solar-p90": ({}, _config(lender_case="P90-10y")),
    "solar-nine-years-just-above": (dict(senior_tenor_years=9, target_dscr=1.01, gearing_ratio=.751), _config()),
    "solar-rates-by-period": ({}, _config(rates_pct=[5.0 + i / 20 for i in range(30)], day_count="act_365")),
}


@pytest.mark.parametrize("name", MORE)
def test_other_projects_end_exactly_on_the_last_date(name):
    change, raw = MORE[name]
    full = _run("solar", _fin(pf.create_generic_solar_reference(), **change), raw)
    note, fin = full.authority_metadata["loan_repayment"], full.g2c_result.financing_result
    senior = fin.project_model_result.senior_debt
    assert note["limit"] == "GEARING" and note["cover_factor"] > 1.0
    assert senior.senior_debt_closing_keur[-1] == 0.0 and min(senior.senior_principal_keur) > 0.0
    assert senior.debt_size_keur == pytest.approx(full.base_project_inputs.financing.gearing_ratio * fin.gearing_basis_keur, abs=1e-3)
    left, payments = _own_plan(full, lambda n: note["cover_used"])
    assert left == pytest.approx(0.0, abs=1e-3) and payments == pytest.approx(senior.senior_debt_service_keur, abs=1e-3)


def test_a_caller_that_does_not_name_the_technology_gets_the_same_plan(monkeypatch):
    monkeypatch.setattr(methods, "FULL_TERM_REPAYMENT_ACTIVATION_ENABLED", True)
    named = _full("solar-cover-sets-the-loan")
    other = execute_production_waterfall(apply_config(PROJECTS["solar-cover-sets-the-loan"][1](), FULL, project_type="Solar"))
    assert repr(other.clean_run.g2c_result) == repr(named.g2c_result)
    assert other.clean_run.authority_metadata["loan_repayment"] == named.authority_metadata["loan_repayment"]


def test_when_the_cover_sets_the_loan_nothing_changes():
    from tests.native_v10_support import evidence_of
    usual, full = _usual("solar-cover-sets-the-loan"), _full("solar-cover-sets-the-loan")
    note = full.authority_metadata["loan_repayment"]
    assert note["limit"] == "COVER" and note["cover_factor"] == 1.0
    assert repr(full.g2c_result) == repr(usual.g2c_result)
    assert evidence_of(replace(full, authority_metadata=usual.authority_metadata, base_project_inputs=usual.base_project_inputs)) == evidence_of(usual)


def test_the_older_solver_of_the_same_plan_agrees():
    """``GEARING_CAP`` with ``DSCR_SCULPTED`` finds the plan by bisection inside the loan solver: another path to the same figures."""
    from financial_engine.financing.generic_product_policy import run_with_generic_financing_policy
    from financial_engine.run_scope import engine_run_scope
    from financial_engine.shareholder_waterfall import run_project_shareholder_waterfall_model
    _kind, build = PROJECTS["wind-equity-only-60"]
    inputs = _fin(build(), debt_sizing_mode=DebtSizingMode.GEARING_CAP, gearing_basis_mode=GearingBasisMode.TOTAL_PROJECT_USES,
                  gearing_cap_repayment_method=GearingCapRepaymentMethod.DSCR_SCULPTED)
    with engine_run_scope():
        other, _inputs, _evidence = run_with_generic_financing_policy(inputs, run_project_shareholder_waterfall_model)
    mine = _full("wind-equity-only-60").g2c_result
    a, b = (r.financing_result.project_model_result.senior_debt for r in (other, mine))
    assert a.debt_size_keur == pytest.approx(b.debt_size_keur, abs=1e-2)
    assert a.senior_principal_keur == pytest.approx(b.senior_principal_keur, abs=1e-2)
    assert other.total_sponsor_xirr == pytest.approx(mine.total_sponsor_xirr, abs=1e-6)


def test_a_plan_that_no_single_cover_can_reach_is_refused():
    """The last year has too little cash: with one cover it pays interest only."""
    project = pf.create_generic_wind_reference()
    first = replace(project.opex[0], annual_overrides=((15, 9000.0),))
    with pytest.raises(pfa.CleanProductionRunUnavailable, match="FULL_TERM_COVER_NOT_POSSIBLE") as refused:
        _run("wind", replace(project, opex=(first,) + tuple(project.opex[1:])), FULL)
    from app.v2.run_failure_explanation import explain_run_failure
    said = explain_run_failure(refused.value, message="")
    assert said["classification"] == "FULL_TERM_COVER_NOT_POSSIBLE" and "usual repayment" in said["recovery"]


def test_closed_nothing_is_offered_and_a_stored_choice_never_runs_as_something_else(monkeypatch):
    monkeypatch.setattr(methods, "FULL_TERM_REPAYMENT_ACTIVATION_ENABLED", False)
    project = pf.create_generic_solar_reference()
    closed = apply_config(project, FULL, project_type="Solar")                   # the project still opens
    for call in (lambda: pfa.run_clean_production(closed, project_type="solar"), lambda: execute_production_waterfall(closed)):
        with pytest.raises(pfa.CleanProductionRunUnavailable, match="FULL_TERM_CLOSED"):
            call()                                                               # no caller gets the usual plan instead, with or without a type
    from financial_engine.shareholder_waterfall import run_project_shareholder_waterfall_model
    with pytest.raises(ValueError, match="GEARING_CAP_REPAYMENT_METHOD_INVALID"):
        run_project_shareholder_waterfall_model(closed)                          # and the engine itself does not know the request
    with pytest.raises(ValueError, match="not available now"):
        assert_materialized_fee_authority(closed, FULL)                          # but it does not run
    assert "full_term_repayment" not in build_view(project, None, project_type="Solar")
    assert build_view(closed, FULL, project_type="Solar")["full_term_repayment"] is False
    from app.workbook.update_service import WorkbookUpdateService
    answer = WorkbookUpdateService.validate_field_update("debt.bankability.configuration", FULL)
    assert not answer.is_valid and answer.error == FULL_TERM_CLOSED


def test_only_wind_and_solar_with_dscr_sculpting_can_choose_it(monkeypatch):
    monkeypatch.setattr(methods, "FULL_TERM_REPAYMENT_ACTIVATION_ENABLED", True)
    with pytest.raises(ValueError, match="level principal"):
        parse_config(json.dumps({"version": 1, "repayment": "same_cover_full_term", "sizing_mode": "gearing_cap"}))
    with pytest.raises(ValueError):
        parse_config(json.dumps({"version": 1, "repayment": "something"}))
    centre = pf.create_generic_data_center_reference()
    with pytest.raises(ValueError, match="Solar and Wind only"):
        apply_config(centre, FULL, project_type="Data Center")
    solar = apply_config(pf.create_generic_solar_reference(), FULL, project_type="Solar")
    assert_materialized_fee_authority(solar, FULL)
    view = build_view(solar, FULL, project_type="Solar")
    assert view["full_term_repayment"] is True and view["mode"] == "flat_dscr_sculpted"


@pytest.mark.parametrize("share", [0.6487234448606756, 0.6492])
def test_a_loan_just_within_the_limit_is_found_with_a_large_reserve(share):
    """The limit first shortened the last payment, and with it a reserve of twelve months: thirty calculations found nothing."""
    project = pf.create_generic_wind_reference()
    build = lambda part: replace(project, financing=replace(project.financing, target_dscr=2.0, dsra_months=12, gearing_ratio=part))  # noqa: E731
    near, clear = _run("wind", build(share), FULL), _run("wind", build(0.655), FULL)      # there the cover alone decides from the first run
    told, free = near.authority_metadata["loan_repayment"], clear.authority_metadata["loan_repayment"]
    assert told["limit"] == free["limit"] == "COVER" and told["cover_factor"] == 1.0 and told["capacity_difference_keur"] <= 0.0
    assert told["loan_keur"] == pytest.approx(free["loan_keur"], abs=1e-5) and told["runs"] <= 6
    paid = lambda run: [float(x) for x in run.g2c_result.financing_result.project_model_result.senior_debt.senior_principal_keur]  # noqa: E731
    assert paid(near) == pytest.approx(paid(clear), abs=1e-4) and sum(paid(near)) == pytest.approx(told["loan_keur"], abs=1e-4)      # the precision of the loan calculation
