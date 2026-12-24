"""One completed Run, the same loan, different revenue or operating cost (``AGREED_LOAN_STRESS_V1``).

Taken from the completed Run and never changed here: loan schedules, reserve targets and opening reserve, shareholder-loan terms and
draws, owners' contributions, investment cost, depreciation and tax rules. Calculated again: revenue, operating cost, tax, CFADS, the
order of payments, the shareholder loan and the owners' cash. Loan interest is deducted from tax as contracted, also when paid late.
"""
from __future__ import annotations

import dataclasses
from dataclasses import dataclass
from datetime import date

from financial_engine.agreed_loan.contracts import (
    AGREED_LOAN_METHOD_ID,
    AgreedFacility,
    AgreedLoanError,
    AgreedLoanPeriod,
    AgreedLoanPolicy,
    CashPeriod,
    LoanOutcome,
)
from financial_engine.agreed_loan.owner_loan import owner_loan_of_run, repay_late_balance
from financial_engine.agreed_loan.waterfall import outcome_of, pay_agreed_loan

ZERO_CHANGE_TOLERANCE_KEUR = 1e-6
_OPERATING_FIELDS = frozenset({"revenue_keur", "opex_keur", "ebitda_keur", "ebit_keur"})
_CLOSED = 1e-6


@dataclass(frozen=True)
class OwnerPeriod:
    """What the owners put in or receive in one period."""

    period_index: int
    cash_date: date
    is_construction: bool
    equity_paid_in_keur: float
    loan_paid_in_keur: float
    loan_interest_received_keur: float
    loan_principal_received_keur: float
    loan_closing_keur: float
    distribution_keur: float


@dataclass(frozen=True)
class AgreedLoanCase:
    """Result of one case. ``is_complete`` is False whenever anything stays unpaid: returns are then those of a failed case."""

    method_id: str
    facilities: tuple[AgreedFacility, ...]
    payout_limit_dscr: float | None
    default_interest_rate: float
    operating: tuple[tuple[int, date, float, float, float], ...]      # period, end, revenue, operating cost, tax paid
    rows: tuple[AgreedLoanPeriod, ...]
    owners: tuple[OwnerPeriod, ...]
    outcome: LoanOutcome
    min_dscr: float | None
    min_dscr_date: date | None
    average_dscr: float | None
    first_unpaid_date: date | None
    highest_overdue_keur: float
    overdue_at_last_due_date_keur: float
    overdue_at_end_keur: float
    operating_shortfall_at_end_keur: float
    reserve_used_keur: float
    tax_after_last_period_keur: float
    owner_loan_late_keur: float                # what the shareholder loan still owed on its own last date
    owner_loan_unpaid_at_end_keur: float
    last_contracted_due_date: date | None
    settled_date: date | None                  # when nothing was owed any more, after the first late payment
    problems: tuple[str, ...]                  # what stayed unpaid or was paid late: BANK_LOAN, OPERATION, TAX, OWNER_LOAN
    project_irr: float | None
    equity_irr: float | None
    sponsor_irr: float | None

    @property
    def is_complete(self) -> bool:
        return not self.problems


def _refuse(code: str, detail: str) -> None:
    raise AgreedLoanError(code, detail)


