"""N-12: a Word report on ONE committed Run for a bank or an investment committee.

Every figure is one that the immutable Run History row holds, read through the two read-only projections that the workspace already uses
(``evidence_from_history_entry`` and ``build_credit_decision``). No model runs, nothing is written, and the saved project inputs are never
read: the figures of an older Run stay the same after the project is changed. Only the name of the project, which a Run does not store, is
today's name. A figure the Run does not hold is "Not available", never zero.
"""
from __future__ import annotations

import io
import zipfile
from datetime import date
from typing import Any, Iterable, Mapping, Sequence

from app.export.run_evidence import STATE_HISTORICAL, RunEvidence, number

MEDIA_TYPE = "application/vnd.openxmlformats-officedocument.wordprocessingml.document"
NONE = "Not available"
#: Results that need no attention. An event below the level of a default was not seen, so it did not fail.
_CLEAR = {"PASS", "COMPLIANT", "NOT_APPLICABLE", "NOT_TRIGGERED_UNDER_THIS_FLOOR"}
_OBSERVED_TO_LOOK_AT = {"CD-LOCKUP", "CD-MATURITY"}
_SET_BY = {"GEARING": "The limit on the loan's share of the project", "DSCR": "The cover the lender asks for",
           "BOTH": "The share limit and the cover, at the same amount"}
#: The words of the Debt page for the same checks.
_NAMES = {
    "CD-F2": "The cash does not cover the loan payment in at least one period", "CD-SHORTFALL": "Periods in which the cash does not cover the loan payment",
    "CD-LOCKUP": "Payments to the owners are blocked in some periods", "CD-MATURITY": "The loan is not fully repaid at the end of its contract",
    "CD-INTEGRITY": "This run did not pass all its checks", "CD-EOD": "Lowest cover before default", "CD-COV-DSCR": "Cover in the loan agreement",
    "CD-F5": "Equity IRR", "CD-LLCR": "Cover over the loan's life (LLCR)", "CD-PLCR": "Cover over the project's life (PLCR)",
    "CD-SWEEP": "Early repayment from spare cash", "CD-BINDING": "What set the amount of the loan", "QM-SD-003": "Cover is the cash divided by the loan payment",
    "QM-SD-004": "Loan payments fit the cover the loan was set for", "QM-SD-005": "The loan calculation finished", "QM-SD-006": "The loan stays within its share",
    "QM-SD-007": "Lowest cover against the cover the loan was set for", "QM-CASH-002": "The amount the loan reserve has to reach",
    "QM-COV-001": "Lowest cover the lender accepts", "QM-COV-002": "Lowest cover against the level that blocks payments to the owners",
    "QM-COV-003": "Cover over the loan's life (LLCR)", "QM-COV-004": "The three cover limits are in the right order",
}
_CHECKS = {"PASS": "The main checks of this run passed.", "FAIL": "THE MAIN CHECKS OF THIS RUN FAILED. Do not use its figures before the reason is known.",
           "INCOMPLETE": "Some main checks of this run could not be made."}


def money(value: Any) -> str:
    found = number(value)
    return NONE if found is None else f"{found:,.0f}".replace("-0", "0") if abs(found) < 0.5 else f"{found:,.0f}"


def share(value: Any) -> str:
    found = number(value)
    return NONE if found is None else f"{found * 100:.2f}%"


def cover(value: Any, asked: Any = None) -> str:
    """At least three decimals, and as many as it takes that a cover under 1 or under the cover asked for never reads as equal to it."""
    from app.workbook.dscr_contract_terms import format_ratio
    found = number(value)
    if found is None:
        return NONE
    wanted = number(asked)
    limits = [1.0] + ([wanted] if wanted is not None else [])
    if wanted is not None and wanted != 1.0 and abs(found - wanted) < 1e-6:         # the last decimals of the calculation are not a difference
        found = wanted
    elif abs(found - 1.0) < 1e-9:                                                   # the check of the payment itself is strict
        found = 1.0
    return format_ratio(found, limits, min_digits=3)[:-1]


def rest(value: Any) -> str:
    """What is left of a loan. An amount too small for whole thousands is written out, so that it is not read as nothing."""
    found = number(value)
    return money(value) if found is None or abs(found) >= 0.5 or abs(found) < 1e-7 else f"{found:.7f}".rstrip("0")


def owed(value: Any) -> str:
    """The same for a loan that the Run calls not repaid: however small, it never reads as nothing."""
    found = number(value)
    return f"Less than {10 ** -7:.7f}" if found is not None and abs(found) < 1e-7 else rest(value)


