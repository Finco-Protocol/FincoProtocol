"""app.v2.output_workspace_projection — Statements & Debt output workspace over the persisted Last Run.

Read-only presentation.  Every number originates in the immutable Run evidence the workspace committed
(``RuntimeResult.financial_statements`` / ``debt_schedule`` / ``distribution_schedule`` / ``sponsor_schedule`` /
``runtime_summary.financing_evidence``).  Nothing here runs the engine, recomputes a statement line, creates or
modifies an input, or substitutes zero for an unavailable value: a value the Run did not persist is ``None`` and is
rendered as "not available".

Freshness against the Working Copy is the canonical ``RuntimeFreshness``.  CURRENT, STALE and NOT_RUN are shown as
such, and a STALE view always names the PRIOR Run it displays.  Run Integrity is a separate authority: a CURRENT Run can
carry an Integrity FAIL and both are shown, never merged.
"""
from __future__ import annotations

import math
from typing import Any, Mapping, Optional, Sequence

from app.run_integrity.checks import FIRST_UNFUNDED_CASH, dated_unfunded_cash
from app.run_integrity.storage_statement_use import STORAGE_STATEMENT_USE
from app.v2.returns_projection import build_returns_projection
from app.workbook.runtime_projection import (
    thaw_runtime_payload,
)

# Display-only tolerance for the persisted balance-check row (same ±1 kEUR the Financial Statements sheet uses)
# and for the cross-check of persisted facility service against the persisted PF waterfall.
BALANCE_TOLERANCE_KEUR = 1.0
FACILITY_SERVICE_TOLERANCE_KEUR = 0.01
# A non-zero closing balance below the 2-decimal display grain is labelled as such, never reported as repaid.
UNPAID_DISPLAY_FLOOR_KEUR = 0.005   # the 2-decimal display grain; used only to LABEL a residual, never to alter it

_MONTHS = ("Jan", "Feb", "Mar", "Apr", "May", "Jun", "Jul", "Aug", "Sep", "Oct", "Nov", "Dec")

STATEMENT_NOTES = {
    "pnl": "Income statement lines as persisted by the Run (kEUR per model period).",
    "balance_sheet": ("Balance sheet lines as persisted by the Run. Share capital is a placeholder in the persisted "
                      "statement (★)."),
    "cash_flow": ("Project finance cash waterfall as persisted by the Run. It is not an indirect-method cash flow "
                  "statement. PIK is a non-cash memo; sponsor net cash flow is an investor-perspective memo. Separate "
                  "construction CAPEX/IDC and FC lump-funding dates appear in Sources & Uses and Equity & SHL."),
}


def _num(value: Any) -> Optional[float]:
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        return None
    return float(value) if math.isfinite(value) else None


def period_label(date: Any) -> str:
    text = str(date or "")
    if len(text) >= 7 and text[4] == "-" and text[5:7].isdigit() and 1 <= int(text[5:7]) <= 12:
        return f"{_MONTHS[int(text[5:7]) - 1]} {text[:4]}"
    return text or "—"


def fmt_number(value: Optional[float], decimals: int = 2) -> str:
    return "—" if value is None else f"{value:,.{decimals}f}"


def _cell(value: Any, unit: str = "keur") -> dict[str, Any]:
    v = _num(value)
    return {"v": v, "text": fmt_number(v, 2), "unit": unit, "neg": v is not None and v < 0}


def _columns(periods: Sequence[Mapping[str, Any]], index_key: str) -> list[dict[str, Any]]:
    columns = []
    for position, period in enumerate(periods):
        raw = period.get(index_key)
        index = int(raw) if isinstance(raw, (int, float)) and not isinstance(raw, bool) else position
        columns.append({"index": index, "date": str(period.get("date") or ""),
                        "label": period_label(period.get("date")), "year0": index == 0})
    return columns


def _period_id(column: Optional[Mapping[str, Any]], position: int) -> str:
    """Neutral identifier of a persisted statement column: model index + persisted date (never relabelled)."""
    if not isinstance(column, Mapping):
        return f"P{position} · date unavailable"
    index = column.get("index", position)
    return f"P{index} · {column.get('date')}" if column.get("date") else f"P{index} · date unavailable"


def _balance_check(table: Mapping[str, Any]) -> dict[str, Any]:
    row = next((r for r in table.get("rows", ()) if r["key"] == "balance_check_keur"), None)
    cells = list(row["cells"]) if row else []
    columns = list(table.get("columns") or ())
    values = [c["v"] for c in cells if c["v"] is not None]
    # Columns whose Run published no balance check (e.g. staged construction columns without a posted
    # equity roll-forward) are disclosed by identifier.  They are never treated as zero or as balanced.
    missing = [_period_id(columns[i] if i < len(columns) else None, i) for i, c in enumerate(cells) if c["v"] is None]
    if not values:
        return {"state": "UNAVAILABLE", "label": "Balance check not persisted by this Run",
                "unavailable_periods": missing}
    worst = max(abs(v) for v in values)
    ok = worst <= BALANCE_TOLERANCE_KEUR
    coverage = (f"in all {len(values)} persisted periods" if not missing else
                f"in the {len(values)} of {len(cells)} balance-sheet periods with a persisted check")
    gap = ("" if not missing else
           f"; {len(missing)} period(s) have no persisted balance check (incomplete balance sheet, not verified): "
           + ", ".join(missing))
    breaks = [_period_id(columns[i] if i < len(columns) else None, i) for i, c in enumerate(cells)
              if c["v"] is not None and abs(c["v"]) > BALANCE_TOLERANCE_KEUR]
    return {"state": "OK" if ok else "BREAK", "max_abs_keur": worst, "periods": len(values),
            "total_periods": len(cells), "unavailable_periods": missing, "break_periods": breaks,
            "label": (f"Balance check within ±{BALANCE_TOLERANCE_KEUR:g} kEUR {coverage} "
                      f"(largest {worst:,.4f}){gap}" if ok else
                      f"Balance check outside ±{BALANCE_TOLERANCE_KEUR:g} kEUR (largest {worst:,.4f} kEUR) in "
                      + ", ".join(breaks) + gap)}


def _by_index(periods: Optional[Sequence[Any]], index_key: str) -> dict[int, Mapping[str, Any]]:
    out: dict[int, Mapping[str, Any]] = {}
    for position, p in enumerate(periods or ()):
        if isinstance(p, Mapping):
            raw = p.get(index_key)
            out[int(raw) if isinstance(raw, (int, float)) and not isinstance(raw, bool) else position] = p
    return out


