"""FINCO57: Immutable Solar/Wind Run revenue breakdown & read-only statement projection.

Rules:
- Captures persisted per-period PPA, merchant, CO2 certificate, and balancing
  amounts from the exact committed Run inputs (verifying period-by-period
  reconciliation against ``clean_run.g2c_result.operating_result.periods``).
- Read-only statement/export consumers read ONLY this persisted Run evidence.
- Older/historical Runs without ``revenue_breakdown`` return ``None`` (never
  recomputed, never coerced to zero).
- Annual aggregation sums flow lines ONLY for complete calendar years; incomplete
  stub calendar years remain ``None`` (unavailable), and prices are shown in
  annual view only when uniform across all periods of a complete year.
"""
from __future__ import annotations

import calendar
import json
import math
from typing import Any, Mapping, Optional, Sequence

REVENUE_BREAKDOWN_SCHEMA = "finco-revenue-breakdown-v1"


def _num(value: Any) -> Optional[float]:
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        return None
    f = float(value)
    return f if math.isfinite(f) else None


def build_run_revenue_breakdown(
    effective_inputs: Any,
    clean_run: Any,
    *,
    project_type: str = "",
) -> dict[str, Any] | None:
    """Assemble immutable persisted revenue breakdown for a Solar/Wind Run."""
    ptype = (project_type or "").strip().lower()
    if ptype and ptype not in ("solar", "wind"):
        return None
    if clean_run is None:
        return None
    tech = getattr(effective_inputs, "technical", None)
    if tech is not None and (getattr(tech, "bess_enabled", False) or getattr(tech, "bess_native_config_json", "")):
        return None

    from financial_engine.adapters.project_inputs import from_project_inputs
    from financial_engine.orchestrator import _build_period_engine
    from finco_core.engine.date_authority import date_authority_active, legacy_operating_intervals
    from finco_core.revenue.generation import revenue_decomposition_schedule

    engine = _build_period_engine(
        from_project_inputs(effective_inputs),
        contract_config_json=getattr(effective_inputs.revenue, "multistream_config_json", ""),
    )
    decomps = revenue_decomposition_schedule(effective_inputs, engine)
    dated = date_authority_active(effective_inputs) and engine.dated_life_end_exclusive is not None
    intervals = legacy_operating_intervals(engine, effective_inputs.info.cod_date) if dated else {}

    # Canonical per-period revenue from the SAME committed clean run (read-only).
    _op_sched = clean_run.g2c_result.financing_result.project_model_result.operating_schedules
    engine_revenue_by_idx: dict[int, float] = {
        int(i): float(v) for i, v in zip(_op_sched.period_indices, _op_sched.revenue_keur, strict=True)
    }

    # Determine complete calendar years (days covered == full calendar year days, >= 1 period).
    days_by_year: dict[int, int] = {}
    for p_meta in engine.periods():
        if not p_meta.is_operation:
            continue
        if dated and p_meta.index in intervals:
            iv = intervals[p_meta.index]
            # Split across Jan 1 boundaries if an interval crosses calendar years.
            cur = iv.start
            while cur < iv.end_exclusive:
                yr_end = cur.replace(year=cur.year + 1, month=1, day=1)
                seg_end = min(iv.end_exclusive, yr_end)
                days_by_year[cur.year] = days_by_year.get(cur.year, 0) + (seg_end - cur).days
                cur = seg_end
        else:
            yr = p_meta.end_date.year
            days_by_year[yr] = days_by_year.get(yr, 0) + (p_meta.end_date - p_meta.start_date).days + 1

    complete_years = {
        yr for yr, d_cnt in days_by_year.items()
        if d_cnt >= (366 if calendar.isleap(yr) else 365)
    }

    period_rows: list[dict[str, Any]] = []
    tot_gen = 0.0
    tot_ppa_mwh = 0.0
    tot_merch_mwh = 0.0
    tot_ppa_rev = 0.0
    tot_merch_rev = 0.0
    tot_co2_rev = 0.0
    tot_bal = 0.0
    tot_net = 0.0

    for p_meta in engine.periods():
        d = decomps[p_meta.index]
        net_rev = float(d["net_revenue_after_balancing_keur"])
        engine_rev = engine_revenue_by_idx.get(int(p_meta.index))
        if engine_rev is None:
            if p_meta.is_operation:
                raise ValueError(
                    f"REVENUE_BREAKDOWN_AXIS_MISMATCH: operating period {p_meta.index} "
                    "absent from canonical operating schedule."
                )
        elif abs(net_rev - engine_rev) > 1e-6:
            raise ValueError(
                f"REVENUE_BREAKDOWN_RECONCILIATION_ERROR: period {p_meta.index} "
                f"decomposition={net_rev} != engine={engine_rev}"
            )
        if p_meta.is_operation and dated and p_meta.index in intervals:
            iv = intervals[p_meta.index]
            cal_year = iv.start.year
            start_iso = iv.start.isoformat()
            end_iso = iv.end_exclusive.isoformat()
        else:
            cal_year = p_meta.end_date.year
            start_iso = p_meta.start_date.isoformat()
            end_iso = p_meta.end_date.isoformat()

        is_op = bool(p_meta.is_operation)
        gen = float(d["generation_mwh"])
        ppa_mwh = float(d["ppa_generation_mwh"])
        merch_mwh = float(d["merchant_generation_mwh"])
        ppa_rev = float(d["ppa_revenue_keur"])
        merch_rev = float(d["gross_merchant_revenue_keur"])
        co2_rev = float(d["co2_certificate_revenue_keur"])
        bal_pv = float(d["balancing_cost_pv_keur"])
        bal_wind = float(d["balancing_cost_wind_keur"])
        bal_tot = float(d["balancing_cost_keur"])

        if is_op:
            tot_gen += gen
            tot_ppa_mwh += ppa_mwh
            tot_merch_mwh += merch_mwh
            tot_ppa_rev += ppa_rev
            tot_merch_rev += merch_rev
            tot_co2_rev += co2_rev
            tot_bal += bal_tot
            tot_net += net_rev

        period_rows.append({
            "period_index": int(p_meta.index),
            "date": str(p_meta.end_date.isoformat()),
            "start_date": start_iso,
            "end_date": end_iso,
            "calendar_year": int(cal_year),
            "is_complete_calendar_year": bool(is_op and cal_year in complete_years),
            "is_operation": is_op,
            "is_ppa_active": bool(d["is_ppa_active"]),
            "generation_mwh": gen,
            "ppa_generation_mwh": ppa_mwh,
            "merchant_generation_mwh": merch_mwh,
            "ppa_tariff_eur_mwh": _num(d.get("ppa_tariff_eur_mwh")),
            "market_price_eur_mwh": _num(d.get("market_price_eur_mwh")),
            "co2_eur_mwh": _num(d.get("co2_eur_mwh")) if is_op else 0.0,
            "ppa_revenue_keur": ppa_rev,
            "gross_merchant_revenue_keur": merch_rev,
            "co2_certificate_revenue_keur": co2_rev,
            "balancing_cost_pv_keur": bal_pv,
            "balancing_cost_wind_keur": bal_wind,
            "balancing_cost_keur": bal_tot,
            "net_revenue_after_balancing_keur": net_rev,
        })

    rev = effective_inputs.revenue
    if getattr(rev, "multistream_config_json", ""):
        merchant_mode = "multistream_contracts"
        merchant_schedule = []
    elif getattr(rev, "market_prices_by_calendar_year_eur_mwh", ()):
        merchant_mode = "calendar_year_schedule"
        m_start = int(rev.market_price_calendar_start_year)
        merchant_schedule = [
            {"year": m_start + idx, "price_eur_mwh": float(val)}
            for idx, val in enumerate(rev.market_prices_by_calendar_year_eur_mwh)
        ]
    elif getattr(rev, "market_prices_curve", ()):
        merchant_mode = "legacy_operating_year_curve"
        merchant_schedule = []
    else:
        merchant_mode = "ppa_base_tariff_fallback"
        merchant_schedule = []

    co2_enabled = bool(getattr(rev, "co2_enabled", False))
    if getattr(rev, "co2_prices_by_calendar_year_eur_mwh", ()):
        co2_mode = "annual_schedule"
        c_start = int(rev.co2_price_calendar_start_year)
        co2_schedule = [
            {"year": c_start + idx, "price_eur_mwh": float(val)}
            for idx, val in enumerate(rev.co2_prices_by_calendar_year_eur_mwh)
        ]
        co2_scalar = None
    else:
        co2_mode = "scalar"
        co2_schedule = []
        c_explicit = float(getattr(rev, "co2_certificate_price_eur_per_mwh", 0.0))
        co2_scalar = c_explicit if c_explicit != 0.0 else float(getattr(rev, "co2_price_eur", 0.0))

    return {
        "schema": REVENUE_BREAKDOWN_SCHEMA,
        "calendar_mode": "DATED_CONTRACTUAL" if dated else "LEGACY",
        "complete_calendar_years": sorted(complete_years),
        "merchant_mode": merchant_mode,
        "merchant_schedule": merchant_schedule,
        "co2_enabled": co2_enabled,
        "co2_mode": co2_mode,
        "co2_scalar_eur_mwh": co2_scalar,
        "co2_schedule": co2_schedule,
        "periods": period_rows,
        "totals": {
            "generation_mwh": tot_gen,
            "ppa_generation_mwh": tot_ppa_mwh,
            "merchant_generation_mwh": tot_merch_mwh,
            "ppa_revenue_keur": tot_ppa_rev,
            "gross_merchant_revenue_keur": tot_merch_rev,
            "co2_certificate_revenue_keur": tot_co2_rev,
            "balancing_cost_keur": tot_bal,
            "net_revenue_keur": tot_net,
        },
    }


