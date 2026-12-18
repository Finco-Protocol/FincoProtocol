"""Ephemeral fixed Solar preview terms. Deliberately not a persisted financing activation."""
from __future__ import annotations

from dataclasses import dataclass, replace
from datetime import date
from functools import wraps
from math import fsum, isfinite

from finco_core.inputs._models import (
    SponsorFundingMode, SHLRepaymentMethod, ShlConstructionInterestMethod, ShlTimingBasis,
)
from finco_core.inputs.financing_instruments import (
    DrawdownEntry, FinancingCollection, FinancingError, FinancingInstrument, InstrumentType, InterestTerms,
    RateMode, RepaymentMode, RepaymentTerms,
)
from finco_core.inputs.junior_debt import JuniorDebtPolicy, JuniorProjectInputs, activate_collection
from finco_core.inputs.senior_rate_schedule import SeniorDayCountConvention


class SolarReviewError(FinancingError):
    """Expected, typed refusal at the boundary of the read-only Solar review."""


def solar_review_refusals(func):
    """Translate canonical contract errors at the preview boundary, not in routes."""
    @wraps(func)
    def wrapped(*args, **kwargs):
        try:
            return func(*args, **kwargs)
        except SolarReviewError:
            raise
        except FinancingError as exc:
            _, _, detail = str(exc).partition(": ")
            raise SolarReviewError(exc.code, detail) from exc
    return wrapped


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
            raise SolarReviewError("SOLAR_LAYERED_EXPLICIT_SPONSOR_TERMS_REQUIRED")
        if (not isinstance(self.drawdowns, tuple) or not self.drawdowns
                or any(not isinstance(d, DrawdownEntry) or not _number(d.amount_keur, positive=True)
                       for d in self.drawdowns)
                or abs(fsum(d.amount_keur for d in self.drawdowns) - self.commitment_keur) > 1e-8):
            raise SolarReviewError("SOLAR_LAYERED_FULL_SHL_DRAWS_REQUIRED")


@dataclass(frozen=True, kw_only=True)
class SolarLayeredPreviewInputs(JuniorProjectInputs):
    """Ephemeral type. It cannot be activated by the F3.5 workspace writer."""
    sponsor_bullet: SolarSponsorBulletTerms

    def __post_init__(self):
        super().__post_init__()
        if not isinstance(self.sponsor_bullet, SolarSponsorBulletTerms):
            raise SolarReviewError("SOLAR_LAYERED_EXPLICIT_SPONSOR_TERMS_REQUIRED")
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
            raise SolarReviewError("SOLAR_LAYERED_CASH_BULLET_POLICY_MISMATCH")
        if self.technical.bess_enabled or self.distribution_accounting_policy is not None:
            raise SolarReviewError("SOLAR_LAYERED_UNSUPPORTED_PRODUCT_OR_PAYOUT_POLICY")


def _check_fields(value, expected):
    if not isinstance(value, dict) or set(value) != expected:
        raise SolarReviewError("SOLAR_REVIEW_INVALID_TERMS", "Enter all explicit facility and funding terms.")
    return value


def _bounded_number(value, lower, upper, *, zero_ok=False, integer=False):
    if (type(value) not in ((int,) if integer else (int, float))
            or not lower <= value <= upper or not isfinite(value) or (not zero_ok and value == 0)):
        raise SolarReviewError("SOLAR_REVIEW_INVALID_VALUE", "Enter valid amounts, rates and terms.")
    return value


def _date(value):
    try:
        if not isinstance(value, str) or len(value) != 10:
            raise ValueError()
        day = date.fromisoformat(value)
        if day.isoformat() != value:
            raise ValueError()
        return day
    except ValueError as exc:
        raise SolarReviewError("SOLAR_REVIEW_DATE_REQUIRED", "Enter exact draw and maturity dates.") from exc


