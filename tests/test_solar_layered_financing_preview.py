"""Independent Decimal reconciliation of the opt-in Solar three-tier candidate.

These tests do not activate any workspace flag. The original two-facility
contract and normal production Run retain their existing admission boundaries.
"""
from __future__ import annotations

from dataclasses import replace
from datetime import date, timedelta
from decimal import Decimal
import json

import pytest

from finco_core.inputs.financing_instruments import DrawdownEntry, FinancingCollection, FinancingError, RepaymentMode
from financial_engine.financing.solar_layered_preview import SolarSponsorBulletTerms, review_solar_layered_financing
from tests.test_financing_f3_junior_contract import case

D = lambda n: Decimal(str(n))
TOL = 1e-7


def eq(actual, expected):
    assert actual is not None
    assert float(actual) == pytest.approx(float(expected), rel=0, abs=TOL)


def example():
    pi, periods = case("solar")
    construction = [p for p in periods if p.is_construction]
    # Source hours/days and the stable Solar construction shape are independent
    # fixture inputs, not capitalisation or cash rows read back from the review.
    amounts = (D(660), D(330))
    lenders = tuple(replace(i, commitment_keur=float(a), fees=(),
        drawdowns=(DrawdownEntry(construction[0].period_start+timedelta(days=3), float(a*D(".4"))),
                   DrawdownEntry(construction[1].period_start+timedelta(days=5), float(a*D(".6")))),
        repayment=replace(i.repayment, mode=RepaymentMode.LEVEL_PRINCIPAL, grace_months=0))
        for i,a in zip(pi.financing_collection.instruments,amounts,strict=True))
    pi = replace(pi,financing_collection=FinancingCollection(lenders))
    shl_draws = (DrawdownEntry(construction[0].period_start+timedelta(days=14), 200.),
                 DrawdownEntry(construction[1].period_start+timedelta(days=11), 300.))
    maturity = next(p.period_end for p in periods if p.is_operation and p.period_end>
                    max(i.repayment.maturity_date for i in lenders))
    # Independently integrate committed cash coupons over draw-date exposure
    # until COD. Senior/Mezz only; the SHL contract starts interest at COD.
    loan_idc = sum((sum((D(d.amount_keur)*D(i.interest.fixed_rate)*D((pi.info.cod_date-d.draw_date).days)/D(dc)
                     for d in i.drawdowns),D(0)) for i,dc in zip(lenders,(360,360),strict=True)),D(0))
    total_uses = D(pi.capex.hard_capex_keur)+loan_idc
    eq(total_uses, D("33042.790"))
    funding_equity = total_uses-sum(amounts)-D(500)-D(pi.financing.share_capital_keur)-D(pi.financing.share_premium_keur)
    bullet = SolarSponsorBulletTerms(commitment_keur=500.,annual_fixed_coupon=.0675,drawdowns=shl_draws,
             maturity_date=maturity,committed_additional_equity_keur=float(funding_equity))
    return pi,periods,bullet


