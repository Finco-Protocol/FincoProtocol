"""Tax rules typed by the user for each year (``TAX_RULES_BY_YEAR_V1``), as a project input.

FINCO ships no country's rules here and confirms none. Every row carries the first year it applies to and the words of its source. The
rules are those a tax adviser reads out: which rate, how long a loss lasts, how much interest counts, how each class of asset is written off.
"""
from __future__ import annotations

import math
from dataclasses import dataclass

TAX_RULES_METHOD_ID = "TAX_RULES_BY_YEAR_V1"
RATE_KINDS = ("single", "by_revenue", "by_profit")
AT_THE_END = ("write_off", "leave")


class TaxRulesError(ValueError):
    def __init__(self, code: str, detail: str) -> None:
        super().__init__(f"{code}: {detail}")
        self.code, self.detail = code, detail


def _number(value: object, name: str, low: float, high: float | None = None) -> None:
    if isinstance(value, bool) or not isinstance(value, (int, float)) or not math.isfinite(value) or value < low or (high is not None and value > high):
        raise TaxRulesError("TAX_RULES_INVALID", f"{name} must be a number from {low:g}" + ("" if high is None else f" to {high:g}"))


@dataclass(frozen=True)
class RateBand:
    up_to_keur: float | None          # None: without an upper limit
    pct: float


@dataclass(frozen=True)
class InterestLimit:
    ebitda_pct: float
    floor_keur: float
    carry_years: int                  # 0: interest above the limit is lost


@dataclass(frozen=True)
class YearRules:
    from_year: int
    rate_kind: str
    bands: tuple[RateBand, ...]
    loss_years: int
    source: str
    owner_rate_cap_pct: float | None = None        # interest of the owners' loan counts only up to this rate
    owner_loan_ratio: float | None = None          # ... and only on a loan up to this many times the paid-in capital
    interest_limit: InterestLimit | None = None    # ... and all remaining interest only up to this limit

    def __post_init__(self) -> None:
        year = self.from_year
        if type(year) is not int or not 1990 <= year <= 2200:
            raise TaxRulesError("TAX_RULES_INVALID", "the first year must be a year from 1990 to 2200")
        if self.rate_kind not in RATE_KINDS or not self.bands or (self.rate_kind == "single" and len(self.bands) != 1):
            raise TaxRulesError("TAX_RULES_INVALID", f"{year}: enter one rate, or rates by revenue or by profit")
        limits = [b.up_to_keur for b in self.bands]
        for band in self.bands:
            _number(band.pct, f"{year}: the rate", 0, 100)
        for limit in limits[:-1]:
            _number(limit, f"{year}: the limit of a band", 0)
        if limits[-1] is not None or any(b <= a for a, b in zip(limits, limits[1:-1])):
            raise TaxRulesError("TAX_RULES_INVALID", f"{year}: the limits must grow and the last rate has no limit")
        if type(self.loss_years) is not int or not 0 <= self.loss_years <= 100:
            raise TaxRulesError("TAX_RULES_INVALID", f"{year}: the years a loss can be used must be a whole number from 0 to 100")
        if not self.source.strip() or len(self.source) > 300:
            raise TaxRulesError("TAX_RULES_SOURCE_MISSING", f"{year}: write where this rule comes from, in at most 300 characters")
        if self.owner_rate_cap_pct is not None:
            _number(self.owner_rate_cap_pct, f"{year}: the highest rate of the owners' loan", 0, 100)
        if self.owner_loan_ratio is not None:
            _number(self.owner_loan_ratio, f"{year}: the owners' loan against paid-in capital", 0, 1000)
        if (limit := self.interest_limit) is not None:
            _number(limit.ebitda_pct, f"{year}: the share of EBITDA", 0, 100)
            _number(limit.floor_keur, f"{year}: the amount that always counts", 0)
            if type(limit.carry_years) is not int or not 0 <= limit.carry_years <= 100:
                raise TaxRulesError("TAX_RULES_INVALID", f"{year}: the years for interest above the limit must be a whole number from 0 to 100")