def enrich_pnl_revenue_breakdown(
    base_pnl_table: Mapping[str, Any],
    *,
    runtime_result: Any,
) -> dict[str, Any]:
    """Attach persisted Run revenue breakdown rows to Profit & Loss without recomputation."""
    from app.v2.output_workspace_projection import _cell
    from app.workbook.runtime_projection import thaw_runtime_payload

    if not isinstance(base_pnl_table, Mapping) or not base_pnl_table.get("available"):
        return dict(base_pnl_table) if isinstance(base_pnl_table, Mapping) else {}
    summary = thaw_runtime_payload(getattr(runtime_result, "runtime_summary", None) or {}) or {}
    rb = summary.get("revenue_breakdown")
    if not isinstance(rb, Mapping) or not rb.get("periods"):
        return dict(base_pnl_table)

    cols = list(base_pnl_table.get("columns") or ())
    if not cols:
        return dict(base_pnl_table)

    by_idx: dict[int, Mapping[str, Any]] = {}
    for p in rb["periods"]:
        if isinstance(p, Mapping) and isinstance(p.get("period_index"), int):
            by_idx[int(p["period_index"])] = p

    complete_years = set(int(y) for y in (rb.get("complete_calendar_years") or ()))

    def _row(key: str, label: str, getter, *, unit: str = "keur", total: bool = False) -> dict[str, Any]:
        cells = []
        for c in cols:
            p = by_idx.get(int(c["index"]))
            val = getter(p) if p is not None else None
            cells.append(_cell(val, unit))
        return {"key": key, "label": label, "unit": unit, "total": total, "cells": cells}

    driver_rows = [
        _row("rev_generation_mwh", "Generation", lambda p: p.get("generation_mwh") if p.get("is_operation") else None, unit="MWh"),
        _row("rev_ppa_generation_mwh", "PPA generation", lambda p: p.get("ppa_generation_mwh") if p.get("is_operation") else None, unit="MWh"),
        _row("rev_merchant_generation_mwh", "Merchant generation", lambda p: p.get("merchant_generation_mwh") if p.get("is_operation") else None, unit="MWh"),
        _row("rev_ppa_tariff_eur_mwh", "Effective PPA tariff", lambda p: p.get("ppa_tariff_eur_mwh") if p.get("is_operation") else None, unit="EUR/MWh"),
        _row("rev_merchant_price_eur_mwh", "Effective merchant price", lambda p: p.get("market_price_eur_mwh") if p.get("is_operation") else None, unit="EUR/MWh"),
        _row("rev_co2_price_eur_mwh", "Effective CO2 certificate price", lambda p: p.get("co2_eur_mwh") if p.get("is_operation") else None, unit="EUR/MWh"),
    ]
    component_rows = [
        _row("rev_ppa_keur", "Contracted PPA revenue", lambda p: p.get("ppa_revenue_keur") if p.get("is_operation") else None),
        _row("rev_merchant_keur", "Gross merchant revenue", lambda p: p.get("gross_merchant_revenue_keur") if p.get("is_operation") else None),
        _row("rev_co2_keur", "CO2 certificate revenue", lambda p: p.get("co2_certificate_revenue_keur") if p.get("is_operation") else None),
        _row(
            "rev_balancing_deduction_keur",
            "Balancing deduction",
            lambda p: (-float(p["balancing_cost_keur"])) if (p.get("is_operation") and _num(p.get("balancing_cost_keur")) is not None) else None,
        ),
    ]

    # Statement sheets admit only kEUR / ratio units (existing statement contract);
    # physical drivers & prices (MWh, EUR/MWh) stay in the Revenue curves Last Run
    # view and the XLSX revenue breakdown sheet.
    orig_rows = list(base_pnl_table.get("rows") or ())
    new_rows = [*orig_rows, *component_rows]
    orig_sections = list(base_pnl_table.get("sections") or ())
    sections = [
        *(orig_sections if orig_sections else [{"id": "sec_pnl_core", "label": "Income Statement", "row_keys": [r["key"] for r in orig_rows]}]),
        {"id": "sec_rev_components", "label": "Revenue Decomposition (Persisted Run, kEUR)", "row_keys": [r["key"] for r in component_rows]},
    ]

    out = dict(base_pnl_table)
    out["rows"] = new_rows
    out["sections"] = sections
    out["unavailable"] = [r["label"] for r in new_rows if all(c["v"] is None for c in r["cells"])]

    annual = base_pnl_table.get("annual")
    if isinstance(annual, Mapping) and annual.get("available"):
        annual_cols = list(annual.get("columns") or ())
        annual_years = [int(str(c.get("date") or c.get("label") or "")[:4]) if str(c.get("date") or c.get("label") or "")[:4].isdigit() else None for c in annual_cols]

        def _ann_sum_complete(row_key: str, getter, unit: str) -> dict[str, Any]:
            cells = []
            for yr in annual_years:
                if yr is None or yr not in complete_years:
                    cells.append(_cell(None, unit))
                    continue
                vals = [
                    getter(by_idx[int(c["index"])])
                    for c in cols
                    if int(c["index"]) in by_idx and by_idx[int(c["index"])].get("is_operation")
                    and str(c.get("date") or "")[:4] == str(yr)
                ]
                if not vals or any(_num(v) is None for v in vals):
                    cells.append(_cell(None, unit))
                else:
                    cells.append(_cell(math.fsum(float(v) for v in vals), unit))
            return {"key": row_key, "label": next(r["label"] for r in driver_rows + component_rows if r["key"] == row_key), "unit": unit, "total": False, "cells": cells}

        def _ann_uniform_price(row_key: str, getter, unit: str) -> dict[str, Any]:
            cells = []
            for yr in annual_years:
                if yr is None or yr not in complete_years:
                    cells.append(_cell(None, unit))
                    continue
                vals = [
                    _num(getter(by_idx[int(c["index"])]))
                    for c in cols
                    if int(c["index"]) in by_idx and by_idx[int(c["index"])].get("is_operation")
                    and str(c.get("date") or "")[:4] == str(yr)
                ]
                finite = [v for v in vals if v is not None]
                if not finite or len(finite) != len(vals):
                    cells.append(_cell(None, unit))
                elif max(finite) - min(finite) <= 1e-9:
                    cells.append(_cell(finite[0], unit))
                else:
                    cells.append(_cell(None, unit))
            return {"key": row_key, "label": next(r["label"] for r in driver_rows if r["key"] == row_key), "unit": unit, "total": False, "cells": cells}

        ann_new = [
            *list(annual.get("rows") or ()),
            _ann_sum_complete("rev_ppa_keur", lambda p: p.get("ppa_revenue_keur"), "keur"),
            _ann_sum_complete("rev_merchant_keur", lambda p: p.get("gross_merchant_revenue_keur"), "keur"),
            _ann_sum_complete("rev_co2_keur", lambda p: p.get("co2_certificate_revenue_keur"), "keur"),
            _ann_sum_complete(
                "rev_balancing_deduction_keur",
                lambda p: (-float(p["balancing_cost_keur"])) if _num(p.get("balancing_cost_keur")) is not None else None,
                "keur",
            ),
        ]
        ann_out = dict(annual)
        ann_out["rows"] = ann_new
        ann_out["sections"] = [dict(s, row_keys=list(s["row_keys"])) for s in sections]
        ann_out["unavailable"] = [r["label"] for r in ann_new if all(c["v"] is None for c in r["cells"])]
        out["annual"] = ann_out

    return out


