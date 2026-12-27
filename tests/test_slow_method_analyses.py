"""A method that repeats the calculation of a project many times limits the analyses with many cases; other projects keep them."""
from __future__ import annotations

import json
from dataclasses import replace

import pytest

from app import project_factories as pf
from app.services.sensitivity_execution import (
    EARLIER_PAGE, FULL_TERM_TOO_LONG_CODE, MAX_FULL_TERM_EVALUATIONS, SLOW_METHOD_TOO_LONG_CODE, too_long,
)
from app.workbook.bankability_config import apply_config
from finco_core.inputs.payment_days import PaymentDays
from tests.test_bank_prices_cover_by_income import COVERS, PRICES
from tests.test_tax_rules import LIMITED


def _project(method):
    base = pf.create_generic_solar_reference()
    half = replace(base, revenue=replace(base.revenue, ppa_production_share=0.5), financing=replace(base.financing, gearing_ratio=0.95))
    config = {"prices": {"bank_prices": PRICES}, "covers": {"cover_by_income": COVERS}, "full term": {"repayment": "same_cover_full_term"}}
    if method in config:
        return apply_config(half, json.dumps({"version": 1, **config[method]}), project_type="Solar")
    return replace(base, **({"payment_days": PaymentDays(45, 30)} if method == "days" else {"tax_rules": LIMITED}))


@pytest.mark.parametrize("method", ["prices", "covers", "days", "tax", "full term"])
def test_a_slow_method_takes_three_cases_and_no_search(method):
    project, plain = _project(method), pf.create_generic_solar_reference()
    code = FULL_TERM_TOO_LONG_CODE if method == "full term" else SLOW_METHOD_TOO_LONG_CODE
    assert too_long([project] * MAX_FULL_TERM_EVALUATIONS) is None
    refused = too_long([plain] * MAX_FULL_TERM_EVALUATIONS + [project])
    search = too_long([project], search=True)
    assert refused[0] == search[0] == code
    assert "Nothing was calculated" in refused[1] and "Nothing was calculated" in search[1] and refused[1] != search[1]
    assert "two levels" in EARLIER_PAGE[code] and "three levels" in refused[1]


def test_the_prices_of_a_bank_do_not_limit_a_project_without_a_bank():
    from app.workbook.equity_shl_config import apply_config as owners
    from tests.test_no_senior_loan import _alone
    alone = owners(_project("prices"), json.dumps(_alone(True)))
    assert alone.financing.debt_sizing_case.merchant_prices_by_calendar_year_eur_mwh and too_long([alone] * 15) is None


@pytest.mark.parametrize("make", [pf.create_generic_solar_reference, pf.create_generic_wind_reference])
def test_a_project_without_such_a_method_is_not_limited(make):
    assert too_long([make()] * 49) is None and too_long([make()], search=True) is None
