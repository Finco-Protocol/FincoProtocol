"""Two new methods at once: a finished, balanced Run or a refusal that names the reason. Synthetic projects."""
from __future__ import annotations

import dataclasses as dc
import json
from datetime import date

import pytest

from app import project_factories as pf
from app.services import production_financial_authority as pfa
from app.workbook import calculation_methods as methods
from app.workbook.bankability_config import apply_config as bank
from app.workbook.equity_shl_config import apply_config as equity
from finco_core.inputs.payment_days import PaymentDays
from finco_core.inputs.tax_rules import TaxRules
from tests.test_bank_prices_cover_by_income import COVERS, PRICES
from tests.test_no_senior_loan import _alone
from tests.test_tax_rules import LIMITED, row


@pytest.fixture(autouse=True)
def opened(monkeypatch):
    for name in ("NO_SENIOR_LOAN", "FULL_TERM_REPAYMENT", "BANK_PRICES", "COVER_BY_INCOME", "PAYMENT_DAYS", "TAX_RULES_BY_YEAR"):
        monkeypatch.setattr(methods, f"{name}_ACTIVATION_ENABLED", True)


def _solar(**document):
    base = pf.create_generic_solar_reference()
    base = dc.replace(base, revenue=dc.replace(base.revenue, ppa_production_share=0.5))
    return bank(base, json.dumps({"version": 1, **document}), project_type="Solar") if document else base


def _run(project):
    return pfa.run_clean_production(project, project_type="solar")


@pytest.mark.parametrize("project,reason", [
    (lambda: dc.replace(_solar(repayment="same_cover_full_term"), tax_rules=LIMITED), "TAX_RULES_WITH_OTHER_METHOD.*same cover until the last date"),
    (lambda: dc.replace(_solar(cover_by_income=COVERS), tax_rules=LIMITED), "TAX_RULES_WITH_OTHER_METHOD.*one cover for each kind of income"),
    (lambda: dc.replace(_solar(cover_by_income=COVERS), payment_days=PaymentDays(45, 30)), "PAYMENT_DAYS_NOT_SUPPORTED.*one cover for each kind"),
    (lambda: _solar(cover_by_income=COVERS, repayment="same_cover_full_term"), "COVER_BY_INCOME_FULL_TERM"),
    (lambda: dc.replace(_solar(bank_prices=PRICES), payment_days=PaymentDays(45, 30)), "PAYMENT_DAYS_BANK_CASH"),
])
def test_pairs_that_are_not_offered_are_refused_by_name_before_a_loan_is_shown(project, reason):
    with pytest.raises(pfa.CleanProductionRunUnavailable, match=reason):
        _run(project())


def test_a_junior_loan_with_payment_days_is_refused_by_name():
    from financial_engine.payment_days import PaymentDaysError, require_supported
    from tests.test_financing_f3_junior_contract import case
    project, _ = case("solar")
    with pytest.raises(PaymentDaysError, match="a junior loan"):
        require_supported(dc.replace(project, payment_days=PaymentDays(45, 30)))


def test_without_a_bank_the_covers_a_project_once_had_are_not_used():
    plain, covered = (equity(p, json.dumps(_alone(True))) for p in (_solar(), _solar(cover_by_income=COVERS)))
    a, b = _run(plain).g2c_result, _run(covered).g2c_result
    assert a.total_sponsor_xirr == b.total_sponsor_xirr and a.total_sponsor_receipts_keur == b.total_sponsor_receipts_keur


def test_the_owners_loan_is_averaged_over_the_days_of_operation():
    base = pf.create_generic_solar_reference()
    base = dc.replace(base, info=dc.replace(base.info, cod_date=date(2031, 10, 1), construction_months=21, financial_close=date(2030, 1, 1)),
                      tax_rules=TaxRules((row(owner_loan_ratio=1.0),)))
    base = dc.replace(base, capex=dc.replace(base.capex, **{
        n: dc.replace(getattr(base.capex, n), y0_share=1.0, spending_profile=()) for n in base.capex._CAPEX_ITEM_FIELDS}))
    result = _run(base).g2c_result
    funding = result.financing_result
    paid = funding.share_capital_keur + funding.share_premium_keur + funding.other_equity_funding_before_shl_keur + funding.additional_equity_keur
    first = result.tax_rules.years[0]
    rows = [w for w in result.waterfall_periods if not w.is_construction]
    assert first.year == 2031 and first.owner_interest_keur > 0.0
    assert rows[0].shl_opening_balance_keur == pytest.approx(funding.derived_shl_cash_principal_keur)
    assert first.above_ratio_keur == pytest.approx(first.owner_interest_keur * (1 - paid / rows[0].shl_opening_balance_keur), rel=1e-9)


def test_losses_from_before_lower_the_tax_with_and_without_loans():
    from finco_core.inputs._models import OpeningTaxLossVintageParams
    base = pf.create_generic_solar_reference()
    rules = TaxRules((row(losses=5),))
    before = _run(dc.replace(base, tax_rules=rules)).g2c_result
    vintage = OpeningTaxLossVintageParams(origin_tax_year=2030, opening_amount_keur=3000.0)
    after = _run(dc.replace(base, tax_rules=rules, tax=dc.replace(base.tax, opening_tax_loss_vintages=(vintage,)))).g2c_result
    total = lambda r: r.return_summary.project.total_project_tax_outflow_keur  # noqa: E731
    assert abs(total(before)) - abs(total(after)) == pytest.approx(600.0, abs=1e-6)          # 20 % of 3,000, all of it used in time
    assert after.return_summary.project.project_xirr > before.return_summary.project.project_xirr
    assert sum(y.loss_used_keur for y in after.tax_rules.years) - sum(y.loss_used_keur for y in before.tax_rules.years) == pytest.approx(3000.0)
