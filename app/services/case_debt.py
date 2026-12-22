"""N-01: what happened to the senior loan in each analysis case, read from that case's own completed run.

Sensitivity, matrix and Goal Seek run the model again for every case, so the loan amount and the repayment plan can differ between
cases. This module only READS that: the amount and the last repayment date come from the case's run (never CAPEX x gearing, never the
base case), and nothing here changes how a case is calculated.
"""
from __future__ import annotations

from datetime import date
from typing import Any, Iterable, Mapping, Optional

DEBT, NO_DEBT, MISSING = "DEBT", "NO_DEBT", "MISSING"
RECALCULATED, ENTERED, NONE, MIXED, UNKNOWN = "RECALCULATED", "ENTERED", "NO_DEBT", "MIXED", "UNKNOWN"

BASIS_TEXT: dict[str, tuple[str, str]] = {
    RECALCULATED: ("Loan recalculated in every case",
                   "The model works out the loan again in every case: its amount and its repayment plan. "
                   "This is not a stress test of an agreed loan with a fixed amount and fixed repayments."),
    ENTERED: ("Loan amounts as entered",
              "The loan amounts and principal repayments are entered in Funding and stay the same in every case. They are not resized."),
    NONE: ("No senior loan", "This project has no senior loan, so there is no loan amount, repayment date or DSCR to report."),
    MIXED: ("Loan treatment differs between cases", "The cases do not all treat the loan the same way. Check the loan in each case."),
    UNKNOWN: ("Loan treatment not available", "No completed case says how the loan was calculated."),
}
_RESIZED_MODES = frozenset({"flat_dscr_sculpted", "gearing_cap"})
_TOLERANCE_KEUR = 1e-4


def _number(value: Any) -> Optional[float]:
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        return None
    number = float(value)
    return number if number == number and abs(number) != float("inf") else None


def _last_principal_date(result: Mapping[str, Any]) -> Optional[str]:
    """End date of the last period in which the run's own debt schedule repays senior principal."""
    rows = (result.get("debt_schedule") or {}).get("periods") or []
    dates = [str(r["date"]) for r in rows if (_number(r.get("senior_principal_keur")) or 0.0) > _TOLERANCE_KEUR and r.get("date")]
    return max(dates, default=None)


def case_debt(result: Mapping[str, Any]) -> dict[str, Any]:
    """The senior loan of ONE completed run. ``MISSING`` when the run does not record it; never a zero in its place."""
    evidence = (result.get("financing_evidence") or {}).get("senior_debt_evidence") or {}
    kpis = result.get("kpis") or {}
    status, amount = evidence.get("status"), _number(kpis.get("senior_debt_keur"))
    out: dict[str, Any] = {"status": MISSING, "basis": UNKNOWN, "loan_keur": None, "last_repayment_date": None, "fully_repaid": None}
    if status == "NOT_APPLICABLE_NO_SENIOR":
        return dict(out, status=NO_DEBT, basis=NONE)
    if status == "RECORDED":
        sizing, repayment = evidence.get("sizing") or {}, evidence.get("repayment") or {}
        amount = _number(sizing.get("debt_size_keur"))
        if amount is None:
            return out
        repaid = repayment.get("payoff_status") != "NOT_EXTINGUISHED_AT_CONTRACTUAL_MATURITY" and bool(repayment.get("actual_payoff_date"))
        return dict(out, status=DEBT, basis=RECALCULATED if sizing.get("debt_sizing_mode") in _RESIZED_MODES else UNKNOWN, loan_keur=amount,
                    last_repayment_date=repayment.get("actual_payoff_date") if repaid else None, fully_repaid=repaid)
    if status == "UNSUPPORTED_FACILITY_STRUCTURE" and str(evidence.get("reason") or "").startswith("F3_TWO_SENIOR") and amount is not None:
        # Two senior loans: commitments and repayment terms are inputs of the run; there is no sizing step.
        last = _last_principal_date(result)
        return dict(out, status=DEBT, basis=ENTERED, loan_keur=amount, last_repayment_date=last, fully_repaid=None if last is None else True)
    return out


def with_debt(output: dict[str, Any], result: Mapping[str, Any]) -> dict[str, Any]:
    """Adds the loan to a worker output; a run that does not record one adds nothing (``debt_view`` then says "Not available")."""
    debt = case_debt(result)
    return output if debt["status"] == MISSING else {**output, "debt": debt}


def _date_text(value: Any) -> Optional[str]:
    try:
        day = date.fromisoformat(str(value))
    except ValueError:
        return None
    return f"{day.day} {day:%b %Y}"


def debt_view(output: Optional[Mapping[str, Any]]) -> dict[str, Any]:
    """Display of one worker output: a failed case, a case without a loan and a value that was not recorded stay different."""
    if output is None:
        return {"status": "NO_CASE", "loan": "—", "last_repayment": "—", "loan_keur": None, "last_repayment_date": None}
    if "error" in output:
        return {"status": "FAILED", "loan": "Failed", "last_repayment": "Failed", "loan_keur": None, "last_repayment_date": None}
    debt = output.get("debt") or {"status": MISSING}
    if debt["status"] == NO_DEBT:
        return {"status": NO_DEBT, "loan": "No loan", "last_repayment": "No loan", "loan_keur": None, "last_repayment_date": None}
    if debt["status"] != DEBT:
        return {"status": MISSING, "loan": "Not available", "last_repayment": "Not available", "loan_keur": None, "last_repayment_date": None}
    last = _date_text(debt["last_repayment_date"]) or ("Not fully repaid" if debt["fully_repaid"] is False else "Not available")
    return {"status": DEBT, "loan": f"{debt['loan_keur']:,.0f} kEUR", "last_repayment": last, "loan_keur": debt["loan_keur"],
            "last_repayment_date": debt["last_repayment_date"]}


def basis_of(outputs: Iterable[Optional[Mapping[str, Any]]]) -> dict[str, str]:
    """How the loan was treated, said by the completed cases themselves (not by the inputs)."""
    seen = {(o.get("debt") or {}).get("basis", UNKNOWN) for o in outputs if o is not None and "error" not in o}
    known = seen - {UNKNOWN}
    key = UNKNOWN if not known else known.pop() if len(seen) == 1 else MIXED
    return {"key": key, "label": BASIS_TEXT[key][0], "text": BASIS_TEXT[key][1]}
