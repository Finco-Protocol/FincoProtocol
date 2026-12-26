"""FINCO53A - standalone Storage/BESS evidence sheets for the Run reports (Last Run workbook and historical Run workbook).

READ-ONLY presentation over the frozen :class:`~app.export.run_evidence.RunEvidence` of ONE committed Run: the battery contract is the
contract the Run itself recorded (``bess_input_contract``) and the period table is the Run's own operating audit
(``bess_operating_audit``). Nothing is recalculated, defaulted or read from the Working Copy; missing evidence is ``NOT_AVAILABLE``
and a Run without a native BESS contract gets no BESS sheet at all. A single observational check compares the audit's gross sales with
the persisted total revenue of the same Run.
"""
from __future__ import annotations

import json
from decimal import Decimal, InvalidOperation
from typing import Any

from openpyxl import Workbook

from app.export import institutional_reporting_v2 as V2
from app.export.reporting_common import KEUR_FULL_FORMAT
from app.export.run_evidence import NOT_AVAILABLE, RunEvidence, number

SHEET_BESS_ASSUMPTIONS = "BESS_Assumptions"
SHEET_BESS_AUDIT = "BESS_Operating_Audit"
BESS_SHEETS = (SHEET_BESS_ASSUMPTIONS, SHEET_BESS_AUDIT)

_MWH = "#,##0.000"
_RATIO = "0.000000"
_BATTERY_ROWS = (
    ("discharge_power_mw", "Discharge power (MW)"), ("charge_power_mw", "Charge power (MW)"),
    ("grid_import_limit_mw", "Grid import limit (MW)"), ("grid_export_limit_mw", "Grid export limit (MW)"),
    ("installed_energy_mwh", "Installed energy (MWh)"), ("usable_energy_mwh", "Usable DC energy (MWh)"),
    ("duration_hours", "Duration (h)"), ("soc_min", "Minimum state of charge (fraction)"),
    ("soc_max", "Maximum state of charge (fraction)"), ("charge_efficiency", "Charge efficiency"),
    ("discharge_efficiency", "Discharge efficiency"), ("round_trip_efficiency", "Round-trip efficiency"),
    ("calendar_loss_per_year", "Calendar loss per year (fraction)"), ("cycle_loss_per_efc", "Cycle loss per full cycle (fraction)"),
    ("minimum_soh", "Minimum state of health"), ("useful_life_years", "Physical useful life (years)"),
    ("initial_energy_mwh", "Initial stored energy (MWh)"), ("terminal_energy_mwh", "Terminal stored energy (MWh)"),
)
_PLAN_COLUMNS = ("utc_hour", "charge_mw", "discharge_mw", "auxiliary_grid_mw", "buy_price_eur_mwh", "sell_price_eur_mwh",
                 "import_charge_eur_mwh", "export_charge_eur_mwh")
_AUDIT_COLUMNS = (
    ("period_index", "Period", None), ("cash_date", "Cash date", None), ("hours", "Hours", "0"),
    ("grid_import_mwh", "Charged: grid import MWh", _MWH), ("grid_export_mwh", "Discharged: grid export MWh", _MWH),
    ("dc_throughput_mwh", "DC throughput MWh", _MWH),
    ("gross_sale_revenue_keur", "Gross sales kEUR", KEUR_FULL_FORMAT),
    ("charging_purchase_cost_keur", "Charging purchases kEUR", KEUR_FULL_FORMAT),
    ("auxiliary_purchase_cost_keur", "Auxiliary purchases kEUR", KEUR_FULL_FORMAT),
    ("grid_import_charge_keur", "Import charges kEUR", KEUR_FULL_FORMAT),
    ("grid_export_charge_keur", "Export charges kEUR", KEUR_FULL_FORMAT),
    ("variable_om_keur", "Variable O&M kEUR", KEUR_FULL_FORMAT),
    ("net_after_variable_om_keur", "Net before fixed OPEX kEUR", KEUR_FULL_FORMAT),
    ("opening_energy_mwh", "Opening stored MWh", _MWH), ("closing_energy_mwh", "Closing stored MWh", _MWH),
    ("closing_soh", "Closing SOH", _RATIO), ("cumulative_efc", "Cumulative cycles", _RATIO),
    ("max_energy_residual_mwh", "Max energy residual MWh", "0.000000000"),
)
_HOURS_COLUMNS = (("first_hour_utc", "First working hour (UTC)", None), ("last_hour_utc", "Last working hour (UTC)", None))
_TOTAL_KEYS = ("hours", "grid_import_mwh", "grid_export_mwh", "dc_throughput_mwh", "gross_sale_revenue_keur",
               "charging_purchase_cost_keur", "auxiliary_purchase_cost_keur", "grid_import_charge_keur",
               "grid_export_charge_keur", "variable_om_keur", "net_after_variable_om_keur")
