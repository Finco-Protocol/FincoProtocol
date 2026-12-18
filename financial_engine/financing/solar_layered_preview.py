"""Opt-in local evidence for one narrow Solar lender/sponsor capital structure.

No application writer, Run, production flag, tax policy, cash-sweep policy, or
default changes. All three commitments and the residual *committed* equity are
independently specified. Reuse normal loan, tax, waterfall and statement kernels.
"""
from __future__ import annotations

from dataclasses import dataclass, fields, replace
from typing import TYPE_CHECKING

from finco_core.inputs import SponsorFundingMode, SHLRepaymentMethod
from finco_core.inputs._models import ShlConstructionInterestMethod, ShlTimingBasis
from finco_core.inputs.financing_instruments import FinancingError
from finco_core.inputs.junior_debt import JuniorProjectInputs
from finco_core.inputs.solar_layered_preview import SolarLayeredPreviewInputs, SolarSponsorBulletTerms, _number

if TYPE_CHECKING:
    from financial_engine.financial_statements.contracts import FinancialStatementsResult
    from financial_engine.shareholder_waterfall.contracts import CovenantGatedWaterfallResult

PREVIEW_AUTHORITY = "SOLAR_FIXED_SENIOR_MEZZANINE_SHL_REVIEW_V1"


@dataclass(frozen=True, kw_only=True)
class SolarLayeredPreview:
    g2c_result: CovenantGatedWaterfallResult
    financial_statements_result: FinancialStatementsResult
    ppa_price_factor: float
    authority: str = PREVIEW_AUTHORITY
    committed_run: bool = False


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
    from financial_engine.financing.junior_debt import TOLERANCE_KEUR, validate_project_boundary
    from financial_engine.orchestrator import run_operating_model
    from financial_engine.run_scope import engine_run_scope
    from financial_engine.shareholder_waterfall import run_project_shareholder_waterfall_model

    if project_technology != "solar" or type(pi) is not JuniorProjectInputs or pi.technical.bess_enabled:
        raise FinancingError("SOLAR_LAYERED_PREVIEW_REQUIRES_TYPED_SOLAR")
    validate_project_boundary(pi)
    if any(facility.fees for facility in pi.financing_collection.instruments):
        raise FinancingError("SOLAR_LAYERED_LENDER_FEES_UNSUPPORTED")
    if not pi.tax.clean_cash_tax_timing_enabled or pi.tax.initial_tax_loss_keur > 0:
        raise FinancingError("SOLAR_LAYERED_EXISTING_TAX_TIMING_UNSUPPORTED")
    if not isinstance(bullet, SolarSponsorBulletTerms) or not _number(ppa_price_factor, positive=True) or ppa_price_factor > 1:
        raise FinancingError("SOLAR_LAYERED_PREVIEW_FACTOR_UNSUPPORTED")
    fc, cod = pi.info.financial_close, pi.info.cod_date
    all_instruments = (*pi.financing_collection.instruments, bullet)
    if (fc is None or cod is None or fc >= cod
            or any(not fc <= entry.draw_date < cod for instrument in all_instruments for entry in instrument.drawdowns)):
        raise FinancingError("SOLAR_LAYERED_DRAW_MUST_PRECEDE_COD")
    if ppa_price_factor != 1 and getattr(pi.revenue, "multistream_config_json", ""):
        raise FinancingError("SOLAR_LAYERED_PREVIEW_STRESS_REQUIRES_SCALAR_PPA")
    effective = replace(pi, revenue=replace(pi.revenue, ppa_base_tariff=pi.revenue.ppa_base_tariff * ppa_price_factor))
    with engine_run_scope():
        periods = run_operating_model(from_project_inputs(effective)).periods
        maturity = next((p.period_index for p in periods if p.is_operation and p.period_end == bullet.maturity_date), None)
        if maturity is None or any(i.repayment.maturity_date >= bullet.maturity_date for i in pi.financing_collection.instruments):
            raise FinancingError("SOLAR_LAYERED_SHL_MATURITY_AFTER_BOTH_LENDERS_REQUIRED")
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
        result = run_project_shareholder_waterfall_model(layered, source_id=PREVIEW_AUTHORITY)
        evidence = getattr(result, "_shl_schedule_reconciliation", None)
        if evidence is None or evidence.status != "RECONCILED":
            raise FinancingError("SOLAR_LAYERED_SHL_TAX_WATERFALL_NOT_RECONCILED",
                                 getattr(evidence, "reason_code", None) or getattr(evidence, "status", "MISSING"))
        if any(max(abs(p.shl_pik_keur), abs(p.unpaid_shl_principal_keur)) > TOLERANCE_KEUR
               for p in result.waterfall_periods):
            raise FinancingError("SOLAR_LAYERED_CASH_ONLY_SHL_REQUIRES_FULL_PAYMENT")
        statements = assemble_decision_complete_financial_statements(result, layered)
        if (any(status.value != "OK" for status in (statements.income_statement_status,
                statements.cash_flow_status, statements.balance_sheet_status))
                or any(row.balance_check_keur is None or abs(row.balance_check_keur) > TOLERANCE_KEUR
                       for row in statements.balance_sheet_periods)):
            raise FinancingError("SOLAR_LAYERED_STATEMENTS_NOT_RECONCILED",
                                 "/".join(status.value for status in (statements.income_statement_status,
                                          statements.cash_flow_status, statements.balance_sheet_status)))
    return SolarLayeredPreview(g2c_result=result, financial_statements_result=statements,
                               ppa_price_factor=ppa_price_factor)
