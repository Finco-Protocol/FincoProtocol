"""Opt-in local evidence for one narrow Solar lender/sponsor capital structure.

No application writer, Run, production flag, tax policy, cash-sweep policy, or
default changes. All three commitments and the residual *committed* equity are
independently specified. Reuse normal loan, tax, waterfall and statement kernels.
"""
from __future__ import annotations

from dataclasses import dataclass, fields, replace
from datetime import date, timedelta
import json
from math import fsum, isfinite
from typing import TYPE_CHECKING

from finco_core.inputs import SponsorFundingMode, SHLRepaymentMethod
from finco_core.inputs._models import ShlConstructionInterestMethod, ShlTimingBasis
from finco_core.inputs.junior_debt import JuniorCapitalizedCashInterest, JuniorFundedCapex, JuniorProjectInputs
from finco_core.inputs.solar_layered_preview import (
    SolarLayeredPreviewInputs, SolarReviewError, SolarSponsorBulletTerms, _number, solar_review_refusals,
)
from financial_engine.financing.junior_debt import (
    JuniorConstructionFinancingResult, JuniorFinancingResult, TOLERANCE_KEUR,
    contractual_schedules, validate_project_boundary,
)

if TYPE_CHECKING:
    from financial_engine.financial_statements.contracts import FinancialStatementsResult
    from financial_engine.shareholder_waterfall.contracts import ShlScheduleReconciliation

PREVIEW_AUTHORITY = "SOLAR_FIXED_SENIOR_MEZZANINE_SHL_REVIEW_V1"


@dataclass(frozen=True, kw_only=True)
class SolarReviewCashPeriod:
    """Only the cash evidence this fixed, no-reserve, open-gate slice can substantiate."""
    period_index: int
    cashflow_date: date
    is_construction: bool
    signed_post_senior_keur: float = 0.
    signed_post_junior_keur: float = 0.
    shl_gross_interest_keur: float = 0.
    shl_cash_interest_receipt_keur: float = 0.
    shl_pik_keur: float = 0.
    actual_shl_principal_paid_keur: float = 0.
    unpaid_shl_principal_keur: float = 0.
    actual_shl_closing_balance_keur: float = 0.
    distribution_account_inflow_keur: float = 0.
    distribution_account_release_keur: float = 0.
    distribution_account_closing_keur: float = 0.
    unrestricted_cash_closing_keur: float = 0.
    opening_legal_reserve_keur: float = 0.
    legal_equity_distribution_keur: float = 0.
    gross_dividend_paid_keur: float = 0.
    pure_equity_net_cashflow_keur: float = 0.
    total_sponsor_net_cashflow_keur: float = 0.


@dataclass(frozen=True, kw_only=True)
class SolarReviewCashEvidence:
    """For the statement reader only, not a production waterfall or valuation result."""
    financing_result: JuniorFinancingResult
    waterfall_periods: tuple[SolarReviewCashPeriod, ...]
    total_legal_equity_contributed_keur: float
    total_shl_cash_contributed_keur: float
    shl_schedule_reconciliation: ShlScheduleReconciliation


@dataclass(frozen=True, kw_only=True)
class SolarLayeredPreview:
    cash_review: SolarReviewCashEvidence
    financial_statements_result: FinancialStatementsResult
    ppa_price_factor: float
    authority: str = PREVIEW_AUTHORITY
    committed_run: bool = False