_RECONCILIATION_TOLERANCE_KEUR = 0.02    # persisted period figures are rounded to 2 dp (same tolerance family as the V3 register)


def _dec(value: Any) -> Decimal | None:
    """The audit stores exact decimals as strings: parse them exactly; absent / non-numeric stays None (never zero)."""
    if value is None or isinstance(value, bool):
        return None
    try:
        out = Decimal(str(value))
    except (InvalidOperation, ValueError):
        return None
    return out if out.is_finite() else None


def _cell_number(value: Any):
    d = _dec(value)
    return float(d) if d is not None else NOT_AVAILABLE


def bess_evidence(ev: RunEvidence) -> tuple[dict, list[dict]] | None:
    """(contract, audit rows) of the Run's own committed BESS evidence, or None when the Run has no native BESS contract."""
    rs = ev.runtime_summary or {}
    audit, raw = rs.get("bess_operating_audit"), rs.get("bess_input_contract")
    if not isinstance(audit, list) or not audit or not raw:
        return None
    try:
        contract = json.loads(raw) if isinstance(raw, str) else dict(raw)
    except (TypeError, ValueError):
        return None
    rows = [row for row in audit if isinstance(row, dict)]
    return (contract, rows) if rows and isinstance(contract, dict) and isinstance(contract.get("configuration"), dict) else None


def is_bess_run(ev: RunEvidence) -> bool:
    return bess_evidence(ev) is not None