@pytest.mark.parametrize("factor",[1.,.75])
def test_three_solar_tiers_match_independent_funding_cash_tax_and_balance_sheet(factor):
    pi,periods,bullet = example()
    r = review_solar_layered_financing(pi,bullet,project_technology="solar",ppa_price_factor=factor)
    assert r.committed_run is False
    s,j = pi.financing_collection.instruments
    fin = r.cash_review.financing_result
    f = r.financial_statements_result
    assert f.income_statement_status.value == f.cash_flow_status.value == f.balance_sheet_status.value == "OK"
    assert len(fin.construction_funding.periods)==3
    assert all(v==0 for v in fin.construction_financing.shl_pik_accrual_keur)
    bal = {v.period_index:v for v in f.balance_sheet_periods}
    pnl = {v.period_index:v for v in f.income_statement_periods}
    retained = {v.period_index:v for v in f.retained_earnings_periods}
    construction_model = [p for p in periods if p.is_construction]
    cumulative = dict(capex=D(0),senior=D(0),junior=D(0),shl=D(0),equity=D(0))
    # Independent principal and interest by calendar day and source, not a sum
    # of engine service rows; all source pools and each intermediate BS must tie.
    for idx,(cp,p,hard) in enumerate(zip(fin.construction_funding.periods,construction_model,(20000,13000,0),strict=True)):
        start,end = cp.period_start,cp.period_end
        debt_idc = [sum((D(i.interest.fixed_rate)*D(d.amount_keur)*D((end-max(start,d.draw_date)).days)/D(360)
                        for d in i.drawdowns if d.draw_date<end),D(0)) for i in (s,j)]
        source = [sum((D(d.amount_keur) for d in i.drawdowns if start<=d.draw_date<end),D(0)) for i in (s,j,bullet)]
        uses = D(hard)+sum(debt_idc)
        eq(fin.construction_financing.senior_idc_accrual_keur[idx],debt_idc[0])
        eq(fin.construction_financing.junior_cash_idc.capitalized_cash_by_period_keur[idx],debt_idc[1])
        eq(cp.project_cash_uses_keur,uses)
        eq(cp.senior_draw_keur,source[0]);eq(cp.junior_or_other_main_funding_draw_keur,source[1]);eq(cp.shl_cash_draw_keur,source[2])
        remaining = uses-sum(source)
        eq(cp.share_capital_draw_keur+cp.share_premium_draw_keur+cp.additional_equity_draw_keur,remaining)
        eq(cp.total_sources_keur,uses)
        cumulative["capex"]+=uses
        cumulative["senior"]+=source[0]
        cumulative["junior"]+=source[1]
        cumulative["shl"]+=source[2]
        cumulative["equity"]+=remaining
        bs = bal[p.period_index]
        eq(bs.gross_fixed_assets_keur,cumulative["capex"])
        eq(bs.senior_debt_balance_keur,cumulative["senior"]);eq(bs.junior_debt_balance_keur,cumulative["junior"])
        eq(bs.shl_balance_keur or 0,cumulative["shl"])
        eq(bs.share_capital_keur+bs.share_premium_keur+bs.additional_equity_keur,cumulative["equity"])
        eq(bs.balance_check_keur,D(0))
        eq(pnl[p.period_index].shl_interest_expense_keur,D(0))
    eq(fin.project_uses.total_project_uses_keur,cumulative["capex"])
    eq(r.cash_review.total_shl_cash_contributed_keur,D(500))
    eq(r.cash_review.total_legal_equity_contributed_keur,cumulative["equity"])

    op = {p.period_index:p for p in periods if p.is_operation}
    cf=fin.project_model_result.tax_and_cfads
    taxes=dict(zip(cf.period_indices,cf.corporate_tax_cash_keur))
    accrual=dict(zip(cf.period_indices,cf.tax_keur))
    cfads=dict(zip(cf.period_indices,cf.cfads_keur))
    principals=[D(660),D(330),D(500)]
    installments=[principals[k]/sum(p.period_end<=i.repayment.maturity_date for p in op.values()) for k,i in enumerate((s,j))]
    # Current tax-year allocation can debit pre-COD P&L with a fraction of
    # the first year's CIT accrual even while construction has no sales or
    # sponsor coupon. Do not lose that liability at the COD handoff.
    cit_open=D(0); earned=D(0); retained_cash=D(0)
    for p in construction_model:
        i=p.period_index
        cit_open += D(accrual[i])-D(taxes[i])
        earned -= D(accrual[i])
        eq(pnl[i].cit_accrual_keur,accrual[i])
        eq(bal[i].net_cit_payable_keur,cit_open)
        eq(bal[i].retained_earnings_keur,earned)
    cumulative_depreciation=D(0); prior=None
    for wp in r.cash_review.waterfall_periods:
        if wp.is_construction:
            continue
        i = wp.period_index
        pr = op[i]
        # Contractual lender periods are half-open; the SHL's inclusive
        # operation date is the day after the preceding accounting end.
        days=D((pr.period_end-pr.period_start).days)
        shl_days=D((pr.period_end-(prior+timedelta(days=1) if prior else pi.info.cod_date)).days+1)
        prior=pr.period_end
        it=(principals[0]*D(s.interest.fixed_rate)*days/D(360),
            principals[1]*D(j.interest.fixed_rate)*days/D(360),
            principals[2]*D(bullet.annual_fixed_coupon)*shl_days/D(365))
        pay=(installments[0] if pr.period_end<=s.repayment.maturity_date else D(0),
             installments[1] if pr.period_end<=j.repayment.maturity_date else D(0),
             D(500) if pr.period_end==bullet.maturity_date else D(0))
        x = pnl[i]; bs=bal[i]
        eq(x.senior_interest_expense_keur,it[0]);eq(x.junior_interest_expense_keur,it[1]);eq(x.shl_interest_expense_keur,it[2])
        eq(wp.shl_cash_interest_receipt_keur,it[2]);eq(wp.actual_shl_principal_paid_keur,pay[2]);eq(wp.unpaid_shl_principal_keur,D(0))
        for k in range(3):
            principals[k] -= pay[k]
        eq(bs.senior_debt_balance_keur,principals[0]);eq(bs.junior_debt_balance_keur,principals[1]);eq(bs.shl_balance_keur,principals[2])
        ebitda=D(x.revenue_keur)-D(x.opex_keur)
        eq(cfads[i],ebitda-D(taxes[i]))
        under_lenders=D(cfads[i])-it[0]-pay[0]-it[1]-pay[1]
        eq(wp.signed_post_junior_keur,under_lenders)
        residual=under_lenders-it[2]-pay[2]
        retained_cash += residual-D(wp.legal_equity_distribution_keur)
        eq(bs.unrestricted_cash_keur+bs.distribution_account_balance_keur,retained_cash)
        eq(wp.total_sponsor_net_cashflow_keur,D(wp.pure_equity_net_cashflow_keur)+it[2]+pay[2])
        ebt=ebitda-D(x.book_depreciation_keur)-sum(it)+D(x.financing_income_keur)
        eq(x.earnings_before_tax_keur,ebt)
        cit_open += D(accrual[i])-D(taxes[i])
        eq(bs.net_cit_payable_keur,cit_open)
        cum_reserve = D(bs.legal_reserve_keur or 0.)
        earned += ebt-D(accrual[i])-D(wp.legal_equity_distribution_keur)
        eq(retained[i].closing_retained_earnings_keur,earned-cum_reserve)
        cumulative_depreciation+=D(x.book_depreciation_keur)
        assets=cumulative["capex"]-cumulative_depreciation+retained_cash
        liabilities_plus_equity=sum(principals)+cumulative["equity"]+earned+cit_open
        eq(assets-liabilities_plus_equity,D(0))
        eq(bs.balance_check_keur,D(0))
    assert all(abs(p)<D("0.0000001") for p in principals)


