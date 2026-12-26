"""V4-4: Lender Case & Covenant Analytics service.

Pure computation — no persistence side effects, no engine changes.
Reuses canonical WaterfallResult period data for covenant analytics.
Reuses _apply_shock from sensitivity_service for lender case adjustments.
"""
from __future__ import annotations

from dataclasses import replace
import math
from typing import Any, Optional

from app.services.reporting_kpi_sources import build_canonical_report_kpis


# ─── Lender adjustment registry ──────────────────────────────────────────────

LENDER_ADJUSTMENTS: dict[str, tuple[str, str, float]] = {
    # key: (label, unit, default_value)
    "yield_p90": ("Yield (P90 10yr)", "hours", 0.0),         # absolute hours override
    "yield_haircut": ("Yield Haircut", "%", 0.0),             # % reduction on P50
    "ppa_haircut": ("PPA Price Haircut", "%", 0.0),
    "merchant_haircut": ("Merchant Price Haircut", "%", 0.0),
    "capex_contingency": ("CAPEX Contingency", "%", 0.0),
    "opex_contingency": ("OPEX Contingency", "%", 0.0),
    "interest_stress": ("Interest Rate Stress", "bps", 0.0),
    "inflation_stress": ("Inflation Stress", "%", 0.0),
    "availability_stress": ("Availability Stress", "%", 0.0),
}

# Covenant thresholds (standard project-finance defaults)
DSCR_LOCKUP = 1.10
DSCR_DISTRIBUTION = 1.15
DSCR_EVENT_OF_DEFAULT = 1.05
DSCR_CASH_SWEEP = 1.20


def apply_lender_adjustments(proj: Any, adjustments: dict[str, float]) -> Any:
    """Apply lender case adjustments to ProjectInputs.

    adjustments: dict mapping LENDER_ADJUSTMENTS keys to values.
    Returns a new ProjectInputs with adjustments applied (frozen, no side effects).
    """
    from app.services.sensitivity_service import ShockNotApplied, _apply_shock

    def _applied(current: Any, shock_type: str, level: float) -> Any:
        """FIN-V2-D01: a requested lender stress that changes nothing is refused, never run as a flat 'stressed' case."""
        shocked = _apply_shock(current, shock_type, level)
        if level != 0 and shocked == current:
            raise ShockNotApplied(shock_type, level)
        return shocked

    result = proj

    # P90 yield override (absolute hours)
    if adjustments.get("yield_p90", 0.0) > 0:
        p90 = adjustments["yield_p90"]
        result = replace(
            result,
            technical=replace(result.technical, operating_hours_p50=p90),
        )

    # Yield haircut (applied on top of P90 or P50)
    if adjustments.get("yield_haircut", 0.0) != 0.0:
        result = _applied(result, "yield", -abs(adjustments["yield_haircut"]))

    # PPA price haircut
    if adjustments.get("ppa_haircut", 0.0) != 0.0:
        result = _applied(result, "ppa_price", -abs(adjustments["ppa_haircut"]))

    # Merchant price haircut
    if adjustments.get("merchant_haircut", 0.0) != 0.0:
        result = _applied(result, "merchant_price", -abs(adjustments["merchant_haircut"]))

    # CAPEX contingency (upward only)
    if adjustments.get("capex_contingency", 0.0) != 0.0:
        result = _applied(result, "capex", abs(adjustments["capex_contingency"]))

    # OPEX contingency (upward only)
    if adjustments.get("opex_contingency", 0.0) != 0.0:
        result = _applied(result, "opex", abs(adjustments["opex_contingency"]))

    # Interest rate stress (basis points)
    if adjustments.get("interest_stress", 0.0) != 0.0:
        result = _applied(result, "interest_rate", adjustments["interest_stress"])

    # Inflation stress on opex inflation rates
    if adjustments.get("inflation_stress", 0.0) != 0.0:
        stress = adjustments["inflation_stress"] / 100.0
        new_opex = tuple(
            replace(o, annual_inflation=min(1.0, max(0.0, o.annual_inflation + stress)))
            for o in result.opex
        )
        result = replace(result, opex=new_opex)

    # Availability stress (downward only)
    if adjustments.get("availability_stress", 0.0) != 0.0:
        result = _applied(result, "availability", -abs(adjustments["availability_stress"]))

    return result


