"""Days until revenue is collected and operating cost is paid (``COLLECTION_PAYMENT_DAYS_V1``).

Revenue and cost belong to the day on which power is sold or a service is used. Income, cost, profit and tax stay on those days; only the
money moves: the revenue of a day is collected ``collect`` days later and its cost is paid ``pay`` days later. What is not yet collected is an
asset and what is not yet paid is a liability. Within a period revenue and cost are spread evenly over its days.

After the last day of operation the rest is collected and paid, day by day; bills must be covered on each of these days by what was collected
until then. What is left is paid to the owners once, on the day of the last movement: returns use that day, not the earlier days of collection.
Nothing is lost and nobody is asked for money: a project whose cash does not reach is refused and the refusal names the date and the amount.

How it enters the calculation: the cash of a period is already "EBITDA + other cash income - tax paid". The movement of money still to
collect and still to pay is given as such income, together with a tax correction of the same size, so that taxable profit does not move.
The loan is sized on the lender's own case, whose sales are lower: its own movement is used there (``with_the_banks_days``).
"""
from __future__ import annotations

import dataclasses as dc
from datetime import date, timedelta
from typing import Any, Callable, Sequence

from financial_engine.fewer_repeats import Proposals
from finco_core.inputs.payment_days import PAYMENT_DAYS_METHOD_ID, PaymentDays

SHORT_KEUR = 1e-3
_SIZING_TOLERANCE_KEUR = 1e-6
_MAX_RUNS = 12


class PaymentDaysError(ValueError):
    def __init__(self, code: str, detail: str) -> None:
        super().__init__(f"{code}: {detail}")
        self.code = code


@dc.dataclass(frozen=True)
class OpenAmounts:
    period_index: int
    period_end: date
    revenue_keur: float
    cost_keur: float
    to_collect_keur: float
    to_pay_keur: float
    movement_keur: float          # what the period's cash gains (+) or loses (-) against income minus cost


@dc.dataclass(frozen=True)
class PaymentDaysResult:
    collect: int
    pay: int
    rows: tuple[OpenAmounts, ...]
    settlement_date: date | None
    settlement_keur: float
    method_id: str = PAYMENT_DAYS_METHOD_ID

    def by_index(self) -> dict[int, OpenAmounts]:
        return {r.period_index: r for r in self.rows}


def open_at_period_ends(lengths: Sequence[int], amounts: Sequence[float], days: int) -> list[float]:
    """The part of the amounts that belongs to the last ``days`` days before the end of each period."""
    out = []
    for i in range(len(lengths)):
        left, total, k = days, 0.0, i
        while left > 0 and k >= 0:
            used = min(left, lengths[k])
            total += amounts[k] * used / lengths[k]
            left, k = left - used, k - 1
        out.append(total)
    return out


def _lengths(periods: Sequence[Any], start: date) -> list[int]:
    first = max(periods[0].period_start, start)
    before, out = first - timedelta(days=1), []
    for p in periods:
        days = (p.period_end - before).days
        if days <= 0:
            raise PaymentDaysError("PAYMENT_DAYS_DATES", f"the period to {p.period_end.isoformat()} has no days")
        out.append(days)
        before = p.period_end
    return out


def open_amounts(periods: Sequence[Any], start: date, days: PaymentDays) -> tuple[OpenAmounts, ...]:
    """``periods`` are results of the operating model; construction periods are left out."""
    rows = [p for p in periods if p.is_operation]
    if not rows:
        return ()
    lengths = _lengths(rows, start)
    collect = open_at_period_ends(lengths, [p.revenue_keur for p in rows], days.collect)
    pay = open_at_period_ends(lengths, [p.opex_keur for p in rows], days.pay)
    out, before = [], (0.0, 0.0)
    for p, c, o in zip(rows, collect, pay):
        out.append(OpenAmounts(p.period_index, p.period_end, p.revenue_keur, p.opex_keur, c, o, (before[0] - c) + (o - before[1])))
        before = c, o
    return tuple(out)


def _open_by_day(lengths: Sequence[int], amounts: Sequence[float], days: int) -> list[float]:
    """What each of the last ``days`` days still has open, the oldest first; a day before the start of operation has nothing."""
    out: list[float] = []
    for length, amount in zip(reversed(lengths), reversed(amounts)):
        out += [amount / length] * min(length, days - len(out))
    return ([0.0] * (days - len(out)) + out[::-1]) if days else []