@solar_review_refusals
def review_solar_layered_financing(
    pi: JuniorProjectInputs,
    bullet: SolarSponsorBulletTerms,
    *,
    project_technology: str,
    ppa_price_factor: float = 1.0,
) -> SolarLayeredPreview:
    """Run the canonical ledgers for a supplied Solar candidate, never persist.

    The caller must pass the declared technology of the authorized, typed
    project. Stress changes only a scalar PPA tariff. Lender/SHL commitments,
    maturities, draws, the existing explicit tax policy and approved equity all
    stay fixed. No resizing, new funding, or partial payment accounting is used.
    """
    from financial_engine.adapters.project_inputs import from_project_inputs
    from financial_engine.financial_statements import assemble_decision_complete_financial_statements
    from financial_engine.orchestrator import run_operating_model
    from financial_engine.run_scope import engine_run_scope

    if project_technology != "solar" or type(pi) is not JuniorProjectInputs or pi.technical.bess_enabled:
        raise SolarReviewError("SOLAR_LAYERED_PREVIEW_REQUIRES_TYPED_SOLAR")
    validate_project_boundary(pi)
    if any(facility.fees for facility in pi.financing_collection.instruments):
        raise SolarReviewError("SOLAR_LAYERED_LENDER_FEES_UNSUPPORTED")
    if not pi.tax.clean_cash_tax_timing_enabled or pi.tax.initial_tax_loss_keur > 0:
        raise SolarReviewError("SOLAR_LAYERED_EXISTING_TAX_TIMING_UNSUPPORTED")
    if not isinstance(bullet, SolarSponsorBulletTerms) or not _number(ppa_price_factor, positive=True) or ppa_price_factor > 1:
        raise SolarReviewError("SOLAR_LAYERED_PREVIEW_FACTOR_UNSUPPORTED")
    fc, cod = pi.info.financial_close, pi.info.cod_date
    all_instruments = (*pi.financing_collection.instruments, bullet)
    if (fc is None or cod is None or fc >= cod
            or any(not fc <= entry.draw_date < cod for instrument in all_instruments for entry in instrument.drawdowns)):
        raise SolarReviewError("SOLAR_LAYERED_DRAW_MUST_PRECEDE_COD")
    if ppa_price_factor != 1 and getattr(pi.revenue, "multistream_config_json", ""):
        raise SolarReviewError("SOLAR_LAYERED_PREVIEW_STRESS_REQUIRES_SCALAR_PPA")
    effective = replace(pi, revenue=replace(pi.revenue, ppa_base_tariff=pi.revenue.ppa_base_tariff * ppa_price_factor))
    with engine_run_scope():
        periods = run_operating_model(from_project_inputs(effective)).periods
        maturity = next((p.period_index for p in periods if p.is_operation and p.period_end == bullet.maturity_date), None)
        if maturity is None or any(i.repayment.maturity_date >= bullet.maturity_date for i in pi.financing_collection.instruments):
            raise SolarReviewError("SOLAR_LAYERED_SHL_MATURITY_AFTER_BOTH_LENDERS_REQUIRED")
        fin = replace(effective.financing,
            sponsor_funding_mode=SponsorFundingMode.SHARE_CAPITAL_THEN_SHL,
            shl_amount_keur=bullet.commitment_keur, clean_shl_principal_keur=bullet.commitment_keur,
            shl_rate=bullet.annual_fixed_coupon, clean_shl_repayment_method=SHLRepaymentMethod.BULLET,
            shl_construction_day_count_fraction=0.0, shl_idc_keur=0.0, shl_day_count_convention="ACT_365_FIXED",
            shl_construction_interest_method=ShlConstructionInterestMethod.SIMPLE,
            shl_timing_basis=ShlTimingBasis.ABSOLUTE_INDEX, shl_principal_eligibility_start_period=maturity,
            shl_maturity_period_index=maturity)
        layered = SolarLayeredPreviewInputs(
            **{f.name: fin if f.name=="financing" else getattr(effective,f.name) for f in fields(JuniorProjectInputs)},
            sponsor_bullet=bullet,
        )
        financing = _review_solar_financing_ledger(layered)
        cash_review = _review_solar_cash(flows=financing, pi=layered)
        statements = assemble_decision_complete_financial_statements(cash_review, layered)
        if (any(status.value != "OK" for status in (statements.income_statement_status,
                statements.cash_flow_status, statements.balance_sheet_status))
                or any(row.balance_check_keur is None or abs(row.balance_check_keur) > TOLERANCE_KEUR
                       for row in statements.balance_sheet_periods)):
            raise SolarReviewError("SOLAR_LAYERED_STATEMENTS_NOT_RECONCILED",
                                 "/".join(status.value for status in (statements.income_statement_status,
                                          statements.cash_flow_status, statements.balance_sheet_status)))
    return SolarLayeredPreview(cash_review=cash_review, financial_statements_result=statements,
                               ppa_price_factor=ppa_price_factor)