def run_lender_case(
    proj: Any,
    adjustments: dict[str, float],
) -> dict[str, Any]:
    """Run engine under lender adjustments and return KPIs + period data.

    Returns a dict with:
      - kpis: top-level KPIs
      - periods: list of per-period covenant analytics dicts
      - adjustment_summary: human-readable list of applied adjustments
    """
    from app.services.production_waterfall_seam import execute_production_waterfall

    shocked_proj = apply_lender_adjustments(proj, adjustments)
    rate_stress_evidence = None
    if adjustments.get("interest_stress", 0.0) != 0.0:
        from app.services.rate_shock import rate_shock_evidence
        rate_stress_evidence = rate_shock_evidence(proj, shocked_proj, adjustments["interest_stress"])
    # PR-8 correction pass: lender-case shocks execute through the ONE
    # shared production authority seam — clean G2C for clean-ready projects,
    # explicitly classified legacy for blocked projects. No legacy Base run
    # alongside clean data.
    execution = execute_production_waterfall(shocked_proj)
    result = execution.result

    kpis = build_canonical_report_kpis(result)

    periods = build_covenant_periods(result)

    adjustment_summary = _build_adjustment_summary(adjustments)

    return {
        "kpis": kpis,
        "periods": periods,
        "adjustment_summary": adjustment_summary,
        "project_inputs": shocked_proj,
        "rate_stress_evidence": rate_stress_evidence,
    }


def build_covenant_periods(result: Any) -> list[dict[str, Any]]:
    """Extract per-period covenant analytics from WaterfallResult."""
    rows = []
    for p in result.periods:
        if not p.is_operation:
            continue
        dscr = getattr(p, "dscr", None)
        llcr = getattr(p, "llcr", None)
        plcr = getattr(p, "plcr", None)
        lockup = getattr(p, "lockup_active", False)
        dist = getattr(p, "distribution_keur", 0.0)
        sweep = getattr(p, "cash_sweep_keur", 0.0)

        # Traffic light
        if dscr is None:
            rag = "na"
        elif dscr < DSCR_EVENT_OF_DEFAULT:
            rag = "breach"
        elif dscr < DSCR_LOCKUP:
            rag = "warning"
        elif dscr < DSCR_DISTRIBUTION:
            rag = "caution"
        else:
            rag = "ok"

        rows.append({
            "period": p.period,
            "year_index": getattr(p, "year_index", None),
            "date": str(p.date) if p.date else "",
            "dscr": dscr,
            "llcr": llcr,
            "plcr": plcr,
            "lockup": lockup,
            "distribution_keur": dist,
            "cash_sweep_keur": sweep,
            "senior_balance_keur": getattr(p, "senior_balance_keur", 0.0),
            "ebitda_keur": getattr(p, "ebitda_keur", 0.0),
            "senior_ds_keur": getattr(p, "senior_ds_keur", 0.0),
            "rag": rag,
        })
    return rows


