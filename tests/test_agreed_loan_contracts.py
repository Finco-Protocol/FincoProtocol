"""The agreed loan with several sales contracts at once, with the same cover until the last date, and its loan life cover."""
from __future__ import annotations

import json
from dataclasses import replace
from datetime import date
from functools import lru_cache

import pytest

from app import project_factories as pf
from app.services.agreed_loan_service import AgreedLoanRefusal, changed_contracts, changed_inputs, loan_life_cover, run_agreed_loan_cases
from app.services.production_financial_authority import run_clean_production
from app.workbook import calculation_methods as methods
from app.workbook.revenue_multistream import apply_config
from financial_engine.adapters.project_inputs import from_project_inputs
from financial_engine.agreed_loan.contracts import LoanOutcome
from financial_engine.agreed_loan.model import require_run_reproduced, run_agreed_loan_case
from financial_engine.orchestrator import _build_period_engine
from tests.agreed_loan_support import replay
from tests.test_agreed_loan_v1 import _fin

SHARES = {"ppa-first": .5, "ppa-second": .3, "ppa-later": .4, "cfd": .2}


def contracts(inputs, kind):
    """Contracts that follow each other, overlap and leave a gap; the market takes the rest. Dates are first days of half-years."""
    days = [p for p in _build_period_engine(from_project_inputs(inputs)).periods() if p.is_operation]
    at = lambda n: days[n].start_date.isoformat()                                                     # noqa: E731
    end = days[-1].end_date.isoformat()
    row = lambda name, kind_, start, stop, share, price, rate=0.0, **more: dict(                      # noqa: E731
        id=name, type=kind_, start_date=start, end_date=stop, volume_share=share, price_eur_mwh=price, indexation_rate=rate,
        settlement="SAME_PERIOD", source_ref="synthetic", **more)
    curve = [{"period_start": p.start_date.isoformat(), "price_eur_mwh": 84.0 + n % 3} for n, p in enumerate(days[6:18])]
    return dict(version=2, technology=kind, indexation_basis="OPERATING_YEAR", streams=[
        row("ppa-first", "ppa", at(0), at(10), .5, 92.0, .02),
        row("ppa-second", "ppa", at(6), at(18), .3, 84.0, price_curve=curve),
        row("ppa-later", "ppa", at(22), at(34), .4, 88.0, .01),                       # nothing but the market between 18 and 22
        row("market", "merchant", at(0), end, None, 86.0, .01, capture_rate=.95),
        row("cfd", "cfd", at(0), at(30), .2, 90.0, reference_stream_id="market")])


@lru_cache(maxsize=None)
def _run(name):
    kind = name.split("-")[0]
    inputs = getattr(pf, f"create_generic_{kind}_reference")()
    if "contracts" in name:
        inputs = apply_config(inputs, json.dumps(contracts(inputs, kind)), project_type=kind)
    patch = pytest.MonkeyPatch()
    if "same-cover" in name:
        from finco_core.inputs import DebtSizingMode, GearingBasisMode, GearingCapRepaymentMethod
        patch.setattr(methods, "FULL_TERM_REPAYMENT_ACTIVATION_ENABLED", True)
        inputs = _fin(inputs, gearing_ratio=.35, dsra_months=0, target_dscr=1.2, debt_sizing_mode=DebtSizingMode.GEARING_CAP,
                      gearing_basis_mode=GearingBasisMode.TOTAL_PROJECT_USES,
                      gearing_cap_repayment_method=GearingCapRepaymentMethod.SAME_COVER_FULL_TERM)
    try:
        return run_clean_production(inputs, project_type=kind)
    finally:
        patch.undo()


@pytest.mark.parametrize("name", ["solar-contracts", "wind-contracts", "solar-same-cover", "solar-contracts-same-cover"])
def test_the_loan_of_the_run_is_paid_from_the_changed_cash(name):
    clean = _run(name)
    run, inputs = clean.g2c_result, clean.project_inputs
    zero = run_agreed_loan_case(run, inputs)
    assert max(require_run_reproduced(zero, run).values()) <= 1e-6 and zero.outcome is LoanOutcome.PAID_ON_TIME
    periods = {p.period_index: p for p in run.financing_result.project_model_result.periods}
    balancing = inputs.revenue.balancing_cost_wind_eur_mwh if name.startswith("wind") else 0.0
    for level in (-10.0, -40.0):
        case = run_agreed_loan_case(run, inputs, changed_inputs=changed_inputs(inputs, "price", level))
        for i, _end, revenue, _cost, _tax in case.operating:
            p = periods[i]
            assert revenue == pytest.approx(p.revenue_keur + level / 100 * (p.revenue_keur + p.production_mwh * balancing / 1000), abs=1e-6)
        assert [(f.commitment_keur, f.principal_due_keur, f.interest_due_keur) for f in case.facilities] == [
            (f.commitment_keur, f.principal_due_keur, f.interest_due_keur) for f in zero.facilities]
        mine = replay(run, inputs, {row[0]: row[2] - row[3] - periods[row[0]].ebitda_keur for row in case.operating})
        for r, o, m in zip(case.rows, [o for o in case.owners if not o.is_construction], mine, strict=True):
            assert (r.cfads_keur, r.overdue_closing_keur, r.reserve_closing_keur, o.loan_closing_keur, o.distribution_keur) == pytest.approx(
                (m["cfads"], m["owed"], m["reserve"], m["loan"], m["equity"]), abs=1e-5)
    late = "same-cover" not in name                                        # a small loan is still paid at 40 % lower prices; the others are not
    assert case.is_complete is not late and (case.highest_overdue_keur > 0) is late