def _settlement(rows: Sequence[OpenAmounts], lengths: Sequence[int], days: PaymentDays) -> tuple[date | None, float]:
    """(day, amount) of what is left after the last day of operation.

    The money of the last days moves day by day. The cash kept from it may never be below zero on any of these days: nobody has agreed to
    bridge a bill, also when enough is collected later. What is left goes to the owners once, on the day of the last movement, never earlier.
    """
    if not days.collect and not days.pay:
        return None, 0.0
    last = rows[-1]
    collected = _open_by_day(lengths, [r.revenue_keur for r in rows], days.collect)
    paid = _open_by_day(lengths, [r.cost_keur for r in rows], days.pay)
    cash, lowest, first, worst = 0.0, 0.0, None, None
    for n in range(max(days.collect, days.pay)):
        cash += (collected[n] if n < days.collect else 0.0) - (paid[n] if n < days.pay else 0.0)
        if cash < -SHORT_KEUR and first is None:
            first = last.period_end + timedelta(days=n + 1)
        if cash < lowest:
            lowest, worst = cash, last.period_end + timedelta(days=n + 1)
    if first is not None:
        raise PaymentDaysError(
            "PAYMENT_DAYS_END_NOT_COVERED",
            f"after {last.period_end.isoformat()} the money collected does not cover the bills from {first.isoformat()}; "
            f"on {worst.isoformat()} {-lowest:,.2f} kEUR is missing")
    return last.period_end + timedelta(days=max(days.collect, days.pay)), last.to_collect_keur - last.to_pay_keur


def amounts_of(project_inputs: Any, periods: Sequence[Any]) -> PaymentDaysResult | None:
    days = project_inputs.payment_days
    if days is None:
        return None
    rows = open_amounts(periods, project_inputs.info.cod_date, days)
    operating = [p for p in periods if p.is_operation]
    when, net = _settlement(rows, _lengths(operating, project_inputs.info.cod_date), days)
    return PaymentDaysResult(days.collect, days.pay, rows, when, net)


def tax_inputs(project_inputs: Any) -> dict[str, tuple]:
    """The movement of the project's own case as cash income without tax; empty when no days are set."""
    if project_inputs.payment_days is None:
        return {}
    if not project_inputs.payment_days.resolved:
        raise PaymentDaysError("PAYMENT_DAYS_NOT_RESOLVED", "only the calculation that also sizes the loan with these days may use them")
    from financial_engine.adapters.project_inputs import from_project_inputs
    from financial_engine.inputs import PeriodFinancingIncomeInput, PeriodTaxAdjustmentInput
    from financial_engine.orchestrator import run_operating_model

    rows = [r for r in open_amounts(run_operating_model(from_project_inputs(project_inputs)).periods, project_inputs.info.cod_date,
                                    project_inputs.payment_days) if r.movement_keur]
    return {"period_financing_income": tuple(PeriodFinancingIncomeInput(
                period_index=r.period_index, financing_income_keur=r.movement_keur, authority="GENERIC_FINCO_POLICY") for r in rows),
            "period_adjustments": tuple(PeriodTaxAdjustmentInput(
                period_index=r.period_index, other_fiscal_reintegration_keur=-r.movement_keur) for r in rows)}


def without_the_tax_correction(project_inputs: Any, financing: Any) -> Any:
    """The finished financing with the tax lines a reader knows: the correction that keeps profit unmoved is not one of them."""
    if project_inputs.payment_days is None:
        return financing
    model = financing.project_model_result
    tax = model.tax_and_cfads
    moved = {r.period_index: r.movement_keur for r in open_amounts(model.periods, project_inputs.info.cod_date, project_inputs.payment_days)}
    restored = tuple(v if v is None else v + moved.get(i, 0.0) for i, v in zip(tax.period_indices, tax.fiscal_reintegration_audit_keur))
    return dc.replace(financing, project_model_result=dc.replace(model, tax_and_cfads=dc.replace(
        tax, fiscal_reintegration_audit_keur=tuple(0.0 if v is not None and abs(v) < 1e-9 else v for v in restored))))


