"""Same cover until the last date: a loan limited by gearing is repaid over its whole contractual term.

Today a loan that the gearing limit keeps below what the cash could carry is repaid as fast as the required cover allows, so it ends
years before its last date. This method keeps the loan limit and raises the cover, by one common factor, until the last payment falls
on the contractual date. Every calculation is an ordinary run of the existing engine with that cover: loan, interest, tax, reserve,
fees and owners' funding settle together. Nothing is changed when the required cover is what limits the loan.

The request is a value of its own in the inputs (``SAME_COVER_FULL_TERM``). Only ``run_full_term`` understands it; the loan solver refuses it,
so no path can answer it with another method.

Without a reserve V2 finds the same loan in about half the runs of the engine; with one it only avoids the far
slower runs in which the cover decides (V1 was never released). The conditions that end the search are those of V1;
within them the last digits of cover and payments differ, so V2 is a version of its own and not a copy of V1's figures.
"""
from __future__ import annotations

import dataclasses as dc
from collections.abc import Callable
from typing import Any

from financial_engine.financing.generic_product_policy import (
    DEFAULT_GENERIC_FINANCING_POLICY,
    POLICY_AUTHORITY,
    FinancingPolicyEvidence,
    GenericFinancingPolicy,
    _PERIODS_PER_YEAR,
    _peak_forward_debt_service_keur,
    apply_generic_financing_policy,
    run_with_generic_financing_policy,
)
from financial_engine.shl.maturity_authority import SHL_MATURITY_POLICY_CANONICAL
from finco_core.inputs import DebtSizingMode, GearingBasisMode, GearingCapRepaymentMethod

FULL_TERM_METHOD_ID = "SAME_COVER_FULL_TERM_V2"
CAPACITY_TOLERANCE_KEUR = 1e-4      # the precision of the loan calculation itself (``SeniorDebtPolicy.convergence_tolerance_keur``)
_AIM_KEUR = 3e-5                    # stay on the side on which the gearing limit decides: the last payment then clears the loan exactly
_FIRST_STEP = 0.975                 # a longer loan saves more tax than the first run knows
_FIRST_STEP_ALONE = 0.94            # without a reserve: start on the side on which the gearing limit decides, where one run is far shorter
_KEEP_SIDE = 0.05                   # and stay on that side until the distance is small
_KEEP_SIDE_RESERVE = 0.02           # the same with a reserve, down to the distance below: the step errs by less than one hundredth
_KEEP_UNTIL_KEUR = 3e-3
_MEASURABLE_KEUR = 1e-2             # a hundred times the precision of the loan calculation
PRINCIPAL_TOLERANCE_KEUR = 1e-6
MAX_RUNS = 30


class FullTermRepaymentError(ValueError):
    def __init__(self, code: str, detail: str) -> None:
        super().__init__(f"{code}: {detail}")
        self.code = code


@dc.dataclass(frozen=True)
class FullTermRepayment:
    """What the method did; ``limit`` says what decided the size of the loan."""

    limit: str                          # GEARING or COVER
    required_cover: float               # the lowest one when the lender asks for a cover by period
    required_cover_highest: float
    cover_factor: float                 # 1.0 when the required cover limits the loan
    loan_keur: float
    capacity_at_required_cover_keur: float
    capacity_difference_keur: float
    runs: int
    method_id: str = FULL_TERM_METHOD_ID

    @property
    def cover_used(self) -> float:
        return self.required_cover * self.cover_factor

    def as_dict(self) -> dict[str, Any]:
        return dc.asdict(self) | {"cover_used": self.cover_used, "cover_used_highest": self.required_cover_highest * self.cover_factor}


def requests_full_term(project_inputs: Any) -> bool:
    fin = project_inputs.financing
    return (fin.debt_sizing_mode is DebtSizingMode.GEARING_CAP
            and fin.gearing_cap_repayment_method is GearingCapRepaymentMethod.SAME_COVER_FULL_TERM)


def _with_factor(project_inputs: Any, factor: float) -> Any:
    fin = project_inputs.financing
    schedule = fin.senior_sculpting_config
    return dc.replace(project_inputs, financing=dc.replace(
        fin, debt_sizing_mode=DebtSizingMode.FLAT_DSCR_SCULPTED, gearing_basis_mode=GearingBasisMode.TOTAL_PROJECT_USES,
        gearing_cap_repayment_method=GearingCapRepaymentMethod.LEVEL_PRINCIPAL, target_dscr=fin.target_dscr * factor,
        senior_sculpting_config=dc.replace(schedule, target_dscr_schedule=tuple(t * factor for t in schedule.target_dscr_schedule))))


