"""Ephemeral fixed Solar preview terms. Deliberately not a persisted financing activation."""
from __future__ import annotations

from dataclasses import dataclass
from datetime import date
from math import fsum, isfinite

from finco_core.inputs._models import (
    SponsorFundingMode, SHLRepaymentMethod, ShlConstructionInterestMethod, ShlTimingBasis,
)
from finco_core.inputs.financing_instruments import DrawdownEntry, FinancingError
from finco_core.inputs.junior_debt import JuniorProjectInputs


def _number(value, *, positive=False):
    return not isinstance(value, bool) and isinstance(value, (int, float)) and isfinite(value) and (
        value > 0 if positive else value >= 0)


@dataclass(frozen=True, kw_only=True)
class SolarSponsorBulletTerms:
    """Only cash-pay ACT/365 fixed coupon from COD. Pre-COD interest is explicitly none."""
    commitment_keur: float
    drawdowns: tuple[DrawdownEntry, ...]
    annual_fixed_coupon: float
    maturity_date: date
    committed_additional_equity_keur: float

    def __post_init__(self):
        if (not _number(self.commitment_keur, positive=True)
                or not _number(self.annual_fixed_coupon, positive=True)
                or not _number(self.committed_additional_equity_keur)
                or type(self.maturity_date) is not date):
            raise FinancingError("SOLAR_LAYERED_EXPLICIT_SPONSOR_TERMS_REQUIRED")
        if (not isinstance(self.drawdowns, tuple) or not self.drawdowns
                or any(not isinstance(d, DrawdownEntry) or not _number(d.amount_keur, positive=True)
                       for d in self.drawdowns)
                or abs(fsum(d.amount_keur for d in self.drawdowns) - self.commitment_keur) > 1e-8):
            raise FinancingError("SOLAR_LAYERED_FULL_SHL_DRAWS_REQUIRED")


@dataclass(frozen=True, kw_only=True)
class SolarLayeredPreviewInputs(JuniorProjectInputs):
    """Ephemeral type. It cannot be activated by the F3.5 workspace writer."""
    sponsor_bullet: SolarSponsorBulletTerms

    def __post_init__(self):
        super().__post_init__()
        if not isinstance(self.sponsor_bullet, SolarSponsorBulletTerms):
            raise FinancingError("SOLAR_LAYERED_EXPLICIT_SPONSOR_TERMS_REQUIRED")
        terms, fin = self.sponsor_bullet, self.financing
        if (
            fin.sponsor_funding_mode is not SponsorFundingMode.SHARE_CAPITAL_THEN_SHL
            or fin.clean_shl_principal_keur != terms.commitment_keur
            or fin.shl_amount_keur != terms.commitment_keur
            or fin.shl_rate != terms.annual_fixed_coupon
            or fin.clean_shl_repayment_method is not SHLRepaymentMethod.BULLET
            or fin.shl_timing_basis is not ShlTimingBasis.ABSOLUTE_INDEX
            or fin.shl_principal_eligibility_start_period != fin.shl_maturity_period_index
            or fin.shl_construction_day_count_fraction != 0.0
            or fin.shl_idc_keur != 0.0
            or fin.shl_day_count_convention != "ACT_365_FIXED"
            or fin.shl_construction_interest_method is not ShlConstructionInterestMethod.SIMPLE
        ):
            raise FinancingError("SOLAR_LAYERED_CASH_BULLET_POLICY_MISMATCH")
        if self.technical.bess_enabled or self.distribution_accounting_policy is not None:
            raise FinancingError("SOLAR_LAYERED_UNSUPPORTED_PRODUCT_OR_PAYOUT_POLICY")