def _cfads_table(pf_periods: Optional[Sequence[Any]], debt_periods: Optional[Sequence[Any]]) -> dict[str, Any]:
    note = ("CFADS is the PF waterfall's cash available to Senior debt service (fcf_banks_keur). DSCR and DSRA balance "
            "come from the Run's debt schedule and are shown only where its period date matches.")
    if not pf_periods:
        return {"id": "cfads", "title": "CFADS", "note": note, "available": False, "columns": [], "rows": []}
    pf = [p for p in pf_periods if isinstance(p, Mapping)]
    debt = _by_index(debt_periods, "period")

    def debt_value(p: Mapping[str, Any], key: str):
        match = debt.get(int(p.get("period_index", -1))) if isinstance(p.get("period_index"), (int, float)) else None
        # Align only when the persisted dates agree — never by guess.
        return match.get(key) if match is not None and str(match.get("date")) == str(p.get("date")) else None

    def row(key, label, getter, unit="keur", total=False):
        return {"key": key, "label": label, "unit": unit, "total": total, "cells": [_cell(getter(p), unit) for p in pf]}

    rows = [
        row("ebitda_cash_keur", "EBITDA cash", lambda p: p.get("ebitda_cash_keur")),
        row("cash_tax_keur", "Cash tax", lambda p: p.get("cash_tax_keur")),
        row("cfads_keur", "CFADS to Senior", lambda p: p.get("fcf_banks_keur"), total=True),
        row("senior_service_keur", "Senior debt service", lambda p: p.get("senior_total_ds_keur")),
        row("dscr", "DSCR (x)", lambda p: debt_value(p, "dscr"), "x", True),
        row("dsra_balance_keur", "DSRA balance", lambda p: debt_value(p, "dsra_balance_keur")),
        row("dsra_funding_keur", "DSRA funding", lambda p: p.get("dsra_funding_keur")),
        row("dsra_release_keur", "DSRA release", lambda p: p.get("dsra_release_keur")),
    ]
    return {"id": "cfads", "title": "CFADS", "note": note, "available": True, "columns": _columns(pf, "period_index"),
            "rows": rows}


def _facility_label(position: int, instrument_id: str) -> str:
    return f"Facility {position + 1} · {instrument_id}" if instrument_id else f"Facility {position + 1}"


def _date_lookup(*period_lists: Optional[Sequence[Any]]) -> dict[int, str]:
    dates: dict[int, str] = {}
    for periods, key in zip(period_lists, ("period", "period_index", "period")):
        for index, p in _by_index(periods, key).items():
            if p.get("date"):
                dates.setdefault(index, str(p["date"]))
    return dates


def _facility_operating_table(facility: Mapping[str, Any], dates: Mapping[int, str]) -> dict[str, Any]:
    indices = [int(i) for i in facility.get("period_indices") or ()]
    cols = [{"index": i, "date": dates.get(i, ""), "label": period_label(dates.get(i)) if dates.get(i) else f"Period {i}",
             "year0": i == 0} for i in indices]
    spec = (("opening_keur", "Opening balance", False), ("interest_keur", "Interest", False),
            ("principal_keur", "Principal", False), ("debt_service_keur", "Debt service", True),
            ("closing_keur", "Closing balance", True))
    rows = []
    for key, label, total in spec:
        values = list(facility.get(key) or ())
        rows.append({"key": key, "label": label, "unit": "keur", "total": total,
                     "cells": [_cell(values[n] if n < len(values) else None) for n in range(len(indices))]})
    return {"columns": cols, "rows": rows, "available": bool(indices)}


def _construction_table(facility: Mapping[str, Any], construction_periods: Sequence[Mapping[str, Any]]) -> dict[str, Any]:
    cols = [{"index": int(p.get("period_index", n + 1)), "date": str(p.get("period_end") or ""),
             "label": f"{period_label(p.get('period_start'))} – {period_label(p.get('period_end'))}", "year0": False}
            for n, p in enumerate(construction_periods)]
    spec = (("construction_draws_keur", "Draw"), ("construction_idc_keur", "Capitalised interest (IDC)"),
            ("upfront_fees_keur", "Upfront fee"), ("construction_commitment_fees_keur", "Commitment fee"))
    rows = []
    for key, label in spec:
        values = list(facility.get(key) or ())
        rows.append({"key": key, "label": label, "unit": "keur", "total": False,
                     "cells": [_cell(values[n] if n < len(values) else None) for n in range(len(cols))]})
    return {"columns": cols, "rows": rows, "available": bool(cols)}


def _last_value(values: Sequence[Any]) -> Optional[float]:
    for value in reversed(list(values or ())):
        number = _num(value)
        if number is not None:
            return number
    return None


REPAYMENT_LABELS = {
    "REPAID": "FULLY REPAID — the persisted closing balance is exactly zero",
    "OUTSTANDING": "UNPAID OBLIGATION — the persisted closing balance is outstanding",
    "OUTSTANDING_BELOW_DISPLAY": "OUTSTANDING BELOW DISPLAY PRECISION — the persisted closing balance is not zero",
    "NEGATIVE_BALANCE": "NEGATIVE PERSISTED BALANCE — not a liability; verify the Run evidence",
    "UNAVAILABLE": "REPAYMENT STATUS UNAVAILABLE — the Run did not persist the closing balance",
}


def _repayment(closing: Optional[float], basis: str) -> dict[str, Any]:
    """Repayment status of the PERSISTED closing balance.  Display rounding never decides it: the balance is shown
    as persisted and a non-zero balance is never reported as repaid because it rounds to 0.00."""
    if closing is None:
        status = "UNAVAILABLE"
    elif closing == 0.0:
        status = "REPAID"
    elif closing < 0.0:
        status = "NEGATIVE_BALANCE"
    elif closing >= UNPAID_DISPLAY_FLOOR_KEUR:
        status = "OUTSTANDING"
    else:
        status = "OUTSTANDING_BELOW_DISPLAY"
    return {"status": status, "label": REPAYMENT_LABELS[status], "balance": _cell(closing), "basis": basis,
            "exact_text": None if closing is None else f"{closing:.6g}",
            "problem": status in ("OUTSTANDING", "OUTSTANDING_BELOW_DISPLAY", "NEGATIVE_BALANCE", "UNAVAILABLE")}


def _agg_annual_values(
    values: Sequence[Optional[float]],
    col_dates: Sequence[str],
    annual_years: Sequence[str],
    *,
    mode: str = "sum",
    applicable: Optional[Sequence[bool]] = None,
) -> list[Optional[float]]:
    """Aggregate period values by calendar year without fabricating zeros or partial sums for missing periods."""
    out: list[Optional[float]] = []
    for yr in annual_years:
        matched = [
            values[i]
            for i, d in enumerate(col_dates)
            if i < len(values)
            and len(d) >= 4
            and d[:4] == yr
            and (applicable is None or (i < len(applicable) and applicable[i]))
        ]
        if not matched:
            out.append(None)
        elif mode == "first":
            out.append(matched[0])
        elif mode == "last":
            out.append(matched[-1])
        elif mode == "min":
            valid = [v for v in matched if v is not None]
            out.append(min(valid) if valid else None)
        else:
            out.append(None if any(v is None for v in matched) else math.fsum(matched))
    return out


def _unique_period_map(rows: Sequence[Any], index_key: str) -> tuple[dict[tuple[int, str], Mapping[str, Any]], set[tuple[int, str]]]:
    """Index period dicts uniquely by ``(index, date)``; duplicate keys fail closed."""
    mapping: dict[tuple[int, str], Mapping[str, Any]] = {}
    dups: set[tuple[int, str]] = set()
    for row in rows:
        if not isinstance(row, Mapping):
            continue
        pidx = row.get(index_key)
        if not isinstance(pidx, (int, float)) or isinstance(pidx, bool):
            continue
        key = (int(pidx), str(row.get("date") or ""))
        if key in mapping:
            dups.add(key)
            mapping[key] = {}
        else:
            mapping[key] = row
    return mapping, dups


def _build_period_row(key: str, label: str, values: Sequence[Optional[float]], *, total: bool = False, unit: str = "keur") -> dict[str, Any]:
    return {"key": key, "label": label, "total": total, "unit": unit, "cells": [_cell(v, unit) for v in values], "css_class": "", "status_title": ""}


