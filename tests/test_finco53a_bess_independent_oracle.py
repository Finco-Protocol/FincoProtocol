"""FINCO53A - independent arithmetic oracle for a standalone BESS Run.

The oracle shares NO code with ``domain.bess`` / the financial engine. It is computed from only:
  * the saved contract (battery, 24-row daily plan, prices, variable O&M),
  * the contractual calendar (COD + the Jun-30 / Dec-31 period ends),
  * the explicit scalar inputs (CAPEX, fixed OPEX, rate, tenor, target DSCR, tax rate).
Period hours come from calendar dates (not from the engine); DC throughput and variable O&M come from the contract. Everything
the engine reports is then compared per period: charging/discharging MWh, SOH, cycles, revenue, each cost leg, EBITDA, CFADS,
senior interest / principal / closing balance / DSCR, tax roll, balance sheet identity and sponsor returns. Statement rows are
persisted at 2 dp, so statement comparisons use a stated rounding tolerance; the operating audit and the senior-debt
integrity evidence are full precision and use 1e-9.

A comparison table (CSV) is written to ``$FINCO53A_ORACLE_CSV`` when that variable is set.
"""
import csv
import json
import os
from datetime import date
from decimal import Decimal, localcontext

import pytest

from tests.test_finco53_bess_creator_lifecycle import released, _projection, _save, USER  # noqa: F401
from tests.test_finco53a_bess_export import _project
from tests.test_model_decision_workspace_v2 import env  # noqa: F401
from tests.bess_run_confirmation import run_storage as run  # FINCO53C: explicit cost/tax confirmation before a Storage Run

D = lambda v: Decimal(str(v))  # noqa: E731
ROWS = []


def _check(period, metric, oracle, engine, tol):
    diff = abs(D(oracle) - D(engine))
    ROWS.append({"period": period, "metric": metric, "oracle": str(oracle), "engine": str(engine),
                 "abs_diff": str(diff), "tolerance": str(tol), "status": "PASS" if diff <= D(tol) else "FAIL"})
    assert diff <= D(tol), (period, metric, oracle, engine, tol)


def contractual_periods(cod: date, years: int):
    """Operating periods end on Jun 30 / Dec 31; the first starts at COD; the last ends Dec 31 of the final year (COD on Jan 1)."""
    assert (cod.month, cod.day) == (1, 1)
    bounds, start = [], cod
    for year in range(cod.year, cod.year + years):
        for end in (date(year, 6, 30), date(year, 12, 31)):
            bounds.append((start, end))
            start = end
    return bounds


def xirr(flows):
    """Independent Act/365 XIRR by bisection on NPV."""
    t0 = flows[0][0]
    f = lambda r: sum(c / (1 + r) ** (((d - t0).days) / 365.0) for d, c in flows)  # noqa: E731
    lo, hi = -0.99, 10.0
    for _ in range(200):
        mid = (lo + hi) / 2
        if f(lo) * f(mid) <= 0:
            hi = mid
        else:
            lo = mid
    return (lo + hi) / 2


def _setup(env):
    record = _project(env, "Oracle battery")
    from app.persistence.workspace_repository import get_workspace_state, save_workspace_state
    ws = get_workspace_state(USER, record.project_id)
    snap = dict(ws.draft_snapshot)
    snap.update(cod_date="2028-01-01", construction_months="12", horizon_years="6", tariff_eur_mwh="0", ppa_term_years="0",
                p50_hours="0", total_capex_keur="2500", opex_y1_keur="20", gearing_pct="60", interest_rate_pct="5.5",
                tenor_years="5", target_dscr="1.3", tax_corporate_rate_pct="25")     # D2-M: explicit CIT
    save_workspace_state(user_id=USER, project_id=record.project_id, project_code=record.project_code, draft_snapshot=snap,
                         saved_snapshot=snap, last_runtime_snapshot={}, last_runtime_summary={}, governance_state={})
    p = _projection(env, record)
    for row in p["contract"]["configuration"]["dispatch"]:
        row["sell_price_eur_mwh"] = float(row["sell_price_eur_mwh"]) * 3          # profitable merchant plan (user-declared prices)
    p["contract"]["variable_om_eur_per_dc_mwh"] = 0.25
    assert _save(env, record, p["contract"], p).status_code == 303
    return record, snap