def owners_settlement_row(row: Any, result: PaymentDaysResult) -> Any:
    """The owners' cash after operation: a row like the last one, with nothing in it but this one amount."""
    cleared = {f.name: 0.0 for f in dc.fields(row) if isinstance(getattr(row, f.name), float)}
    amount = result.settlement_keur
    from financial_engine.shareholder_waterfall.contracts import DistributionGateStatus
    return dc.replace(row, **cleared | {
        name: amount for name in ("legal_equity_distribution_keur", "fcf_for_dividends_keur", "cash_dividend_capacity_keur", "distributable_keur",
                                  "accounting_dividend_capacity_keur", "gross_dividend_paid_keur", "net_dividend_received_keur",
                                  "pure_equity_net_cashflow_keur", "total_sponsor_net_cashflow_keur")} | {
        "period_index": row.period_index + 1, "cashflow_date": result.settlement_date,
        "distribution_gate_status": DistributionGateStatus.DSCR_UNAVAILABLE_GATE_OPEN})


def _bank_difference(project_inputs: Any) -> dict[int, float]:
    """How much more (or less) the lender's own case gains from the days in each period than the project's case."""
    from financial_engine.adapters.project_inputs import build_senior_debt_model_input_from_project_inputs
    from financial_engine.orchestrator import derive_debt_sizing_operating_input, run_operating_model

    model = build_senior_debt_model_input_from_project_inputs(dc.replace(project_inputs, payment_days=None))
    own = run_operating_model(model.operating).periods
    bank = run_operating_model(derive_debt_sizing_operating_input(model.operating, model.debt_sizing_case)).periods
    start, days = project_inputs.info.cod_date, project_inputs.payment_days
    return {b.period_index: b.movement_keur - o.movement_keur
            for b, o in zip(open_amounts(bank, start, days), open_amounts(own, start, days))}


def require_supported(project_inputs: Any, *, kept_cash: bool = False) -> None:
    """What the days of collection and payment were not designed with is refused before calculation."""
    from finco_core.inputs.junior_debt import JuniorProjectInputs
    if project_inputs.payment_days is None:
        return
    if isinstance(project_inputs, JuniorProjectInputs):
        raise PaymentDaysError("PAYMENT_DAYS_NOT_SUPPORTED", "a junior loan is also set")
    if project_inputs.financing.senior_sculpting_config.cover_by_income is not None:
        raise PaymentDaysError("PAYMENT_DAYS_NOT_SUPPORTED", "one cover for each kind of income is also set")
    accounting = getattr(project_inputs, "distribution_accounting_policy", None)
    if kept_cash:
        raise PaymentDaysError("PAYMENT_DAYS_WITH_KEPT_CASH", "how kept cash and money still to collect work together is not agreed")
    if getattr(project_inputs, "cash_reserve_interest_policy", None) is not None or getattr(accounting, "enabled", False):
        raise PaymentDaysError("PAYMENT_DAYS_NOT_SUPPORTED", "interest on cash or a limit on dividends is also set")