def write_bess_sheets(wb: Workbook, ev: RunEvidence) -> list[str]:
    found = bess_evidence(ev)
    if found is None:
        return []
    contract, audit = found
    config = contract["configuration"]
    battery = config.get("battery") or {}

    sh = wb.create_sheet(SHEET_BESS_ASSUMPTIONS)
    cur = V2._Cursor(sh, ev, "Storage / BESS assumptions -- the contract this Run used",
                     "The battery contract recorded by the Run itself; not the current Working Copy. User-declared, not a forecast.")
    cur.section("Basis")
    cur.kv([
        ("Revenue authority", "Native BESS dispatch plan", "run evidence",
         "FINCO neither forecasts prices nor optimises dispatch; every price, power and charge is a user input."),
        ("Dispatch mode", config.get("dispatch_mode"), "run evidence", ""),
        ("Plan window start (UTC)", config.get("start"), "run evidence", ""),
        ("Plan window end (UTC, exclusive)", config.get("end"), "run evidence", ""),
        ("Plan source reference", config.get("source_ref"), "run evidence", "Free text declared by the user."),
        ("Variable O&M (EUR per DC MWh)", contract.get("variable_om_eur_per_dc_mwh"), "run evidence", "Explicit input (0 is a declared value)."),
    ])
    rs = ev.runtime_summary or {}
    structure = rs.get("bess_financing_structure") if isinstance(rs.get("bess_financing_structure"), dict) else {}
    cur.section("Financing structure and confirmed cost / tax inputs of this Run")
    if structure.get("mode") == "ALL_EQUITY":
        statuses = structure.get("metric_status") or {}
        cur.kv([
            ("Financing structure", "ALL_EQUITY -- no Senior facility", "run evidence",
             "Explicit Storage selection saved with 0% gearing; never inferred from failed debt sizing."),
            ("Senior facility / schedule", "NONE", "run evidence", "No Senior debt, interest, fees or DSRA exist for this Run."),
            ("Sources", structure.get("sources", NOT_AVAILABLE), "run evidence", ""),
            ("Project IRR basis", structure.get("project_irr_basis", NOT_AVAILABLE), "run evidence", ""),
            ("Equity IRR basis", structure.get("equity_irr_basis", NOT_AVAILABLE), "run evidence", ""),
        ] + [(f"{key} (coverage / lender metric)", "n/a", statuses.get(key, "NOT_APPLICABLE_NO_SENIOR_DEBT"),
              "Not applicable: there is no Senior debt to cover (never 0, infinity or compliant).") for key in sorted(statuses)])
    elif structure.get("mode") == "SENIOR_DEBT":
        cur.kv([("Financing structure", "SENIOR_DEBT -- Senior debt + sponsor equity (no shareholder loan)", "run evidence", "")])
    else:
        cur.kv([("Financing structure", NOT_AVAILABLE, "NOT_AVAILABLE", "This Run predates the recorded Storage financing structure.")])
    conf = rs.get("bess_run_confirmation") if isinstance(rs.get("bess_run_confirmation"), dict) else None
    if conf:
        cur.kv([
            ("Confirmed corporate income tax rate (%)", conf.get("effective_cit_rate_pct", conf.get("cit_rate_pct")), "run evidence",
             "Explicit user confirmation of the effective rate before Run; generic tax template, not a statutory regime."),
            ("Confirmed hard CAPEX (kEUR)", conf.get("hard_capex_total_keur"), "run evidence",
             "Itemized Storage cost lines (candidate labels; see below)." if conf.get("cost_mode") == "ITEMIZED"
             else "Total-only CAPEX/OPEX (cost categories not itemized for this Run)."),
            ("Confirmed fixed OPEX year 1 (kEUR)", conf.get("fixed_opex_y1_total_keur"), "run evidence", ""),
            ("Confirmed variable O&M (EUR per DC MWh)", conf.get("variable_om_eur_per_dc_mwh"), "run evidence", ""),
            ("Confirmation scope / digest", f"{conf.get('scope', 'base')} / {str(conf.get('digest', ''))[:16]}", "run evidence", ""),
        ])
    else:
        cur.kv([("Cost / tax confirmation", NOT_AVAILABLE, "NOT_AVAILABLE", "This Run predates the Storage cost/tax confirmation.")])
    _write_cost_lines(cur, rs.get("bess_cost_authority"))
    cur.section("Battery")
    cur.kv([(label, battery.get(key) if key in battery else NOT_AVAILABLE, "run evidence", "") for key, label in _BATTERY_ROWS])
    dispatch = config.get("dispatch") or []
    cur.section("Dispatch plan and prices")
    if config.get("dispatch_mode") == "FIXED_DAILY_PLAN" and 0 < len(dispatch) <= 48:
        cur.table(_PLAN_COLUMNS, [[row.get(k) for k in _PLAN_COLUMNS] for row in dispatch])
    else:
        by_column = isinstance(dispatch, dict)
        cur.note(f"An explicit hourly plan of {dispatch['hours'] if by_column else len(dispatch)} rows is part of the Run's contract record and is not reprinted here.")
        if by_column:
            cur.kv([("First hour (UTC)", dispatch["first_hour"], "run evidence", ""), ("End (UTC, exclusive)", config.get("end"), "run evidence", ""),
                    ("Hours with their own values", dispatch["hours"], "run evidence", "No hour is added, repeated or left out."),
                    ("Check value of the plan", dispatch["sha256"], "run evidence", "SHA-256 of all hours")])
    cur.section("Scope of this release (typed refusals, never approximated)")
    cur.table(("Excluded", "Behaviour"), [
        ("Augmentation / replacement events", "Refused at Save"),
        ("Non-zero initial or terminal stored energy", "Refused at Save (inventory accounting basis not approved)"),
        ("PPA, certificates or multistream revenue beside the battery", "Refused / neutralised before the engine"),
        ("Hybrid generation + storage; negative prices", "Refused"),
        ("LCOS", "Not available (no approved methodology)"),
    ])

    audit_sheet = wb.create_sheet(SHEET_BESS_AUDIT)
    cur = V2._Cursor(audit_sheet, ev, "Storage / BESS operating audit -- per period",
                     "The Run's own persisted audit. Gross sales and every purchase, auxiliary and network cost are shown separately; no spread is netted.")
    columns = _AUDIT_COLUMNS
    if any(row.get("battery_hours_method") for row in audit):      # a Run that includes the last day of operation
        columns = (*_AUDIT_COLUMNS[:3], *_HOURS_COLUMNS, *_AUDIT_COLUMNS[3:])
        cur.section("Working hours")
        cur.kv([("Method", audit[0]["battery_hours_method"], "run evidence", "Every day counts, from the first to the last day of operation."),
                ("First working hour (UTC)", audit[0]["first_hour_utc"], "run evidence", ""),
                ("Last working hour (UTC)", audit[-1]["last_hour_utc"], "run evidence", "")])
    cur.section("Operating audit by period (kEUR unless stated)")
    cur.table(tuple(h for _, h, _ in columns),
              [[(row.get(k) if k in ("period_index", "cash_date", "first_hour_utc", "last_hour_utc") else _cell_number(row.get(k))) if row.get(k) is not None else NOT_AVAILABLE
                for k, _, _ in columns] for row in audit],
              formats={i + 1: fmt for i, (_, _, fmt) in enumerate(columns) if fmt})
    complete = {k: all(_dec(row.get(k)) is not None for row in audit) for k in _TOTAL_KEYS}
    totals = {k: (float(sum((_dec(row.get(k)) for row in audit), Decimal(0))) if complete[k] else NOT_AVAILABLE) for k in _TOTAL_KEYS}
    cur.section("Totals (PRESENTATION_ARITHMETIC over the persisted periods above)")
    cur.kv([(label, totals[key], "PRESENTATION_ARITHMETIC", "") for key, label, _ in _AUDIT_COLUMNS if key in totals])
    persisted = number((ev.runtime_summary or {}).get("total_revenue_keur"))
    cur.section("Observational check (changes no figure)")
    if persisted is None or totals["gross_sale_revenue_keur"] == NOT_AVAILABLE:
        cur.kv([("Audit gross sales vs persisted total revenue", NOT_AVAILABLE, "OBSERVATIONAL_CHECK",
                 "The Run did not persist a total revenue figure.")])
    else:
        diff = totals["gross_sale_revenue_keur"] - persisted
        cur.kv([("Audit gross sales total (kEUR)", totals["gross_sale_revenue_keur"], "OBSERVATIONAL_CHECK", ""),
                ("Persisted total revenue (kEUR)", persisted, "OBSERVATIONAL_CHECK", ""),
                ("Difference (kEUR)", diff, "OBSERVATIONAL_CHECK",
                 ("PASS" if abs(diff) <= _RECONCILIATION_TOLERANCE_KEUR + 0.005 * len(audit) else "FAIL")
                 + f" (tolerance {_RECONCILIATION_TOLERANCE_KEUR} + 0.005 per period)")])
    return list(BESS_SHEETS)