def _require_scope(run, base_inputs) -> None:
    from finco_core.inputs import DebtServiceReserveSupportMode
    from finco_core.inputs._models import PeriodFrequency
    from financial_engine.financing.junior_debt import JuniorFinancingResult
    from financial_engine.shl.maturity_authority import current_attempt

    technical, financing = base_inputs.technical, base_inputs.financing
    if getattr(technical, "bess_enabled", False) or getattr(technical, "bess_native_config_json", ""):
        _refuse("AGREED_LOAN_STORAGE_NOT_SUPPORTED", "the analysis covers wind and solar only")
    if base_inputs.info.period_frequency is not PeriodFrequency.SEMESTRIAL:
        _refuse("AGREED_LOAN_CALENDAR_NOT_SUPPORTED", "the analysis covers half-year periods only")
    accounting = getattr(base_inputs, "distribution_accounting_policy", None)
    if accounting is not None and getattr(accounting, "enabled", False):
        _refuse("AGREED_LOAN_DIVIDEND_LIMIT_NOT_SUPPORTED", "the Run limits dividends by accounting profit")
    if getattr(base_inputs, "cash_reserve_interest_policy", None) is not None:
        _refuse("AGREED_LOAN_CASH_INTEREST_NOT_SUPPORTED", "the Run earns interest on cash")
    if getattr(run, "terminal_cash", None) is not None:
        _refuse("AGREED_LOAN_KEPT_CASH_NOT_SUPPORTED", "the Run keeps cash for coming payments")
    if base_inputs.payment_days is not None:
        _refuse("AGREED_LOAN_PAYMENT_DAYS_NOT_SUPPORTED", "the Run collects revenue and pays cost some days later")
    if base_inputs.tax_rules is not None:
        _refuse("AGREED_LOAN_TAX_RULES_NOT_SUPPORTED", "the Run follows tax rules by year")
    if current_attempt() is not None:
        _refuse("AGREED_LOAN_MATURITY_CANDIDATE_NOT_SUPPORTED", "the closed final-state maturity candidate is active")
    if isinstance(run.financing_result, JuniorFinancingResult):
        _refuse("AGREED_LOAN_JUNIOR_NOT_SUPPORTED", "Runs with a junior loan are not covered yet")
    if financing.dsra_support_mode == DebtServiceReserveSupportMode.DSRF:
        _refuse("AGREED_LOAN_RESERVE_FACILITY_NOT_SUPPORTED", "the Run uses a reserve facility instead of a cash reserve")


def facilities_of_run(run) -> tuple[AgreedFacility, ...]:
    """The contracted schedules of a completed Run, loan by loan. Empty when the Run has no loan."""
    from financial_engine.financing.multisenior import MultiSeniorFinancingResult

    financing = run.financing_result
    if isinstance(financing, MultiSeniorFinancingResult):
        operating = {p.period_index for p in financing.project_model_result.periods if p.is_operation}
        out = []
        for f in financing.facility_schedules:
            keep = [k for k, i in enumerate(f.period_indices) if i in operating]
            out.append(AgreedFacility(f.instrument_id, f.commitment_keur, tuple(f.period_indices[k] for k in keep),
                                      tuple(f.interest_keur[k] for k in keep), tuple(f.principal_keur[k] for k in keep)))
        return tuple(out)
    senior = financing.project_model_result.senior_debt
    if senior is None or senior.debt_size_keur <= 0.0:
        return ()
    if abs(senior.senior_debt_closing_keur[-1]) > ZERO_CHANGE_TOLERANCE_KEUR:
        _refuse("AGREED_LOAN_SCHEDULE_INCOMPLETE", "the Run does not repay the loan by its last date, so the last payment is not known")
    # The solver leaves a balance far below a cent; it belongs to the last principal, so that the schedule adds up to the loan.
    return (AgreedFacility("SENIOR", sum(senior.senior_principal_keur), tuple(senior.period_indices),
                           tuple(senior.senior_interest_keur), tuple(senior.senior_principal_keur)),)


