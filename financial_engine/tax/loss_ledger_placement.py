"""Single presentation mapping of the annual FIFO tax-loss ledger onto the model period axis.

The annual ledger (``TaxAnnualResult.loss_*``, produced by the tax engine's FIFO loss ledger) is the only
authority for tax-loss amounts; this module never recalculates them. It decides only WHERE each tax year's
ledger is shown on the period axis, by calling the tax engine's own ``TAX_YEAR_LAST_PERIOD`` payment-period rule
(``financial_engine.tax.tax_year._payment_period_for_year``, read-only): the latest period of the tax year whose
last calendar day (half-open ``[start, end)``: ``end - 1 day``) falls inside it, else the period carrying the
largest share of that tax year.

Per period the three presentation values keep their semantics:

* the placed period shows the year's opening stock, the loss used in the year and the closing stock;
* every other period shows the stock it carries (opening == closing == the stock brought forward into the
  next placed year) and zero loss used - a known zero flow, never a zeroed stock.

If any tax year cannot be placed (no period of that year ends inside it, or two years would share one
period slot) the whole per-period mapping is unavailable with a named reason and the annual records stay
available: a misleading per-period vector is never substituted.
"""
from __future__ import annotations

from dataclasses import dataclass
from datetime import timedelta
from typing import Iterable, Mapping, Sequence

RULE = "TAX_YEAR_END_PERIOD_V1"
REASON_NOT_PLACEABLE = "TAX_LOSS_LEDGER_YEAR_NOT_PLACEABLE"


@dataclass(frozen=True)
class PlacedLossLedgerYear:
    tax_year: int
    period_index: int | None
    opening_keur: float
    expired_keur: float
    used_keur: float
    generated_keur: float
    closing_keur: float


@dataclass(frozen=True)
class LossLedgerPlacement:
    rule: str
    years: tuple[PlacedLossLedgerYear, ...]
    # period_index -> (opening, used, closing); empty when ``reason`` is set.
    per_period: Mapping[int, tuple[float, float, float]]
    unplaceable_years: tuple[int, ...]
    reason: str | None

    @property
    def available(self) -> bool:
        return self.reason is None

    def as_payload(self) -> dict:
        return {
            "rule": self.rule,
            "status": "AVAILABLE" if self.available else "UNAVAILABLE",
            "reason": self.reason,
            "unplaceable_years": list(self.unplaceable_years),
            "years": [
                {
                    "tax_year": y.tax_year,
                    "period_index": y.period_index,
                    "opening_keur": y.opening_keur,
                    "expired_keur": y.expired_keur,
                    "used_keur": y.used_keur,
                    "generated_keur": y.generated_keur,
                    "closing_keur": y.closing_keur,
                }
                for y in self.years
            ],
        }


def _year_end_period(tax_year: int, period_indices: Iterable[int], by_index: Mapping[int, object]) -> int | None:
    """The tax engine's own TAX_YEAR_LAST_PERIOD period for ``tax_year`` (read-only reuse, no re-derivation)."""
    from financial_engine.tax.tax_year import TaxYearPeriodFragment, _payment_period_for_year, _split_period

    frags = []
    for idx in period_indices:
        p = by_index.get(int(idx))
        if p is None or getattr(p, "period_start", None) is None or getattr(p, "period_end", None) is None:
            return None
        own = [f for f in _split_period(int(idx), p.period_start, p.period_end) if f.tax_year == tax_year]
        if not own:  # tax-year keys that are not calendar years (model-year pairing): whole-period membership
            own = [TaxYearPeriodFragment(tax_year=tax_year, source_period_index=int(idx), start_date=p.period_start,
                                         end_date=p.period_end, days=(p.period_end - p.period_start).days,
                                         source_period_days=(p.period_end - p.period_start).days,
                                         allocation_fraction=1.0, ebitda_keur=0.0, tax_depreciation_keur=0.0,
                                         total_interest_keur=0.0, other_fiscal_reintegration_keur=0.0)]
        frags.extend(own)
    if not frags:
        return None
    return int(_payment_period_for_year(tax_year, tuple(frags), by_index))


def place_annual_loss_ledger(annual_results: Sequence[object], periods: Sequence[object]) -> LossLedgerPlacement:
    """Place each annual ledger entry on its tax-year-end period (see module docstring)."""
    by_index = {int(p.period_index): p for p in periods}
    ordered = sorted(annual_results, key=lambda ar: int(ar.tax_year))
    years: list[PlacedLossLedgerYear] = []
    taken: dict[int, int] = {}
    unplaceable: list[int] = []
    for ar in ordered:
        idx = _year_end_period(int(ar.tax_year), ar.period_indices, by_index)
        if idx is None or idx in taken:
            unplaceable.append(int(ar.tax_year))
            idx = None
        else:
            taken[idx] = int(ar.tax_year)
        years.append(PlacedLossLedgerYear(
            tax_year=int(ar.tax_year),
            period_index=idx,
            opening_keur=float(ar.loss_opening_keur),
            expired_keur=float(ar.loss_expired_keur),
            used_keur=float(ar.loss_used_keur),
            generated_keur=float(ar.loss_generated_keur),
            closing_keur=float(ar.loss_closing_keur),
        ))
    if unplaceable:
        return LossLedgerPlacement(
            rule=RULE, years=tuple(years), per_period={}, unplaceable_years=tuple(unplaceable),
            reason=f"{REASON_NOT_PLACEABLE}: tax years {unplaceable}",
        )
    covered = sorted({int(i) for ar in ordered for i in ar.period_indices})
    events = sorted((y.period_index, y) for y in years)
    per_period: dict[int, tuple[float, float, float]] = {}
    for idx in covered:
        nxt = next((y for e, y in events if e >= idx), None)
        if nxt is None:
            stock = events[-1][1].closing_keur
            per_period[idx] = (stock, 0.0, stock)
        elif nxt.period_index == idx:
            per_period[idx] = (nxt.opening_keur, nxt.used_keur, nxt.closing_keur)
        else:
            per_period[idx] = (nxt.opening_keur, 0.0, nxt.opening_keur)
    return LossLedgerPlacement(rule=RULE, years=tuple(years), per_period=per_period,
                               unplaceable_years=(), reason=None)
