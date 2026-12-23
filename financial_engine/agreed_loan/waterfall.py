"""Order in which the cash of a period pays an agreed loan. Pure arithmetic; no model run, no sizing, no file or database access.

In every period:
1. a shortfall of operation (this one, then earlier ones) is paid first, from cash held back earlier and from the period's cash;
2. for each rank: interest due now, principal due now, late interest, late principal. Loans of one rank share in proportion;
3. the reserve pays rank 1 only, and only what cash did not cover. It never pays a shortfall of operation;
4. reserve above its target is released once nothing of rank 1 is owed; later ranks that are owed take it before the owners;
5. the reserve is filled to its target;
6. what is left goes to the owners, unless something is owed, the reserve is short or cover is below the payout limit. Then it waits.

Late amounts are not added to the loan, carry no interest and do not move the maturity. Owners add no money.
"""
from __future__ import annotations

import math
from collections.abc import Sequence

from financial_engine.agreed_loan.contracts import (
    BLOCK_COVER,
    BLOCK_OPERATING,
    BLOCK_OVERDUE,
    BLOCK_RESERVE,
    AgreedFacility,
    AgreedLoanError,
    AgreedLoanPeriod,
    CashPeriod,
    FacilityPeriod,
    LoanOutcome,
)

CONSERVATION_TOLERANCE_KEUR = 1e-6
RESERVE_TOLERANCE_KEUR = 1e-9
ROUNDING_KEUR = 1e-9                  # a remainder this small is rounding of the additions, not an unpaid amount


class _Purse:
    """Cash of one period; every payment is taken from here, so nothing is spent twice."""

    def __init__(self, amount: float) -> None:
        self.amount = amount

    def pay(self, wanted: float) -> float:
        paid = wanted if self.amount >= wanted else self.amount
        self.amount -= paid
        return paid


def _share(purses: Sequence[_Purse], claims: list[float]) -> tuple[list[float], list[float]]:
    """Pay claims of equal standing in proportion. Returns (paid per claim, taken per purse)."""
    total = sum(claims)
    taken = []
    left = total
    for purse in purses:
        paid = purse.pay(left)
        taken.append(paid)
        left -= paid
    if left <= ROUNDING_KEUR:
        return list(claims), taken                 # exactly, so that a full payment leaves no rounding behind
    paid_total = sum(taken)
    return [paid_total * c / total for c in claims], taken