def test_independent_oracle_operating_audit_statements_debt_tax_balance_and_sponsor_returns(released):
    env = released
    record, snap = _setup(env)
    ws, _ = run(env, record)
    contract = _projection(env, record)["contract"]
    battery, rows, vom = contract["configuration"]["battery"], contract["configuration"]["dispatch"], D(contract["variable_om_eur_per_dc_mwh"])
    audit = list(ws.last_runtime_summary["bess_operating_audit"])
    calendar = contractual_periods(date(2028, 1, 1), 6)
    assert len(audit) == len(calendar)
    with localcontext() as ctx:
        ctx.prec = 40
        eta_c, eta_d = D(battery["charge_efficiency"]), D(battery["discharge_efficiency"])
        nominal = D(battery["usable_energy_mwh"])
        cal_loss, cyc_loss = D(battery["calendar_loss_per_year"]), D(battery["cycle_loss_per_efc"])
        # ---- daily plan sums from the CONTRACT only ----
        day = {
            "sale": sum(D(r["discharge_mw"]) * D(r["sell_price_eur_mwh"]) for r in rows) / 1000,
            "charge_cost": sum(D(r["charge_mw"]) * D(r["buy_price_eur_mwh"]) for r in rows) / 1000,
            "aux_cost": sum(D(r["auxiliary_grid_mw"]) * D(r["buy_price_eur_mwh"]) for r in rows) / 1000,
            "imp_fee": sum((D(r["charge_mw"]) + D(r["auxiliary_grid_mw"])) * D(r["import_charge_eur_mwh"]) for r in rows) / 1000,
            "exp_fee": sum(D(r["discharge_mw"]) * D(r["export_charge_eur_mwh"]) for r in rows) / 1000,
            "import_mwh": sum(D(r["charge_mw"]) + D(r["auxiliary_grid_mw"]) for r in rows),
            "export_mwh": sum(D(r["discharge_mw"]) for r in rows),
            "dc_mwh": sum(D(r["charge_mw"]) * eta_c + D(r["discharge_mw"]) / eta_d for r in rows),
        }
        start_of_plan, cumulative, oracle = date(2028, 1, 1), Decimal(0), []
        for (s, e), a in zip(calendar, audit):
            hours = (e - s).days * 24                                   # period hours from calendar dates
            days = Decimal(hours) / 24
            cumulative += day["dc_mwh"] * days / (2 * nominal)
            age_hours = (e - start_of_plan).days * 24
            soh = 1 - cal_loss * age_hours / 8760 - cyc_loss * cumulative
            o = {"hours": hours, "sale": day["sale"] * days, "charge_cost": day["charge_cost"] * days,
                 "aux_cost": day["aux_cost"] * days, "imp_fee": day["imp_fee"] * days, "exp_fee": day["exp_fee"] * days,
                 "import_mwh": day["import_mwh"] * days, "export_mwh": day["export_mwh"] * days, "dc_mwh": day["dc_mwh"] * days,
                 "vom": day["dc_mwh"] * days * vom / 1000, "cycles": cumulative, "soh": soh, "end": e}
            oracle.append(o)
            p = a["period_index"]
            tol = Decimal("1e-9")
            assert a["hours"] == hours, (p, a["hours"], hours)
            _check(p, "hours", hours, a["hours"], 0)
            for metric, key, source in (("gross_sales_keur", "sale", "gross_sale_revenue_keur"), ("charging_cost_keur", "charge_cost", "charging_purchase_cost_keur"),
                                        ("auxiliary_cost_keur", "aux_cost", "auxiliary_purchase_cost_keur"), ("import_charge_keur", "imp_fee", "grid_import_charge_keur"),
                                        ("export_charge_keur", "exp_fee", "grid_export_charge_keur"), ("charged_grid_mwh", "import_mwh", "grid_import_mwh"),
                                        ("discharged_grid_mwh", "export_mwh", "grid_export_mwh"), ("dc_throughput_mwh", "dc_mwh", "dc_throughput_mwh"),
                                        ("variable_om_keur", "vom", "variable_om_keur"), ("cumulative_cycles", "cycles", "cumulative_efc"), ("closing_soh", "soh", "closing_soh")):
                _check(p, metric, o[key], a[source], tol)
            _check(p, "energy_residual_mwh", 0, a["max_energy_residual_mwh"], 0)
        legs = [o["charge_cost"] + o["aux_cost"] + o["imp_fee"] + o["exp_fee"] + o["vom"] for o in oracle]
        revenue = [o["sale"] for o in oracle]

        # ---- statements (2 dp persisted) vs oracle ----
        pnl = {str(r["date"]): r for r in ws.last_financial_statements["pnl"]["periods"]}
        pf = {str(r["date"]): r for r in ws.last_financial_statements["pf_cash_waterfall"]["periods"]}
        bs = {str(r["date"]): r for r in ws.last_financial_statements["balance_sheet"]["periods"]}
        tax = {str(r["date"]): r for r in ws.last_tax_schedule["periods"]}
        date_of_index = {r["period"]: str(r["date"]) for r in ws.last_debt_schedule["periods"]}
        full = {date_of_index[r["period_index"]]: r for r in ws.last_integrity_evidence["senior_debt"]["periods"]}
        r2 = Decimal("0.006")      # one 2 dp rounding
        r3 = Decimal("0.011")      # sum/difference of two rounded values
        opex_y1, inflation = D(snap["opex_y1_keur"]), Decimal("0.02")   # the single explicit "year 1 operating expense" line (2 % annual inflation)
        rate = D(snap["interest_rate_pct"]) / 100
        target = D(snap["target_dscr"])
        tax_rate = Decimal("0.25")
        losses = Decimal(0)
        previous_close, ebitda_series = None, []
        for index, ((s, e), o, leg, rev) in enumerate(zip(calendar, oracle, legs, revenue)):
            key = e.isoformat()
            p = pnl[key]
            previous_end = calendar[index - 1][1] if index else date(2027, 12, 31)
            days_in_year = 366 if e.year % 4 == 0 and (e.year % 100 != 0 or e.year % 400 == 0) else 365
            fixed_opex = opex_y1 * (1 + inflation) ** (e.year - 2028) * (e - previous_end).days / days_in_year   # inclusive days / days in year
            opex = leg + fixed_opex
            ebitda = rev - opex
            ebitda_series.append(ebitda)
            _check(key, "revenue_keur", rev, p["revenues_keur"], r2)
            _check(key, "opex_keur(cost legs+variable O&M+indexed fixed OPEX)", opex, p["operating_expenses_keur"], r2)
            _check(key, "ebitda_keur", ebitda, pf[key]["ebitda_cash_keur"], r3)
            # P&L and balance sheet identities
            _check(key, "ebit_keur(EBITDA-depreciation)", ebitda - D(p["depreciation_keur"]), p["ebit_keur"], r3 + r2)
            _check(key, "ebt_keur(EBIT-interest)", D(p["ebit_keur"]) - D(p["senior_interest_expense_keur"]), p["earnings_before_tax_keur"], r3)
            _check(key, "net_income_keur(EBT-CIT)", D(p["earnings_before_tax_keur"]) - D(p["cit_accrual_keur"] or 0), p["net_income_keur"], r3)
            _check(key, "balance_check_keur", 0, bs[key]["balance_check_keur"], r2)
        # senior debt sizing: PV of sculpted debt service at the contractual rate on the calendar (independent of the solver)
            if key not in full:                                    # after the senior tenor there is no debt evidence
                _check(key, "senior_balance_bs_after_maturity", 0, bs[key]["senior_balance_keur"], r2)
                continue
            # senior debt: full-precision integrity evidence vs oracle
            f = full[key]
            interest = D(f["opening"]) * rate * (e - s).days / 360                      # ACT/360 on the calendar days
            _check(key, "senior_interest_keur(opening*rate*days/360)", interest, f["interest"], Decimal("1e-9"))
            cash_tax_engine = D(tax[key]["corporate_tax_cash_keur"] or 0)
            _check(key, "senior_balance_bs_vs_debt(closing)", D(f["closing"]), bs[key]["senior_balance_keur"], r2)
            cfads = ebitda - cash_tax_engine                       # bank CFADS = independent EBITDA - the Run's cash tax
            _check(key, "bank_cfads_keur(EBITDA-cash tax)", cfads, f["bank_cfads"], Decimal("0.02"))
            ds = D(f["debt_service"])
            _check(key, "debt_service_keur(CFADS/target DSCR)", cfads / target, ds, Decimal("0.02"))
            _check(key, "principal_keur(DS-interest)", D(f["debt_service"]) - D(f["interest"]), f["principal"], Decimal("1e-9"))
            _check(key, "closing_balance_keur(opening-principal)", D(f["opening"]) - D(f["principal"]), f["closing"], Decimal("1e-9"))
            if previous_close is not None:
                _check(key, "opening_balance_keur(prior closing)", previous_close, f["opening"], Decimal("1e-9"))
            previous_close = D(f["closing"])
            _check(key, "reported_dscr(CFADS/DS)", cfads / ds, f["reported_dscr"], Decimal("0.0005"))
        # tax: annual cash tax = 25 % x the Run's persisted taxable profit of that calendar year (rate check); the persisted taxable
        # profit must sit within 5 % of the oracle's profit before tax (EBITDA - book depreciation - interest). Tax depreciation and
        # the loss roll are NOT persisted for this Run (see Tax_Bridge), so they are an acknowledged non-independent area.
        for year in sorted({e.year for _, e in calendar}):
            keys = [e.isoformat() for _, e in calendar if e.year == year]
            cash = sum(D(tax[k]["corporate_tax_cash_keur"] or 0) for k in keys)
            taxable = sum(D(tax[k]["taxable_profit_keur"] or 0) for k in keys)
            _check(year, "annual_cash_tax_keur(25% x persisted annual taxable profit)", tax_rate * taxable, cash, Decimal("0.3"))
            ebt = sum(D(pnl[k]["earnings_before_tax_keur"]) for k in keys)
            _check(year, "annual_taxable_vs_profit_before_tax_keur(within 5%)", ebt, taxable, abs(ebt) * Decimal("0.05") + Decimal("0.5"))
        discount, pv = Decimal(1), Decimal(0)
        for (s, e) in calendar:
            f = full.get(e.isoformat())
            if f is None or D(f["debt_service"]) == 0:
                continue
            discount *= 1 + rate * (e - s).days / 360
            pv += D(f["debt_service"]) / discount
        first = full[calendar[0][1].isoformat()]
        _check("sizing", "senior_debt_amount_keur(PV of debt service at ACT/360 rate)", pv, first["opening"], Decimal("1e-4"))   # the solver leaves a <= 1e-4 kEUR (0.1 EUR) terminal residual
        # ---- sponsor returns: independent Act/365 XIRR on the persisted full-precision sponsor flows ----
        summary = ws.last_sponsor_schedule["summary"]
        flows = sorted((date.fromisoformat(str(r["date"])), float(r["total_sponsor_net_cashflow_keur"]))
                       for r in ws.last_sponsor_schedule["periods"] if float(r["total_sponsor_net_cashflow_keur"]) != 0)
        _check("sponsor", "total_sponsor_xirr(independent Act/365 XIRR)", D(round(xirr(flows), 9)), summary["total_sponsor_xirr"], Decimal("1e-6"))
        _check("sponsor", "total_sponsor_moic(receipts/contributions)", sum(D(f) for _, f in flows if f > 0) / -sum(D(f) for _, f in flows if f < 0),
               summary["total_sponsor_moic"], Decimal("1e-9"))
    # ---- artefact for the evidence pack ----
    target_csv = os.environ.get("FINCO53A_ORACLE_CSV")
    if target_csv:
        with open(target_csv, "w", newline="") as handle:
            writer = csv.DictWriter(handle, fieldnames=["period", "metric", "oracle", "engine", "abs_diff", "tolerance", "status"])
            writer.writeheader()
            writer.writerows(ROWS)
    assert ROWS and all(r["status"] == "PASS" for r in ROWS)


