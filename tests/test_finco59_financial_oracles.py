"""Independent Decimal expectations for the released financing conventions."""
from __future__ import annotations

from dataclasses import replace
from datetime import date
from decimal import Decimal
from math import isinf

import pytest

from finco_core.construction.stage_b2 import (
    CapexPaymentItem, CapexScheduleSet, ConstructionRuntimeConfig, FinancingCostFundingPolicy,
    FundingShortfallError, TimelinePeriod, run_stage_b2,
)
from financial_engine.policies.tax import CashTaxTiming, TaxPolicy
from financial_engine.tax.atad import allocate_atad_to_periods, calculate_annual_atad
from financial_engine.tax.interest_limitation import EquityStatePeriodInput, roll_forward_equity_state
from financial_engine.tax.models import TaxYearCalculationBasis

D = Decimal
# Decimal expectation on a kEUR basis. Tolerance covers the existing float fixed point.
KEUR_TOLERANCE = D("0.00000001")


def _assert_amount(actual, expected):
    assert abs(D(str(actual)) - expected) <= KEUR_TOLERANCE


def _vat_config(vat_rate, *, enabled=True, commitment=300, coupon=.12, fee=.03):
    days = (11, 29, 31)
    boundaries = (
        (date(2032, 1, 21), date(2032, 1, 31)),
        (date(2032, 2, 1), date(2032, 2, 29)),
        (date(2032, 3, 1), date(2032, 3, 31)),
    )
    timeline = tuple(
        TimelinePeriod(i, start, end, days[i] / 360, i < 2, i < 2, False, enabled)
        for i, (start, end) in enumerate(boundaries)
    )
    return ConstructionRuntimeConfig(
        timeline=timeline,
        capex_schedule=CapexScheduleSet((CapexPaymentItem("synthetic", "Equipment", 1500, (2 / 3, 1 / 3), vat_rate),)),
        funding_policy=FinancingCostFundingPolicy((1., 0.)),
        source_total_uses_validation_keur=(),
        equity_available_keur=0,
        shl_available_keur=2000,
        senior_commitment_keur=0,
        vat_facility_enabled=enabled,
        vat_facility_commitment_keur=commitment,
        vat_facility_interest_rate=coupon,
        vat_facility_commitment_fee_rate=fee,
        vat_financing_cost_spending_profile=(1., 0.),
        vat_reimbursement_lag_periods=1,
        vat_schedule_horizon_periods=3,
        vat_commitment_fee_active_periods=2,
    )


def test_vat_modeled_bridge_costs_and_permanent_capex_decimal():
    result = run_stage_b2(_vat_config(.2))
    opening = D(0)
    interest = fee = D(0)
    invoices = (D(200), D(100), D(0))
    repayments = (D(0), D(200), D(100))
    for index, (days, invoice, repayment, row) in enumerate(zip(
        (11, 29, 31), invoices, repayments, result.vat_schedule, strict=True,
    )):
        ending = opening + invoice - repayment
        undrawn = D(300) - ending
        _assert_amount(row.vat_payable_keur, invoice)
        _assert_amount(row.vat_reimbursement_keur, repayment)
        _assert_amount(row.vat_requirement_keur, ending)
        _assert_amount(row.vat_undrawn_keur, undrawn)
        interest += ending * D(".12") * D(days) / D(360)
        if index < 2:
            fee += undrawn * D(".03") * D(days) / D(360)
        opening = ending
    assert opening == 0
    assert max(row.vat_requirement_keur for row in result.vat_schedule) == 200
    _assert_amount(result.capitalized_financing_costs.vat_idc_keur, interest)
    _assert_amount(result.capitalized_financing_costs.vat_commitment_fee_keur, fee)
    _assert_amount(result.final_gfa_keur, D(1500) + interest + fee)
    _assert_amount(sum(result.total_permanent_uses_keur), D(1500) + interest + fee)
    with pytest.raises(FundingShortfallError, match="VAT facility commitment breached"):
        run_stage_b2(_vat_config(.2, commitment=199))
    full_draw = run_stage_b2(_vat_config(.2, commitment=200))
    _assert_amount(full_draw.vat_schedule[0].vat_undrawn_keur, D(0))


def test_vat_disabled_and_zero_pricing_do_not_add_vat_principal_to_uses():
    baseline = run_stage_b2(_vat_config(0, enabled=False, commitment=0, coupon=0, fee=0))
    priced_zero = run_stage_b2(_vat_config(.2, coupon=0, fee=0))
    assert baseline.total_permanent_uses_keur == priced_zero.total_permanent_uses_keur == (1000., 500.)
    assert baseline.final_gfa_keur == priced_zero.final_gfa_keur == 1500
    assert sum(row.vat_payable_keur for row in priced_zero.vat_schedule) == 300


@pytest.mark.parametrize("ebitda,threshold,capacity", [(100, 4, 30), (0, 4, 4), (-25, 4, 4), (-25, 0, 0), (200, 4, 60)])
def test_annual_atad_chronological_allocation(ebitda, threshold, capacity):
    policy = TaxPolicy(
        policy_id="synthetic", policy_version="1",
        corporate_rate=.2, periods_per_tax_year=2, loss_carryforward_years=5,
        atad_enabled=True, atad_ebitda_limit=.3, atad_de_minimis_threshold_keur_annual=threshold,
        cash_tax_timing=CashTaxTiming.TAX_YEAR_LAST_PERIOD,
    )
    basis = TaxYearCalculationBasis(2032, (), (3, 4), 4, ebitda, 0., 45., 0.)
    result = allocate_atad_to_periods(calculate_annual_atad(basis, policy), (22., 23.))
    first = min(D(22), D(capacity))
    second = min(D(23), D(capacity) - first)
    _assert_amount(result.deduction_capacity_keur, D(capacity))
    _assert_amount(result.period_deductible_keur[0], first)
    _assert_amount(result.period_deductible_keur[1], second)
    _assert_amount(result.disallowed_interest_keur, D(45) - first - second)
    unlimited = calculate_annual_atad(basis, replace(policy, atad_enabled=False))
    assert isinf(unlimited.deduction_capacity_keur)
    assert unlimited.deductible_interest_keur == 45


def test_reserve_roll_forward_conserves_equity_and_respects_share_cap():
    rows = (EquityStatePeriodInput(1, 9., 0.), EquityStatePeriodInput(2, -4., 0.),
            EquityStatePeriodInput(3, 25., 3.))
    results = roll_forward_equity_state(
        rows, share_capital_keur=200, legal_reserve_cap_fraction=.2,
        opening_legal_reserve_keur=12, opening_retained_earnings_keur=-6,
    )
    equity_bucket = D(6)
    for result, data, (transfer, reserve, retained) in zip(
        results, rows, ((9, 21, -6), (0, 21, -10), (19, 40, -7)), strict=True,
    ):
        equity_bucket += D(str(data.net_income_keur)) - D(str(data.gross_dividends_keur))
        _assert_amount(result.legal_reserve_transfer_keur, D(transfer))
        _assert_amount(result.closing_legal_reserve_keur, D(reserve))
        _assert_amount(result.closing_retained_earnings_keur, D(retained))
        _assert_amount(result.closing_retained_earnings_keur + result.closing_legal_reserve_keur, equity_bucket)
    no_reserve = roll_forward_equity_state(rows, share_capital_keur=200, legal_reserve_cap_fraction=0)
    assert all(row.legal_reserve_transfer_keur == 0 for row in no_reserve)
    _assert_amount(no_reserve[-1].closing_retained_earnings_keur, D(27))