def _changed_periods(base_model, base_inputs, changed_inputs):
    """The Run's periods with only revenue and operating cost taken from the changed inputs."""
    from financial_engine.adapters.project_inputs import from_project_inputs
    from financial_engine.orchestrator import run_operating_model

    before = run_operating_model(from_project_inputs(base_inputs)).periods
    after = run_operating_model(from_project_inputs(changed_inputs)).periods if changed_inputs is not base_inputs else before
    if not len(before) == len(after) == len(base_model.periods):
        _refuse("AGREED_LOAN_PERIODS_CHANGED", "the change moves the project's periods")
    out = []
    for run_row, old, new in zip(base_model.periods, before, after):
        for name in ("revenue_keur", "opex_keur", "ebitda_keur"):
            if getattr(run_row, name) != getattr(old, name):
                _refuse("AGREED_LOAN_RUN_NOT_REPRODUCED", f"period {run_row.period_index}: {name} differs from the Run")
        for f in dataclasses.fields(old):
            if f.name not in _OPERATING_FIELDS and getattr(old, f.name) != getattr(new, f.name):
                _refuse("AGREED_LOAN_CHANGE_NOT_SUPPORTED", f"the change also moves {f.name}; only price and operating cost may change")
        out.append(dataclasses.replace(run_row, revenue_keur=new.revenue_keur, opex_keur=new.opex_keur, ebitda_keur=new.ebitda_keur,
                                       ebit_keur=run_row.ebit_keur + (new.ebit_keur - old.ebit_keur)))
    return tuple(out)


def _locked_inputs(base_inputs, changed_inputs):
    """The Run's own inputs with revenue and operating cost replaced. Any other difference is refused."""
    if changed_inputs is None:
        return base_inputs
    for f in dataclasses.fields(base_inputs):
        if f.name not in ("revenue", "opex") and getattr(base_inputs, f.name) != getattr(changed_inputs, f.name):
            _refuse("AGREED_LOAN_CHANGE_NOT_SUPPORTED", f"{f.name} also differs; only price and operating cost may change")
    return dataclasses.replace(base_inputs, revenue=changed_inputs.revenue, opex=changed_inputs.opex)


