"""N-01: what happened to the senior loan in each analysis case, read from that case's own completed run.

Sensitivity, matrix and Goal Seek run the model again for every case, so the loan amount and the repayment plan can differ between
cases. This module only READS that: the amount and the last repayment date come from the case's run (never CAPEX x gearing, never the
base case), and nothing here changes how a case is calculated.
"""
from __future__ import annotations

import logging
from datetime import date
from typing import Any, Iterable, Mapping, Optional

DEBT, NO_DEBT, MISSING = "DEBT", "NO_DEBT", "MISSING"
RECALCULATED, ENTERED, NONE, MIXED, PARTLY, UNKNOWN = "RECALCULATED", "ENTERED", "NO_DEBT", "MIXED", "PARTLY", "UNKNOWN"

BASIS_TEXT: dict[str, tuple[str, str]] = {
    RECALCULATED: ("Loan recalculated in every case",
                   "The model works out the loan again in every case: its amount and its repayment plan. "
                   "This is not a stress test of an agreed loan with a fixed amount and fixed repayments."),
    ENTERED: ("Loan amounts as entered",
              "The loan amounts and principal repayments are entered in Funding and stay the same in every case. They are not resized."),
    NONE: ("No senior loan", "The completed cases have no senior loan, so there is no loan amount, repayment date or DSCR to report."),
    MIXED: ("Loan treatment differs between cases", "The cases do not all treat the loan the same way. Check the loan in each case."),
    PARTLY: ("Loan treatment not available for every case", "Some completed cases do not say how the loan was calculated. Check the loan in each case."),
    UNKNOWN: ("Loan treatment not available", "No completed case says how the loan was calculated."),
}
_RESIZED_MODES = frozenset({"flat_dscr_sculpted", "gearing_cap"})
_TOLERANCE_KEUR = 1e-4
_BALANCE_TOLERANCE_KEUR = 0.01
_REPAID = frozenset({"EXTINGUISHED_BEFORE_CONTRACTUAL_MATURITY", "EXTINGUISHED_AT_CONTRACTUAL_MATURITY"})
_log = logging.getLogger(__name__)


def _number(value: Any) -> Optional[float]:
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        return None
    number = float(value)
    return number if number == number and abs(number) != float("inf") else None


def _iso_day(value: Any) -> Optional[date]:
    try:
        return date.fromisoformat(value) if isinstance(value, str) else None
    except ValueError:
        return None


def _last_principal_date(result: Mapping[str, Any]) -> Optional[str]:
    """End date of the last period in which the run's own debt schedule repays senior principal."""
    rows = (result.get("debt_schedule") or {}).get("periods") or []
    dates = [str(r["date"]) for r in rows if (_number(r.get("senior_principal_keur")) or 0.0) > _TOLERANCE_KEUR and _iso_day(r.get("date"))]
    return max(dates, default=None)


def _period_dates(result: Mapping[str, Any]) -> dict[Any, Optional[date]]:
    """Date of each model period; ``None`` when it is missing, not a date, or recorded twice with different dates."""
    dates: dict[Any, Optional[date]] = {}
    for row in (result.get("debt_schedule") or {}).get("periods") or []:
        period, day = row.get("period"), _iso_day(row.get("date"))
        dates[period] = day if period not in dates or dates[period] == day else None
    return dates


def _loan_repaid(loan: Mapping[str, Any], dates: Mapping[Any, Optional[date]]) -> tuple[Optional[bool], Optional[date]]:
    """(repaid, last known principal date) of one entered loan. Repaid needs a complete schedule that agrees with itself."""
    periods, principal, closing = (list(loan.get(k) or []) for k in ("period_indices", "principal_keur", "closing_keur"))
    amounts, balances = [_number(a) for a in principal], [_number(b) for b in closing]
    days = [dates.get(p) for p, amount in zip(periods, amounts) if (amount or 0.0) > _TOLERANCE_KEUR]
    last = max((d for d in days if d is not None), default=None)
    aligned = bool(periods) and len(periods) == len(amounts) == len(balances)
    if aligned and balances[-1] is not None and balances[-1] > _TOLERANCE_KEUR:
        return False, last
    commitment = _number(loan.get("commitment_keur"))
    if not aligned or commitment is None or None in amounts or None in balances or not days or None in days:
        return None, last
    in_order = (all(type(p) is int for p in periods) and all(a < b for a, b in zip(periods, periods[1:]))
                and all(a < b for a, b in zip(days, days[1:])))
    # each balance is the one before it less the principal, down to zero, and the principal adds up to the loan
    adds_up = all(abs(before - paid - after) <= _BALANCE_TOLERANCE_KEUR
                  for before, paid, after in zip(balances, amounts[1:], balances[1:]))
    possible = all(a >= -_TOLERANCE_KEUR for a in amounts) and all(b >= -_TOLERANCE_KEUR for b in balances)
    whole = abs(sum(amounts) - commitment) <= _BALANCE_TOLERANCE_KEUR
    return True if in_order and adds_up and possible and whole else None, last


