"""Excel file of one agreed-loan analysis. It writes the figures it is given and calculates nothing."""
from __future__ import annotations

from collections.abc import Mapping
from io import BytesIO
from typing import Any

from openpyxl import Workbook
from openpyxl.styles import Alignment, Font, PatternFill
from openpyxl.utils import get_column_letter

from app.export.reporting_common import DATE_FORMAT, KEUR_FORMAT, parse_date

_COVER, _PCT = '0.000"x"', "0.00%"
_HEAD, _FAILED = PatternFill("solid", fgColor="E8EDF3"), PatternFill("solid", fgColor="FBE3E1")
OUTCOMES = {
    "NO_LOAN": "No loan", "PAID_ON_TIME": "Paid on time", "PAID_WITH_RESERVE": "Paid on time, reserve used",
    "LATE_THEN_SETTLED": "Paid late, settled by the last date", "SETTLED_AFTER_MATURITY": "Paid late, settled after the last date",
    "UNPAID": "Not fully paid",
}
PROBLEMS = {"BANK_LOAN": "bank loan paid late or not fully", "OPERATION": "operating shortfall", "TAX": "tax due after the last period",
            "OWNER_LOAN": "shareholder loan not repaid by its date"}
BLOCKS = {"LOAN_OVERDUE": "Loan overdue", "OPERATING_SHORTFALL": "Operating shortfall", "RESERVE_BELOW_TARGET": "Reserve below target",
          "COVER_BELOW_LIMIT": "Cover below the payout limit"}
SUMMARY = (
    ("Lowest cover (DSCR)", "min_dscr", _COVER), ("Date of the lowest cover", "min_dscr_date", DATE_FORMAT),
    ("Average cover (DSCR)", "average_dscr", _COVER), ("Loan life cover at the start (LLCR)", "llcr", _COVER),
    ("Reserve used", "reserve_used_keur", KEUR_FORMAT),
    ("First unpaid date", "first_unpaid_date", DATE_FORMAT), ("Highest overdue", "highest_overdue_keur", KEUR_FORMAT),
    ("Overdue on the last payment date", "overdue_at_last_due_date_keur", KEUR_FORMAT), ("Settled on", "settled_date", DATE_FORMAT),
    ("Overdue at the end", "overdue_at_end_keur", KEUR_FORMAT),
    ("Operating shortfall at the end", "operating_shortfall_at_end_keur", KEUR_FORMAT),
    ("Tax due after the last period", "tax_after_last_period_keur", KEUR_FORMAT),
    ("Shareholder loan not repaid by its date", "owner_loan_late_keur", KEUR_FORMAT),
    ("Shareholder loan unpaid at the end", "owner_loan_unpaid_at_end_keur", KEUR_FORMAT),
    ("Project IRR", "project_irr", _PCT), ("Equity IRR", "equity_irr", _PCT), ("Total sponsor IRR", "sponsor_irr", _PCT),
)
PERIOD = (
    ("Date", "date", DATE_FORMAT), ("Revenue", "revenue_keur", KEUR_FORMAT), ("Operating cost", "operating_cost_keur", KEUR_FORMAT),
    ("Tax paid", "tax_keur", KEUR_FORMAT), ("Cash before the loan (CFADS)", "cfads_keur", KEUR_FORMAT), ("Due", "due_keur", KEUR_FORMAT),
    ("Paid of what is due", "paid_keur", KEUR_FORMAT), ("Unpaid", "unpaid_keur", KEUR_FORMAT), ("Late amounts paid", "late_paid_keur", KEUR_FORMAT),
    ("Overdue at the end of the period", "overdue_keur", KEUR_FORMAT), ("Cover (DSCR)", "dscr", _COVER),
    ("Reserve, opening", "reserve_opening_keur", KEUR_FORMAT), ("Reserve used for the loan", "reserve_used_keur", KEUR_FORMAT),
    ("Reserve filled", "reserve_filled_keur", KEUR_FORMAT), ("Reserve released", "reserve_released_keur", KEUR_FORMAT),
    ("Reserve, closing", "reserve_closing_keur", KEUR_FORMAT), ("Reserve target", "reserve_target_keur", KEUR_FORMAT),
    ("Operating shortfall not covered", "operating_shortfall_keur", KEUR_FORMAT), ("Cash held back", "held_keur", KEUR_FORMAT),
    ("Payout blocked by", "blocked_by", None), ("Shareholder loan interest paid", "owner_loan_interest_keur", KEUR_FORMAT),
    ("Shareholder loan principal paid", "owner_loan_principal_keur", KEUR_FORMAT),
    ("Shareholder loan, closing", "owner_loan_closing_keur", KEUR_FORMAT), ("Paid to equity", "distribution_keur", KEUR_FORMAT),
)
LOAN = (
    ("Interest due", "interest_due_keur"), ("Principal due", "principal_due_keur"), ("Interest paid", "interest_paid_keur"),
    ("Principal paid", "principal_paid_keur"), ("Late interest paid", "late_interest_paid_keur"),
    ("Late principal paid", "late_principal_paid_keur"), ("Interest overdue", "overdue_interest_keur"),
    ("Principal overdue", "overdue_principal_keur"), ("Principal not yet due", "not_yet_due_keur"),
)