def enrich_pf_cash_flow_table(base_table: dict[str, Any], *, runtime_result: Any) -> dict[str, Any]:
    """Expand the 11-row PF waterfall table with persisted, period-aligned debt/SHL/cash/memo lines."""
    if not isinstance(base_table, Mapping) or not base_table.get("available"):
        return dict(base_table)
    fs = thaw_runtime_payload(getattr(runtime_result, "financial_statements", None) or {}) or {}
    pf_periods = [p for p in ((fs.get("pf_cash_waterfall") or {}).get("periods") or ()) if isinstance(p, Mapping)]
    cols = list(base_table.get("columns") or ())
    if not pf_periods or len(pf_periods) != len(cols):
        return dict(base_table)

    bs_periods = (fs.get("balance_sheet") or {}).get("periods") or ()
    debt = thaw_runtime_payload(getattr(runtime_result, "debt_schedule", None) or {}) or {}
    debt_periods = debt.get("periods") or ()
    sponsor = thaw_runtime_payload(getattr(runtime_result, "sponsor_schedule", None) or {}) or {}
    sp_periods = sponsor.get("periods") or ()

    debt_map, debt_dups = _unique_period_map(debt_periods, "period")
    bs_map, bs_dups = _unique_period_map(bs_periods, "period_index")
    sp_op_rows = [s for s in sp_periods if isinstance(s, Mapping) and str(s.get("axis_kind") or "OPERATING").upper() == "OPERATING" and str(s.get("date") or "")]
    sp_op_map, sp_op_dups = _unique_period_map(sp_op_rows, "period")

    sp_con_by_date: dict[str, Mapping[str, Any]] = {}
    sp_con_dups: set[str] = set()
    for s in sp_periods:
        if not isinstance(s, Mapping):
            continue
        dt = str(s.get("date") or "")
        axis = str(s.get("axis_kind") or "OPERATING").upper()
        if axis == "CONSTRUCTION" and dt:
            if dt in sp_con_by_date:
                sp_con_dups.add(dt)
                sp_con_by_date[dt] = {}  # ambiguous duplicate construction date -> refuse guess
            else:
                sp_con_by_date[dt] = s

    existing = {str(r["key"]): r for r in (base_table.get("rows") or ()) if isinstance(r, Mapping) and r.get("key")}
    col_dates = [str(c.get("date") or "") for c in cols]

    sc_draws: list[Optional[float]] = []
    shl_draws: list[Optional[float]] = []
    sr_int: list[Optional[float]] = []
    sr_prin: list[Optional[float]] = []
    shl_int: list[Optional[float]] = []
    shl_prin: list[Optional[float]] = []
    shl_tot: list[Optional[float]] = []
    close_cash: list[Optional[float]] = []
    pik_memo: list[Optional[float]] = []
    sponsor_net_memo: list[Optional[float]] = []

    con_app: list[bool] = []
    debt_op_app: list[bool] = []
    shl_op_app: list[bool] = []
    bs_app: list[bool] = []
    sp_app: list[bool] = []

    for c, p in zip(cols, pf_periods):
        pidx = int(c["index"])
        pdt = str(c.get("date") or p.get("date") or "")
        key = (pidx, pdt)
        d = debt_map.get(key, {})
        b = bs_map.get(key, {})
        sp_op = sp_op_map.get(key, {})
        sp_con = sp_con_by_date.get(pdt, {}) if pdt else {}
        sc_raw = _num(p.get("share_capital_draw_keur"))
        shl_raw = _num(p.get("shl_cash_draw_keur"))
        sc_draw = sc_raw if sc_raw is not None else (_num(sp_con.get("share_capital_contribution_keur")) if sp_con else None)
        shl_draw = shl_raw if shl_raw is not None else (_num(sp_con.get("shl_cash_contribution_keur")) if sp_con else None)
        sc_draws.append(sc_draw)
        shl_draws.append(shl_draw)
        con_app.append(bool(sp_con) or (pdt in sp_con_dups) or sc_raw is not None or shl_raw is not None)

        is_con = bool(p.get("is_construction"))
        sr_int_raw = None if is_con else _num(p.get("senior_cash_interest_keur"))
        sr_prin_raw = None if is_con else _num(p.get("senior_principal_keur"))
        sr_int.append(sr_int_raw if sr_int_raw is not None else _num(d.get("senior_interest_keur")))
        sr_prin.append(sr_prin_raw if sr_prin_raw is not None else _num(d.get("senior_principal_keur")))
        has_sr_direct = (not is_con) and (p.get("senior_cash_interest_keur") is not None or p.get("senior_principal_keur") is not None)
        debt_op_app.append(has_sr_direct or (bool(d) and d.get("is_operation") is not False) or (key in debt_dups))

        si_raw = None if is_con else _num(p.get("shl_cash_interest_keur"))
        spr_raw = (
            None
            if is_con
            else (
                _num(p.get("shl_principal_paid_keur"))
                if p.get("shl_principal_paid_keur") is not None
                else _num(p.get("shl_principal_keur"))
            )
        )
        si = si_raw if si_raw is not None else (_num(sp_op.get("shl_cash_interest_receipt_keur")) if sp_op else None)
        spr = spr_raw if spr_raw is not None else (_num(sp_op.get("shl_principal_receipt_keur")) if sp_op else None)
        shl_int.append(si)
        shl_prin.append(spr)
        shl_tot.append((si + spr) if (si is not None and spr is not None) else None)

        close_cash.append(_num(b.get("cash_keur")))
        bs_app.append(bool(b) or (key in bs_dups))

        pik_raw = None if is_con else _num(p.get("shl_pik_keur"))
        pik_val = pik_raw if pik_raw is not None else (_num(sp_op.get("shl_pik_keur")) if sp_op else None)
        pik_memo.append(pik_val)
        shl_op_app.append(bool(sp_op) or (key in sp_op_dups) or si_raw is not None or spr_raw is not None or pik_raw is not None)

        snc = _num((sp_op or sp_con).get("total_sponsor_net_cashflow_keur")) if (sp_op or sp_con) else None
        sponsor_net_memo.append(snc)
        sp_app.append(bool(sp_op or sp_con) or (key in sp_op_dups) or (pdt in sp_con_dups))

    def orig_row(key: str, *, label_override: Optional[str] = None, total: Optional[bool] = None) -> tuple[dict[str, Any], str, Optional[list[bool]]]:
        src = existing.get(key)
        if src is None:
            return _build_period_row(key, label_override or key, [None] * len(cols), total=bool(total)), "sum", None
        row = dict(src)
        row.pop("section", None)
        if label_override is not None:
            row["label"] = label_override
        if total is not None:
            row["total"] = total
        return row, "sum", None

    has_con_draws = any(v is not None for v in sc_draws) or any(v is not None for v in shl_draws)
    con_mask = con_app if any(con_app) else None
    debt_mask = debt_op_app if any(debt_op_app) else None
    shl_mask = shl_op_app if any(shl_op_app) else None
    bs_mask = bs_app if any(bs_app) else None
    sp_mask = sp_app if any(sp_app) else None

    section_specs: list[tuple[str, str, list[tuple[dict[str, Any], str, Optional[list[bool]]]]]] = []
    if has_con_draws:
        section_specs.append((
            "sec_construction",
            "Construction Financing Contributions (Date-Aligned)",
            [
                (_build_period_row("share_capital_draw_keur", "Share Capital Draw", sc_draws), "sum", con_mask),
                (_build_period_row("shl_cash_draw_keur", "SHL Cash Draw", shl_draws), "sum", con_mask),
            ],
        ))

    section_specs.extend([
        (
            "sec_operating",
            "Operating Cash Flow & CFADS",
            [orig_row(k) for k in ("revenue_cash_keur", "opex_cash_keur", "ebitda_cash_keur", "cash_tax_keur", "fcf_banks_keur")],
        ),
        (
            "sec_senior",
            "Senior Debt Service & Reserves",
            [
                (_build_period_row("senior_interest_keur", "Senior Interest", sr_int), "sum", debt_mask),
                (_build_period_row("senior_principal_keur", "Senior Principal", sr_prin), "sum", debt_mask),
                *(orig_row(k) for k in ("senior_total_ds_keur", "dsra_funding_keur", "dsra_release_keur", "fcf_junior_keur", "fcf_for_distribution_keur")),
            ],
        ),
        (
            "sec_shl_equity",
            "SHL Cash Service & Legal Equity Dividends",
            [
                (_build_period_row("shl_cash_interest_keur", "SHL Cash Interest", shl_int), "sum", shl_mask),
                (_build_period_row("shl_principal_keur", "SHL Cash Principal", shl_prin), "sum", shl_mask),
                (_build_period_row("shl_total_cash_service_keur", "Total SHL Cash Service", shl_tot, total=True), "sum", shl_mask),
                orig_row("net_dividends_keur"),
            ],
        ),
        (
            "sec_closing_cash",
            "Closing Project Cash (Balance Sheet)",
            [(_build_period_row("closing_cash_keur", "Closing Unrestricted Cash", close_cash, total=True), "last", bs_mask)],
        ),
        (
            "sec_noncash_memo",
            "Non-Cash Memo (Excluded from Distributable Cash)",
            [(_build_period_row("shl_pik_memo_keur", "SHL PIK Capitalization (Non-Cash Memo)", pik_memo), "sum", shl_mask)],
        ),
        (
            "sec_sponsor_memo",
            "Sponsor Perspective Memo (Investor Cash Flow — Not Project Cash)",
            [(_build_period_row("sponsor_net_cashflow_memo_keur", "Sponsor Net Cash Flow (Investor Memo)", sponsor_net_memo, total=True), "sum", sp_mask)],
        ),
    ])

    assembled: list[tuple[dict[str, Any], str, Optional[list[bool]]]] = []
    sections: list[dict[str, Any]] = []
    for sec_id, sec_label, sec_items in section_specs:
        row_keys: list[str] = []
        for row, mode, mask in sec_items:
            assembled.append((row, mode, mask))
            row_keys.append(str(row["key"]))
        if row_keys:
            sections.append({"id": sec_id, "label": sec_label, "row_keys": row_keys})

    model_rows = [r for r, _, _ in assembled]
    out = dict(base_table)
    out["rows"] = model_rows
    out["sections"] = [dict(s, row_keys=list(s["row_keys"])) for s in sections]
    out["unavailable"] = [r["label"] for r in model_rows if all(c["v"] is None for c in r["cells"])]

    annual = base_table.get("annual")
    if isinstance(annual, Mapping) and annual.get("available"):
        annual_cols = list(annual.get("columns") or ())
        annual_years = [str(c.get("date") or c.get("label") or "")[:4] for c in annual_cols]
        base_annual = {str(r["key"]): r for r in (annual.get("rows") or ()) if isinstance(r, Mapping) and r.get("key")}
        ann_rows: list[dict[str, Any]] = []
        for row, mode, mask in assembled:
            if row["key"] in base_annual:
                ar = dict(base_annual[row["key"]])
                ar["label"] = row["label"]
                ar.pop("section", None)
                ann_rows.append(ar)
            else:
                vals = [c["v"] for c in row["cells"]]
                agg = _agg_annual_values(vals, col_dates, annual_years, mode=mode, applicable=mask)
                ann_rows.append(_build_period_row(row["key"], row["label"], agg, total=bool(row.get("total")), unit=row.get("unit", "keur")))
        ann_out = dict(annual)
        ann_out["rows"] = ann_rows
        ann_out["sections"] = [dict(s, row_keys=list(s["row_keys"])) for s in sections]
        ann_out["unavailable"] = [r["label"] for r in ann_rows if all(c["v"] is None for c in r["cells"])]
        out["annual"] = ann_out
    return out