def _entered_loans_repaid(result: Mapping[str, Any], total_keur: float) -> tuple[Optional[bool], Optional[str]]:
    """(repaid, last principal date) of the entered loans, from each loan's own schedule.

    A last payment is not proof that a loan is repaid. ``None`` when a date, a payment or a balance is missing or does not agree with
    the others, or when the schedules do not cover the whole loan amount.
    """
    dates = _period_dates(result)
    loans = (result.get("financing_evidence") or {}).get("facility_schedules") or []
    read = [_loan_repaid(loan, dates) for loan in loans]
    repaid = [r for r, _ in read]
    last = max((d for _, d in read if d is not None), default=None)
    day = last.isoformat() if last is not None else _last_principal_date(result)
    if False in repaid:
        return False, day
    covered = sum(_number(loan.get("commitment_keur")) or 0.0 for loan in loans)
    return True if repaid and None not in repaid and abs(covered - total_keur) <= _BALANCE_TOLERANCE_KEUR else None, day


def case_debt(result: Mapping[str, Any]) -> dict[str, Any]:
    """The senior loan of ONE completed run. ``MISSING`` when the run does not record it; never a zero in its place."""
    evidence = (result.get("financing_evidence") or {}).get("senior_debt_evidence") or {}
    kpis = result.get("kpis") or {}
    status, amount = evidence.get("status"), _number(kpis.get("senior_debt_keur"))
    out: dict[str, Any] = {"status": MISSING, "basis": UNKNOWN, "loan_keur": None, "last_repayment_date": None, "last_principal_date": None,
                           "fully_repaid": None}
    if status == "NOT_APPLICABLE_NO_SENIOR":
        return dict(out, status=NO_DEBT, basis=NONE)
    if status == "RECORDED":
        sizing, repayment = evidence.get("sizing") or {}, evidence.get("repayment") or {}
        amount = _number(sizing.get("debt_size_keur"))
        if amount is None:
            return out
        payoff, day = repayment.get("payoff_status"), repayment.get("actual_payoff_date")
        repaid = False if payoff == "NOT_EXTINGUISHED_AT_CONTRACTUAL_MATURITY" else True if payoff in _REPAID and _iso_day(day) else None
        return dict(out, status=DEBT, basis=RECALCULATED if sizing.get("debt_sizing_mode") in _RESIZED_MODES else UNKNOWN, loan_keur=amount,
                    last_repayment_date=day if repaid else None, last_principal_date=_last_principal_date(result), fully_repaid=repaid)
    if status == "UNSUPPORTED_FACILITY_STRUCTURE" and str(evidence.get("reason") or "").startswith("F3_TWO_SENIOR") and amount is not None:
        # Two senior loans: commitments and repayment terms are inputs of the run; there is no sizing step.
        repaid, day = _entered_loans_repaid(result, amount)
        return dict(out, status=DEBT, basis=ENTERED, loan_keur=amount, last_repayment_date=day if repaid else None, last_principal_date=day,
                    fully_repaid=repaid)
    return out


def with_debt(output: dict[str, Any], result: Mapping[str, Any]) -> dict[str, Any]:
    """Adds the loan to a worker output; a run that does not record one adds nothing (``debt_view`` then says "Not available")."""
    try:
        debt = case_debt(result)
    except Exception:  # noqa: BLE001 - a display value never turns a completed case into a failed one
        _log.exception("The loan of a completed case could not be read")
        return output
    return output if debt["status"] == MISSING else {**output, "debt": debt}


