"""Read-only Solar/Wind basis for the saved Working Copy, not a Run result."""
from __future__ import annotations

import math
from typing import Any

from finco_core.revenue.generation import annual_generation_mwh


def effective_production_basis(pis: Any) -> dict[str, float] | None:
    """Resolve the same typed settings as a Run and show an annual P50 reference.

    This excludes the contractual calendar, curves, overrides and every price.
    A full first operating year is used solely to demonstrate the two factors;
    the card must not imply a settled quantity for a specific period.
    """
    try:
        tech = pis.to_projectinputs().technical
        capacity = float(tech.capacity_mw)
        hours = float(tech.operating_hours_p50)
        plant = float(tech.plant_availability)
        grid = float(tech.grid_availability)
        degradation = float(tech.pv_degradation)
        if not (math.isfinite(capacity) and capacity > 0 and math.isfinite(hours) and hours > 0):
            return None
        if not all(0 <= v <= 1 for v in (plant, grid, degradation)):
            return None
        gross = capacity * hours
        after_availability = annual_generation_mwh(tech, 1, yield_scenario="P50")
        if not all(math.isfinite(v) for v in (gross, after_availability)):
            return None
    except Exception:  # noqa: BLE001 - display-only, unavailable rather than a guessed value
        return None
    return {
        "capacity_mw": capacity,
        "p50_hours": hours,
        "gross_mwh": gross,
        "plant_availability": plant,
        "grid_availability": grid,
        "after_availability_mwh": after_availability,
        "degradation_annual": degradation,
    }