def _canonical_senior_terminal(sponsor_schedule: Any) -> Optional[dict[str, Any]]:
    """The Run's own typed Senior terminal state (``terminal_financial_state.senior``), when persisted."""
    summary = sponsor_schedule.get("summary") if isinstance(sponsor_schedule, Mapping) else None
    tfs = summary.get("terminal_financial_state") if isinstance(summary, Mapping) else None
    senior = tfs.get("senior") if isinstance(tfs, Mapping) else None
    if not isinstance(senior, Mapping) or not senior.get("status"):
        return None
    index = senior.get("contractual_maturity_period_index")
    return {"status": str(senior["status"]), "maturity_index": int(index) if isinstance(index, (int, float)) and not isinstance(index, bool) else None,
            "maturity_date": senior.get("contractual_maturity_date"),
            "balance": _cell(senior.get("balance_at_contractual_maturity_keur"))}


def _aggregate_construction_table(debt_schedule: Optional[Mapping[str, Any]]) -> dict[str, Any]:
    """Build aggregate Senior construction & COD FC bridge table from persisted debt_schedule."""
    if not isinstance(debt_schedule, Mapping):
        return {"available": False, "columns": [], "rows": []}
    con_periods = [p for p in (debt_schedule.get("construction_periods") or ()) if isinstance(p, Mapping)]
    if not con_periods:
        return {"available": False, "columns": [], "rows": []}

    cols = [{
        "index": int(p.get("period_index", n + 1)),
        "date": str(p.get("period_end") or ""),
        "label": f"{period_label(p.get('period_start'))} – {period_label(p.get('period_end'))}",
        "year0": False,
    } for n, p in enumerate(con_periods)]
    entries: list[Mapping[str, Any]] = list(con_periods)

    cod = debt_schedule.get("cod_fc_funding")
    if isinstance(cod, Mapping) and (
        (_num(cod.get("senior_draw_keur")) or 0.0) != 0.0
        or (_num(cod.get("uses_keur")) or 0.0) != 0.0
    ):
        cols.append({
            "index": len(cols) + 1,
            "date": "",
            "label": "COD / FC",
            "year0": False,
        })
        entries.append({
            "senior_opening_keur": cod.get("last_construction_senior_closing_keur"),
            "senior_draw_keur": cod.get("senior_draw_keur"),
            "senior_idc_capitalized_keur": None,
            "senior_commitment_fee_keur": None,
            "structuring_fee_keur": None,
            "senior_closing_keur": cod.get("first_operating_senior_opening_keur"),
        })

    spec = (
        ("opening", "Opening balance", "senior_opening_keur", False),
        ("draw", "Senior draw", "senior_draw_keur", False),
        ("idc", "Capitalised interest (IDC)", "senior_idc_capitalized_keur", False),
        ("commitment_fee", "Commitment fee", "senior_commitment_fee_keur", False),
        ("structuring_fee", "Structuring fee", "structuring_fee_keur", False),
        ("closing", "Closing balance", "senior_closing_keur", True),
    )
    rows = [{
        "key": key,
        "label": label,
        "unit": "keur",
        "total": total,
        "cells": [_cell(entry.get(source), "keur") for entry in entries],
    } for key, label, source, total in spec]
    return {"available": True, "columns": cols, "rows": rows}