def scenario_revenue_input_evidence(override_inputs: Any, *, active_scenario_id: str | None) -> dict[str, Any]:
    """Build canonical scenario_revenue_input attestation block for Solar/Wind Runs."""
    rev = override_inputs.revenue
    ev: dict[str, Any] = {
        "effective_tariff_eur_mwh": rev.ppa_base_tariff,
        "scenario_id": active_scenario_id,
        "authority": "materialized_project_inputs",
        "co2_enabled": bool(getattr(rev, "co2_enabled", False)),
    }
    contracts = getattr(rev, "multistream_config_json", "")
    if contracts:
        ev.pop("effective_tariff_eur_mwh")
        ev["multistream_config_json"] = contracts
    elif getattr(rev, "market_prices_by_calendar_year_eur_mwh", ()):
        m_start = int(rev.market_price_calendar_start_year)
        ev["merchant_curve_json"] = json.dumps(
            [{"year": m_start + i, "price_eur_mwh": float(p)}
             for i, p in enumerate(rev.market_prices_by_calendar_year_eur_mwh)],
            separators=(",", ":"),
        )
    else:
        ev["merchant_curve_json"] = ""

    if getattr(rev, "co2_prices_by_calendar_year_eur_mwh", ()):
        c_start = int(rev.co2_price_calendar_start_year)
        ev["co2_mode"] = "annual_schedule"
        ev["co2_schedule_json"] = json.dumps(
            [{"year": c_start + i, "price_eur_mwh": float(p)}
             for i, p in enumerate(rev.co2_prices_by_calendar_year_eur_mwh)],
            separators=(",", ":"),
        )
    else:
        ev["co2_mode"] = "scalar"
        c_explicit = float(getattr(rev, "co2_certificate_price_eur_per_mwh", 0.0))
        ev["co2_scalar_eur_mwh"] = c_explicit if c_explicit != 0.0 else float(getattr(rev, "co2_price_eur", 0.0))
    return ev
