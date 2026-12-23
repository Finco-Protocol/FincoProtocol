"""One set of dates for the three IRRs (``RETURN_DATES_V2``).

The present method dates a building cost on the last day of its construction period in the Project IRR and the money that pays
it on the first day in the Equity and Total sponsor IRR. This method dates both on the first day, which is also the day from
which construction interest counts.

It reads one finished result. Amounts, operating dates, funding, tax, interest and debt are taken as they are; only the date of
the building costs in the Project IRR changes. Equity and Total sponsor lists are rebuilt from the same rows the present IRRs use
and must give the same digits, otherwise the run is refused. NPV and cover ratios keep the dates of the present method.
"""
from __future__ import annotations

import dataclasses
from datetime import date
from typing import Iterable

from finco_core.sponsor.xirr import robust_xirr

from financial_engine.dated_returns.contracts import (
    ADDITIONAL_EQUITY, DEVELOPER_COSTS, DIVIDENDS, HARD_CAPEX, MONTHLY_DATES, OPERATING_CASH, OTHER_EQUITY, PERIOD_DATES,
    PROJECT_TAX, SHARE_CAPITAL, SHARE_PREMIUM, SHL_INTEREST, SHL_PAID_IN, SHL_PRINCIPAL, ConstructionDateRow, DatedMovement,
    DatedReturnSeries, DatedReturnsResult, DatedReturnSummary, ReturnDatesError, ReturnDatesPolicy,
)
from financial_engine.project_returns.contracts import ProjectReturnCashFlow, ProjectReturnStatus
from financial_engine.sponsor_returns.model import _construction_period_date

AMOUNT_TOLERANCE_KEUR = 1e-7
_LONGEST_MONTH_DAYS = 31


def _net(movements: Iterable[DatedMovement]) -> tuple[tuple[date, float], ...]:
    by_date: dict[date, float] = {}
    for m in movements:
        by_date[m.cashflow_date] = by_date.get(m.cashflow_date, 0.0) + m.amount_keur
    return tuple(sorted(by_date.items()))


def _sign_changes(net: tuple[tuple[date, float], ...]) -> int:
    signs = [amount > 0.0 for _, amount in net if abs(amount) > AMOUNT_TOLERANCE_KEUR]
    return sum(1 for a, b in zip(signs, signs[1:]) if a is not b)


def _building_costs(financing, financial_close: date) -> tuple[tuple[date, date | None, float], ...]:
    """(first day, last day, amount) of every construction period, from the period list the funding uses."""
    periods = financing.construction_funding.periods
    starts = tuple(p.period_start or _construction_period_date(financial_close, p.period_index) for p in periods)
    construction = financing.construction_financing
    if construction is None:
        amounts, ends = tuple(float(p.project_cash_uses_keur) for p in periods), tuple(p.period_end for p in periods)
    else:
        amounts, ends = tuple(float(a) for a in construction.hard_capex_uses_keur), tuple(construction.period_end_dates)
        if tuple(construction.period_start_dates) != starts:
            raise ReturnDatesError("RETURN_DATES_CONSTRUCTION_DATES_DIFFER",
                                   "building costs and their funding do not have the same construction periods")
    if not (len(starts) == len(amounts) == len(ends)):
        raise ReturnDatesError("RETURN_DATES_CONSTRUCTION_DATES_DIFFER", "a construction period has no amount or no date")
    if any(b <= a for a, b in zip(starts, starts[1:])):
        raise ReturnDatesError("RETURN_DATES_CONSTRUCTION_DATES_DIFFER", "construction periods are not in date order")
    return tuple(zip(starts, ends, amounts))