def _debt_section(summary: Mapping[str, Any], debt_schedule: Optional[Mapping[str, Any]],
                  pf_periods: Optional[Sequence[Any]], pnl_periods: Optional[Sequence[Any]],
                  sponsor_schedule: Any = None,
                  integrity_evidence: Optional[Mapping[str, Any]] = None) -> dict[str, Any]:
    canonical = _canonical_senior_terminal(sponsor_schedule)
    evidence = summary.get("financing_evidence") if isinstance(summary, Mapping) else None
    evidence = evidence if isinstance(evidence, Mapping) else {}
    debt_periods = (debt_schedule or {}).get("periods") if isinstance(debt_schedule, Mapping) else None
    dates = _date_lookup(pnl_periods, pf_periods, debt_periods)
    schedules = evidence.get("facility_schedules")
    if isinstance(schedules, list) and schedules:
        construction = (evidence.get("construction_funding") or {}).get("periods") or []
        facilities = []
        for position, f in enumerate(s for s in schedules if isinstance(s, Mapping)):
            maturity_index = f.get("maturity_period_index")
            maturity_index = int(maturity_index) if isinstance(maturity_index, (int, float)) else None
            operating = _facility_operating_table(f, dates)
            indices = [int(i) for i in f.get("period_indices") or ()]
            closings = list(f.get("closing_keur") or ())
            at_maturity = (_num(closings[indices.index(maturity_index)])
                           if maturity_index in indices and indices.index(maturity_index) < len(closings) else None)
            repayment = _repayment(at_maturity, f"closing balance at this facility's maturity period {maturity_index}"
                                   if maturity_index is not None else "maturity period not persisted")
            facilities.append({
                "id": str(f.get("instrument_id") or ""), "label": _facility_label(position, str(f.get("instrument_id") or "")),
                "commitment": _cell(f.get("commitment_keur")),
                "maturity_index": maturity_index, "maturity_date": dates.get(maturity_index) if maturity_index is not None else None,
                "repayment": repayment,
                "construction": _construction_table(f, construction), "operating": operating, "fees_supported": True,
            })
        check = _facility_service_check(schedules, pf_periods)
        return {"mode": "F3_TWO_SENIOR", "authority": str(evidence.get("facility_authority") or ""), "facilities": facilities,
                "service_check": check, "canonical_terminal": canonical,
                "note": "Facility schedules are the Run's own F3 evidence; the aggregate Senior lines are the PF waterfall's."}
    periods = [p for p in (debt_periods or ()) if isinstance(p, Mapping)]
    if not periods:
        return {"mode": "UNAVAILABLE", "facilities": [], "service_check": {"state": "UNAVAILABLE"}, "canonical_terminal": canonical,
                "note": "This Run persisted no debt schedule."}
    cols = _columns(periods, "period")
    # Resolve Senior opening balance per period strictly from sealed integrity evidence or
    # contiguous prior operating closing (never prev_closing + draw, never forced post-maturity 0).
    sealed_periods = ((integrity_evidence or {}).get("senior_debt") or {}).get("periods") if isinstance(integrity_evidence, Mapping) else ()
    sealed_open = {
        int(sp["period_index"]): _num(sp.get("opening"))
        for sp in (sealed_periods or ())
        if isinstance(sp, Mapping) and isinstance(sp.get("period_index"), (int, float)) and not isinstance(sp.get("period_index"), bool)
    }
    openings: list[Optional[float]] = []
    for pos, p in enumerate(periods):
        pidx = p.get("period")
        idx_int = int(pidx) if isinstance(pidx, (int, float)) and not isinstance(pidx, bool) else None
        op = _num(p.get("senior_opening_keur"))
        if op is None and p.get("is_operation") and pos > 0:
            prev = periods[pos - 1]
            prev_idx = prev.get("period")
            if (
                prev.get("is_operation")
                and isinstance(prev_idx, (int, float)) and not isinstance(prev_idx, bool)
                and idx_int is not None and idx_int == int(prev_idx) + 1
            ):
                op = _num(prev.get("senior_balance_keur"))
        if op is None and idx_int is not None and p.get("is_operation"):
            op = sealed_open.get(idx_int)
        openings.append(op)

    fc = evidence.get("financial_core_v1") if isinstance(evidence, Mapping) else None
    llc = fc.get("loan_life_coverage") if isinstance(fc, Mapping) else None
    llcr_by_idx = (
        {int(o["period_index"]): _num(o.get("ratio")) for o in (llc.get("rolling") or ()) if isinstance(o, Mapping) and isinstance(o.get("period_index"), int)}
        if isinstance(llc, Mapping) and llc.get("status") == "OK" else {}
    )
    plcr_by_idx = (
        {int(o["period_index"]): _num(o.get("ratio")) for o in (llc.get("rolling_plcr") or ()) if isinstance(o, Mapping) and isinstance(o.get("period_index"), int)}
        if isinstance(llc, Mapping) and llc.get("status") == "OK" else {}
    )
    llcr_vals = [
        llcr_by_idx.get(int(p["period"]), _num(p.get("llcr")))
        if isinstance(p.get("period"), (int, float)) and not isinstance(p.get("period"), bool) and p.get("is_operation")
        else None
        for p in periods
    ]
    plcr_vals = [
        plcr_by_idx.get(int(p["period"]), _num(p.get("plcr")))
        if isinstance(p.get("period"), (int, float)) and not isinstance(p.get("period"), bool) and p.get("is_operation")
        else None
        for p in periods
    ]

    spec = (("interest", "Interest", "senior_interest_keur", False, "sum"),
            ("principal", "Principal", "senior_principal_keur", False, "sum"),
            ("service", "Debt service", "senior_ds_keur", True, "sum"),
            ("closing", "Closing balance", "senior_balance_keur", True, "last"),
            ("dscr", "DSCR (x)", "dscr", False, "min"))
    rows = [{"key": "opening", "label": "Opening balance", "unit": "keur", "total": False,
             "not_exposed": all(v is None for v in openings), "cells": [_cell(v, "keur") for v in openings]}]
    ann_specs: list[tuple[str, str, str, bool, str, list[Optional[float]]]] = [
        ("opening", "Opening balance", "keur", False, "first", openings),
    ]
    for key, label, source, total, ann_mode in spec:
        unit = "x" if key == "dscr" else "keur"
        vals = [_num(p.get(source)) for p in periods]
        rows.append({"key": key, "label": label, "unit": unit, "total": total, "not_exposed": False,
                     "cells": [_cell(v, unit) for v in vals]})
        ann_specs.append((key, label, unit, total, ann_mode, vals))
    if any(v is not None for v in llcr_vals):
        rows.append({"key": "llcr", "label": "LLCR (x)", "unit": "x", "total": False, "not_exposed": False,
                     "cells": [_cell(v, "x") for v in llcr_vals]})
        ann_specs.append(("llcr", "LLCR (x)", "x", False, "min", llcr_vals))
    if any(v is not None for v in plcr_vals):
        rows.append({"key": "plcr", "label": "PLCR (x)", "unit": "x", "total": False, "not_exposed": False,
                     "cells": [_cell(v, "x") for v in plcr_vals]})
        ann_specs.append(("plcr", "PLCR (x)", "x", False, "min", plcr_vals))

    col_dates = [str(p.get("date") or "") for p in periods]
    annual_years: list[str] = []
    for d in col_dates:
        yr = d[:4] if len(d) >= 4 and d[:4].isdigit() else ""
        if yr and yr not in annual_years:
            annual_years.append(yr)
    ann_cols = [{"index": i, "date": yr, "label": yr, "year0": False} for i, yr in enumerate(annual_years)]
    ann_rows = [
        {
            "key": key,
            "label": label,
            "unit": unit,
            "total": total,
            "cells": [_cell(v, unit) for v in _agg_annual_values(vals, col_dates, annual_years, mode=ann_mode)],
        }
        for key, label, unit, total, ann_mode, vals in ann_specs
    ]
    at_maturity = None
    basis = "closing balance in the last persisted period"
    if canonical and canonical["maturity_index"] is not None:
        row = next((p for p in periods if p.get("period") == canonical["maturity_index"]), None)
        if row is not None and _num(row.get("senior_balance_keur")) is not None:
            at_maturity, basis = _num(row["senior_balance_keur"]), f"closing balance at the canonical maturity period {canonical['maturity_index']}"
    if at_maturity is None:
        at_maturity = _last_value([p.get("senior_balance_keur") for p in periods])
    repayment = _repayment(at_maturity, basis)
    con_table = _aggregate_construction_table(debt_schedule)
    con_avail = bool(con_table.get("available"))
    return {"mode": "AGGREGATE_SENIOR", "facilities": [{
        "id": "senior", "label": "Senior debt (aggregate)", "commitment": _cell(None), "maturity_index": canonical["maturity_index"] if canonical else None,
        "maturity_date": canonical["maturity_date"] if canonical else None, "repayment": repayment,
        "construction": con_table, "fees_supported": con_avail,
        "operating": {
            "columns": cols,
            "rows": rows,
            "available": True,
            "annual": {
                "id": "debt-annual",
                "title": "Senior debt (annual)",
                "available": bool(ann_cols),
                "columns": ann_cols,
                "rows": ann_rows,
                "note": "Canonical annual view · flows summed; balances first/last; coverage ratios (DSCR, LLCR, PLCR) aggregated by annual minimum, never summed.",
            },
        }}],
        "service_check": {"state": "NOT_APPLICABLE"}, "canonical_terminal": canonical,
        "note": ("This Run carries an aggregate Senior schedule (construction draws, IDC, fees and operating service are persisted); "
                 "per-facility F3 splits are not persisted."
                 if con_avail else
                 "This Run carries a single aggregate Senior schedule; per-facility interest, principal, balances, fees "
                 "and maturities are not persisted for it and are shown as not available.")}