def day(value: Any) -> str:
    try:
        found = date.fromisoformat(str(value)[:10])
    except ValueError:
        return NONE
    return f"{found.day} {found:%b %Y}"


def _shown(cell: Any) -> str:
    return str(cell["d"]) if isinstance(cell, Mapping) and cell.get("v") is not None else NONE


def _of(cell: Any) -> Any:
    return cell.get("v") if isinstance(cell, Mapping) else None


def _section(value: Any) -> Mapping[str, Any]:
    return value if isinstance(value, Mapping) else {}


def _methods(ev: RunEvidence, capacity: Mapping[str, Any]) -> list[tuple[str, str]]:
    """The ways of calculation that this Run recorded. One it did not record is not guessed."""
    kept, rows = ev.integrity_evidence, []
    if kept.get("cash_for_coming_payments_method"):
        rows.append(("Cash for coming payments", "Kept back before money is paid to the owners"))
    if days := _section(kept.get("payment_days")):
        rows.append(("Payment days", f"Revenue is collected after {days.get('collect_days')} days, costs are paid after {days.get('pay_days')} days"))
    if _section(kept.get("tax_rules")):
        rows.append(("Tax", "Rules entered by the user for each year. FINCO does not confirm the rules of any country"))
    if method := capacity.get("repayment_method"):
        rows.append(("Repayment", f"The same cover until the last date ({_shown(method['cover_used'])}). The lender asks for {_shown(method['required_cover'])}"
                     if method.get("limit") == "GEARING" else "As fast as the cover allows"))
    if by_income := capacity.get("cover_by_income"):
        rows.append(("Cover by income", f"{_shown(by_income['contract'])} on contract income and {_shown(by_income['market'])} on market income"))
    if prices := capacity.get("bank_prices"):
        rows.append(("Market prices of the bank", f"{prices['lowest']} to {prices['highest']} EUR/MWh, {prices['first_year']} to {prices['last_year']}. "
                     "They set the loan. Cash and returns use the project's own prices"))
    return rows


def _findings(credit: Mapping[str, Any]) -> tuple[list[tuple[str, str, str]], list[str]]:
    """(what needs a look, what this Run cannot tell). The rule is the one of the Debt page."""
    look, unknown = [], []
    for f in credit.get("findings") or ():
        title = _NAMES.get(str(f.get("id") or "").split(":")[-1]) or str(f.get("title") or "Check of the loan")
        if f.get("classification") == "UNSUPPORTED_EVIDENCE_MISSING":
            if title not in unknown:
                unknown.append(title)
        elif (str(f.get("id") or "").split(":")[-1] in _OBSERVED_TO_LOOK_AT) if f.get("status") == "OBSERVED" else f.get("status") not in _CLEAR:
            look.append((title, *(_shown(f.get(k)) if number(_of(f.get(k))) is not None else "See the name of the check" if k == "actual" else "—"
                                  for k in ("actual", "threshold"))))
    return look, unknown


def _periods(ev: RunEvidence, no_loan_after: str | None, asked: Any = None, unpaid: tuple[str, Any] | None = None) -> list[tuple[str, ...]]:
    """One line for each half-year of operation, as stored. The three schedules are matched by the end of the period, never by their order.
    ``no_loan_after``: the day from which the Run itself says that nothing is owed. Until then a missing figure of the loan is named as missing.
    ``unpaid``: the end of the contract and what is left then, when the Run says that the loan was not repaid."""
    cash = {str(p.get("date"))[:10]: p for p in ev.statement_periods("pf_cash_waterfall") if not p.get("is_construction")}
    debt = {str(p.get("date"))[:10]: p for p in ev.schedule_periods("debt_schedule") if p.get("is_operation")}
    exact = {p.get("period_index"): number(p.get("reported_dscr")) for p in _section(ev.integrity_evidence.get("senior_debt")).get("periods") or ()}
    rows = []
    for when in sorted(set(cash) | set(debt)):
        c, d = cash.get(when, {}), debt.get(when, {})
        paid = number(d.get("senior_ds_keur"))
        if paid is None and no_loan_after is not None and when > no_loan_after:
            loan = ("—", "—", "—")
        else:
            kept = exact.get(d.get("period"))                    # the loan schedule itself is stored with two decimals only
            shown = cover(kept, asked) if kept is not None else NONE if number(d.get("dscr")) is None else f"{d['dscr']:.2f}"
            balance = number(d.get("senior_balance_keur"))
            left = rest(balance)
            if unpaid and balance is not None and abs(balance) < 0.005:      # the schedule rounds to two decimals; the Run says that something is left
                left = "Less than 0.01" if not unpaid[0] or when < unpaid[0] else owed(unpaid[1]) if when == unpaid[0] else NONE
            loan = (money(paid), "—" if paid is not None and abs(paid) < 1e-6 else shown, left)
        rows.append((day(when), money(c.get("revenue_cash_keur")), money(c.get("opex_cash_keur")), money(c.get("cash_tax_keur")), money(c.get("fcf_banks_keur")),
                     *loan, money(c.get("fcf_for_distribution_keur"))))
    return rows