def loan_of_clean_run(clean_run: Any) -> dict[str, Any]:
    """The same reading for a run that is still in memory (the commercial comparison runs the model without the run wrapper)."""
    if clean_run is None:
        return {}
    try:
        from app.run_integrity.senior_debt_evidence import build_from_clean_run
        return with_debt({}, {"financing_evidence": {"senior_debt_evidence": build_from_clean_run(clean_run)}})
    except Exception:  # noqa: BLE001 - see with_debt
        _log.exception("The loan of a completed case could not be read")
        return {}


def _date_text(value: Any) -> Optional[str]:
    try:
        day = date.fromisoformat(str(value))
    except ValueError:
        return None
    return f"{day.day} {day:%b %Y}"


def _last_text(debt: Mapping[str, Any]) -> str:
    if debt["fully_repaid"]:
        return _date_text(debt["last_repayment_date"]) or "Not available"
    head = "Not fully repaid" if debt["fully_repaid"] is False else "Repayment not confirmed"
    day = _date_text(debt.get("last_principal_date"))
    return f"{head} (last payment {day})" if day else "Not fully repaid" if debt["fully_repaid"] is False else "Not available"


def debt_view(output: Optional[Mapping[str, Any]]) -> dict[str, Any]:
    """Display of one worker output, with how its own run treated the loan."""
    if output is None:
        key, label, text = "NO_CASE", "—", "No case was calculated."
    elif "error" in output:
        key, label, text = "FAILED", "Failed", "The model did not complete this case."
    else:
        key = (output.get("debt") or {}).get("basis", UNKNOWN)
        label, text = BASIS_TEXT[key] if key != UNKNOWN else (BASIS_TEXT[key][0], "This case does not say how the loan was calculated.")
    return {**_loan_view(output), "treatment": key, "treatment_label": label, "treatment_text": text}


def _loan_view(output: Optional[Mapping[str, Any]]) -> dict[str, Any]:
    """A failed case, a case without a loan and a value that was not recorded stay different."""
    if output is None:
        return {"status": "NO_CASE", "loan": "—", "last_repayment": "—", "loan_keur": None, "last_repayment_date": None}
    if "error" in output:
        return {"status": "FAILED", "loan": "Failed", "last_repayment": "Failed", "loan_keur": None, "last_repayment_date": None}
    debt = output.get("debt") or {"status": MISSING}
    if debt["status"] == NO_DEBT:
        return {"status": NO_DEBT, "loan": "No loan", "last_repayment": "No loan", "loan_keur": None, "last_repayment_date": None}
    if debt["status"] != DEBT:
        return {"status": MISSING, "loan": "Not available", "last_repayment": "Not available", "loan_keur": None, "last_repayment_date": None}
    return {"status": DEBT, "loan": f"{debt['loan_keur']:,.0f} kEUR", "last_repayment": _last_text(debt), "loan_keur": debt["loan_keur"],
            "last_repayment_date": debt["last_repayment_date"]}


NOBODY_PAYS = ("In this project nobody pays the rest, so a run stops when money is missing. "
               "These cases do not stop: they are calculated as if share capital paid whatever is missing.")
OWNERS_LIMIT = ("In this project the owners pay up to a stated amount, so a run stops when it needs more. "
                "These cases do not stop: they are calculated as if the owners paid whatever is missing.")


def basis_of(outputs: Iterable[Optional[Mapping[str, Any]]], *, nobody_pays: bool = False) -> dict[str, str]:
    """How the loan was treated, said by the completed cases themselves (not by the inputs)."""
    seen = {(o.get("debt") or {}).get("basis", UNKNOWN) for o in outputs if o is not None and "error" not in o}
    known = seen - {UNKNOWN}
    key = UNKNOWN if not known else MIXED if len(known) > 1 else PARTLY if UNKNOWN in seen else known.pop()
    return {"key": key, "label": BASIS_TEXT[key][0], "text": f"{BASIS_TEXT[key][1]} {OWNERS_LIMIT if key == NONE else NOBODY_PAYS}" if nobody_pays else BASIS_TEXT[key][1]}