def _project_series(project, building, developer_keur: float, financial_close: date):
    movements = [DatedMovement(start, HARD_CAPEX, -amount) for start, _, amount in building if amount]
    if developer_keur > 0.0:
        movements.append(DatedMovement(financial_close, DEVELOPER_COSTS, -developer_keur))
    for row in project.cashflows:
        if row.project_operating_inflow_keur:
            movements.append(DatedMovement(row.cashflow_date, OPERATING_CASH, row.project_operating_inflow_keur))
        if row.project_tax_outflow_keur:
            movements.append(DatedMovement(row.cashflow_date, PROJECT_TAX, -row.project_tax_outflow_keur))
        if row.terminal_component_keur:
            raise ReturnDatesError("RETURN_DATES_MOVEMENT_UNKNOWN", "a terminal amount has no movement of its own")
    before = sum(row.net_unlevered_project_cashflow_keur for row in project.cashflows)
    if abs(sum(m.amount_keur for m in movements) - before) > max(1e-6, 1e-12 * sum(abs(m.amount_keur) for m in movements)):
        raise ReturnDatesError("RETURN_DATES_AMOUNTS_DIFFER", "moving dates changed the total of the project cash flows")
    return tuple(sorted(movements, key=lambda m: m.cashflow_date))


def _project_rows(movements) -> tuple[ProjectReturnCashFlow, ...]:
    rows: dict[date, dict[str, float]] = {}
    for m in movements:
        row = rows.setdefault(m.cashflow_date, {"out": 0.0, "in": 0.0, "tax": 0.0})
        if m.kind in (HARD_CAPEX, DEVELOPER_COSTS):
            row["out"] -= m.amount_keur
        elif m.kind == OPERATING_CASH:
            row["in"] += m.amount_keur
        else:
            row["tax"] -= m.amount_keur
    return tuple(ProjectReturnCashFlow(
        cashflow_date=day, project_investment_outflow_keur=r["out"], project_operating_inflow_keur=r["in"],
        project_tax_outflow_keur=r["tax"], terminal_component_keur=0.0,
        net_unlevered_project_cashflow_keur=r["in"] - r["tax"] - r["out"]) for day, r in sorted(rows.items()))


_EQUITY = ((SHARE_CAPITAL, "share_capital_contribution_keur", -1.0), (SHARE_PREMIUM, "share_premium_contribution_keur", -1.0),
           (OTHER_EQUITY, "other_committed_equity_contribution_keur", -1.0),
           (ADDITIONAL_EQUITY, "additional_equity_contribution_keur", -1.0))
_LOAN = ((SHL_PAID_IN, "shl_cash_contribution_keur", -1.0), (SHL_INTEREST, "shl_cash_interest_receipt_keur", 1.0),
         (SHL_PRINCIPAL, "shl_principal_receipt_keur", 1.0))


def _owner_movements(rows, lines, net_field: str):
    """Movements of the owners' rows; what the named lines do not explain is the dividend that the owners received."""
    out = []
    for row in rows:
        named = [(kind, sign * float(getattr(row, field))) for kind, field, sign in lines]
        rest = float(getattr(row, net_field)) - sum(amount for _, amount in named)
        paid = float(row.net_dividend_received_keur)
        dividend = paid if abs(paid - rest) <= AMOUNT_TOLERANCE_KEUR else float(row.legal_equity_distribution_keur)
        if abs(dividend - rest) > max(AMOUNT_TOLERANCE_KEUR, 1e-12 * abs(rest)):
            raise ReturnDatesError("RETURN_DATES_MOVEMENT_UNKNOWN",
                                   f"{net_field} on {row.cashflow_date.isoformat()} is not explained by its parts")
        out += [DatedMovement(row.cashflow_date, kind, amount) for kind, amount in (*named, (DIVIDENDS, dividend)) if amount]
    return tuple(out)


def _owner_series(rows, movements, net_field: str, present_xirr, status) -> DatedReturnSeries:
    """The list behind an unchanged IRR. Its own solution must be the present one to the last digit."""
    again = robust_xirr([float(getattr(r, net_field)) for r in rows], [r.cashflow_date for r in rows])
    if present_xirr is not None and again != present_xirr:
        raise ReturnDatesError("RETURN_DATES_OWNER_RETURN_MOVED", f"{net_field}: {present_xirr!r} became {again!r}")
    net = _net(movements)
    return DatedReturnSeries(movements=movements, net=net, xirr=present_xirr, xirr_status=str(getattr(status, "value", status)),
                             sign_changes=_sign_changes(net))