def _review_solar_financing_ledger(pi: SolarLayeredPreviewInputs) -> JuniorFinancingResult:
    """Build the candidate G2A ledger without changing the released F3.5 calculator.

    The typed candidate cannot be constructed by a normal Run request.
    Reuse released contractual
    schedules, construction allocations and the financial statement contracts.
    """
    from finco_core.construction.allocator import allocate_construction_sources_per_period
    from finco_core.construction.stage_b2 import CapitalizedFinancingCosts, apply_capitalized_financing_costs
    from financial_engine.adapters.project_inputs import from_project_inputs, build_senior_debt_model_input_from_project_inputs
    from financial_engine.book_basis import build_book_depreciable_asset_basis
    from financial_engine.financing.generic_product_policy import derive_construction_financing
    from financial_engine.financing.project_uses import compute_project_uses
    from financial_engine.financing.stack import build_construction_funding_schedule
    from financial_engine.inputs import PeriodInterestInput
    from financial_engine.orchestrator import run_operating_model, run_senior_debt_model

    if type(pi) is not SolarLayeredPreviewInputs:
        raise SolarReviewError("SOLAR_LAYERED_PREVIEW_SCOPE_REQUIRED")
    # Apply the standard lender/cost/tax restrictions unchanged to the two
    # lender projection, before binding the separate sponsor terms in this slice.
    lender_validation = JuniorProjectInputs(**{
        f.name: replace(pi.financing, sponsor_funding_mode=SponsorFundingMode.EQUITY_ONLY)
        if f.name == "financing" else getattr(pi, f.name)
        for f in fields(JuniorProjectInputs)
    })
    validate_project_boundary(lender_validation)
    periods = run_operating_model(from_project_inputs(pi, source_id=PREVIEW_AUTHORITY)).periods
    construction = derive_construction_financing(pi)
    # Operating-date authority and the generic lender construction
    # grid are independent for legacy and explicitly dated projects.
    # Refuse the combination if the same date would acquire two meanings.
    model_windows = tuple((p.period_start, p.period_end) for p in periods if p.is_construction)
    funding_windows = tuple((p.start_date, p.end_date + timedelta(days=1)) for p in construction.periods)
    operations = tuple(p for p in periods if p.is_operation)
    if (not model_windows or model_windows != funding_windows or not operations
            or model_windows[0][0] != pi.info.financial_close
            or model_windows[-1][1] != pi.info.cod_date or operations[0].period_start != pi.info.cod_date):
        raise SolarReviewError("SOLAR_LAYERED_CONSTRUCTION_CALENDAR_MISMATCH")
    senior_facility, junior_facility = contractual_schedules(pi, periods)
    n = len(construction.periods)
    s, j = senior_facility, junior_facility
    cost = JuniorCapitalizedCashInterest.from_funded_ledger(j.instrument_id,
        pi.financing_collection.content_digest(), j.construction_idc_keur, pi.junior_debt_policy.idc_book_life_years)
    senior_cost = CapitalizedFinancingCosts(senior_idc_keur=fsum(s.construction_idc_keur),
        senior_commitment_fee_keur=fsum(s.construction_commitment_fees_keur),
        structuring_fee_keur=fsum(s.upfront_fees_keur), vat_idc_keur=0., vat_commitment_fee_keur=0.)
    capex = apply_capitalized_financing_costs(pi.capex, senior_cost)
    capex = JuniorFundedCapex(**{f.name: getattr(capex, f.name) for f in fields(type(pi.capex))}, junior_cash_idc=cost)
    working = replace(pi, capex=capex)
    uses = compute_project_uses(working)
    senior_capacity = uses.total_project_uses_keur * pi.financing.gearing_ratio
    if s.commitment_keur > senior_capacity + TOLERANCE_KEUR:
        raise SolarReviewError("F35_SENIOR_GEARING_CAP_EXCEEDED")
    total_debt = s.commitment_keur + j.commitment_keur
    if total_debt > uses.total_project_uses_keur * pi.junior_debt_policy.maximum_total_debt_gearing + TOLERANCE_KEUR:
        raise SolarReviewError("F35_TOTAL_DEBT_GEARING_CAP_EXCEEDED")
    # The third layer is a sponsor instrument, never part of lender gearing.
    # Its construction cash is contract-dated. Equity is an independently
    # committed amount, not the value that makes an underfunded model balance.
    bullet = pi.sponsor_bullet
    dated_draws = [
        tuple(d for d in bullet.drawdowns if p.start_date <= d.draw_date <= p.end_date)
        for p in construction.periods
    ]
    if (sum(map(len, dated_draws)) != len(bullet.drawdowns)
            or any(d.draw_date >= pi.info.cod_date for d in bullet.drawdowns)):
        raise SolarReviewError("SOLAR_LAYERED_SHL_DRAW_OUTSIDE_CONSTRUCTION")
    shl_draws = tuple(fsum(d.amount_keur for d in ds) for ds in dated_draws)
    shl_cash = bullet.commitment_keur
    equity = bullet.committed_additional_equity_keur
    gap = uses.total_project_uses_keur - fsum((s.commitment_keur, j.commitment_keur, shl_cash,
                                               pi.financing.share_capital_keur, pi.financing.share_premium_keur, equity))
    if abs(gap) > 1e-7:
        raise SolarReviewError("SOLAR_LAYERED_UNFUNDED_OR_OVERFUNDED_SOURCES",
                             json.dumps({"signed_unfunded_keur": gap}))
    hard = tuple(fsum(getattr(pi.capex, item.code).amount_keur * item.payment_weights[i]
        for item in construction.capex_items) for i in range(n))
    total_uses = tuple(hard[i] + s.construction_idc_keur[i] + j.construction_idc_keur[i]
        + s.construction_commitment_fees_keur[i] + s.upfront_fees_keur[i] for i in range(n))
    if abs(fsum(total_uses) - uses.total_project_uses_keur) > TOLERANCE_KEUR:
        raise SolarReviewError("F35_CONSTRUCTION_USES_MISMATCH")
    residual = tuple(total_uses[i] - s.construction_draws_keur[i] - j.construction_draws_keur[i] - shl_draws[i] for i in range(n))
    if any(v < -TOLERANCE_KEUR for v in residual):
        raise SolarReviewError("SOLAR_LAYERED_CONSTRUCTION_PERIOD_OVERFUNDED")
    rows = allocate_construction_sources_per_period(period_uses=tuple(max(0., v) for v in residual),
        share_capital_keur=pi.financing.share_capital_keur, share_premium_keur=pi.financing.share_premium_keur,
        other_committed_equity_keur=0., additional_equity_keur=equity, shl_cash_keur=0., junior_keur=0., senior_commitment_keur=0.)
    # The canonical CAPEX schedule puts y0_share at Financial Close
    # and the remaining uses/IDC at the construction bucket ends. A
    # bucket that balances does not prove that Close can be funded.
    # Count only same-day contractual draws and the equity actually
    # committed to that bucket, callable as needed; nothing from later
    # buckets, no equity plug and no deferred payment to an EPC vendor.
    fc = pi.info.financial_close
    if fc is None or construction.periods[0].start_date != fc:
        raise SolarReviewError("SOLAR_LAYERED_FINANCIAL_CLOSE_AUTHORITY_UNAVAILABLE")
    first = rows[0]
    equity_at_close = fsum((first.share_capital_draw_keur, first.share_premium_draw_keur,
                            first.additional_equity_draw_keur))
    paid_at_close = [fsum(d.amount_keur for d in contract.drawdowns if d.draw_date == fc)
                     for contract in (*pi.financing_collection.instruments, bullet)]
    due_at_close = fsum(getattr(pi.capex, col.code).amount_keur * getattr(pi.capex, col.code).y0_share
                       for col in construction.capex_items)
    cash_at_close = equity_at_close + fsum(paid_at_close)
    if due_at_close - cash_at_close > TOLERANCE_KEUR:
        raise SolarReviewError("SOLAR_LAYERED_FINANCIAL_CLOSE_CASH_SHORTFALL", json.dumps({
            "date": fc.isoformat(), "closed_capex_uses_keur": due_at_close,
            "same_day_facility_draws_keur": fsum(paid_at_close),
            "callable_equity_first_bucket_keur": equity_at_close,
            "available_funding_keur": cash_at_close, "unfunded_keur": due_at_close - cash_at_close,
            "statement_status": "REFUSED_NO_RESULT",
        }, sort_keys=True))
    rows = tuple(replace(r, period_uses_keur=total_uses[i], senior_draw_keur=s.construction_draws_keur[i],
        junior_draw_keur=j.construction_draws_keur[i], shl_draw_keur=shl_draws[i], total_sources_keur=r.total_sources_keur
        + s.construction_draws_keur[i] + j.construction_draws_keur[i] + shl_draws[i]) for i, r in enumerate(rows))
    dates = tuple((p.start_date, p.end_date + timedelta(days=1), p.end_date + timedelta(days=1)) for p in construction.periods)
    funding = build_construction_funding_schedule(construction_period_count=n, total_project_uses_keur=uses.total_project_uses_keur,
        senior_keur=s.commitment_keur, junior_keur=j.commitment_keur, share_capital_keur=pi.financing.share_capital_keur,
        share_premium_keur=pi.financing.share_premium_keur, other_committed_equity_keur=0., additional_equity_keur=equity,
        shl_cash_keur=shl_cash, period_dates=dates, canonical_economic_allocations=rows)
    model_input = build_senior_debt_model_input_from_project_inputs(working, source_id=PREVIEW_AUTHORITY)
    from financial_engine.shl.construction import ShlConstructionPeriodInput
    if model_input.shareholder_loan is None:
        raise SolarReviewError("SOLAR_LAYERED_CANONICAL_SHL_CONTRACT_MISSING")
    shl_contract = replace(model_input.shareholder_loan,
        construction_periods_override=tuple(ShlConstructionPeriodInput(draw_keur=draw, day_count_fraction=0.,
                                                                      period_index=i)
                                            for i, draw in enumerate(shl_draws, 1)),
        construction_period_end_dates_override=tuple(p.end_date for p in construction.periods))
    model_input = replace(model_input, shareholder_loan=shl_contract)
    junior_interest = dict(zip(j.period_indices, j.interest_keur))
    existing = {r.period_index: r for r in model_input.tax.period_interest}
    if any(r.other_interest_keur or r.shl_interest_keur for r in existing.values()):
        raise SolarReviewError("F35_COMPETING_OTHER_INTEREST")
    interest = tuple(replace(existing.get(p.period_index, PeriodInterestInput(p.period_index)),
        other_interest_keur=junior_interest.get(p.period_index, 0.)) for p in periods if p.is_operation)
    tax = replace(model_input.tax, period_interest=interest)
    model = run_senior_debt_model(replace(model_input, tax=tax))
    schedule = model.shareholder_loan
    if schedule is None:
        raise SolarReviewError("SOLAR_LAYERED_CANONICAL_SHL_CONTRACT_MISSING")
    shl_coupon_by_index = dict(zip(schedule.period_indices, schedule.shl_gross_interest_keur))
    senior = model.senior_debt
    if senior is None or not senior.diagnostics.get("is_authoritative", False):
        raise SolarReviewError("F35_SENIOR_NOT_AUTHORITATIVE")
    for output, field in (("senior_debt_opening_keur", "opening_keur"), ("senior_interest_keur", "interest_keur"),
        ("senior_principal_keur", "principal_keur"), ("senior_debt_service_keur", "debt_service_keur"),
        ("senior_debt_closing_keur", "closing_keur")):
        expected = dict(zip(s.period_indices, getattr(s, field)))
        if any(abs(v - expected.get(i, 0.)) > TOLERANCE_KEUR for i, v in zip(senior.period_indices, getattr(senior, output))):
            raise SolarReviewError("F35_SENIOR_HANDSHAKE_FAILED", output)
    cfads = dict(zip(model.tax_and_cfads.period_indices, model.tax_and_cfads.cfads_keur))
    service_s, service_j = dict(zip(s.period_indices, s.debt_service_keur)), dict(zip(j.period_indices, j.debt_service_keur))
    last_operating_end = None
    for p in operations:
        i = p.period_index
        s_due, j_due = service_s.get(i, 0.), service_j.get(i, 0.)
        coupon = shl_coupon_by_index.get(i, 0.)
        accrual_start = pi.info.cod_date if last_operating_end is None else last_operating_end + timedelta(days=1)
        last_operating_end = p.period_end
        shl_open = shl_cash if i <= shl_contract.maturity_period_index else 0.
        shl_act_days = (p.period_end - accrual_start).days + 1
        contractual_coupon = shl_open * bullet.annual_fixed_coupon * shl_act_days / 365.
        # The common SHL bridge translates legacy Jun 30/Dec 31 period
        # boundaries. That can drop the actual first day when COD is
        # itself such a boundary: refuse unlike evidence, not the date.
        if shl_act_days <= 0 or abs(coupon - contractual_coupon) > TOLERANCE_KEUR:
            raise SolarReviewError("SOLAR_LAYERED_SHL_COUPON_CALENDAR_MISMATCH")
        bullet_due = shl_cash if i == shl_contract.maturity_period_index else 0.
        due = fsum((s_due, j_due, coupon, bullet_due))
        if cfads[i] + TOLERANCE_KEUR < due:
            raise SolarReviewError("SOLAR_LAYERED_CONTRACTUAL_SERVICE_CASH_SHORTFALL", json.dumps({
                "period_index": i, "period_end": p.period_end.isoformat(), "base_cfads_keur": cfads[i],
                "senior_due_keur": s_due, "mezzanine_due_keur": j_due, "shl_cash_coupon_due_keur": coupon,
                "shl_bullet_due_keur": bullet_due, "post_lender_cash_keur": cfads[i] - s_due - j_due,
                "unfunded_keur": due - cfads[i],
                "senior_contractual_opening_keur": dict(zip(s.period_indices, s.opening_keur)).get(i, 0.),
                "mezzanine_contractual_opening_keur": dict(zip(j.period_indices, j.opening_keur)).get(i, 0.),
                "shl_contractual_opening_keur": shl_open,
                "statement_status": "REFUSED_NO_RESULT",
            }, sort_keys=True))
    if any(abs(v) > TOLERANCE_KEUR for v in schedule.shl_pik_interest_keur):
        raise SolarReviewError("SOLAR_LAYERED_SHL_CASH_ONLY_NOT_SETTLED")
    zero = (0.,) * n
    cfr = JuniorConstructionFinancingResult(period_start_dates=tuple(d[0] for d in dates),
        period_end_dates=tuple(p.end_date for p in construction.periods), hard_capex_uses_keur=hard,
        total_period_uses_keur=total_uses, senior_draws_keur=s.construction_draws_keur,
        cumulative_senior_keur=tuple(fsum(s.construction_draws_keur[:i+1]) for i in range(n)),
        senior_idc_accrual_keur=s.construction_idc_keur, senior_commitment_fee_accrual_keur=s.construction_commitment_fees_keur,
        structuring_fee_keur=s.upfront_fees_keur, shl_allocation_keur=shl_draws, shl_cash_contribution_keur=shl_draws,
        shl_day_count_fraction=zero, shl_pik_accrual_keur=zero,
        total_capitalized_financing_keur=senior_cost.total_keur + cost.amount_keur,
        shl_construction_pik_keur=0., opening_operating_shl_keur=shl_cash, final_total_project_uses_keur=uses.total_project_uses_keur,
        final_senior_commitment_keur=s.commitment_keur, sources_uses_residual_keur=funding.total_audit_residual_keur,
        outer_iterations=1, outer_residual_keur=0., stage_b2_iterations=0, stage_b2_residual_keur=0.,
        share_capital_draws_keur=tuple(r.share_capital_draw_keur for r in rows), share_premium_draws_keur=tuple(r.share_premium_draw_keur for r in rows),
        other_committed_equity_draws_keur=zero, additional_equity_draws_keur=tuple(r.additional_equity_draw_keur for r in rows),
        junior_draws_keur=j.construction_draws_keur, period_sources_uses_residual_keur=tuple(r.residual_keur for r in rows),
        senior_idc_capitalized_uses_keur=s.construction_idc_keur, senior_commitment_fee_capitalized_keur=fsum(s.construction_commitment_fees_keur),
        authority=PREVIEW_AUTHORITY, junior_cash_idc=cost)
    return JuniorFinancingResult(project_model_result=model, project_uses=uses, dscr_debt_capacity_keur=None,
        gearing_basis_keur=uses.total_project_uses_keur, gearing_ratio=pi.financing.gearing_ratio,
        gearing_debt_capacity_keur=senior_capacity, final_senior_commitment_keur=s.commitment_keur,
        binding_senior_constraint="EXPLICIT_SENIOR_COMMITMENT", junior_or_other_main_project_funding_keur=j.commitment_keur,
        share_capital_keur=pi.financing.share_capital_keur, share_premium_keur=pi.financing.share_premium_keur,
        other_equity_funding_before_shl_keur=0., additional_equity_keur=equity, derived_shl_cash_principal_keur=shl_cash,
        shl_construction_pik_keur=0., opening_operating_shl_balance_keur=shl_cash, construction_funding=funding,
        shareholder_loan_model_input=shl_contract,
        fixed_point_iteration_count=1, fixed_point_maximum_difference_keur=0., construction_financing=cfr,
        book_depreciable_asset_basis=build_book_depreciable_asset_basis(pi.capex, cfr),
        senior_facility=s, junior_facility=j, financing_collection_digest=pi.financing_collection.content_digest(),
        financing_authority=PREVIEW_AUTHORITY)