def test_same_fixed_terms_refuse_impossible_shl_maturity_without_arrears():
    pi,_,bullet=example()
    with pytest.raises(FinancingError,match="SOLAR_LAYERED_CONTRACTUAL_SERVICE_CASH_SHORTFALL") as error:
        review_solar_layered_financing(pi,bullet,project_technology="solar",ppa_price_factor=.15)
    payload=json.loads(str(error.value).split(": ",1)[1])
    assert payload["statement_status"]=="REFUSED_NO_RESULT"
    eq(payload["shl_bullet_due_keur"],D(500));eq(payload["shl_contractual_opening_keur"],D(500))
    eq(payload["shl_cash_coupon_due_keur"],D("500")*D(".0675")*D(181)/D(365))
    eq(payload["unfunded_keur"],D(500)+D(payload["shl_cash_coupon_due_keur"])-D(payload["post_lender_cash_keur"]))
    assert all(not k.startswith(("paid_","posted_")) for k in payload)


def test_no_hidden_equity_top_up_no_scoped_out_technology():
    pi,_,bullet=example()
    with pytest.raises(FinancingError,match="SOLAR_LAYERED_UNFUNDED_OR_OVERFUNDED_SOURCES"):
        review_solar_layered_financing(pi,replace(bullet,committed_additional_equity_keur=bullet.committed_additional_equity_keur-1),
                                      project_technology="solar")
    with pytest.raises(FinancingError,match="SOLAR_LAYERED_PREVIEW_REQUIRES_TYPED_SOLAR"):
        review_solar_layered_financing(pi,bullet,project_technology="wind")