def _facility_service_check(schedules: Sequence[Any], pf_periods: Optional[Sequence[Any]]) -> dict[str, Any]:
    """Cross-check persisted facility service against the persisted PF waterfall (display only)."""
    pf = _by_index(pf_periods, "period_index")
    totals: dict[int, float] = {}
    for f in schedules:
        if not isinstance(f, Mapping):
            continue
        for index, service in zip(f.get("period_indices") or (), f.get("debt_service_keur") or ()):
            number = _num(service)
            if number is not None:
                totals[int(index)] = totals.get(int(index), 0.0) + number
    diffs = []
    for index, total in totals.items():
        reported = _num((pf.get(index) or {}).get("senior_total_ds_keur"))
        if reported is not None:
            diffs.append(abs(total - reported))
    if not diffs:
        return {"state": "UNAVAILABLE", "label": "Facility service could not be matched to the PF waterfall"}
    worst = max(diffs)
    ok = worst <= FACILITY_SERVICE_TOLERANCE_KEUR
    return {"state": "OK" if ok else "BREAK", "max_abs_keur": worst, "periods": len(diffs),
            "label": (f"Facility debt service equals the PF waterfall's Senior service in {len(diffs)} periods "
                      f"(largest difference {worst:,.4f} kEUR)" if ok else
                      f"Facility debt service differs from the PF waterfall (largest {worst:,.4f} kEUR)")}