def _capacities(result: Any) -> tuple[float, float]:
    """(what the cash can carry at the cover used, what the gearing limit allows) of the finished run."""
    diagnostics = result.financing_result.project_model_result.senior_debt.diagnostics
    return float(diagnostics["dscr_debt_capacity_keur"]), float(diagnostics["gearing_debt_capacity_keur"])


def _peak_at_full_term(result: Any, applied: Any) -> float:
    """The largest payment after the first when every payment takes the whole budget of the cover used."""
    fin, model = applied.financing, result.financing_result.project_model_result
    config, periods = fin.senior_sculpting_config, model.senior_debt.period_indices
    cash = dict(zip(model.debt_sizing.period_indices, model.debt_sizing.bank_cfads_keur))
    covers = config.target_dscr_schedule or (fin.target_dscr,) * len(periods)
    parts = config.debt_service_availability_schedule or (1.0,) * len(periods)
    return max([max(0.0, cash[i]) / cover * part for i, cover, part in zip(periods, covers, parts)][1:], default=0.0)


def _slope(before: tuple[float, float] | None, now: tuple[float, float], through_zero: float) -> float:
    """How fast the distance to the limit moves with 1 / factor: measured from the last two runs of the search, or a line through zero.

    Two runs too near to each other say nothing: their difference is the rounding of the loan calculation.
    """
    if before is None or abs(now[1] - before[1]) < _MEASURABLE_KEUR or now[0] == before[0]:
        return through_zero
    measured = (now[1] - before[1]) / (now[0] - before[0])
    return measured if through_zero / 2.0 < measured < through_zero * 2.0 else through_zero


def _with_limits(result: Any, at_required: float) -> Any:
    """The finished run with the limits that decided the loan. At the raised cover both limits meet by construction, which says nothing."""
    fin = result.financing_result
    model = fin.project_model_result
    senior = model.senior_debt
    senior = dc.replace(senior, binding_constraint="GEARING", diagnostics=dict(senior.diagnostics) | {
        "binding_constraint": "GEARING", "dscr_debt_capacity_keur": at_required})
    return dc.replace(result, financing_result=dc.replace(
        fin, binding_senior_constraint="GEARING", dscr_debt_capacity_keur=at_required,
        project_model_result=dc.replace(model, senior_debt=senior)))


def _require_whole_term(result: Any) -> None:
    senior = result.financing_result.project_model_result.senior_debt
    if senior.senior_principal_keur[-1] <= PRINCIPAL_TOLERANCE_KEUR:
        raise FullTermRepaymentError(
            "FULL_TERM_COVER_NOT_POSSIBLE", "in some periods the cash at this cover pays interest only, so one cover cannot reach the last date")