def run_agreed_loan_case(run, base_inputs, *, changed_inputs=None, policy: AgreedLoanPolicy | None = None) -> AgreedLoanCase:
    """Calculate one case on the loan of ``run`` (a completed shareholder-waterfall result made from ``base_inputs``).

    ``changed_inputs`` supplies revenue and operating cost; ``None`` is the case without a change, which must give the Run's own numbers.
    """
    policy = policy or AgreedLoanPolicy()
    if not isinstance(policy, AgreedLoanPolicy):
        raise TypeError("policy must be AgreedLoanPolicy")
    _require_scope(run, base_inputs)
    from financial_engine.adapters.tax_inputs import build_tax_contract_from_project_inputs
    from financial_engine.cfads import calculate_canonical_cfads
    from financial_engine.inputs import CapitalisationGateEquityInput
    from financial_engine.orchestrator import _build_dynamic_interest_limitation_state, _merge_financing_tax_input
    from financial_engine.project_returns.model import _project_return
    from financial_engine.shl.production import compute_shareholder_loan_schedules
    from financial_engine.sponsor_returns.model import compute_gated_sponsor_return_metrics
    from financial_engine.tax.engine import calculate_tax

    financing = run.financing_result
    model = financing.project_model_result
    inputs = _locked_inputs(base_inputs, changed_inputs)
    periods = _changed_periods(model, base_inputs, inputs)
    operating = [p for p in periods if p.is_operation]
    facilities = facilities_of_run(run)
    loan_interest: dict[int, float] = {}
    for f in facilities:
        for i, amount in zip(f.period_indices, f.interest_due_keur):
            loan_interest[i] = loan_interest.get(i, 0.0) + amount
    due_periods = [i for f in facilities for i, a, b in zip(f.period_indices, f.interest_due_keur, f.principal_due_keur) if a + b > 0.0]
    last_due = max(due_periods, default=None)

    reserve = {r.period_index: r for r in getattr(model.cash_dsra, "period_results", ()) if not r.is_construction}
    opening_reserve = reserve[operating[0].period_index].opening_balance_keur if reserve else 0.0
    targets = {i: r.required_balance_keur for i, r in reserve.items()}
    limit = base_inputs.financing.lockup_dscr
    limit = float(limit) if facilities and limit is not None and limit > 0.0 else None

    owner_loan = None
    if financing.derived_shl_cash_principal_keur > 0.0:
        owner_loan = owner_loan_of_run(base_inputs, model, financing, last_due)
        if owner_loan is None:
            _refuse("AGREED_LOAN_RUN_NOT_REPRODUCED", "the terms of the shareholder loan are missing")
        if any(w.actual_shl_closing_balance_keur > _CLOSED for w in run.waterfall_periods if w.period_index == owner_loan.maturity_period_index):
            _refuse("AGREED_LOAN_OWNER_LOAN_SHORT_IN_RUN", "the shareholder loan is not repaid by its date in the Run itself")

    tax_base = build_tax_contract_from_project_inputs(inputs, complete_financing_interest_will_be_injected=True)
    dynamic = getattr(tax_base.policy, "interest_limitation_policy", None)
    equity_in = (CapitalisationGateEquityInput(share_capital_keur=base_inputs.financing.share_capital_keur,
                                               legal_reserve_cap_fraction=base_inputs.tax.legal_reserve_cap)
                 if dynamic is not None and dynamic.enabled else None)

    def limitation(schedule, tax):
        return _build_dynamic_interest_limitation_state(
            periods=periods, tax_policy=tax_base.policy, equity_input=equity_in, senior_interest_by_period=loan_interest,
            shl_gross_interest_by_period={} if schedule is None else dict(zip(schedule.period_indices, schedule.shl_gross_interest_keur)),
            shl_closing_by_period={} if schedule is None else dict(zip(schedule.period_indices, schedule.shl_closing_keur)),
            tax_result=tax)

    schedule = model.shareholder_loan if owner_loan is not None else None
    state = limitation(schedule, None)
    most = owner_loan.maximum_iterations if owner_loan is not None else 50
    tolerance = min(owner_loan.convergence_tolerance_keur, ZERO_CHANGE_TOLERANCE_KEUR) if owner_loan is not None else ZERO_CHANGE_TOLERANCE_KEUR
    for _ in range(most):
        owner_interest = None if schedule is None else dict(zip(schedule.period_indices, schedule.shl_gross_interest_keur))
        tax = calculate_tax(periods, _merge_financing_tax_input(tax_base, loan_interest, owner_interest, state.limitation_by_period))
        cfads = {r.period_index: r for r in calculate_canonical_cfads(periods, tax.period_results)}
        rows = pay_agreed_loan(
            [CashPeriod(p.period_index, p.period_end, cfads[p.period_index].cfads_keur, targets.get(p.period_index, 0.0)) for p in operating],
            facilities, opening_reserve_keur=opening_reserve, payout_limit_dscr=limit)
        if owner_loan is None and equity_in is None:
            break
        to_owners = {r.period_index: r.available_to_owners_keur for r in rows}
        new_schedule = None if owner_loan is None else repay_late_balance(compute_shareholder_loan_schedules(
            periods, owner_loan, [to_owners.get(p.period_index, 0.0) for p in periods], diagnostics=None, enforce_maturity_residual=False),
            owner_loan, to_owners)
        new_state = limitation(new_schedule, tax)
        moved = 0.0 if new_schedule is None else max(
            max(abs(a - b) for a, b in zip(getattr(schedule, n), getattr(new_schedule, n)))
            for n in ("shl_gross_interest_keur", "shl_closing_keur"))
        same_limits = _same_limits(state, new_state)
        schedule, state = new_schedule, new_state
        if moved <= tolerance and same_limits:
            break
    else:
        _refuse("AGREED_LOAN_NOT_SETTLED", f"tax and the shareholder loan did not settle in {most} steps")

    # ── Owners ────────────────────────────────────────────────────────────────
    by_period = {} if schedule is None else {
        i: (gi, pr, cl) for i, gi, pr, cl in zip(schedule.period_indices, schedule.shl_cash_interest_keur, schedule.shl_principal_keur,
                                                 schedule.shl_closing_keur)}
    available = {r.period_index: r.available_to_owners_keur for r in rows}
    owners: list[OwnerPeriod] = []
    late_owner_loan = 0.0
    for w in run.waterfall_periods:
        if w.is_construction:
            owners.append(OwnerPeriod(
                w.period_index, w.cashflow_date, True,
                w.share_capital_contribution_keur + w.share_premium_contribution_keur + w.other_committed_equity_contribution_keur
                + w.additional_equity_contribution_keur, w.shl_cash_contribution_keur, 0.0, 0.0, 0.0, 0.0))
            continue
        interest, principal, closing = by_period.get(w.period_index, (0.0, 0.0, 0.0))
        rest = available[w.period_index] - interest - principal
        if rest < -_CLOSED:
            _refuse("AGREED_LOAN_CASH_NOT_CONSERVED", f"period {w.period_index}: the shareholder loan was paid more than was available")
        if owner_loan is not None and w.period_index == owner_loan.maturity_period_index and closing > _CLOSED:
            late_owner_loan = closing
        owners.append(OwnerPeriod(w.period_index, w.cashflow_date, False, 0.0, 0.0, interest, principal, closing, max(0.0, rest)))

    dates = [o.cash_date for o in owners]
    equity = [o.distribution_keur - o.equity_paid_in_keur for o in owners]
    sponsor = [e - o.loan_paid_in_keur + o.loan_interest_received_keur + o.loan_principal_received_keur for e, o in zip(equity, owners)]
    paid_equity = sum(o.equity_paid_in_keur for o in owners)
    metrics = compute_gated_sponsor_return_metrics(
        cashflow_dates=dates, pure_equity_cashflows=equity, total_sponsor_cashflows=sponsor, total_legal_equity_contributed_keur=paid_equity,
        total_sponsor_contributed_keur=paid_equity + sum(o.loan_paid_in_keur for o in owners))
    project = _project_return(inputs, dataclasses.replace(financing, project_model_result=dataclasses.replace(model, periods=periods)))

    covers = [(r.dscr, r.period_end) for r in rows if r.dscr is not None]
    lowest = min(covers, key=lambda c: c[0], default=(None, None))
    unpaid = [r for r in rows if r.overdue_closing_keur > 0.0]
    settled = None
    if unpaid and rows[-1].overdue_closing_keur == 0.0:
        settled = next(r.period_end for r in rows if r.period_index > unpaid[-1].period_index)
    at_last = next((r for r in rows if r.period_index == last_due), None)
    late_tax = float(tax.terminal_unpaid_tax_keur)
    outcome = outcome_of(rows)
    tax_paid = {r.period_index: r.cash_tax_keur for r in tax.period_results}
    return AgreedLoanCase(
        method_id=AGREED_LOAN_METHOD_ID, facilities=facilities, payout_limit_dscr=limit, default_interest_rate=policy.default_interest_rate,
        operating=tuple((p.period_index, p.period_end, p.revenue_keur, p.opex_keur, tax_paid[p.period_index]) for p in operating),
        rows=rows, owners=tuple(owners), outcome=outcome, min_dscr=lowest[0], min_dscr_date=lowest[1],
        average_dscr=sum(c for c, _ in covers) / len(covers) if covers else None,
        first_unpaid_date=next((r.period_end for r in rows if r.unpaid_this_period_keur > 0.0), None),
        highest_overdue_keur=max((r.overdue_closing_keur for r in rows), default=0.0),
        overdue_at_last_due_date_keur=at_last.overdue_closing_keur if at_last else 0.0, overdue_at_end_keur=rows[-1].overdue_closing_keur,
        operating_shortfall_at_end_keur=rows[-1].operating_shortfall_closing_keur,
        reserve_used_keur=sum(r.reserve_used_for_loan_keur for r in rows), tax_after_last_period_keur=late_tax,
        owner_loan_late_keur=late_owner_loan,
        owner_loan_unpaid_at_end_keur=owners[-1].loan_closing_keur if owners[-1].loan_closing_keur > _CLOSED else 0.0, last_contracted_due_date=at_last.period_end if at_last else None, settled_date=settled,
        problems=tuple(name for name, found in (
            ("BANK_LOAN", bool(unpaid)), ("OPERATION", any(r.operating_shortfall_closing_keur > 0.0 for r in rows)),
            ("TAX", abs(late_tax) > _CLOSED), ("OWNER_LOAN", late_owner_loan > 0.0)) if found),
        project_irr=project.project_xirr, equity_irr=metrics[0], sponsor_irr=metrics[4])


