"""SC-06: the revenue inputs the NEXT Run will actually use, with where each value comes from.

Presentation only. It reads the already-resolved ``ProjectInputs`` that a Run would be built from (the same ``pis.to_projectinputs()`` the model
uses), plus the persisted snapshot keys, so a value that comes from a saved legacy key or a project-template default is shown as such instead of
as an empty field. It performs no revenue arithmetic, never writes, and never invents an override: a number appears only when the engine
inputs carry it.
"""
from __future__ import annotations

from typing import Any, Mapping

_RUN_NOTE = "A change takes effect only after Save and a new Run; the Last Run keeps the values it was computed with."


def _num(value: Any) -> float | None:
    try:
        return float(value)
    except (TypeError, ValueError):
        return None


def _row(key: str, label: str, value: float | None, unit: str, source: str, detail: str, editable: str) -> dict:
    return {"key": key, "label": label, "value": value, "unit": unit, "source": source, "detail": detail, "editable": editable, "run_note": _RUN_NOTE}


def build_effective_revenue_inputs(pis: Any, *, contracts_active: bool = False) -> tuple[dict, ...]:
    try:
        snapshot: Mapping[str, str] = pis.to_snapshot()
        revenue = pis.to_projectinputs().revenue
    except Exception:           # display helper: an unavailable resolution shows nothing rather than a guess
        return ()
    rows: list[dict] = []

    # --- contracted tariff -------------------------------------------------------------------------------------------------------------------
    if contracts_active:
        rows.append(_row("tariff", "PPA base tariff", None, "EUR/MWh", "Not used",
                         "Explicit revenue contracts are active, so each contract sets its own price.",
                         "Edit prices in the contract table."))
    else:
        tariff = _num(getattr(revenue, "ppa_base_tariff", None))
        if _num(snapshot.get("rev_ppa_base_tariff")) is not None:
            source, detail = "Saved input", "Saved on this Working Copy."
        elif _num(snapshot.get("tariff_eur_mwh")) is not None:
            source = "Saved legacy tariff key"
            detail = ("This Working Copy stores the tariff under an older key, so the PPA base tariff field above can look empty. "
                      "The model uses the saved value shown here.")
        else:
            source, detail = "Project template default", "No tariff has been saved; the project template supplies this value."
        rows.append(_row("tariff", "PPA base tariff", tariff, "EUR/MWh", source, detail,
                         "Editable in 1. Contracted Revenue (PPA base tariff)."))

    # --- balancing deduction (EUR/MWh on total generation) -----------------------------------------------------------------------------------
    schedule = getattr(revenue, "balancing_cost_schedule", None)
    explicit = _num(getattr(revenue, "balancing_cost_eur_per_mwh", 0.0)) or 0.0
    template = _num(getattr(revenue, "balancing_cost_wind_eur_mwh", 0.0)) or 0.0
    entered_balancing = _num(snapshot.get("rev_balancing_cost_eur_per_mwh"))
    meaning = "Deducted for every MWh generated: net revenue = gross revenue - balancing deduction."
    if schedule is not None:
        rows.append(_row("balancing", "Balancing deduction", None, "EUR/MWh", "Explicit schedule",
                         "A per-period schedule overrides the flat values. " + meaning, "Edit the schedule input."))
    elif explicit != 0.0:
        rows.append(_row("balancing", "Balancing deduction", explicit, "EUR/MWh", "Saved input",
                         "The Balancing Cost (EUR/MWh) field is set and replaces the template value. " + meaning,
                         "Editable in 2. Merchant Adjustments (Balancing Cost)."))
    elif template != 0.0:
        detail = "No Balancing Cost (EUR/MWh) has been saved, so the template deduction applies. "
        rows.append(_row("balancing", "Balancing deduction", template, "EUR/MWh", "Project template default (not an entered value)",
                         detail + "Enter a value (including 0) there to replace it. " + meaning,
                         "Editable in 2. Merchant Adjustments (Balancing Cost)."))
    else:
        detail = (
            "The saved Balancing Cost is explicitly 0 EUR/MWh and overrides the template default. "
            if entered_balancing == 0.0 else ""
        )
        rows.append(_row("balancing", "Balancing deduction", 0.0, "EUR/MWh", "No deduction",
                         detail + "No flat per-MWh balancing deduction applies to this project.", "Editable in 2. Merchant Adjustments (Balancing Cost)."))

    merchant_fraction = _num(getattr(revenue, "balancing_cost_pv", 0.0)) or 0.0
    if merchant_fraction != 0.0:
        rows.append(_row("merchant_balancing", "Merchant balancing", round(merchant_fraction * 100, 6), "% of spot sales",
                         "Saved input", "Deducted from merchant (spot) electricity revenue only, not from contracted PPA revenue.",
                         "Editable in 2. Merchant Adjustments."))

    # --- merchant price authority ------------------------------------------------------------------------------------------------------------
    if contracts_active:
        rows.append(_row("merchant_curve", "Merchant price curve", None, "EUR/MWh", "Not used",
                         "Explicit revenue contracts govern merchant streams.", "Edit streams in Revenue & PPA contracts."))
    else:
        cal_prices = tuple(getattr(revenue, "market_prices_by_calendar_year_eur_mwh", ()) or ())
        cal_start = getattr(revenue, "market_price_calendar_start_year", None)
        if cal_prices and cal_start is not None:
            rows.append(_row(
                "merchant_curve", "Merchant price curve", float(cal_prices[0]), "EUR/MWh",
                f"Calendar-year schedule ({cal_start}-{cal_start + len(cal_prices) - 1})",
                f"Nominal calendar-year schedule covering {len(cal_prices)} years ({cal_start}-{cal_start + len(cal_prices) - 1}); market inflation is not re-applied.",
                "Editable in Annual Merchant & CO2 Price Curves.",
            ))
        elif getattr(revenue, "market_prices_curve", ()):
            legacy_curve = tuple(getattr(revenue, "market_prices_curve", ()) or ())
            rows.append(_row(
                "merchant_curve", "Merchant price curve", float(legacy_curve[0]), "EUR/MWh",
                "Project template / operating-year curve",
                "Operating-year fallback curve applies when no calendar-year merchant schedule is saved.",
                "Editable in Annual Merchant & CO2 Price Curves.",
            ))

    # --- CO2 certificate pricing (EUR/MWh on total generation) ------------------------------------------------------------------------------
    co2_enabled = bool(getattr(revenue, "co2_enabled", False))
    co2_cal_prices = tuple(getattr(revenue, "co2_prices_by_calendar_year_eur_mwh", ()) or ())
    co2_cal_start = getattr(revenue, "co2_price_calendar_start_year", None)
    if not co2_enabled:
        rows.append(_row(
            "co2", "CO2 certificate price", 0.0, "EUR/MWh", "Disabled",
            "CO2 certificate revenue is disabled (0.00 kEUR).",
            "Editable in Annual Merchant & CO2 Price Curves.",
        ))
    elif co2_cal_prices and co2_cal_start is not None:
        rows.append(_row(
            "co2", "CO2 certificate price", float(co2_cal_prices[0]), "EUR/MWh",
            f"Annual schedule ({co2_cal_start}-{co2_cal_start + len(co2_cal_prices) - 1})",
            "Annual nominal EUR/MWh schedule applied to total generation (not EUR/tCO2).",
            "Editable in Annual Merchant & CO2 Price Curves.",
        ))
    else:
        entered_co2 = _num(snapshot.get("rev_co2_price_eur_mwh"))
        co2_val = _num(getattr(revenue, "co2_certificate_price_eur_per_mwh", 0.0)) or 0.0
        if entered_co2 is not None:
            co2_src = "Saved input"
            co2_det = "Flat scalar EUR/MWh applied to total generation (not EUR/tCO2)."
        else:
            co2_val = _num(getattr(revenue, "co2_price_eur", 0.0)) or 0.0
            co2_src = "Project template default"
            co2_det = "Template default EUR/MWh applied to total generation (not EUR/tCO2)."
        rows.append(_row(
            "co2", "CO2 certificate price", co2_val, "EUR/MWh", co2_src, co2_det,
            "Editable in Annual Merchant & CO2 Price Curves.",
        ))
    return tuple(rows)


def effective_pricing_fallbacks(pis: Any) -> dict:
    """Resolved values for the Revenue Pricing Basis summary when the matching input field is empty (display only; no field is written)."""
    try:
        revenue = pis.to_projectinputs().revenue
    except Exception:
        return {}
    out = {}
    tariff = _num(getattr(revenue, "ppa_base_tariff", None))
    term = _num(getattr(revenue, "ppa_term_years", None))
    index = _num(getattr(revenue, "ppa_index", None))
    if tariff is not None:
        out["tariff"] = tariff
    if term is not None:
        out["term"] = term
    if index is not None:
        out["escalation"] = round(index * 100, 6)
    return out