def _with_the_settlement(project_inputs: Any, result: Any) -> Any:
    """The finished run with the money collected and paid after the last day of operation in the owners' cash and returns.

    What is owed or kept on the last day of operation stays as the engine reports it; the amount never repays a loan.
    """
    from financial_engine.shareholder_waterfall.contracts import PaymentDaysWaterfallResult
    from financial_engine.sponsor_returns.contracts import ReturnMetricStatus
    from financial_engine.sponsor_returns.model import compute_gated_sponsor_return_metrics

    financing = without_the_tax_correction(project_inputs, result.financing_result)
    days = amounts_of(project_inputs, financing.project_model_result.periods)
    changes: dict[str, Any] = {"financing_result": financing, "payment_days": days}
    amount = days.settlement_keur
    if amount:
        rows = (*result.waterfall_periods, owners_settlement_row(result.waterfall_periods[-1], days))
        changes["waterfall_periods"] = rows
        dividends = sum(r.legal_equity_distribution_keur for r in rows)
        receipts = dividends + result.total_shl_cash_interest_received_keur + result.total_shl_principal_received_keur
        changes |= {"total_legal_equity_distributions_keur": dividends, "total_gross_dividend_paid_keur": dividends,
                    "total_net_dividend_received_keur": dividends, "total_sponsor_receipts_keur": receipts}
        names = ("pure_equity_xirr", "pure_equity_xirr_status", "pure_equity_moic", "pure_equity_moic_status",
                 "total_sponsor_xirr", "total_sponsor_xirr_status", "total_sponsor_moic", "total_sponsor_moic_status")
        withheld = (ReturnMetricStatus.UNPAID_SHL_AT_CONTRACTUAL_MATURITY, ReturnMetricStatus.UPSTREAM_FINANCIAL_FEEDBACK_NOT_CLOSED)
        found = {n: getattr(result, n) for n in names}
        if result.pure_equity_xirr_status not in withheld:              # a return the engine withholds stays withheld
            found = dict(zip(names, compute_gated_sponsor_return_metrics(
                cashflow_dates=[r.cashflow_date for r in rows], pure_equity_cashflows=[r.pure_equity_net_cashflow_keur for r in rows],
                total_sponsor_cashflows=[r.total_sponsor_net_cashflow_keur for r in rows],
                total_legal_equity_contributed_keur=result.total_legal_equity_contributed_keur,
                total_sponsor_contributed_keur=result.total_sponsor_contributed_keur)))
        changes |= found
        old = result.return_summary

        def metric(before: Any, prefix: str, receipts: float) -> Any:
            return dc.replace(before, xirr=found[f"{prefix}_xirr"], xirr_status=found[f"{prefix}_xirr_status"], moic=found[f"{prefix}_moic"],
                              moic_status=found[f"{prefix}_moic_status"], total_receipts_keur=receipts,
                              net_cashflow_keur=receipts - before.total_contributions_keur)
        summary = dc.replace(old, legal_equity=metric(old.legal_equity, "pure_equity", dividends), total_sponsor=metric(old.total_sponsor, "total_sponsor", receipts))
        object.__setattr__(summary, "_shl_schedule_reconciliation", old.shl_schedule_reconciliation)
        changes["return_summary"] = summary
    finished = PaymentDaysWaterfallResult(**{f.name: getattr(result, f.name) for f in dc.fields(result)} | changes)
    object.__setattr__(finished, "_shl_schedule_reconciliation", result.shl_schedule_reconciliation)
    return finished


def with_the_banks_days(run: Callable[[Any], Any], *, kept_cash: bool = False) -> Callable[[Any], Any]:
    """One run of the engine whose loan is sized on the lender's cash with the lender's own amounts still to collect and to pay.

    The engine moves the lender's cash by the project's amounts. The cover of each period is set so that the payment is the right cash divided
    by the cover asked for. Tax moves a little with the loan, so the run is repeated until every payment agrees to 1e-6 kEUR.
    """
    seen: dict[int, float] = {}
    proposals = Proposals()

    def sized(project_inputs: Any) -> Any:
        if project_inputs.payment_days is None:
            return run(project_inputs)
        require_supported(project_inputs, kept_cash=kept_cash)
        days = dc.replace(project_inputs.payment_days, resolved=True)
        project_inputs = dc.replace(project_inputs, payment_days=days)
        difference = _bank_difference(project_inputs)
        fin = project_inputs.financing
        from finco_core.inputs import DebtSizingMode
        count = fin.senior_tenor_years * 2
        config = fin.senior_sculpting_config
        order = sorted(difference)[:count]
        relevant = any(abs(difference[i]) > _SIZING_TOLERANCE_KEUR for i in order)
        if not relevant or fin.debt_sizing_mode is DebtSizingMode.NO_SENIOR_FACILITY:
            return _with_the_settlement(project_inputs, _run_named(run, project_inputs))
        sculpted = fin.debt_sizing_mode is DebtSizingMode.FLAT_DSCR_SCULPTED
        asked = config.target_dscr_schedule[:count] or (fin.target_dscr,) * count
        shares = config.debt_service_availability_schedule[:count] or (1.0,) * count
        proposals.again()
        for _attempt in range(_MAX_RUNS):
            applied, covers, parts = project_inputs, asked, shares
            if sculpted and seen:
                covers, parts = [], []
                for index, cover, part in zip(order, asked, shares):
                    engine, right = seen[index], seen[index] + difference[index]
                    if engine <= 0.0 < right:
                        raise PaymentDaysError("PAYMENT_DAYS_BANK_CASH", f"the lender's cash of period {index} cannot be worked out with these days")
                    usable = engine > 0.0 and right > 0.0
                    if usable and cover * engine / right <= 1.0:   # the engine takes no such cover; nothing approximate is put in its place
                        raise PaymentDaysError(
                            "PAYMENT_DAYS_BANK_CASH", f"in period {index} so much less is still to collect in the lender's case than in the "
                            "project's own that the loan calculation cannot follow it")
                    covers.append(cover * engine / right if usable else cover)
                    parts.append(part if usable or engine <= 0.0 else 0.0)
                applied = dc.replace(project_inputs, financing=dc.replace(fin, senior_sculpting_config=dc.replace(
                    config, target_dscr_schedule=tuple(covers), debt_service_availability_schedule=tuple(parts))))
            result = _run_named(run, applied)
            sizing = result.financing_result.project_model_result.debt_sizing
            found = dict(zip(sizing.period_indices, sizing.bank_cfads_keur))
            off = max(abs(max(0.0, found[i]) / used * have - max(0.0, found[i] + difference[i]) / cover * part)
                      for i, used, have, cover, part in zip(order, covers, parts, asked, shares))
            if off <= _SIZING_TOLERANCE_KEUR or not sculpted:
                seen.update({i: found[i] for i in order})
                return _with_the_banks_cash(_with_the_settlement(applied, result), difference)
            answer = [found[i] for i in order]
            seen.update(zip(order, proposals.next([seen[i] for i in order], answer) if seen else answer))
        raise PaymentDaysError("PAYMENT_DAYS_NOT_FOUND", f"the loan was not found in {_MAX_RUNS} calculations")

    return sized