def report_content(ev: RunEvidence, credit: Mapping[str, Any], *, newest: bool = True) -> list[tuple[str, list[Any]]]:
    """The report as plain sections: a paragraph is text, a table is (heads, rows). The document below only sets it in type.
    ``newest``: no Run of the project is newer. The last Run of the scenario in use can be an older one, or none."""
    run = credit["runs"][0]
    if run["identity"]["history_id"] != ev.history_id or run["identity"]["snapshot_id"] != ev.snapshot_id:
        raise ValueError("COMMITTEE_REPORT_RUN_MISMATCH: the two readings are not of the same run.")
    s, c, rs = run["structure"], run["capacity"], ev.runtime_summary
    su = _section(ev.financing_evidence.get("sources_uses")) if s["state"] == "AVAILABLE" else {}
    loan, entered = _of(s["commitment"]), bool(c["explicit_commitments"])
    asked = None if entered else _of(c["target_dscr"])
    look, unknown = _findings(credit)
    scenario = run["identity"]["scenario"]
    facts = ("What", "Value")

    about: list[Any] = [(facts, [
        ("Project, present name", ev.project_name or NONE), ("Scenario", scenario if scenario != "UNAVAILABLE" else NONE),
        ("Run of", f"{day(ev.ran_at)}, {ev.ran_at[11:16]} UTC" if len(ev.ran_at) >= 16 else day(ev.ran_at)),
        ("This is", "The newest run. Another scenario is in use now" if ev.state == STATE_HISTORICAL and newest
         else "An earlier run. A newer one exists" if ev.state == STATE_HISTORICAL
         else ("The last run" if newest else "The last run of the scenario in use. A newer run of another scenario exists") + (". The inputs were changed after it" if ev.state == "STALE" else "")),
        *_methods(ev, c)]), _CHECKS.get(str(run["identity"]["integrity"]), "The main checks of this run could not be read.")]

    returns: list[Any] = [(facts, [
        ("Project IRR", share(rs.get("project_irr"))), ("IRR of all money of the owners", share(rs.get("total_sponsor_xirr"))),
        ("IRR of the share capital alone", share(rs.get("equity_irr"))),
        ("Senior loan, kEUR", money(loan)), ("All that has to be paid, kEUR", money(su.get("total_uses_keur"))),
        ("Lowest cover (DSCR)", "No senior loan" if loan == 0 else cover(rs.get("min_dscr"), asked)),
        ("Average cover (DSCR)", "No senior loan" if loan == 0 else cover(rs.get("avg_dscr"), asked))])]

    if su:
        uses = [("Building costs", "base_project_capex_keur"), ("Interest while building", "capitalized_idc_keur"), ("Fee for the loan not yet drawn", "commitment_fee_keur"),
                ("Arrangement fee", "structuring_fee_keur"), ("First loan reserve", "initial_dsra_funding_keur"), ("Developer fee", "developer_fee_keur"),
                ("Development costs paid back", "development_cost_reimbursement_keur"), ("Other financing costs", "other_financing_costs_keur"), ("Other", "other_uses_keur")]
        sources = [("Senior loan", "senior_debt_keur"), ("Other loans", "junior_or_other_keur"), ("Shareholder loan", "shareholder_loan_cash_keur"),
                   ("Share capital and other capital", "share_capital_and_other_equity_keur")]
        # A line of exactly zero is left out; a line the Run does not hold is shown as not available.
        rows = lambda lines: [(name, money(su.get(key))) for name, key in lines if number(su.get(key)) != 0]   # noqa: E731
        need, total = number(su.get("total_uses_keur")), number(su.get("total_sources_keur"))
        money_in: list[Any] = [(("What has to be paid", "kEUR"), rows(uses) + [("Total", money(need))]), (("Where the money comes from", "kEUR"), rows(sources) + [("Total", money(total))])]
        if need is None or total is None or abs(need - total) > 0.01:
            money_in.append("THE SOURCES OF THIS RUN DO NOT MATCH THE NEED, or one of them is not available.")
    else:
        money_in = ["This run does not hold a list of sources and uses that can be read. Nothing is estimated in its place."]

    # The Run itself says whether the loan was repaid. A small remainder never makes it so.
    left, repaid = _of(s["maturity"]["balance_at_maturity"]), {"REPAID": True, "OUTSTANDING_AT_MATURITY": False}.get(str(_of(s["maturity"]["status"])))
    if loan == 0:
        lender: list[Any] = ["This run has no senior loan, so there is no debt cover."]
    else:
        tenor, rate = s["tenor"], s["interest"]
        roles = [str(f["role"]).replace("_", " ").capitalize() for f in s["facilities"] or ()]
        names = [f"{r} {roles[:i + 1].count(r)}" if roles.count(r) > 1 else r for i, r in enumerate(roles)]
        low, high = _shown(rate["annual_rate_min"]), _shown(rate["annual_rate_max"])
        lender = [(facts, [
            ("Loan, kEUR", money(loan)),
            ("What set the amount", "Amounts entered by the user" if entered else _SET_BY.get(str(_of(c["binding_constraint"])), NONE)),
            *([] if entered else [("Most the cover allows, kEUR", money(_of(c["dscr_debt_capacity"]))),
                                                    ("Most the share limit allows, kEUR", money(_of(c["gearing_debt_capacity"])))]),
            ("Share of the project", _shown(s["actual_gearing"])),
            *([] if entered else [("Limit on that share", _shown(s["requested_gearing"])), ("Cover the lender asks for", _shown(c["target_dscr"]))]),
            ("Lowest cover over the loan's life (LLCR)", _shown(c["min_llcr"])),
            ("First loan payment", day(_of(tenor["first_debt_service_date"]))), ("Last loan payment", day(_of(tenor["last_debt_service_date"]))),
            ("End of the loan contract", day(_of(tenor["contractual_maturity_date"]))),
            ("Repaid by the end of the contract", NONE if repaid is None else "Yes" if repaid else "No"),
            ("Left to pay at the end of the contract, kEUR", owed(left) if repaid is False else rest(left)),
            ("Interest rate a year", low if low == high else f"{low} to {high}"),
            ("First loan reserve, kEUR", money(_of(s["reserve"]["initial_dsra_funding"])))])]
        if s["facilities"]:
            lender.append((("Loan", "Amount, kEUR", "Drawn, kEUR", "Interest while building, kEUR"),
                           [(name, money(_of(f["commitment"])), money(_of(f["drawn"])), money(_of(f["idc"]))) for name, f in zip(names, s["facilities"])]))
        if c["tightest"]:
            lender.append((("Lowest cover: period to", "Cover", "Cash before the loan, kEUR", "Loan payment, kEUR"),
                           [(day(t["date"]), cover(_of(t["dscr"]), asked), money(_of(t["base_cfads"])), money(_of(t["debt_service"]))) for t in c["tightest"]]))
        read = str(run["identity"]["integrity"]) in _CHECKS
        lender.append("Checks of the loan that need a look:" if look else "No check of the loan that this run could make has failed." if read
                      else "The checks of the loan could not be read in this run.")
        if look:
            look = [(title, f"{owed(left) if repaid is False else rest(left)} kEUR left", "0") if title == _NAMES["CD-MATURITY"] and number(left) is not None else (title, *cells) for title, *cells in look]
            lender.append((("Check", "This run", "Limit"), look))
        if unknown:
            lender.append("This run cannot tell the following. It is not passed and not failed: " + "; ".join(unknown) + ".")

    whole: list[Any] = [(("Whole life of the project", "kEUR"), [
        ("Revenue", money(rs.get("total_revenue_keur"))), ("Operating costs", money(rs.get("total_opex_keur"))), ("EBITDA", money(rs.get("total_ebitda_keur"))),
        ("Tax", money(rs.get("total_tax_keur"))), ("Senior loan payments", money(rs.get("total_senior_ds_keur"))),
        ("Shareholder loan payments", money(rs.get("total_shl_service_keur"))), ("Paid out on share capital", money(rs.get("total_distributions_keur")))])]

    ended = str(_of(s["tenor"]["contractual_maturity_date"]) or "")[:10]
    balance = number(_of(s["maturity"]["balance_at_maturity"]))
    over = repaid is True or repaid is None and balance == 0
    rows = _periods(ev, "" if loan == 0 else ended if ended and over else None, asked, None if repaid is not False else (ended, left))
    plan: list[Any] = [(("Period to", "Revenue", "Costs", "Tax", "Cash before the loan", "Loan payment", "Cover", "Loan left", "Cash for the owners"), rows)] if rows else [
        "This run does not hold its cash by period."]
    if rows:
        plan.insert(0, "kEUR, as stored in the run. Cash for the owners is before payments on a shareholder loan and before anything that is kept back. "
                    "A dash means that there is no loan payment to compare with.")

    limits: list[Any] = [
        "The figures were read from the stored run. Nothing was calculated again for this report.",
        "A run does not store the full list of its inputs, so this report does not repeat them. The Excel file of the same run has the statements and the checks.",
        "This is not a credit approval, not an opinion on the loan contract and not tax or legal advice.",
        (facts, [("Run", ev.history_id or NONE), ("Snapshot", ev.snapshot_id or NONE), ("Inputs", ev.composite_hash or NONE),
                 ("Program version", ev.engine_version or NONE), ("Content of the run (SHA-256)", ev.evidence_digest)])]
    return [("1. This report", about), ("2. Main figures", returns), ("3. Money for building", money_in), ("4. The senior loan", lender),
            ("5. Totals", whole), ("6. Cash by period", plan), ("7. What this report is based on", limits)]