def pay_agreed_loan(
    periods: Sequence[CashPeriod],
    facilities: Sequence[AgreedFacility],
    *,
    opening_reserve_keur: float = 0.0,
    payout_limit_dscr: float | None = None,
) -> tuple[AgreedLoanPeriod, ...]:
    """Pay the contracted schedule from the cash of each period. ``payout_limit_dscr`` ``None`` means that none is specified."""
    axis = [p.period_index for p in periods]
    if not periods or any(b <= a for a, b in zip(axis, axis[1:])):
        raise AgreedLoanError("AGREED_LOAN_PERIODS_INVALID", "operating periods are missing or not in order")
    if any(not math.isfinite(v) for p in periods for v in (p.cfads_keur, p.reserve_target_keur)) or not math.isfinite(opening_reserve_keur):
        raise AgreedLoanError("AGREED_LOAN_PERIODS_INVALID", "an amount is not a number")
    if opening_reserve_keur < 0.0 or any(p.reserve_target_keur < 0.0 for p in periods):
        raise AgreedLoanError("AGREED_LOAN_PERIODS_INVALID", "the reserve cannot be negative")
    if len({f.facility_id for f in facilities}) != len(facilities):
        raise AgreedLoanError("AGREED_LOAN_SCHEDULE_INVALID", "two loans have the same id")
    known = set(axis)
    for f in facilities:
        if not set(f.period_indices) <= known:
            raise AgreedLoanError("AGREED_LOAN_SCHEDULE_OUTSIDE_AXIS", f"{f.facility_id}: a payment is due outside the operating periods")

    due_i = {f.facility_id: dict(zip(f.period_indices, f.interest_due_keur)) for f in facilities}
    due_p = {f.facility_id: dict(zip(f.period_indices, f.principal_due_keur)) for f in facilities}
    late_i = {f.facility_id: 0.0 for f in facilities}
    late_p = dict(late_i)
    contracted = {f.facility_id: f.commitment_keur for f in facilities}
    ranks = sorted({f.rank for f in facilities})
    last_due = max((i for f in facilities for i in f.period_indices if due_i[f.facility_id][i] or due_p[f.facility_id][i]), default=None)

    reserve, held, operating_owed = float(opening_reserve_keur), 0.0, 0.0
    rows: list[AgreedLoanPeriod] = []
    for period in periods:
        idx, cfads = period.period_index, float(period.cfads_keur)
        reserve_opening, held_opening, operating_opening = reserve, held, operating_owed
        new_shortfall = max(0.0, -cfads)
        operating_owed += new_shortfall
        cash = _Purse(max(0.0, cfads) + held)
        operating_paid = cash.pay(operating_owed)
        operating_owed -= operating_paid
        reserve_purse = _Purse(reserve)

        paid: dict[str, list[float]] = {f.facility_id: [0.0, 0.0, 0.0, 0.0] for f in facilities}
        reserve_used = 0.0
        for rank in ranks:
            group = [f.facility_id for f in facilities if f.rank == rank]
            purses = (cash, reserve_purse) if rank == 1 else (cash,)
            for slot, claims in ((0, [due_i[g].get(idx, 0.0) for g in group]), (1, [due_p[g].get(idx, 0.0) for g in group])):
                shares, taken = _share(purses, claims)
                reserve_used += taken[1] if rank == 1 else 0.0
                for g, claim, share in zip(group, claims, shares):
                    paid[g][slot] = share
                    paid[g][slot + 2] = claim - share           # unpaid now; becomes late below
            for slot, owed in ((0, late_i), (1, late_p)):
                claims = [owed[g] for g in group]               # late before this period
                shares, taken = _share(purses, claims)
                reserve_used += taken[1] if rank == 1 else 0.0
                for g, share in zip(group, shares):
                    unpaid_now = paid[g][slot + 2]
                    owed[g] = owed[g] - share + unpaid_now
                    paid[g][slot + 2] = share
        for g in contracted:
            contracted[g] -= due_p[g].get(idx, 0.0)
        reserve = reserve_purse.amount

        senior_owed = sum(late_i[f.facility_id] + late_p[f.facility_id] for f in facilities if f.rank == 1)
        target = float(period.reserve_target_keur)
        released = max(0.0, reserve - target) if senior_owed == 0.0 else 0.0
        reserve -= released
        cash.amount += released
        for rank in ranks[1:] if ranks and ranks[0] == 1 else ranks:      # released money first settles what later ranks are owed
            group = [f.facility_id for f in facilities if f.rank == rank]
            for slot, owed in ((2, late_i), (3, late_p)):
                current = due_i if slot == 2 else due_p
                shares, _ = _share((cash,), [owed[g] for g in group])
                for g, share in zip(group, shares):
                    unpaid_current = max(0.0, current[g].get(idx, 0.0) - paid[g][slot - 2])
                    now = min(share, unpaid_current)
                    paid[g][slot - 2] += now
                    paid[g][slot] += share - now
                    owed[g] -= share
        owed_total = sum(late_i.values()) + sum(late_p.values())
        top_up = cash.pay(max(0.0, target - reserve))
        reserve += top_up

        due_now = {f.facility_id: due_i[f.facility_id].get(idx, 0.0) + due_p[f.facility_id].get(idx, 0.0) for f in facilities}
        due = sum(due_now.values())
        senior_due = sum(due_now[f.facility_id] for f in facilities if f.rank == 1)
        dscr = cfads / senior_due if senior_due > 0.0 else None
        loan_running = last_due is not None and idx <= last_due
        reasons = []
        if owed_total > 0.0:
            reasons.append(BLOCK_OVERDUE)
        if operating_owed > 0.0:
            reasons.append(BLOCK_OPERATING)
        if loan_running and reserve < target - RESERVE_TOLERANCE_KEUR:
            reasons.append(BLOCK_RESERVE)
        if loan_running and payout_limit_dscr is not None and dscr is not None and dscr < payout_limit_dscr:
            reasons.append(BLOCK_COVER)
        left = cash.amount
        to_owners, held = (0.0, left) if reasons else (left, 0.0)

        current = sum(p[0] + p[1] for p in paid.values())
        late = sum(p[2] + p[3] for p in paid.values())
        sources = max(0.0, cfads) + held_opening + reserve_opening
        uses = operating_paid + current + late + reserve + held + to_owners
        if abs(sources - uses) > CONSERVATION_TOLERANCE_KEUR:
            raise AgreedLoanError("AGREED_LOAN_CASH_NOT_CONSERVED", f"period {idx}: {sources - uses} kEUR has no use")
        if abs(operating_opening + new_shortfall - operating_paid - operating_owed) > CONSERVATION_TOLERANCE_KEUR:
            raise AgreedLoanError("AGREED_LOAN_CASH_NOT_CONSERVED", f"period {idx}: the shortfall of operation does not add up")

        rows.append(AgreedLoanPeriod(
            period_index=idx, period_end=period.period_end, cfads_keur=cfads, due_keur=due, senior_due_keur=senior_due,
            paid_current_keur=current, paid_late_keur=late, unpaid_this_period_keur=max(0.0, due - current),
            overdue_closing_keur=owed_total, senior_overdue_closing_keur=senior_owed, dscr=dscr,
            reserve_opening_keur=reserve_opening, reserve_target_keur=target, reserve_used_for_loan_keur=reserve_used,
            reserve_top_up_keur=top_up, reserve_released_keur=released, reserve_closing_keur=reserve,
            operating_shortfall_this_period_keur=new_shortfall, operating_shortfall_paid_keur=operating_paid,
            operating_shortfall_closing_keur=operating_owed, held_opening_keur=held_opening, held_closing_keur=held,
            payout_block_reasons=tuple(reasons), available_to_owners_keur=to_owners,
            facilities=tuple(FacilityPeriod(
                facility_id=f.facility_id, rank=f.rank, interest_due_keur=due_i[f.facility_id].get(idx, 0.0),
                principal_due_keur=due_p[f.facility_id].get(idx, 0.0), interest_paid_keur=paid[f.facility_id][0],
                principal_paid_keur=paid[f.facility_id][1], late_interest_paid_keur=paid[f.facility_id][2],
                late_principal_paid_keur=paid[f.facility_id][3], overdue_interest_keur=late_i[f.facility_id],
                overdue_principal_keur=late_p[f.facility_id], not_yet_due_principal_keur=contracted[f.facility_id],
            ) for f in facilities),
        ))
    return tuple(rows)


def outcome_of(rows: Sequence[AgreedLoanPeriod]) -> LoanOutcome:
    if not any(r.due_keur > 0.0 for r in rows):
        return LoanOutcome.NO_LOAN
    if rows[-1].overdue_closing_keur > 0.0:
        return LoanOutcome.UNPAID
    late = [r for r in rows if r.overdue_closing_keur > 0.0]
    if not late:
        return LoanOutcome.PAID_WITH_RESERVE if any(r.reserve_used_for_loan_keur > 0.0 for r in rows) else LoanOutcome.PAID_ON_TIME
    last_due = max(r.period_index for r in rows if r.due_keur > 0.0)
    owed_at_maturity = next(r for r in rows if r.period_index == last_due).overdue_closing_keur > 0.0
    return LoanOutcome.SETTLED_AFTER_MATURITY if owed_at_maturity else LoanOutcome.LATE_THEN_SETTLED


__all__ = ["CONSERVATION_TOLERANCE_KEUR", "outcome_of", "pay_agreed_loan"]