def _facility(value, junior):
    v = _check_fields(value, {"commitment_keur", "rate_pct", "draw_date", "maturity_date", "repayment"})
    amount = _bounded_number(v["commitment_keur"], 0, 1_000_000_000)
    if v["repayment"] not in ("LEVEL_PRINCIPAL", "BULLET"):
        raise SolarReviewError("SOLAR_REVIEW_AMORTIZATION_REQUIRED", "Choose Level principal or Bullet.")
    return FinancingInstrument(instrument_id="review-mezzanine" if junior else "review-senior",
        instrument_type=InstrumentType.JUNIOR_DEBT if junior else InstrumentType.SENIOR_TERM_LOAN,
        name="Mezzanine" if junior else "Senior", seniority_rank=2 if junior else 1, commitment_keur=amount,
        drawdowns=(DrawdownEntry(_date(v["draw_date"]), amount),),
        interest=InterestTerms(RateMode.FIXED, fixed_rate=_bounded_number(v["rate_pct"], 0, 100, zero_ok=True) / 100),
        repayment=RepaymentTerms(RepaymentMode(v["repayment"]), maturity_date=_date(v["maturity_date"])))


@dataclass(frozen=True, kw_only=True)
class SolarReviewTerms:
    """Canonical lender/sponsor terms constructed only for an ephemeral review."""
    lenders: FinancingCollection
    sponsor_bullet: SolarSponsorBulletTerms
    day_count: SeniorDayCountConvention
    junior_idc_book_life_years: int
    maximum_lender_gearing: float
    haircut: float | None

    @classmethod
    @solar_review_refusals
    def from_request(cls, value) -> SolarReviewTerms:
        v = _check_fields(value, {"senior", "mezzanine", "shl", "day_count", "junior_idc_book_life_years",
                                   "max_lender_gearing_pct", "committed_additional_equity_keur", "ppa_haircut_pct"})
        if v["day_count"] not in ("act_360", "act_365"):
            raise SolarReviewError("SOLAR_REVIEW_DAY_COUNT_REQUIRED", "Choose lender ACT/360 or ACT/365.")
        senior, mezz = _facility(v["senior"], False), _facility(v["mezzanine"], True)
        shl = _check_fields(v["shl"], {"commitment_keur", "rate_pct", "draw_date", "maturity_date"})
        amount = _bounded_number(shl["commitment_keur"], 0, 1_000_000_000)
        bullet = SolarSponsorBulletTerms(commitment_keur=amount,
            annual_fixed_coupon=_bounded_number(shl["rate_pct"], 0, 100) / 100,
            drawdowns=(DrawdownEntry(_date(shl["draw_date"]), amount),), maturity_date=_date(shl["maturity_date"]),
            committed_additional_equity_keur=_bounded_number(v["committed_additional_equity_keur"], 0, 1_000_000_000, zero_ok=True))
        haircut = v["ppa_haircut_pct"]
        return cls(lenders=FinancingCollection((senior, mezz)), sponsor_bullet=bullet,
            day_count=SeniorDayCountConvention(v["day_count"]),
            junior_idc_book_life_years=_bounded_number(v["junior_idc_book_life_years"], 1, 100, integer=True),
            maximum_lender_gearing=_bounded_number(v["max_lender_gearing_pct"], 0, 100) / 100,
            haircut=None if haircut is None else _bounded_number(haircut, 0, 99.99) / 100)

    @solar_review_refusals
    def bind_lenders(self, pi):
        # The existing typed F3.5 contract owns the lender definitions.
        # Passing it to the preview does not activate or persist any facility.
        fin = replace(pi.financing, senior_debt_interest_config=replace(
            pi.financing.senior_debt_interest_config, day_count=self.day_count))
        policy = JuniorDebtPolicy(junior_instrument_id=self.lenders.instruments[1].instrument_id,
            day_count=self.day_count.value, idc_book_life_years=self.junior_idc_book_life_years,
            idc_tax_treatment="BOOK_BASED_POLICY" if pi.tax.tax_dep_basis_source_owned else "EXCLUDED_BY_EXISTING_POLICY",
            maximum_total_debt_gearing=self.maximum_lender_gearing)
        return activate_collection(replace(pi, financing=fin), self.lenders, policy)
