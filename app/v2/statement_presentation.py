"""Shared table adapter over the existing persisted/annual statement projection.

No statement assembly, engine execution or second aggregation authority.
"""
from app.workbook.runtime_projection import build_runtime_projection_bundle


def statement_table(rows, labels, table_id, title, note="", classification="", periods=None, index_key="period"):
    from app.v2.output_workspace_projection import _cell, _columns, period_label
    columns = (_columns(periods, index_key) if periods else
               [{"index": n, "date": label, "label": period_label(label), "year0": False}
                for n, label in enumerate(labels)])
    return {"id": table_id, "title": title, "note": note, "classification": classification,
            "unavailable": [row["label"] for row in rows or () if all(v is None for v in row["values"])],
            "available": rows is not None and bool(columns), "columns": columns,
            "rows": [{"key": row["key"], "label": row["label"], "total": row.get("is_total", False),
                      "unit": "keur", "cells": [_cell(value) for value in row["values"]],
                      "css_class": row.get("css_class", ""), "status_title": row.get("status_title", "")}
                     for row in rows or ()]}


def financial_statement_tables(projection, *, payload=None, runtime_result=None):
    """Both views use the SAME canonical rows; annual values already aggregated exactly once."""
    payload = payload or {}
    from app.v2.output_workspace_projection import STATEMENT_NOTES, enrich_pf_cash_flow_table
    result = []
    for table_id, title, attr, section, index_key in (
        ("pnl", "Profit & Loss", "pnl", "pnl", "period"),
        ("balance_sheet", "Balance Sheet", "bs", "balance_sheet", "period_index"),
        ("cash_flow", "Cash Flow (PF waterfall)", "pf_cf", "pf_cash_waterfall", "period_index"),
    ):
        table = statement_table(getattr(projection, attr + "_rows"),
                                getattr(projection, attr + "_period_labels"), table_id, title,
                                STATEMENT_NOTES[table_id],
                                getattr(projection, attr + "_classification"),
                                (payload.get(section) or {}).get("periods"), index_key)
        table["annual"] = statement_table(getattr(projection, attr + "_annual_rows"),
                                          getattr(projection, attr + "_annual_labels"),
                                          table_id + "-annual", title, "Canonical annual view · flows summed; stocks year-end.")
        if table_id == "pnl" and runtime_result is not None:
            from app.workbook.revenue_run_evidence import enrich_pnl_revenue_breakdown
            table = enrich_pnl_revenue_breakdown(table, runtime_result=runtime_result)
        if table_id == "cash_flow" and runtime_result is not None:
            table = enrich_pf_cash_flow_table(table, runtime_result=runtime_result)
        result.append(table)
    kept = payload.get("terminal_cash")
    if kept:      # only a Run made with the method carries this section
        result.append(terminal_cash_table(kept))
    dated = payload.get("return_dates")
    if dated:
        result.append(return_dates_table(dated))
    return result


RETURN_DATE_KINDS = {
    "BUILDING_COSTS": "Building costs", "DEVELOPER_COSTS": "Developer costs", "OPERATING_CASH": "Operating cash",
    "PROJECT_TAX": "Project tax", "SHARE_CAPITAL": "Share capital", "SHARE_PREMIUM": "Share premium",
    "OTHER_COMMITTED_EQUITY": "Other committed equity", "ADDITIONAL_EQUITY": "Additional equity", "DIVIDENDS": "Dividends",
    "SHAREHOLDER_LOAN_PAID_IN": "Shareholder loan paid in", "SHAREHOLDER_LOAN_INTEREST": "Shareholder loan interest",
    "SHAREHOLDER_LOAN_REPAYMENT": "Shareholder loan repayment",
}
RETURN_DATE_SERIES = (("project", "Project"), ("equity", "Equity"), ("sponsor", "Total sponsor"))