def failed_text(case: Mapping[str, Any]) -> str:
    return "Failed case: " + ", ".join(PROBLEMS[p] for p in case["problems"])


def case_name(level: float) -> str:
    return "No change" if level == 0 else f"{level:+g} %"


def _text(value: Any, fmt: str | None) -> str:
    if value is None:
        return "—"
    if isinstance(value, list):
        return ", ".join(BLOCKS.get(v, v) for v in value) or "—"
    if fmt == KEUR_FORMAT:
        return "0.0" if abs(value) < 0.05 else f"{value:,.1f}"
    return f"{value:.3f}x" if fmt == _COVER else f"{100 * value:.2f} %" if fmt == _PCT else str(value)


#: What the page shows of each period; the Excel file has every column.
SCREEN = ("date", "cfads_keur", "due_keur", "paid_keur", "late_paid_keur", "overdue_keur", "dscr", "reserve_used_keur", "reserve_closing_keur",
          "held_keur", "blocked_by", "distribution_keur")


def screen_view(payload: Mapping[str, Any]) -> dict[str, Any]:
    """The same figures as text for the page, so that the browser calculates and rounds nothing."""
    cases, loan = payload["result"]["cases"], payload["result"]["loan"]
    limit = payload["result"]["payout_limit_dscr"]
    columns = [(label, key, fmt) for label, key, fmt in PERIOD if key in SCREEN]
    return {
        "loan": [["Loan amount", _text(loan["amount_keur"], KEUR_FORMAT) + " kEUR"], ["Last payment date", loan["last_due_date"] or "No loan"],
                 ["Number of loans", str(len(loan["facilities"]))],
                 ["Cover limit for payouts", "Not specified" if limit is None else _text(limit, _COVER)],
                 ["Interest on late amounts", _text(payload["result"]["default_interest_rate"], _PCT) + " (assumption)"],
                 *([["Loan life cover (LLCR)", payload["result"]["no_llcr"]]] if payload["result"].get("no_llcr") else [])],
        "cases": [{"name": case_name(c["level"]), "ok": c["status"] == "OK", "complete": c.get("complete", False),
                   "outcome": OUTCOMES[c["outcome"]] if c["status"] == "OK" else "Not calculated", "failed": failed_text(c) if c.get("problems") else None, "message": c.get("message")} for c in cases],
        "rows": [{"key": key, "label": label + (" (kEUR)" if fmt == KEUR_FORMAT else ""),
                  "values": [_text(c["summary"][key], fmt) if c["status"] == "OK" else "—" for c in cases]} for label, key, fmt in SUMMARY],
        "period_columns": [label + (" (kEUR)" if fmt == KEUR_FORMAT else "") for label, _key, fmt in columns],
        "periods": [[[_text(p[key], fmt) for _label, key, fmt in columns] for p in c["periods"]] if c["status"] == "OK" else [] for c in cases],
    }


def _put(ws, row: int, column: int, value: Any, fmt: str | None = None):
    if fmt == DATE_FORMAT:
        value = parse_date(value)
    if isinstance(value, list):
        value = ", ".join(BLOCKS.get(v, v) for v in value)
    cell = ws.cell(row, column, value)
    if fmt and value is not None:
        cell.number_format = fmt
    return cell


def _header(ws, row: int, labels) -> None:
    for column, label in enumerate(labels, 1):
        cell = ws.cell(row, column, label)
        cell.font, cell.fill, cell.alignment = Font(bold=True), _HEAD, Alignment(wrap_text=True, vertical="top")


def _widths(ws, first: float, rest: float) -> None:
    for column in range(1, ws.max_column + 1):
        ws.column_dimensions[get_column_letter(column)].width = first if column == 1 else rest