def _first_difference(project, equity) -> tuple[date, float, float] | None:
    a, b = dict(project), dict(equity)
    for day in sorted({*a, *b}):
        left, right = a.get(day, 0.0), b.get(day, 0.0)
        if abs(left - right) > 1e-6:
            return day, left, right
    return None


def with_return_dates(result, *, project_inputs, policy: ReturnDatesPolicy):
    """The same finished result with one set of dates for the three IRRs. ``result`` itself is not changed."""
    if not isinstance(policy, ReturnDatesPolicy):
        raise TypeError("policy must be ReturnDatesPolicy")
    summary, rows = result.return_summary, result.waterfall_periods
    project, financing = summary.project, result.financing_result
    financial_close = project_inputs.info.financial_close
    equity = _owner_series(rows, _owner_movements(rows, _EQUITY, "pure_equity_net_cashflow_keur"),
                           "pure_equity_net_cashflow_keur", summary.legal_equity.xirr, summary.legal_equity.xirr_status)
    sponsor = _owner_series(rows, _owner_movements(rows, (*_EQUITY, *_LOAN), "total_sponsor_net_cashflow_keur"),
                            "total_sponsor_net_cashflow_keur", summary.total_sponsor.xirr, summary.total_sponsor.xirr_status)
    developer = float(project.included_developer_economics_uses_keur)
    if project.cashflows:
        building = _building_costs(financing, financial_close)
        movements = _project_series(project, building, developer, financial_close)
        cashflows = _project_rows(movements)
        xirr, status = project.project_xirr, project.project_xirr_status
        if status in (ProjectReturnStatus.OK, ProjectReturnStatus.NON_CONVERGENT):
            xirr = robust_xirr([r.net_unlevered_project_cashflow_keur for r in cashflows], [r.cashflow_date for r in cashflows])
            status = ProjectReturnStatus.OK if xirr is not None else ProjectReturnStatus.NON_CONVERGENT
        project_after = dataclasses.replace(
            project, cashflows=cashflows, project_xirr=xirr, project_xirr_status=status,
            methodology_authority=f"{project.methodology_authority};{policy.method_id}")
    else:      # no dated project cash flows were available; the present refusal stays
        building, movements, project_after = (), (), project
    net = _net(movements)
    paid_in = {r.cashflow_date: r for r in rows if r.is_construction}
    construction = tuple(ConstructionDateRow(
        period_start=start, period_end=end, building_costs_keur=amount,
        developer_costs_keur=developer if start == financial_close else 0.0,
        equity_paid_in_keur=sum(float(getattr(paid_in[start], f)) for _, f, _ in _EQUITY) if start in paid_in else 0.0,
        shareholder_loan_paid_in_keur=float(paid_in[start].shl_cash_contribution_keur) if start in paid_in else 0.0,
    ) for start, end, amount in building)
    monthly = bool(construction) and all(
        r.period_end is not None and (r.period_end - r.period_start).days <= _LONGEST_MONTH_DAYS for r in construction)
    dated = DatedReturnsResult(
        method_id=policy.method_id, construction_dates=MONTHLY_DATES if monthly else PERIOD_DATES, construction=construction,
        project=DatedReturnSeries(movements=movements, net=net, xirr=project_after.project_xirr,
                                  xirr_status=project_after.project_xirr_status.value, sign_changes=_sign_changes(net)),
        equity=equity, sponsor=sponsor, project_xirr_before=project.project_xirr,
        first_difference=_first_difference(net, equity.net) if net else None)
    fields = {f.name: getattr(summary, f.name) for f in dataclasses.fields(summary) if f.name != "dated_returns"}
    after = DatedReturnSummary(**{**fields, "project": project_after}, dated_returns=dated)
    object.__setattr__(after, "_shl_schedule_reconciliation", summary.shl_schedule_reconciliation)
    out = dataclasses.replace(result, return_summary=after)
    object.__setattr__(out, "_shl_schedule_reconciliation", getattr(result, "_shl_schedule_reconciliation", None))
    return out