def _same_limits(left, right) -> bool:
    from financial_engine.orchestrator import _dynamic_interest_limitation_delta

    retained, ratio, gates = _dynamic_interest_limitation_delta(left, right)
    return retained <= ZERO_CHANGE_TOLERANCE_KEUR and ratio <= 1e-9 and gates == 0


def differences_from_run(case: AgreedLoanCase, run) -> dict[str, float]:
    """Largest difference per ledger between the case without a change and the Run itself (kEUR; IRR as a fraction)."""
    model = run.financing_result.project_model_result
    post, tax = model.post_senior_cash, model.tax_and_cfads
    cash = dict(zip(post.period_indices, post.base_cfads_keur))
    service = dict(zip(post.period_indices, post.senior_debt_service_keur))
    paid_tax = dict(zip(tax.period_indices, tax.corporate_tax_cash_keur))
    reserve = {r.period_index: r.closing_balance_keur for r in getattr(model.cash_dsra, "period_results", ())}
    waterfall = {w.period_index: w for w in run.waterfall_periods if not w.is_construction}
    owners = {o.period_index: o for o in case.owners if not o.is_construction}

    def most(pairs) -> float:
        return max((abs(a - b) for a, b in pairs), default=0.0)

    def rate(a, b) -> float:
        return 0.0 if a is None and b is None else float("inf") if a is None or b is None else abs(a - b)

    return {
        "cfads": most((r.cfads_keur, cash[r.period_index]) for r in case.rows),
        "tax": most((row[4], paid_tax[row[0]]) for row in case.operating),
        "loan_paid": most((r.paid_current_keur + r.paid_late_keur, service[r.period_index]) for r in case.rows),
        "reserve": most((r.reserve_closing_keur, reserve.get(r.period_index, 0.0)) for r in case.rows),
        "held_cash": most((r.held_closing_keur, waterfall[r.period_index].distribution_account_closing_keur) for r in case.rows),
        "owner_loan": most((owners[i].loan_closing_keur, w.actual_shl_closing_balance_keur) for i, w in waterfall.items()),
        "owner_loan_paid": most((owners[i].loan_interest_received_keur + owners[i].loan_principal_received_keur,
                                 w.shl_cash_interest_receipt_keur + w.actual_shl_principal_paid_keur) for i, w in waterfall.items()),
        "distributions": most((owners[i].distribution_keur, w.legal_equity_distribution_keur) for i, w in waterfall.items()),
        "equity_irr": rate(case.equity_irr, run.pure_equity_xirr),
        "sponsor_irr": rate(case.sponsor_irr, run.total_sponsor_xirr),
    }


def require_run_reproduced(case: AgreedLoanCase, run) -> dict[str, float]:
    """The method is used on a Run only when the case without a change gives that Run's own ledgers."""
    found = differences_from_run(case, run)
    worst = max(found, key=lambda k: found[k])
    if not found[worst] <= ZERO_CHANGE_TOLERANCE_KEUR:
        _refuse("AGREED_LOAN_RUN_NOT_REPRODUCED", f"without a change, {worst} differs from the Run by {found[worst]:.9f}")
    return found


__all__ = ["AgreedLoanCase", "OwnerPeriod", "ZERO_CHANGE_TOLERANCE_KEUR", "differences_from_run", "facilities_of_run",
           "require_run_reproduced", "run_agreed_loan_case"]