def _write_cost_lines(cur, record) -> None:
    """FINCO53D: the cost lines THIS Run used (its own persisted record; never the current Working Copy)."""
    cur.section("Hard CAPEX and fixed OPEX lines of this Run")
    if not isinstance(record, dict):
        cur.kv([("Cost lines", NOT_AVAILABLE, "NOT_AVAILABLE", "This Run predates the recorded Storage cost lines.")])
        return
    cur.kv([
        ("Cost authority", f"{record.get('mode')} -- {record.get('authority')}", "run evidence", record.get("limitation") or ""),
        ("Tax depreciation basis", "Book life (straight line)", "run evidence", record.get("tax_life_disclosure") or ""),
        ("Payment / indexation convention", "Per construction period / annual", "run evidence", record.get("timing_disclosure") or ""),
    ])
    cur.table(("Hard CAPEX line", "Amount kEUR", "Asset class", "Book life (years)", "Depreciable", "Payment % by construction period"),
              [[r.get("name"), _cell_number(r.get("amount_keur")), r.get("asset_class"),
                r.get("book_life_years") if r.get("book_life_years") is not None else "asset-class table",
                "yes" if r.get("is_depreciable") else "no",
                " / ".join(f"{float(w):g}" for w in (r.get("payment_weights_pct") or []))] for r in record.get("capex") or []])
    cur.table(("Fixed OPEX line", "Year-1 kEUR per year", "Indexation % per year"),
              [[r.get("name"), _cell_number(r.get("y1_amount_keur")), r.get("indexation_pct")] for r in record.get("fixed_opex") or []])
    excluded = record.get("excluded_dispatch_costs") or []
    if excluded:
        cur.note("Not cost lines (already in the battery contract / dispatch plan): " + "; ".join(excluded) + ".")