def _build_equity_shl_table(
    distribution_rows: Sequence[Mapping[str, Any]],
    sponsor_rows: Sequence[Mapping[str, Any]],
    loan_rows: Sequence[Mapping[str, Any]],
) -> dict[str, Any]:
    """Unified period-aligned Equity, Distributions & SHL schedule over committed Run evidence."""
    if not distribution_rows and not sponsor_rows and not loan_rows:
        return {"id": "equity_shl", "title": "Equity & SHL", "available": False, "columns": [], "rows": []}

    timeline: dict[tuple[str, int], dict[str, Any]] = {}
    op_dates = {
        str(r.get("date"))
        for r in sponsor_rows
        if r.get("date") and str(r.get("axis_kind") or "OPERATING").upper() == "OPERATING"
    }

    def slot(dt: Any, axis_hint: Optional[str], idx_hint: Any) -> Optional[dict[str, Any]]:
        if not isinstance(dt, str) or not dt.strip():
            return None
        d = dt.strip()
        axis = str(axis_hint or "").upper()
        if not axis:
            axis = "OPERATING" if d in op_dates else "CONSTRUCTION"
        rank = 0 if axis == "CONSTRUCTION" else 1
        key = (d, rank)
        if key not in timeline:
            idx = int(idx_hint) if isinstance(idx_hint, (int, float)) and not isinstance(idx_hint, bool) else 0
            timeline[key] = {"date": d, "axis": axis, "index": idx, "dist": {}, "spon": {}, "loan": {}, "_seen": set(), "_dup": set()}
        return timeline[key]

    def assign_bucket(bucket: str, row: Mapping[str, Any], s: Optional[dict[str, Any]]) -> None:
        if s is None:
            return
        if bucket in s["_seen"]:
            s["_dup"].add(bucket)
            s[bucket] = {}
        else:
            s["_seen"].add(bucket)
            s[bucket] = row

    for r in distribution_rows:
        assign_bucket("dist", r, slot(r.get("date"), "OPERATING" if r.get("is_operation") else "CONSTRUCTION", r.get("period")))
    for r in sponsor_rows:
        assign_bucket("spon", r, slot(r.get("date"), r.get("axis_kind"), r.get("period")))
    for r in loan_rows:
        assign_bucket("loan", r, slot(r.get("date"), r.get("axis_kind"), None))

    ordered_keys = sorted(timeline.keys())
    if not ordered_keys:
        return {"id": "equity_shl", "title": "Equity & SHL", "available": False, "columns": [], "rows": []}

    ordered = [timeline[k] for k in ordered_keys]
    cols = [
        {
            "index": n if s["axis"] == "CONSTRUCTION" and n == 0 else s["index"],
            "date": s["date"],
            "label": period_label(s["date"]),
            "year0": (n == 0 and s["axis"] == "CONSTRUCTION"),
        }
        for n, s in enumerate(ordered)
    ]
    col_dates = [s["date"] for s in ordered]

    has_sweep = any(_num(s["dist"].get("cash_sweep_keur")) is not None for s in ordered)
    dist_rows_spec: list[tuple[str, str, str, str, bool, str]] = [
        ("dist", "cf_after_reserves_keur", "Cash flow after reserves", "cf_after_reserves_keur", False, "sum"),
        ("dist", "distribution_keur", "Distribution", "distribution_keur", True, "sum"),
        ("dist", "dsra_balance_keur", "DSRA balance", "dsra_balance_keur", False, "last"),
    ]
    if has_sweep:
        dist_rows_spec.append(("dist", "cash_sweep_keur", "Cash sweep", "cash_sweep_keur", False, "sum"))

    section_specs: list[tuple[str, str, list[tuple[str, str, str, str, bool, str]]]] = [
        ("sec_dist_dsra", "Distribution Waterfall & DSRA", dist_rows_spec),
        (
            "sec_shl_roll",
            "Shareholder Loan (SHL) Schedule",
            [
                ("loan", "shl_opening_keur", "SHL Opening Balance", "shl_opening_keur", False, "first"),
                ("loan", "shl_draw_keur", "SHL Cash Draw", "shl_draw_keur", False, "sum"),
                ("loan", "shl_pik_keur", "SHL PIK Capitalization (Non-Cash +)", "shl_pik_keur", False, "sum"),
                ("loan", "shl_principal_keur", "SHL Principal Repaid (-)", "shl_principal_keur", False, "sum"),
                ("loan", "shl_closing_keur", "SHL Closing Balance", "shl_closing_keur", True, "last"),
                ("spon", "shl_cash_interest_receipt_keur", "SHL Cash Interest Paid (Separate from Principal)", "shl_cash_interest_receipt_keur", False, "sum"),
            ],
        ),
        (
            "sec_sponsor_cf",
            "Legal Equity & Sponsor Cash Flows",
            [
                ("spon", "share_capital_contribution_keur", "Share capital contribution", "share_capital_contribution_keur", False, "sum"),
                ("spon", "share_premium_contribution_keur", "Share premium contribution", "share_premium_contribution_keur", False, "sum"),
                ("spon", "additional_equity_contribution_keur", "Additional equity contribution", "additional_equity_contribution_keur", False, "sum"),
                ("spon", "shl_cash_contribution_keur", "SHL cash contribution", "shl_cash_contribution_keur", False, "sum"),
                ("spon", "legal_equity_distribution_keur", "Legal equity dividends", "legal_equity_distribution_keur", True, "sum"),
                ("spon", "pure_equity_net_cashflow_keur", "Pure Equity Net Cash Flow", "pure_equity_net_cashflow_keur", True, "sum"),
                ("spon", "total_sponsor_net_cashflow_keur", "Total Sponsor Net Cash Flow", "total_sponsor_net_cashflow_keur", True, "sum"),
            ],
        ),
    ]

    annual_years: list[str] = []
    for d in col_dates:
        yr = d[:4] if len(d) >= 4 and d[:4].isdigit() else ""
        if yr and yr not in annual_years:
            annual_years.append(yr)
    ann_cols = [{"index": i, "date": yr, "label": yr, "year0": False} for i, yr in enumerate(annual_years)]

    bucket_masks = {
        b: [bool(s[b]) or (b in s["_dup"]) for s in ordered]
        for b in ("dist", "spon", "loan")
    }
    rows_out: list[dict[str, Any]] = []
    ann_rows: list[dict[str, Any]] = []
    sections: list[dict[str, Any]] = []

    for sec_id, sec_label, specs in section_specs:
        row_keys: list[str] = []
        for bucket, key, label, field, total, mode in specs:
            vals = [_num(s[bucket].get(field)) for s in ordered]
            rows_out.append(_build_period_row(key, label, vals, total=total))
            ann_vals = _agg_annual_values(vals, col_dates, annual_years, mode=mode, applicable=bucket_masks[bucket])
            ann_rows.append(_build_period_row(key, label, ann_vals, total=total))
            row_keys.append(key)
        if row_keys:
            sections.append({"id": sec_id, "label": sec_label, "row_keys": row_keys})

    return {
        "id": "equity_shl",
        "title": "Equity & SHL",
        "available": True,
        "columns": cols,
        "rows": rows_out,
        "sections": [dict(s, row_keys=list(s["row_keys"])) for s in sections],
        "note": "Period-aligned Distribution waterfall, SHL principal roll-forward (Opening + Draws + Non-Cash PIK - Principal Repaid = Closing; cash interest shown separately), and Equity / Sponsor cash flows.",
        "annual": {
            "id": "equity_shl-annual",
            "title": "Equity & SHL",
            "available": bool(ann_cols),
            "columns": ann_cols,
            "rows": ann_rows,
            "sections": [dict(s, row_keys=list(s["row_keys"])) for s in sections],
            "note": "Canonical annual view · flows summed; opening SHL first period in year; closing SHL/DSRA year-end.",
        },
    }


def _returns_section(rr: Any, ws: Any, is_stale: bool) -> dict[str, Any]:
    projection = build_returns_projection(rr, ws, runtime_is_stale=is_stale)
    sponsor = thaw_runtime_payload(getattr(rr, "sponsor_schedule", None) or {})
    loan_rows = tuple(dict(r) for r in (sponsor.get("loan_balance_periods") or ()) if isinstance(r, Mapping))
    metrics = [{"label": m.label, "display": m.display, "available": m.value is not None, "source": m.source}
               for m in projection.metrics]

    def period_table(table_id: str, title: str, rows: Sequence[Mapping[str, Any]], spec: Sequence[tuple]) -> dict[str, Any]:
        if not rows:
            return {"id": table_id, "title": title, "available": False, "columns": [], "rows": []}
        cols = [{"index": int(r["period"]) if isinstance(r.get("period"), (int, float)) else n, "date": str(r.get("date") or ""),
                 "label": period_label(r.get("date")), "year0": False} for n, r in enumerate(rows)]
        return {"id": table_id, "title": title, "available": True, "columns": cols,
                "rows": [{"key": key, "label": label, "unit": "keur", "total": total,
                          "cells": [_cell(r.get(key)) for r in rows]} for key, label, total in spec]}

    distributions = period_table("distributions", "Distribution waterfall", projection.distribution_rows, (
        ("cf_after_reserves_keur", "Cash flow after reserves", False), ("distribution_keur", "Distribution", True),
        ("dsra_balance_keur", "DSRA balance", False)))
    sponsor_tbl = period_table("sponsor", "Sponsor cash flows", projection.sponsor_rows, (
        ("share_capital_contribution_keur", "Share capital contribution", False),
        ("share_premium_contribution_keur", "Share premium contribution", False),
        ("additional_equity_contribution_keur", "Additional equity contribution", False),
        ("shl_principal_receipt_keur", "SHL principal receipt", False),
        ("shl_cash_interest_receipt_keur", "SHL cash interest receipt", False),
        ("legal_equity_distribution_keur", "Legal equity distribution", True)))
    equity_shl = _build_equity_shl_table(projection.distribution_rows, projection.sponsor_rows, loan_rows)
    return {"available": projection.has_runtime, "metrics": metrics, "distributions": distributions,
            "sponsor": sponsor_tbl, "equity_shl": equity_shl,
            "sponsor_source": projection.sponsor_source, "distribution_source": projection.distribution_source}