@dataclass(frozen=True)
class TaxRules:
    rows: tuple[YearRules, ...]
    write_off_pct: tuple[tuple[str, float], ...] = ()      # asset class -> share of its cost a year; empty: the tax lives the project has
    at_the_end: str = "write_off"                          # what is not written off by the last day of operation
    # Set only by the calculation that finds loan and tax together: (period, amount) added to the taxable profit of the engine.
    found: tuple[tuple[int, float], ...] | None = None
    # Losses of the project from before the first year, (year, amount); the engine must not use them a second time. Set with ``found``.
    earlier_losses: tuple[tuple[int, float], ...] = ()

    def __post_init__(self) -> None:
        years = [r.from_year for r in self.rows]
        if not years or years != sorted(set(years)):
            raise TaxRulesError("TAX_RULES_INVALID", "enter at least one row, each with its own first year, the oldest first")
        if self.at_the_end not in AT_THE_END:
            raise TaxRulesError("TAX_RULES_INVALID", "choose what happens at the end to cost that is not written off")
        names = [name for name, _ in self.write_off_pct]
        if len(names) != len(set(names)):
            raise TaxRulesError("TAX_RULES_INVALID", "an asset class is listed twice")
        for name, pct in self.write_off_pct:
            _number(pct, f"the share of {name} written off each year", 0, 100)

    def of_year(self, year: int) -> YearRules:
        """The rules of a year; a year before the first row has none and nothing is guessed for it."""
        row = next((r for r in reversed(self.rows) if r.from_year <= year), None)
        if row is None:
            raise TaxRulesError("TAX_RULES_YEAR_MISSING", f"there is no rule for {year}; the first row starts in {self.rows[0].from_year}")
        return row


def tax_rules_to_dict(rules: TaxRules) -> dict:
    """The document a user saves; the amounts found by a calculation are never part of it."""
    return {"version": 1, "at_the_end": rules.at_the_end, "write_off_pct": {name: pct for name, pct in rules.write_off_pct}, "rows": [
        {"from_year": r.from_year, "rate_kind": r.rate_kind, "bands": [{"up_to_keur": b.up_to_keur, "pct": b.pct} for b in r.bands],
         "loss_years": r.loss_years, "source": r.source, "owner_rate_cap_pct": r.owner_rate_cap_pct, "owner_loan_ratio": r.owner_loan_ratio,
         "interest_limit": None if r.interest_limit is None else {"ebitda_pct": r.interest_limit.ebitda_pct, "floor_keur": r.interest_limit.floor_keur,
                                                                  "carry_years": r.interest_limit.carry_years}} for r in rules.rows]}


def tax_rules_from_dict(document: object) -> TaxRules:
    """Exact fields only: an unknown or missing field is refused by name, never read as zero."""
    def fields(value: object, names: set[str], where: str) -> dict:
        if not isinstance(value, dict) or set(value) != names:
            raise TaxRulesError("TAX_RULES_INVALID", f"{where} must have exactly: {', '.join(sorted(names))}")
        return value

    body = fields(document, {"version", "at_the_end", "write_off_pct", "rows"}, "the tax rules")
    if body["version"] != 1 or type(body["version"]) is not int or not isinstance(body["rows"], list) or not isinstance(body["write_off_pct"], dict):
        raise TaxRulesError("TAX_RULES_INVALID", "this version of the tax rules is not known")
    if len(body["rows"]) > 60 or len(body["write_off_pct"]) > 60:
        raise TaxRulesError("TAX_RULES_INVALID", "at most 60 rows are possible")
    rows = []
    for raw in body["rows"]:
        row = fields(raw, {"from_year", "rate_kind", "bands", "loss_years", "source", "owner_rate_cap_pct", "owner_loan_ratio", "interest_limit"}, "a row")
        if not isinstance(row["bands"], list) or not isinstance(row["source"], str) or not isinstance(row["rate_kind"], str) or len(row["bands"]) > 20:
            raise TaxRulesError("TAX_RULES_INVALID", "a row needs its rates and its source")
        limit = row["interest_limit"]
        rows.append(YearRules(
            **{k: row[k] for k in ("from_year", "rate_kind", "loss_years", "source", "owner_rate_cap_pct", "owner_loan_ratio")},
            bands=tuple(RateBand(**fields(b, {"up_to_keur", "pct"}, "a rate")) for b in row["bands"]),
            interest_limit=None if limit is None else InterestLimit(**fields(limit, {"ebitda_pct", "floor_keur", "carry_years"}, "the interest limit"))))
    return TaxRules(rows=tuple(rows), write_off_pct=tuple((str(k), v) for k, v in sorted(body["write_off_pct"].items())), at_the_end=body["at_the_end"])


__all__ = ["tax_rules_from_dict", "tax_rules_to_dict", "AT_THE_END", "InterestLimit", "RATE_KINDS", "RateBand", "TAX_RULES_METHOD_ID", "TaxRules", "TaxRulesError", "YearRules"]