def _run_named(run: Callable[[Any], Any], project_inputs: Any) -> Any:
    from financial_engine.senior_debt.models import SeniorDebtNonConvergenceError
    try:
        return run(project_inputs)
    except SeniorDebtNonConvergenceError as exc:
        if "NO_DEBT_CAPACITY" not in str(exc):
            raise
        raise PaymentDaysError(
            "PAYMENT_DAYS_NO_LOAN", "with these days the cash of the first loan periods does not reach the interest, so no loan can be set") from exc


def _with_the_banks_cash(result: Any, difference: dict[int, float]) -> Any:
    fin = result.financing_result
    model = fin.project_model_result
    sizing, senior = model.debt_sizing, model.senior_debt
    cash = tuple(v + difference.get(i, 0.0) for i, v in zip(sizing.period_indices, sizing.bank_cfads_keur))
    due = dict(zip(senior.period_indices, senior.senior_debt_service_keur))
    ratio = tuple(old if old is None else c / due[i] if due.get(i) else old
                  for i, c, old in zip(sizing.period_indices, cash, sizing.bank_sizing_dscr))
    return dc.replace(result, financing_result=dc.replace(fin, project_model_result=dc.replace(
        model, debt_sizing=dc.replace(sizing, bank_cfads_keur=cash, bank_sizing_dscr=ratio))))


def require_enough_cash(result: Any) -> None:
    """Late money is not lent by anyone: a period whose cash does not reach is named, with the amount."""
    for row in result.waterfall_periods:
        # A project whose dividends no loan limits passes on what the period brings, also when that is less than nothing.
        left = min(row.distribution_account_closing_keur, row.distribution_account_release_keur)
        if not row.is_construction and left < -SHORT_KEUR:
            raise PaymentDaysError(
                "PAYMENT_DAYS_CASH_SHORT",
                f"in the period to {row.cashflow_date.isoformat()} the project is {-left:,.2f} kEUR short, "
                "because revenue is collected later than costs, tax or loan payments are due")


__all__ = ["OpenAmounts", "PAYMENT_DAYS_METHOD_ID", "PaymentDays", "PaymentDaysError", "PaymentDaysResult", "amounts_of", "open_amounts",
           "open_at_period_ends", "owners_settlement_row", "require_enough_cash", "require_supported", "tax_inputs", "with_the_banks_days",
           "without_the_tax_correction"]