def _integrity(report: Optional[Mapping[str, Any]], financial_statements: Any = None) -> dict[str, Any]:
    if not isinstance(report, Mapping) or not report.get("checks"):
        return {"status": "UNAVAILABLE", "label": "Run Integrity not available", "counts": {}, "failures": []}
    overall = str(report.get("overall") or "")
    status = overall if overall in ("PASS", "FAIL", "INCOMPLETE") else "UNAVAILABLE"
    failures = [{"id": c.get("check_id"), "title": c.get("title"), "reason": c.get("reason_code")}
                for c in report.get("checks", ()) if c.get("status") == "FAIL"]
    view = {"status": status, "label": f"Run Integrity {status}", "counts": dict(report.get("counts") or {}),
            "failures": failures}
    use = report.get(STORAGE_STATEMENT_USE)
    if isinstance(use, Mapping):
        # Compact qualification in Statements and History. Model checks carry the period evidence.
        view[STORAGE_STATEMENT_USE] = {key: use[key] for key in ("status", "reason_codes", "message")}
    shortfall = dated_unfunded_cash(report.get(FIRST_UNFUNDED_CASH), financial_statements)
    if shortfall:
        view[FIRST_UNFUNDED_CASH] = shortfall
    return view


UNAVAILABLE_LABEL = "UNAVAILABLE"


def _identity(rr: Any, ws: Any, scenario_label: Optional[str]) -> dict[str, Any]:
    """Committed Run identity.  The scenario label is proven by the authorized request layer
    (``resolve_last_run_scenario``); a label that could not be proven is UNAVAILABLE — never Base Case, never the
    active Working Copy scenario, never a name read from the Run's own identity blob."""
    identity = getattr(ws, "last_runtime_identity", None)
    identity = identity if isinstance(identity, Mapping) else {}
    label = scenario_label.strip() if isinstance(scenario_label, str) and scenario_label.strip() else None
    ran_at = (getattr(rr, "ran_at", "") or "")
    return {"snapshot_id": getattr(rr, "snapshot_id", "") or "", "ran_at": ran_at[:19].replace("T", " "),
            "composite_hash": getattr(ws, "last_runtime_composite_hash", "") or "",
            "scenario": label or UNAVAILABLE_LABEL, "scenario_proven": label is not None,
            "engine_version": str(identity.get("engine_version") or "")}


def build_output_workspace(*, runtime_result: Any, workspace: Any, freshness: Any,
                           last_run_scenario: Optional[str],
                           integrity_report: Optional[Mapping[str, Any]] = None,
                           statement_projection: Any = None) -> dict[str, Any]:
    """Compact, template-ready projection of the Statements & Debt workspace."""
    state = getattr(getattr(freshness, "state", None), "value", None)
    state = state if state in ("CURRENT", "STALE") else "NOT_RUN"
    if runtime_result is None or state == "NOT_RUN":
        return {"state": "NOT_RUN", "identity": None, "integrity": _integrity(None), "reconciliation": None,
                "statements": [], "cfads": None, "debt": None, "returns": None}
    fs = thaw_runtime_payload(getattr(runtime_result, "financial_statements", None) or {}) or {}
    summary = thaw_runtime_payload(getattr(runtime_result, "runtime_summary", None) or {}) or {}
    debt_schedule = thaw_runtime_payload(getattr(runtime_result, "debt_schedule", None) or {}) or {}
    pnl_periods = (fs.get("pnl") or {}).get("periods")
    bs_periods = (fs.get("balance_sheet") or {}).get("periods")
    pf_periods = (fs.get("pf_cash_waterfall") or {}).get("periods")
    from app.v2.statement_presentation import financial_statement_tables, statements_from_run
    statements = (financial_statement_tables(statement_projection, payload=fs, runtime_result=runtime_result) if statement_projection is not None
                  else statements_from_run(runtime_result, state == "STALE"))
    balance = _balance_check(statements[1]) if statements[1]["available"] else {
        "state": "UNAVAILABLE", "label": "Balance sheet not persisted by this Run"}
    sponsor_schedule = thaw_runtime_payload(getattr(runtime_result, "sponsor_schedule", None) or {}) or {}
    ie = thaw_runtime_payload(getattr(workspace, "last_integrity_evidence", None) or {}) or {}
    debt = _debt_section(summary, debt_schedule, pf_periods, pnl_periods, sponsor_schedule, integrity_evidence=ie)
    service = debt.get("service_check", {"state": "NOT_APPLICABLE"})
    integrity = _integrity(integrity_report, fs)
    statement_use = integrity.get(STORAGE_STATEMENT_USE) or {}
    if "BALANCE_SHEET_IMBALANCE" in statement_use.get("reason_codes", ()) and balance["state"] != "BREAK":
        # Rounded display tolerance cannot overrule the committed full-precision Storage failure.
        balance.update(state="BREAK", label="The full-precision Run Integrity balance-sheet check failed.")
    checks = [balance] + ([service] if service.get("state") != "NOT_APPLICABLE" else [])
    if statement_use.get("status") == "DIAGNOSTIC_ONLY" or any(c["state"] == "BREAK" for c in checks):
        overall = "BREAK"
    elif statement_use or any(c["state"] == "UNAVAILABLE" for c in checks):
        overall = "UNVERIFIED"
    else:
        overall = "RECONCILED"
    identity = _identity(runtime_result, workspace, last_run_scenario)
    from app.v2.statement_drilldown import build_statement_drilldown, input_context
    from app.workbook.runtime_authority import RunContext, resolve_run_status_dimensions
    # Four independent dimensions of the displayed Run (SC-03).  Input freshness is the canonical state above; engine
    # currency compares the engine identity the Run itself committed with the running engine; Integrity is the Run's own
    # verdict.  None of them is derived from another.
    dimensions = resolve_run_status_dimensions(
        run_context=RunContext.LAST_RUN, input_freshness=state, integrity=integrity["status"],
        identity=getattr(workspace, "last_runtime_identity", None),
        replay_metadata=getattr(workspace, "replay_metadata", None))
    drill_context = input_context(run_context="LAST_RUN", freshness_state=state)
    audit = summary.get("revenue_multistream_audit") if isinstance(summary, Mapping) else None
    return {
        "status_dimensions": dimensions.to_dict(),
        "drilldown": {"context": drill_context, "statements": build_statement_drilldown(
            statements, multistream_audit=audit, context=drill_context)},
        "state": state, "identity": identity, "integrity": integrity,
        "reconciliation": {"overall": overall, "checks": [{"name": n, **c} for n, c in
                           zip(["Balance sheet check", "Facility service vs PF waterfall"], checks)]},
        "statements": statements, "cfads": _cfads_table(pf_periods, debt_schedule.get("periods")),
        "debt": debt, "returns": _returns_section(runtime_result, workspace, state == "STALE"),
        "construction_bridge": fs.get("construction_bridge") if isinstance(fs.get("construction_bridge"), Mapping) else None,
        "banner": (f"STALE — showing the PRIOR Last Run ({identity['ran_at']} · snapshot {identity['snapshot_id'][:22]} · "
                   f"{identity['scenario']}). The Working Copy changed after it; these values are not the current inputs."
                   if state == "STALE" else ""),
    }


def build_output_workspace_safe(**kwargs: Any) -> dict[str, Any]:
    try:
        return build_output_workspace(**kwargs)
    except Exception:  # noqa: BLE001 - presentation adapter fails closed, never fabricates
        return {"state": "UNAVAILABLE", "identity": None, "integrity": _integrity(None), "reconciliation": None,
                "statements": [], "cfads": None, "debt": None, "returns": None,
                "message": "The persisted Run evidence could not be projected; nothing is estimated."}


__all__ = ["build_output_workspace", "build_output_workspace_safe", "fmt_number", "period_label"]