def test_ephemeral_candidate_cannot_be_serialized_or_submitted_to_run(monkeypatch):
    from app.services.production_financial_authority import CleanProductionRunUnavailable, run_clean_production
    from finco_core.inputs import project_inputs_to_dict
    from financial_engine.financing import solar_layered_preview as module
    from financial_engine.financing.junior_debt import run_junior_financing
    from financial_engine.financing.project import run_project_financing_model
    from financial_engine.financing.solar_layered_preview import PREVIEW_AUTHORITY
    pi,_,bullet=example()
    real=module._review_solar_financing_ledger
    seen=[]
    def record_preview(inputs):
        seen.append(inputs)
        return real(inputs)
    monkeypatch.setattr(module,"_review_solar_financing_ledger",record_preview)
    result=review_solar_layered_financing(pi,bullet,project_technology="solar")
    assert result.cash_review.financing_result.financing_authority==PREVIEW_AUTHORITY
    with pytest.raises(FinancingError,match="F35_ACTIVE_SHL_NOT_RELEASED"):
        run_junior_financing(seen[0],source_id=PREVIEW_AUTHORITY)
    with pytest.raises(FinancingError,match="F35_ACTIVE_SHL_NOT_RELEASED"):
        run_project_financing_model(seen[0],source_id=PREVIEW_AUTHORITY)
    with pytest.raises(ValueError,match="PREVIEW_IS_NOT_PERSISTABLE"):
        project_inputs_to_dict(seen[0])
    with pytest.raises(CleanProductionRunUnavailable,match="PREVIEW_IS_NOT_RUN_AUTHORITY"):
        run_clean_production(seen[0])
    assert len(seen)==1


def test_period_totals_cannot_hide_a_financial_close_shortfall():
    pi, periods, contract = example()
    fc = pi.info.financial_close
    construction = [p for p in periods if p.is_construction]
    # The independent test project has hard costs of 33,000k, of which
    # 5,500k is contractually due at FC. Both first and second buckets
    # can close at zero across their full dates; no commitment draw is
    # available when the first invoice is due.
    senior, junior = (replace(i, commitment_keur=amount,
        drawdowns=(DrawdownEntry(p.period_start+timedelta(days=7), amount),),
        interest=replace(i.interest,fixed_rate=0.)) for i,p,amount in zip(
            pi.financing_collection.instruments,construction,(16_000.,12_500.)))
    pi = replace(pi,financing_collection=FinancingCollection((senior,junior)),
                 junior_debt_policy=replace(pi.junior_debt_policy,maximum_total_debt_gearing=.95))
    contracted_equity = D(33000)-D(16000)-D(12500)-D(500)
    bullet = replace(contract,drawdowns=(DrawdownEntry(fc+timedelta(days=7), 500.),),
        committed_additional_equity_keur=float(contracted_equity-D(pi.financing.share_capital_keur)-D(pi.financing.share_premium_keur)))
    with pytest.raises(FinancingError,match="SOLAR_LAYERED_FINANCIAL_CLOSE_CASH_SHORTFALL") as error:
        review_solar_layered_financing(pi,bullet,project_technology="solar")
    payload=json.loads(str(error.value).split(": ",1)[1])
    assert payload["date"]==fc.isoformat() and payload["statement_status"]=="REFUSED_NO_RESULT"
    eq(payload["closed_capex_uses_keur"],D(5500))
    assert 0<payload["callable_equity_first_bucket_keur"]<=float(contracted_equity)
    eq(payload["same_day_facility_draws_keur"],D(0))
    eq(payload["unfunded_keur"],D(5500)-D(payload["callable_equity_first_bucket_keur"]))


@pytest.mark.parametrize("at_cod", [True, False])
def test_explicit_canonical_operating_and_lender_construction_windows_must_match(at_cod):
    from financial_engine.adapters.project_inputs import from_project_inputs
    from financial_engine.orchestrator import run_operating_model

    pi, _, bullet = example()
    fc, cod = date(2030, 6, 29), date(2031, 6, 29)
    pi = replace(pi, info=replace(pi.info, financial_close=fc, cod_date=cod,
        construction_months=12, date_authority_version="OD-TIME-01/v1"),
        revenue=replace(pi.revenue, ppa_base_tariff=177., market_prices_curve=(165.,)*pi.info.horizon_years))
    periods = run_operating_model(from_project_inputs(pi)).periods
    op = [p for p in periods if p.is_operation]
    assert op[0].period_start == cod
    lender_draws = (cod if at_cod else cod-timedelta(days=1), date(2030, 12, 29))
    lenders = tuple(replace(i, drawdowns=(DrawdownEntry(d,i.commitment_keur),),
                            repayment=replace(i.repayment,mode=RepaymentMode.BULLET,maturity_date=op[m].period_end))
                    for i,d,m in zip(pi.financing_collection.instruments,lender_draws,(5,7),strict=True))
    pi = replace(pi,financing_collection=FinancingCollection(lenders))
    bullet = replace(bullet,drawdowns=(DrawdownEntry(fc,bullet.commitment_keur),), maturity_date=op[9].period_end)
    code="SOLAR_LAYERED_DRAW_MUST_PRECEDE_COD" if at_cod else "SOLAR_LAYERED_CONSTRUCTION_CALENDAR_MISMATCH"
    with pytest.raises(FinancingError,match=code):
        review_solar_layered_financing(pi,bullet,project_technology="solar")