def build_committee_report(ev: RunEvidence, credit: Mapping[str, Any], *, newest: bool = True) -> bytes:
    from docx import Document
    from docx.enum.text import WD_ALIGN_PARAGRAPH
    from docx.oxml import OxmlElement
    from docx.shared import Cm, Pt

    doc = Document()
    for part in doc.sections:
        part.page_width, part.page_height = Cm(21), Cm(29.7)
        part.left_margin = part.right_margin = part.top_margin = part.bottom_margin = Cm(2)
    doc.styles["Normal"].font.name, doc.styles["Normal"].font.size = "Calibri", Pt(10)
    made = _moment(ev.ran_at)
    doc.core_properties.title, doc.core_properties.author, doc.core_properties.comments = "Committee report", "FINCO", ""
    doc.core_properties.created = doc.core_properties.modified = made
    doc.add_heading("Committee report", level=0)

    def table(heads: Sequence[str], rows: Iterable[Sequence[str]]) -> None:
        grid = doc.add_table(rows=1, cols=len(heads), style="Light Grid Accent 1")
        first = OxmlElement("w:tblHeader")                       # the heads are repeated on every page
        grid.rows[0]._tr.get_or_add_trPr().append(first)
        wide = len(heads) > 5
        for line, cells in enumerate([heads, *rows]):
            row = grid.rows[0] if line == 0 else grid.add_row()
            row._tr.get_or_add_trPr().append(OxmlElement("w:cantSplit"))
            for i, text in enumerate(cells):
                paragraph = row.cells[i].paragraphs[0]
                written = paragraph.add_run(str(text))
                written.bold = line == 0 or i == 0 or cells[0] == "Total"
                written.font.size = Pt(7.5 if wide else 9.5)
                if i > 0 and (len(heads) > 2 or heads[1] == "kEUR"):
                    paragraph.alignment = WD_ALIGN_PARAGRAPH.RIGHT
        doc.add_paragraph()

    for title, blocks in report_content(ev, credit, newest=newest):
        doc.add_heading(title, level=1)
        for block in blocks:
            doc.add_paragraph(block) if isinstance(block, str) else table(*block)
    out = io.BytesIO()
    doc.save(out)
    return _same_bytes(out.getvalue())


def _moment(text: str):
    from datetime import datetime
    try:
        return datetime.fromisoformat(text).replace(tzinfo=None, microsecond=0)
    except ValueError:
        return datetime(2000, 1, 1)


def _same_bytes(data: bytes) -> bytes:
    """The same run in the same state gives the same file: the parts carry no time of writing."""
    out = io.BytesIO()
    with zipfile.ZipFile(io.BytesIO(data)) as before, zipfile.ZipFile(out, "w", zipfile.ZIP_DEFLATED) as after:
        for name in before.namelist():
            after.writestr(zipfile.ZipInfo(name, (1980, 1, 1, 0, 0, 0)), before.read(name), zipfile.ZIP_DEFLATED)
    return out.getvalue()


__all__ = ["MEDIA_TYPE", "build_committee_report", "report_content"]