def run_full_term(
    project_inputs: Any, run: Callable[[Any], Any], policy: GenericFinancingPolicy = DEFAULT_GENERIC_FINANCING_POLICY,
) -> tuple[Any, Any, FinancingPolicyEvidence, FullTermRepayment]:
    """Returns (result, applied inputs, financing-policy evidence, what this method did). ``run`` is one run of the engine.

    What the cash can carry falls as the cover rises; the cover is the one at which it equals the gearing limit. The reserve is a project
    use, so it moves the limit, and it is often set by the last payment, so it moves with the cover. Both are therefore found together.
    """
    from finco_core.inputs.junior_debt import JuniorProjectInputs
    from finco_core.inputs.multisenior import MultiSeniorProjectInputs
    if isinstance(project_inputs, (MultiSeniorProjectInputs, JuniorProjectInputs)):
        raise FullTermRepaymentError("FULL_TERM_FIXED_LOANS", "loans with their own amounts are not worked out again")
    if policy.shl_maturity_authority != SHL_MATURITY_POLICY_CANONICAL:
        raise FullTermRepaymentError("FULL_TERM_POLICY_NOT_SUPPORTED", "another rule for the end of the shareholder loan is requested")
    asked = project_inputs.financing.senior_sculpting_config.target_dscr_schedule or (project_inputs.financing.target_dscr,)
    required = min(asked), max(asked)
    start = _with_factor(project_inputs, 1.0)
    result, applied, evidence = run_with_generic_financing_policy(start, run, policy)
    capacity, cap = _capacities(result)
    at_required, runs = capacity, 1
    if capacity <= cap:
        loan = result.financing_result.project_model_result.senior_debt.debt_size_keur
        return result, applied, evidence, FullTermRepayment("COVER", *required, 1.0, loan, at_required, capacity - cap, runs)
    if cap <= 0.0:
        raise FullTermRepaymentError("FULL_TERM_NO_LOAN", "the gearing limit leaves no loan to repay")

    # x = 1 / factor: in it, what the cash can carry is nearly a straight line through zero.
    reserve_months = int(project_inputs.financing.dsra_months) * _PERIODS_PER_YEAR / 12.0 if evidence.cash_dsra_applied else 0.0
    share = project_inputs.financing.gearing_ratio
    shortening = 0.0
    funding = evidence.initial_dsra_funding_keur * cap / capacity
    x_next = cap / capacity / (_FIRST_STEP if evidence.cash_dsra_applied else _FIRST_STEP_ALONE)
    if x_next >= 1.0:                  # never try a cover below the required one
        x_next = (1.0 + cap / capacity) / 2.0
    aim = _AIM_KEUR
    before = None
    at_limit_reserve = False
    while runs < MAX_RUNS:
        inputs = _with_factor(project_inputs, 1.0 / x_next)
        applied, construction_on, dsra_on = apply_generic_financing_policy(inputs, policy, initial_dsra_keur=funding)
        result = run(applied)
        runs += 1
        capacity, cap = _capacities(result)
        needed = _peak_forward_debt_service_keur(result) * reserve_months if dsra_on else funding
        x, gap = x_next, capacity - cap
        if at_limit_reserve and x == 1.0 and gap <= 0.0:
            # The required cover itself, with the reserve of a payment that the limit does not shorten: here the cover limits the loan.
            if abs(needed - funding) <= policy.dsra_tolerance_keur:
                loan = result.financing_result.project_model_result.senior_debt.debt_size_keur
                evidence = FinancingPolicyEvidence(POLICY_AUTHORITY, construction_on, dsra_on, funding, runs, abs(needed - funding))
                return result, applied, evidence, FullTermRepayment("COVER", *required, 1.0, loan, capacity, gap, runs)
            funding = needed
            continue
        if 0.0 <= gap <= CAPACITY_TOLERANCE_KEUR and abs(needed - funding) <= policy.dsra_tolerance_keur:
            if result.financing_result.project_model_result.senior_debt.senior_debt_closing_keur[-1] == 0.0:
                _require_whole_term(result)
                loan = result.financing_result.project_model_result.senior_debt.debt_size_keur
                evidence = FinancingPolicyEvidence(POLICY_AUTHORITY, construction_on, dsra_on, funding if dsra_on else 0.0,
                                                   runs if dsra_on else 0, abs(needed - funding))
                return _with_limits(result, at_required), applied, evidence, FullTermRepayment(
                    "GEARING", *required, 1.0 / x, loan, at_required, gap, runs)
            # Too near to the limit: the last payment does not clear the loan exactly. Look a little further from it.
            aim = min(aim + _AIM_KEUR / 2.0, CAPACITY_TOLERANCE_KEUR * 0.9)
        slope = capacity / x
        step = (gap - aim) / slope
        if dsra_on:
            # A payment is cash / cover: the reserve for the next cover follows from the largest payment at this one. While the limit still
            # shortens the last payment, that payment is read as it will be at the cover sought.
            full = _peak_at_full_term(result, applied) * reserve_months * (1.0 - step / x)
            if gap > 0.0:              # by how much the small distance kept from the limit shortens the last payment
                shortening = max(0.0, _peak_at_full_term(result, applied) * reserve_months - needed) / gap
            kept = max(aim, _KEEP_SIDE_RESERVE * gap) if gap > _KEEP_UNTIL_KEUR else aim
            full -= shortening * kept
            x_next = x - (gap - kept - share * (full - funding)) / slope
            funding = full
        else:
            # One condition only, so the last two runs show the way: about half the runs of a line through zero.
            slope, before = _slope(before, (x, gap), slope), (x, gap)
            x_next = x - (gap - max(aim, _KEEP_SIDE * abs(gap) if abs(gap) > 1.0 else 0.0)) / slope
        if x_next >= 1.0 and dsra_on and not at_limit_reserve:
            # The first run found the limit only because the limit shortened the last payment and with it the reserve. Try the required cover.
            at_limit_reserve, x_next = True, 1.0
            funding = _peak_at_full_term(result, applied) * reserve_months / x
        elif x_next >= 1.0:
            x_next = (1.0 + x) / 2.0
        if x_next <= 0.0:
            raise FullTermRepaymentError("FULL_TERM_COVER_NOT_FOUND", "no cover above the required one repays the loan on its last date")
    raise FullTermRepaymentError("FULL_TERM_COVER_NOT_FOUND", f"no cover was found in {MAX_RUNS} calculations")


__all__ = ["CAPACITY_TOLERANCE_KEUR", "FULL_TERM_METHOD_ID", "FullTermRepayment", "FullTermRepaymentError", "requests_full_term", "run_full_term"]