def build_agreed_loan_workbook(project_name: str, payload: Mapping[str, Any]) -> bytes:
    run, result = payload["run"], payload["result"]
    cases = result["cases"]
    book = Workbook()
    ws = book.active
    ws.title = "Summary"
    ws["A1"] = "Same loan, other prices or costs"
    ws["A1"].font = Font(bold=True, size=14)
    loan = result["loan"]
    limit = result["payout_limit_dscr"]
    facts = [
        ("Project", project_name, None), ("Loan taken from the Run of", run["ran_at"][:19].replace("T", " "), None),
        ("Scenario of that Run", run["scenario"], None), ("Run", run["history_id"], None), ("Record of that Run (SHA-256)", run["evidence_digest"], None),
        ("Loan amount (kEUR)", loan["amount_keur"], KEUR_FORMAT), ("Last payment date of the loan", loan["last_due_date"], DATE_FORMAT),
        ("Cover limit for payouts", limit if limit is not None else "Not specified", _COVER if limit is not None else None),
        ("Interest on late amounts", result["default_interest_rate"], _PCT),
        *([("Loan life cover (LLCR)", result["no_llcr"], None)] if result.get("no_llcr") else []), ("What changes", payload["driver"]["label"], None),
        ("Method", result["method"], None), ("This result (SHA-256)", payload["result_digest"], None),
    ]
    for row, (label, value, fmt) in enumerate(facts, 3):
        ws.cell(row, 1, label).font = Font(bold=True)
        _put(ws, row, 2, value, fmt).alignment = Alignment(horizontal="left")
    row = len(facts) + 4
    _header(ws, row, ["Case", *(case_name(c["level"]) for c in cases)])
    ws.cell(row + 1, 1, "Bank loan")
    ws.cell(row + 2, 1, "Returns")
    for column, case in enumerate(cases, 2):
        if case["status"] != "OK":
            ws.cell(row + 1, column, f"Not calculated: {case['message']}").fill = _FAILED
            continue
        cell = ws.cell(row + 1, column, OUTCOMES[case["outcome"]])
        note = ws.cell(row + 2, column, "Complete" if case["complete"] else failed_text(case))
        if not case["complete"]:
            cell.fill = note.fill = _FAILED
    for offset, (label, key, fmt) in enumerate(SUMMARY, 3):
        unit = " (kEUR)" if fmt == KEUR_FORMAT else ""
        ws.cell(row + offset, 1, label + unit)
        for column, case in enumerate(cases, 2):
            value = case["summary"][key] if case["status"] == "OK" else None
            _put(ws, row + offset, column, value if value is not None else "n/a", fmt if value is not None else None)
    row += len(SUMMARY) + 5
    ws.cell(row, 1, "How it is calculated").font = Font(bold=True)
    for n, text in enumerate(payload["assumptions"], 1):
        ws.cell(row + n, 1, text)
    _widths(ws, 42, 24)
    ws.freeze_panes = "B2"

    agreed = book.create_sheet("Loan as agreed")
    _header(agreed, 1, ["Loan", "Date", "Interest (kEUR)", "Principal (kEUR)"])
    line = 2
    for facility in loan["facilities"]:
        for item in facility["schedule"]:
            agreed.cell(line, 1, facility["id"])
            _put(agreed, line, 2, item["date"], DATE_FORMAT)
            _put(agreed, line, 3, item["interest_keur"], KEUR_FORMAT)
            _put(agreed, line, 4, item["principal_keur"], KEUR_FORMAT)
            line += 1
    _widths(agreed, 18, 18)
    agreed.freeze_panes = "A2"

    for number, case in enumerate((c for c in cases if c["status"] == "OK"), 1):
        sheet = book.create_sheet(f"Case {number} ({case['level']:+g}%)" if case["level"] else f"Case {number} (no change)")
        ids = [f["id"] for f in case["periods"][0]["facilities"]]
        _header(sheet, 1, [*(f"{label} (kEUR)" if fmt == KEUR_FORMAT else label for label, _key, fmt in PERIOD),
                           *(f"{fid}: {label.lower()} (kEUR)" for fid in ids for label, _key in LOAN)])
        for line, period in enumerate(case["periods"], 2):
            for column, (_label, key, fmt) in enumerate(PERIOD, 1):
                _put(sheet, line, column, period[key] if period[key] is not None else "n/a", fmt if period[key] is not None else None)
            column = len(PERIOD) + 1
            for facility in period["facilities"]:
                for _label, key in LOAN:
                    _put(sheet, line, column, facility[key], KEUR_FORMAT)
                    column += 1
        _widths(sheet, 12, 16)
        sheet.freeze_panes = "B2"
    out = BytesIO()
    book.save(out)
    return out.getvalue()


__all__ = ["BLOCKS", "OUTCOMES", "build_agreed_loan_workbook", "case_name", "screen_view"]