def _price(row, year, n):
    curve = row.get("price_curve")
    return curve[n - 6]["price_eur_mwh"] if curve else row["price_eur_mwh"] * (1 + row["indexation_rate"]) ** (year - 1)


@pytest.mark.parametrize("driver", ["contract_price", "market_price"])
def test_only_the_chosen_prices_move_and_each_contract_keeps_its_dates(driver):
    clean = _run("solar-contracts")
    run, inputs = clean.g2c_result, clean.project_inputs
    terms = {row["id"]: row for row in contracts(inputs, "solar")["streams"]}
    case = run_agreed_loan_case(run, inputs, changed_inputs=changed_inputs(inputs, driver, -20.0))
    axis = [p for p in _build_period_engine(from_project_inputs(inputs)).periods() if p.is_operation]
    before = {p.period_index: p for p in run.financing_result.project_model_result.periods}
    seen = set()
    for n, (p, row) in enumerate(zip(axis, case.operating, strict=True)):
        active = {k for k, v in terms.items() if v["start_date"] <= p.start_date.isoformat() < v["end_date"]}
        seen.add(frozenset(active))
        energy = before[row[0]].production_mwh
        market = _price(terms["market"], p.year_index, n)
        physical = sum(SHARES[k] for k in active if k.startswith("ppa"))
        if driver == "contract_price":                                     # strike and contract prices; the reference stays
            moved = sum(SHARES[k] * _price(terms[k], p.year_index, n) for k in active if k != "market")
        else:                                                              # sold at the captured price; a CfD pays the reference price back
            moved = (1 - physical) * market * .95 - (SHARES["cfd"] * market if "cfd" in active else 0.0)
        assert row[2] - before[row[0]].revenue_keur == pytest.approx(-.2 * energy * moved / 1000, abs=1e-6), (n, sorted(active))
    assert len(seen) >= 5                                                  # overlap, one contract, none, later contract, market alone


def test_what_a_change_of_prices_leaves_alone_and_what_it_refuses():
    inputs = pf.create_generic_solar_reference()
    raw = json.dumps(contracts(inputs, "solar"))
    old, new = json.loads(raw), json.loads(changed_contracts(raw, "price", .5))
    for a, b in zip(old["streams"], new["streams"], strict=True):
        assert b["price_eur_mwh"] == a["price_eur_mwh"] / 2
        assert {k: v for k, v in a.items() if not k.startswith("price")} == {k: v for k, v in b.items() if not k.startswith("price")}
        assert [(p["period_start"], p["price_eur_mwh"] / 2) for p in a.get("price_curve", [])] == [
            (p["period_start"], p["price_eur_mwh"]) for p in b.get("price_curve", [])]
    only_market = {**old, "streams": [r for r in old["streams"] if r["type"] == "merchant"]}
    with pytest.raises(AgreedLoanRefusal) as nothing:
        changed_contracts(json.dumps(only_market), "contract_price", .5)
    assert nothing.value.code == "AGREED_LOAN_NO_EFFECT"
    with pytest.raises(AgreedLoanRefusal) as products:
        changed_contracts(json.dumps({**old, "version": 3}), "price", .5)
    assert products.value.code == "AGREED_LOAN_CONTRACT_PRODUCTS_NOT_SUPPORTED"


def test_loan_life_cover_is_the_discounted_cash_over_the_agreed_loan():
    from app.run_integrity import build_run_integrity_evidence
    from app.run_integrity.evidence import canonical_json
    from finco_core.inputs.valuation import (
        CoverageCalculationDatePolicy, CoverageCashflowBasis, CoverageCfadsCase, CoverageDenominatorBasis, DebtCoverageValuationPolicy,
        DiscountConvention, ValuationPolicies,
    )

    plain = _run("solar-contracts")
    assert loan_life_cover(plain) == (None, "No discount rate for LLCR is set in this Run.")
    policy = DebtCoverageValuationPolicy(.06, CoverageCfadsCase.BASE, CoverageCalculationDatePolicy.FIRST_SENIOR_PERIOD_OPENING,
                                         DiscountConvention.ACT_365_FIXED, "synthetic", CoverageCashflowBasis.RAW_SELECTED_CFADS,
                                         CoverageCashflowBasis.RAW_SELECTED_CFADS, CoverageDenominatorBasis.SENIOR_OPENING_BALANCE)
    clean = run_clean_production(replace(plain.project_inputs, valuation=ValuationPolicies(coverage=policy)), project_type="solar")
    evidence = json.loads(canonical_json(build_run_integrity_evidence(clean)))
    result = run_agreed_loan_cases("solar", clean.project_inputs, evidence, None, "price", (0.0, -20.0))
    assert "refused" not in result and result["no_llcr"] is None
    periods = {p.period_index: p for p in clean.g2c_result.financing_result.project_model_result.periods}
    values = []
    for case in result["cases"]:
        loan = [r for r in case["periods"] if r["due_keur"] > 0]
        start = periods[loan[0]["period"]].period_start
        value = sum(r["cfads_keur"] / 1.06 ** ((date.fromisoformat(r["date"]) - start).days / 365) for r in loan)
        assert case["summary"]["llcr"] == pytest.approx(value / result["loan"]["amount_keur"], abs=1e-9)
        values.append(case["summary"]["llcr"])
    assert values[1] < values[0] - .1