def return_dates_note(dated) -> str:
    """How closely the model knows the dates of the building costs, and where project and equity first differ."""
    count = len(dated.get("construction") or [])
    parts = ["Money out is negative. The same payment has the same date in all three IRRs."]
    if dated.get("construction_dates") == "MONTHLY":
        parts.append(f"Building costs follow the monthly plan ({count} months).")
    elif count:
        number = {1: "one date", 2: "two dates"}.get(count, f"{count} dates")
        parts.append(f"Building costs are dated on {number}. Add a monthly plan for closer dates.")
    first = dated.get("first_difference")
    if first:
        parts.append(f"Project and equity payments first differ on {first['date']}.")
    unsure = [label for key, label in RETURN_DATE_SERIES if dated[key].get("more_than_one_solution_possible")]
    if unsure:
        parts.append(f"More than one IRR is possible for: {', '.join(unsure)}.")
    return " ".join(parts)


def return_dates_table(dated):
    """The dated list behind each IRR, exactly as the Run stored it."""
    days = sorted({r["date"] for key, _ in RETURN_DATE_SERIES for r in dated[key]["rows"]})
    rows = []
    for key, label in RETURN_DATE_SERIES:
        by_day = {r["date"]: r for r in dated[key]["rows"]}
        lines = [(kind, f"{label}: {RETURN_DATE_KINDS[kind].lower()}") for kind in dated[key]["kinds"]]
        for field, text in (*lines, ("net_keur", f"{label}: total")):
            rows.append({"key": f"{key}_{field.lower()}", "label": text, "is_total": field == "net_keur",
                         "values": [by_day[d][field] if d in by_day else None for d in days]})
    periods = [{"index": n, "date": d} for n, d in enumerate(days)]
    table = statement_table(rows, days, "return_dates", "Dates behind the IRRs", return_dates_note(dated), "", periods, "index")
    table["annual"] = statement_table([], [], "return_dates-annual", "Dates behind the IRRs")
    return table


#: The bridge of a Run with tax rules by year, in the order in which it is calculated.
TAX_RULE_LINES = (
    ("ebitda_keur", "Income less running costs"),
    ("depreciation_keur", "Tax depreciation"),
    ("bank_interest_keur", "Interest of the bank loan"),
    ("owner_interest_keur", "Interest of the owners' loan"),
    ("above_rate_keur", "Added back: above the highest rate allowed"),
    ("above_ratio_keur", "Added back: loan too large against paid-in capital"),
    ("above_limit_keur", "Added back: above the yearly interest limit"),
    ("earlier_interest_used_keur", "Interest of earlier years used"),
    ("profit_before_losses_keur", "Taxable profit before losses"),
    ("loss_used_keur", "Earlier losses used"),
    ("taxable_profit_keur", "Taxable profit"),
    ("tax_keur", "Profit tax"),
    ("interest_limit_keur", "Yearly interest limit"),
    ("earlier_interest_left_keur", "Interest left for later years"),
    ("earlier_interest_lapsed_keur", "Interest that can no longer be used"),
    ("loss_closing_keur", "Losses left for later years"),
    ("loss_lapsed_keur", "Losses that were too old to use"),
)
TERMINAL_CASH_LINES = (
    ("opening_cash_keur", "Opening cash"), ("cash_needed_keur", "Needed for coming payments"), ("cash_kept_keur", "Kept"),
    ("cash_released_keur", "Released"), ("payment_keur", "Payment"), ("closing_cash_keur", "Closing cash"),
    ("total_cash_keur", "Total cash after operation"), ("net_cit_payable_keur", "Tax payable after operation"),
    ("balance_check_keur", "Balance check after operation"),
)


def terminal_cash_table(kept):
    """Cash kept for coming payments, exactly as the Run stored it."""
    periods = kept.get("periods") or []
    rows = [{"key": key, "label": label, "values": [p.get(key) for p in periods]} for key, label in TERMINAL_CASH_LINES
            if any(p.get(key) is not None for p in periods)]
    table = statement_table(rows, [p.get("date") for p in periods], "terminal_cash", "Cash for coming payments",
                            "Cash kept so that later payments can be made on their dates.", "", periods, "period_index")
    table["annual"] = statement_table([], [], "terminal_cash-annual", "Cash for coming payments")
    return table


def statements_from_run(runtime_result, stale=False):
    from app.workbook.runtime_projection import thaw_runtime_payload
    projection = build_runtime_projection_bundle(runtime_result, stale).fs
    payload = thaw_runtime_payload(getattr(runtime_result, "financial_statements", None) or {}) or {}
    return financial_statement_tables(projection, payload=payload, runtime_result=runtime_result)