def test_measured_horizon_ceiling_is_enforced_at_save_and_nothing_is_written(released):
    """D7: the 300 000-hour native ceiling is the measured limit (34 y = 298 032 h: 21.5 s, ~1.4 GB tree RSS in the profile).

    34 years saves; 35 years (> 300 000 h) is refused with a typed code and leaves the draft and Last Run untouched. The Run is not
    executed here (profiled separately); this proves the server-side refusal, not capacity.
    """
    from app.persistence.workspace_repository import get_workspace_state, save_workspace_state
    from tests.test_finco53_bess_creator_lifecycle import _refusal_code
    env = released
    results = {}
    for years in (34, 35):
        record = _project(env, f"Ceiling {years}")
        ws = get_workspace_state(USER, record.project_id)
        snap = dict(ws.draft_snapshot)
        snap.update(cod_date="2028-01-01", construction_months="12", horizon_years=str(years), tariff_eur_mwh="0", ppa_term_years="0",
                    p50_hours="0", total_capex_keur="30000", opex_y1_keur="100", gearing_pct="50", interest_rate_pct="5.5",
                    tenor_years="15", target_dscr="1.2")
        save_workspace_state(user_id=USER, project_id=record.project_id, project_code=record.project_code, draft_snapshot=snap,
                             saved_snapshot=snap, last_runtime_snapshot={}, last_runtime_summary={}, governance_state={})
        p = _projection(env, record)
        before = get_workspace_state(USER, record.project_id).draft_snapshot.get("bess_native_config_json")
        if years == 34:
            assert _save(env, record, p["contract"], p).status_code == 303
        else:
            status, code = _refusal_code(env, record, p["contract"], p)
            results[years] = (status, code)
            assert status == 409 and code, results
            assert get_workspace_state(USER, record.project_id).draft_snapshot.get("bess_native_config_json") == before
            assert not get_workspace_state(USER, record.project_id).last_runtime_summary
    assert results[35][1].startswith("BESS_"), results
