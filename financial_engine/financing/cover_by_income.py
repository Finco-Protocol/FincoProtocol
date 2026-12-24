"""One cover for contract income and another for market income (``COVER_BY_INCOME_V1``).

The lender allows in each period: cash from contracts / its cover + cash from the market / its cover. Operating cost and tax belong to
both, shared by revenue, so the two parts of the cash are the cash of the period times the two shares of revenue. The allowed payment is
therefore the cash of the period divided by ONE cover, 1 / (share / contract cover + (1 - share) / market cover), and the existing loan
calculation takes covers by period. Nothing else in it changes: a period without positive cash carries no payment, as before.

The shares are those of the bank's case (its production and its prices), because its cash is what the loan is sized on.
A contract for difference is contract income at its strike price; the market sale it refers to is taken out of market income.
Where one of the two is below zero (a contract refers to a higher price than the plant achieves), the split is refused: no rule is agreed for it.
Certificates sold without a contract are market income. The cost of balancing is an operating cost here and is shared like the others.
"""
from __future__ import annotations

import dataclasses as dc
import json
import math
from datetime import date
from typing import Any

COVER_BY_INCOME_METHOD_ID = "COVER_BY_INCOME_V1"
_ROUNDING_KEUR = 1e-6


class CoverByIncomeError(ValueError):
    def __init__(self, code: str, detail: str) -> None:
        super().__init__(f"{code}: {detail}")
        self.code = code


@dc.dataclass(frozen=True)
class IncomePeriod:
    period_index: int
    period_end: date
    contract_keur: float
    market_keur: float
    contract_share: float | None           # None: nothing is sold; the higher cover applies
    cover: float


@dc.dataclass(frozen=True)
class CoverByIncome:
    contract_cover: float
    market_cover: float
    periods: tuple[IncomePeriod, ...]
    method_id: str = COVER_BY_INCOME_METHOD_ID

    def as_dict(self) -> dict[str, Any]:
        return {"method_id": self.method_id, "contract_cover": self.contract_cover, "market_cover": self.market_cover,
                "periods": [dc.asdict(p) | {"period_end": p.period_end.isoformat()} for p in self.periods]}


def one_cover(contract_keur: float, market_keur: float, contract_cover: float, market_cover: float) -> tuple[float | None, float]:
    """(share of contracts in revenue, the one cover that allows the same payment)."""
    if min(contract_keur, market_keur) < -_ROUNDING_KEUR:
        raise CoverByIncomeError("COVER_BY_INCOME_NEGATIVE_INCOME", f"contract income {contract_keur:,.2f} kEUR and market income {market_keur:,.2f} kEUR")
    contract_keur, market_keur = max(0.0, contract_keur), max(0.0, market_keur)
    total = contract_keur + market_keur
    if total <= 0.0:
        return None, max(contract_cover, market_cover)
    share = contract_keur / total
    if share in (0.0, 1.0):
        return share, contract_cover if share else market_cover
    return share, 1.0 / (share / contract_cover + (1.0 - share) / market_cover)


def income_of_bank_case(project_inputs: Any) -> list[tuple[Any, float, float]]:
    """(period, contract income, market income) of each operating period with the bank's production and prices."""
    from financial_engine import orchestrator as engine
    from financial_engine.adapters.project_inputs import build_senior_debt_model_input_from_project_inputs
    from finco_core.revenue.generation import revenue_decomposition_schedule

    plain = dc.replace(project_inputs, financing=dc.replace(project_inputs.financing, senior_sculpting_config=dc.replace(
        project_inputs.financing.senior_sculpting_config, cover_by_income=None)))
    model = build_senior_debt_model_input_from_project_inputs(plain)
    bank = engine.derive_debt_sizing_operating_input(model.operating, model.debt_sizing_case)
    axis = engine._build_period_engine(bank)
    periods = axis.periods()
    tariffs = () if axis.dated_life_end_exclusive is not None else engine._build_ppa_tariff_schedule(bank, periods)
    rows = revenue_decomposition_schedule(engine._build_project_inputs_proxy(bank, tariffs), axis)
    out = []
    for period in periods:
        if not period.is_operation:
            continue
        row = rows[period.index]
        if "multistream_evidence" in row and row["multistream_evidence"].get("products"):
            raise CoverByIncomeError("COVER_BY_INCOME_PRODUCTS_NOT_SUPPORTED", "income other than power has no cover of its own")
        contract, market = row["ppa_revenue_keur"], row["gross_merchant_revenue_keur"] + row["co2_certificate_revenue_keur"]
        for stream in row.get("multistream_evidence", {}).get("streams", ()):
            if stream["type"] == "cfd":
                at_strike = stream["quantity_mwh"] * (stream["price_eur_mwh"] or 0.0) / 1000.0
                contract += at_strike
                market -= at_strike - stream["settlement_keur"]
        if not (math.isfinite(contract) and math.isfinite(market)):
            raise CoverByIncomeError("COVER_BY_INCOME_NOT_A_NUMBER", f"income of period {period.index} is not a number")
        out.append((period, float(contract), float(market)))
    return out


def with_cover_by_income(project_inputs: Any) -> tuple[Any, CoverByIncome | None]:
    """The same inputs with the cover of each period of the loan, and what it was made from. Unchanged when it is not requested."""
    fin = project_inputs.financing
    asked = fin.senior_sculpting_config.cover_by_income
    if asked is None:
        return project_inputs, None
    from finco_core.inputs import DebtSizingMode
    from finco_core.inputs.junior_debt import JuniorProjectInputs
    from finco_core.inputs.multisenior import MultiSeniorProjectInputs
    from financial_engine.financing.full_term_repayment import requests_full_term
    if isinstance(project_inputs, (MultiSeniorProjectInputs, JuniorProjectInputs)):
        raise CoverByIncomeError("COVER_BY_INCOME_FIXED_LOANS", "loans with their own amounts are not worked out again")
    if requests_full_term(project_inputs):
        raise CoverByIncomeError("COVER_BY_INCOME_FULL_TERM", "repayment with one cover until the last date is also chosen")
    if fin.debt_sizing_mode is not DebtSizingMode.FLAT_DSCR_SCULPTED:
        raise CoverByIncomeError("COVER_BY_INCOME_NEEDS_SCULPTING", "the repayment plan must follow the cover")
    if fin.senior_sculpting_config.target_dscr_schedule:
        raise CoverByIncomeError("COVER_BY_INCOME_TWO_TARGETS", "covers by period are also entered")
    contract_cover, market_cover = asked
    count = fin.senior_tenor_years * 2
    rows = []
    for period, contract, market in income_of_bank_case(project_inputs)[:count]:
        try:
            share, cover = one_cover(contract, market, contract_cover, market_cover)
        except CoverByIncomeError as exc:
            raise CoverByIncomeError(exc.code, f"in the period to {period.end_date.isoformat()}: {str(exc).split(': ', 1)[1]}") from None
        rows.append(IncomePeriod(period.index, period.end_date, contract, market, share, cover))
    config = dc.replace(fin.senior_sculpting_config, cover_by_income=None, target_dscr_schedule=tuple(r.cover for r in rows))
    lowest = min(r.cover for r in rows)                    # where one figure is shown it is the lowest cover of a period
    return (dc.replace(project_inputs, financing=dc.replace(fin, senior_sculpting_config=config, target_dscr=lowest)),
            CoverByIncome(contract_cover, market_cover, tuple(rows)))


__all__ = ["COVER_BY_INCOME_METHOD_ID", "CoverByIncome", "CoverByIncomeError", "IncomePeriod", "income_of_bank_case", "one_cover",
           "with_cover_by_income"]
