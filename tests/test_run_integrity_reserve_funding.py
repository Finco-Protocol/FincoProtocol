"""FIN-003: a clipped Balance Sheet cash line never proves a reserve funded a deficit."""

import copy

import pytest

from app.run_integrity.checks import check_no_unfunded_deficit
from app.run_integrity.contracts import CheckStatus


def _evidence():
    return {
        "cash": [{"period_index": 3, "cash_after_senior_before_reserves": -30.0,
                  "reserve_funding": {"mode": "cash_dsra", "opening": 50.0,
                                      "cash_before": -30.0, "draw": 30.0, "release": 5.0,
                                      "top_up": 0.0, "closing": 15.0, "cash_after": 5.0}}],
        "balance_sheet": [{"period_index": 3, "unrestricted_cash": 0.0,
                           "dsra_balance": 15.0, "distribution_account": 0.0}],
        "senior_debt": {"periods": [{"period_index": 3, "debt_service": 40.0}]},
    }


def test_reconciled_draw_from_funded_senior_cash_reserve_covers_shortfall():
    ev = _evidence()
    before = copy.deepcopy(ev)
    check = check_no_unfunded_deficit(ev)
    assert check.status is CheckStatus.PASS
    assert check.reason_code == "RESERVE_FUNDED_PRE_RESERVE_DEFICIT"
    assert ev == before


def test_confirmed_zero_debt_zero_reserve_with_clipped_unrestricted_cash_does_not_pass():
    ev = _evidence()
    ev["cash"][0]["reserve_funding"].update(mode="none", opening=0, draw=0, release=0, closing=0, cash_after=-30)
    ev["balance_sheet"][0]["dsra_balance"] = 0.0
    ev["senior_debt"]["periods"][0]["debt_service"] = 0.0
    check = check_no_unfunded_deficit(ev)
    assert check.status is CheckStatus.FAIL
    assert check.reason_code == "NEGATIVE_CASH_WITHOUT_FUNDING_SOURCE"
    assert check.max_abs_deviation == 30.0


def test_historical_negative_pre_reserve_without_movements_is_unavailable_not_a_pass():
    ev = _evidence()
    del ev["cash"][0]["reserve_funding"]
    check = check_no_unfunded_deficit(ev)
    assert check.status is CheckStatus.UNAVAILABLE
    assert check.reason_code == "CASH_DEFICIT_FUNDING_EVIDENCE_MISSING"
    ev["cash"][0]["cash_after_senior_before_reserves"] = 10.0
    assert check_no_unfunded_deficit(ev).status is CheckStatus.PASS


@pytest.mark.parametrize("damage", [
    lambda e: e["cash"][0]["reserve_funding"].update(opening=2.0),
    lambda e: e["cash"][0]["reserve_funding"].update(cash_after=8.0),
    lambda e: e["cash"][0]["reserve_funding"].update(mode="dsrf"),
    lambda e: e["balance_sheet"][0].update(dsra_balance=25.0),
])
def test_unreconciled_funding_cannot_be_labeled_reserve_covered(damage):
    ev = _evidence()
    damage(ev)
    assert check_no_unfunded_deficit(ev).status is CheckStatus.FAIL


def test_partial_draw_reports_remaining_shortfall_not_the_full_pre_reserve_amount():
    ev = _evidence()
    ev["cash"][0]["reserve_funding"].update(draw=20.0, release=0.0, closing=30.0, cash_after=-10.0)
    ev["balance_sheet"][0]["dsra_balance"] = 30.0
    check = check_no_unfunded_deficit(ev)
    assert check.status is CheckStatus.FAIL
    assert check.max_abs_deviation == 10.0

def test_reserve_release_without_senior_service_does_not_assert_debt_service_coverage():
    ev = _evidence()
    ev["senior_debt"]["periods"][0]["debt_service"] = 0.0
    check = check_no_unfunded_deficit(ev)
    assert check.status is CheckStatus.UNAVAILABLE
    assert check.reason_code == "CASH_DEFICIT_FUNDING_EVIDENCE_MISSING"

def test_model_reserve_draw_is_carried_into_new_committed_evidence():
    from types import SimpleNamespace
    from app.run_integrity.evidence import _cash
    from finco_core.inputs import DebtServiceReserveSupportMode
    from financial_engine.dsra.contracts import CashDsraInput
    from financial_engine.dsra.model import run_cash_dsra_model
    from financial_engine.results import PostSeniorCashSchedules

    # Synthetic ordinary loan: CFADS 10 and due service 40, funded reserve opens at 50.
    post = PostSeniorCashSchedules((3,), (10.0,), (40.0,), (-30.0,), (0.0,))
    reserve = run_cash_dsra_model(
        post, CashDsraInput(DebtServiceReserveSupportMode.CASH_DSRA, 50.0),
        (SimpleNamespace(period_index=3, is_construction=False),),
    )
    ev = {"cash": _cash(SimpleNamespace(cash_dsra=reserve, post_senior_cash=post)),
          "balance_sheet": [{"period_index": 3, "unrestricted_cash": 0.0,
                             "dsra_balance": 20.0, "distribution_account": 0.0}],
          "senior_debt": {"periods": [{"period_index": 3, "debt_service": 40.0}]}}
    assert ev["cash"][0]["reserve_funding"]["draw"] == 30.0
    check = check_no_unfunded_deficit(ev)
    assert check.status is CheckStatus.PASS and check.reason_code == "RESERVE_FUNDED_PRE_RESERVE_DEFICIT"


@pytest.mark.parametrize("balance_rows", [
    [],
    [{"period_index": 2, "unrestricted_cash": 0.0, "dsra_balance": 15.0, "distribution_account": 0.0}],
    [{"period_index": 3, "unrestricted_cash": None, "dsra_balance": 15.0, "distribution_account": 0.0}],
])
def test_known_deficit_without_complete_same_period_post_reserve_balance_is_fail(balance_rows):
    ev = _evidence()
    del ev["cash"][0]["reserve_funding"]
    ev["balance_sheet"] = balance_rows
    check = check_no_unfunded_deficit(ev)
    assert check.status is CheckStatus.FAIL
    assert check.reason_code == "NEGATIVE_CASH_WITHOUT_FUNDING_SOURCE"
    assert check.max_abs_deviation == 30.0