def test_preview_never_passes_off_non_eur_as_eur():
    from types import SimpleNamespace
    from app.v2.solar_stack_review import _inputs

    draft = SimpleNamespace(snapshot_origin={},to_snapshot=lambda: {"currency":"USD"})
    terms = dict(senior=None, mezzanine=None, shl=None, day_count="act_360", junior_idc_book_life_years=8,
                 max_lender_gearing_pct=89, committed_additional_equity_keur=0, ppa_haircut_pct=None)
    with pytest.raises(FinancingError,match="SOLAR_REVIEW_CURRENCY_UNSUPPORTED"):
        _inputs(SimpleNamespace(draft_inputs=draft),terms)


def test_shl_coupon_at_semester_end_cod_must_cover_the_actual_first_day():
    from financial_engine.adapters.project_inputs import from_project_inputs
    from financial_engine.orchestrator import run_operating_model

    pi, _, bullet = example()
    fc, cod = date(2030, 6, 30), date(2031, 6, 30)
    pi = replace(pi, info=replace(pi.info, financial_close=fc, cod_date=cod,
        construction_months=12, date_authority_version="OD-TIME-01/v1"),
        revenue=replace(pi.revenue, ppa_base_tariff=177., market_prices_curve=(165.,)*pi.info.horizon_years))
    periods = run_operating_model(from_project_inputs(pi)).periods
    op = [p for p in periods if p.is_operation]
    assert op[0].period_start == cod
    assert (op[0].period_end-cod).days+1 == 185
    lenders=tuple(replace(i,drawdowns=(DrawdownEntry(d,i.commitment_keur),),
                          repayment=replace(i.repayment,mode=RepaymentMode.BULLET,maturity_date=op[m].period_end))
                  for i,d,m in zip(pi.financing_collection.instruments,(fc,date(2030,12,30)),(5,7),strict=True))
    pi=replace(pi,financing_collection=FinancingCollection(lenders))
    idc=sum((D(i.commitment_keur)*D(i.interest.fixed_rate)*D((cod-i.drawdowns[0].draw_date).days)/D(360) for i in lenders),D(0))
    funding=D(pi.capex.hard_capex_keur)+idc-sum(D(i.commitment_keur) for i in lenders)-D(bullet.commitment_keur)-D(pi.financing.share_capital_keur)
    bullet=replace(bullet,drawdowns=(DrawdownEntry(fc,bullet.commitment_keur),), maturity_date=op[9].period_end,
                   committed_additional_equity_keur=float(funding))
    with pytest.raises(FinancingError,match="SOLAR_LAYERED_SHL_COUPON_CALENDAR_MISMATCH"):
        review_solar_layered_financing(pi,bullet,project_technology="solar")


@pytest.mark.parametrize("changes",[{"clean_cash_tax_timing_enabled":False},{"prior_tax_loss_keur":1.,"construction_pl":None}])
def test_preview_does_not_replace_an_unsupported_saved_tax_policy(changes):
    pi, _, bullet=example()
    with pytest.raises(FinancingError,match="SOLAR_LAYERED_EXISTING_TAX_TIMING_UNSUPPORTED"):
        review_solar_layered_financing(replace(pi,tax=replace(pi.tax,**changes)),bullet,project_technology="solar")


def test_solar_review_refuses_a_binding_senior_lockup_even_if_fixed_payments_fit():
    pi, _, bullet = example()
    normal = review_solar_layered_financing(pi, bullet, project_technology="solar")
    assert normal.cash_review.total_shl_cash_contributed_keur == 500.
    assert sum(p.actual_shl_principal_paid_keur for p in normal.cash_review.waterfall_periods) == 500.
    constrained = replace(pi, financing=replace(pi.financing, lockup_dscr=1_000.))
    with pytest.raises(FinancingError, match="SOLAR_LAYERED_SENIOR_LOCKUP_NOT_IN_REVIEW"):
        review_solar_layered_financing(constrained, bullet, project_technology="solar")