def _review_solar_cash(*, flows: JuniorFinancingResult, pi: SolarLayeredPreviewInputs) -> SolarReviewCashEvidence:
    """Reconcile the direct fixed cash review without touching the released dispatcher.

    The lender schedules and base CFADS come from G2A. With no reserve,
    distribution accounting, or binding senior lock-up, cash remaining
    after both lenders goes to the canonical SHL scheduler; only its
    positive residual is modeled as legal equity cash. Unsupported locks
    are refused instead of approximating their impact on cash or tax.
    """
    from finco_core.engine.period_engine import map_period_vector
    from financial_engine.shareholder_waterfall.model import reconcile_shl_schedules
    from financial_engine.shl.production import compute_shareholder_loan_schedules

    model = flows.project_model_result
    post, senior = model.post_senior_cash, model.senior_debt
    loan = flows.shareholder_loan_model_input
    if post is None or senior is None or loan is None or model.axis_contract is None:
        raise SolarReviewError("SOLAR_LAYERED_CASH_EVIDENCE_INCOMPLETE")
    full_axis = tuple(p.period_index for p in model.periods)
    post_senior = map_period_vector(post.period_indices, post.cash_after_senior_before_reserves_keur,
                                   label="solar_review.post_senior", expected_indices=full_axis)
    dscr = map_period_vector(senior.period_indices, senior.base_dscr, label="solar_review.senior_dscr",
                             expected_indices=model.axis_contract.senior_axis)
    service = map_period_vector(senior.period_indices, senior.senior_debt_service_keur,
                                label="solar_review.senior_service", expected_indices=model.axis_contract.senior_axis)
    lockup = pi.financing.lockup_dscr
    if not _number(lockup):
        raise SolarReviewError("SOLAR_LAYERED_SENIOR_LOCKUP_NOT_IN_REVIEW")
    post_lender = {}
    for p in model.periods:
        if not p.is_operation:
            continue
        i = p.period_index
        ratio = dscr.get(i)
        if service.get(i, 0.) > TOLERANCE_KEUR and (
            ratio is None or not isfinite(ratio) or ratio < lockup
        ):
            raise SolarReviewError("SOLAR_LAYERED_SENIOR_LOCKUP_NOT_IN_REVIEW", p.period_end.isoformat())
        available = post_senior[i] - flows.junior_values(i)["junior_debt_service_keur"]
        if not isfinite(available) or available < -TOLERANCE_KEUR:
            raise SolarReviewError("SOLAR_LAYERED_POST_LENDER_CASH_NOT_RECONCILED")
        post_lender[i] = max(available, 0.)
    paid = compute_shareholder_loan_schedules(
        model.periods, loan, tuple(post_lender.get(i, 0.) for i in full_axis), diagnostics=None)
    evidence = reconcile_shl_schedules(
        model.shareholder_loan, paid, has_shl=True,
        shl_interest_deductible=any(v > TOLERANCE_KEUR for v in model.tax_and_cfads.shl_deductible_interest_audit_keur),
        tolerance_keur=TOLERANCE_KEUR,
    )
    if evidence.status != "RECONCILED":
        raise SolarReviewError("SOLAR_LAYERED_SHL_TAX_WATERFALL_NOT_RECONCILED", evidence.reason_code or evidence.status)
    if paid.period_indices != full_axis:
        raise SolarReviewError("SOLAR_LAYERED_CASH_EVIDENCE_INCOMPLETE")
    shl_rows = {i: (gross, coupon, pik, principal, close) for i, gross, coupon, pik, principal, close in zip(
        paid.period_indices, paid.shl_gross_interest_keur, paid.shl_cash_interest_keur, paid.shl_pik_interest_keur,
        paid.shl_principal_keur, paid.shl_closing_keur, strict=True)}
    rows = []
    legal_draws, shl_draws = [], []
    for cp in flows.construction_funding.periods:
        invested = fsum((cp.share_capital_draw_keur, cp.share_premium_draw_keur,
                         cp.other_committed_equity_draw_keur, cp.additional_equity_draw_keur))
        legal_draws.append(invested)
        shl_draws.append(cp.sponsor_shl_cash_contribution_keur)
        if cp.period_start is None:
            raise SolarReviewError("SOLAR_LAYERED_CASH_EVIDENCE_INCOMPLETE")
        rows.append(SolarReviewCashPeriod(period_index=cp.period_index, cashflow_date=cp.period_start,
            is_construction=True, pure_equity_net_cashflow_keur=-invested,
            total_sponsor_net_cashflow_keur=-invested-cp.sponsor_shl_cash_contribution_keur))
    for p in model.periods:
        if not p.is_operation:
            continue
        i = p.period_index
        gross, coupon, pik, principal, close = shl_rows[i]
        contractual_bullet = pi.sponsor_bullet.commitment_keur if i == loan.maturity_period_index else 0.
        unpaid = contractual_bullet - principal
        if max(abs(pik), abs(gross-coupon), abs(unpaid)) > TOLERANCE_KEUR:
            raise SolarReviewError("SOLAR_LAYERED_CASH_ONLY_SHL_REQUIRES_FULL_PAYMENT")
        remaining = post_lender[i] - fsum((coupon, principal))
        if remaining < -TOLERANCE_KEUR:
            raise SolarReviewError("SOLAR_LAYERED_POST_LENDER_CASH_NOT_RECONCILED")
        dividend = max(remaining, 0.)
        rows.append(SolarReviewCashPeriod(period_index=i, cashflow_date=p.period_end, is_construction=False,
            signed_post_senior_keur=post_senior[i], signed_post_junior_keur=post_lender[i],
            shl_gross_interest_keur=gross, shl_cash_interest_receipt_keur=coupon, shl_pik_keur=pik,
            actual_shl_principal_paid_keur=principal, unpaid_shl_principal_keur=unpaid,
            actual_shl_closing_balance_keur=close, distribution_account_inflow_keur=post_lender[i],
            distribution_account_release_keur=post_lender[i], gross_dividend_paid_keur=dividend,
            legal_equity_distribution_keur=dividend, pure_equity_net_cashflow_keur=dividend,
            total_sponsor_net_cashflow_keur=fsum((dividend, coupon, principal))))
    if abs(rows[-1].actual_shl_closing_balance_keur) > TOLERANCE_KEUR:
        raise SolarReviewError("SOLAR_LAYERED_CASH_ONLY_SHL_REQUIRES_FULL_PAYMENT")
    return SolarReviewCashEvidence(financing_result=flows, waterfall_periods=tuple(rows),
        total_legal_equity_contributed_keur=fsum(legal_draws), total_shl_cash_contributed_keur=fsum(shl_draws),
        shl_schedule_reconciliation=evidence)