def build_credit_summary(
    proj: Any,
    kpis: dict[str, Any],
    lender_kpis: Optional[dict[str, Any]] = None,
    result: Any = None,
) -> dict[str, Any]:
    """Assemble one-page credit summary from project inputs and KPIs."""
    fin = proj.financing
    tech = proj.technical
    info = proj.info
    rev = proj.revenue
    tax = proj.tax

    # Without a calculation the amounts follow from the inputs and are disclosed as an estimate. A calculation that came
    # without its Sources & Uses is not a reason to estimate: its loan is unknown, and debt service is not debt principal.
    gearing = getattr(fin, "gearing_ratio", None)
    total_capex = proj.capex.total_capex
    can_estimate = (result is None and gearing is not None and math.isfinite(gearing) and 0 <= gearing <= 1
                    and total_capex is not None and math.isfinite(total_capex) and total_capex >= 0)
    debt_keur = total_capex * gearing if can_estimate else None
    equity_keur = total_capex * (1.0 - gearing) if can_estimate else None

    status = "ESTIMATE" if can_estimate else "UNAVAILABLE"
    source = ("Current input CAPEX × gearing; executed Run Sources & Uses unavailable" if result is None
              else "The calculation did not return its sources and uses; no amount is estimated")
    share_pct = gearing * 100.0 if can_estimate else None
    from app.services.ic_report_service import calculated_capital
    capital = calculated_capital(result)
    if capital["debt_keur"] is not None:
        status, source = "CALCULATED NOW", "Sources and uses of the calculation made for this page; it is not a saved Run"
        debt_keur, equity_keur, share_pct = capital["debt_keur"], capital["equity_keur"], capital["gearing_pct"]

    # Payback: first period where cum_distributions >= equity_invest (approximate)
    payback_years = None

    return {
        "project_name": info.name,
        "company": info.company,
        "country": info.country_iso,
        "technology": "Wind" if "wind" in info.name.lower() else "Solar",
        "capacity_mw": tech.capacity_mw,
        "cod_date": str(info.cod_date),
        "horizon_years": info.horizon_years,
        "ppa_tariff": rev.ppa_base_tariff,
        "ppa_term_years": rev.ppa_term_years,
        "total_capex_keur": total_capex,
        "debt_keur": debt_keur,
        "equity_keur": equity_keur,
        "gearing_pct": share_pct,
        "total_uses_keur": capital["total_uses_keur"],
        "junior_keur": capital["junior_keur"],
        "shareholder_loan_keur": capital["shareholder_loan_keur"],
        "financing_status": status,
        "financing_source": source,
        "corporate_tax_rate_pct": tax.corporate_rate * 100.0,
        "senior_tenor_years": getattr(fin, "senior_tenor_years", None),
        # KPIs from base run
        "project_irr": kpis.get("project_irr"),
        "equity_irr": kpis.get("equity_irr"),
        "equity_npv": kpis.get("equity_npv"),
        "avg_dscr": kpis.get("actual_avg_dscr"),
        "min_dscr": kpis.get("min_dscr"),
        "min_llcr": kpis.get("min_llcr"),
        "total_distribution_keur": kpis.get("total_distribution_keur"),
        "total_tax_keur": kpis.get("total_tax_keur"),
        # Lender case KPIs (if provided)
        "lender_project_irr": lender_kpis.get("project_irr") if lender_kpis else None,
        "lender_equity_irr": lender_kpis.get("equity_irr") if lender_kpis else None,
        "lender_avg_dscr": lender_kpis.get("actual_avg_dscr") if lender_kpis else None,
        "lender_min_dscr": lender_kpis.get("min_dscr") if lender_kpis else None,
        "lender_min_llcr": lender_kpis.get("min_llcr") if lender_kpis else None,
    }


def _build_adjustment_summary(adjustments: dict[str, float]) -> list[dict[str, Any]]:
    rows = []
    for key, value in adjustments.items():
        if value == 0.0:
            continue
        meta = LENDER_ADJUSTMENTS.get(key, (key, "", 0.0))
        label, unit = meta[0], meta[1]
        if unit == "%":
            display = f"{value:+.1f}%"
        elif unit == "bps":
            display = f"{value:+.0f} bps"
        elif unit == "hours":
            display = f"{value:.0f} hrs"
        else:
            display = str(value)
        rows.append({"key": key, "label": label, "value": value, "display": display})
    return rows
