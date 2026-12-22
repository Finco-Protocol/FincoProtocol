"""Read-only Solar/Wind production basis: the saved Working Copy, or one recorded Run's own input snapshot."""
from __future__ import annotations

import math
from typing import Any, Mapping

from app.workbook.yield_basis import SNAPSHOT_KEYS, resolve
from finco_core.revenue.generation import annual_generation_mwh


def _template_technical(pis: Any, applied: Any, snapshot: Mapping[str, Any]) -> Any:
    """Technical block before the saved basis: the applied one, unless a basis key replaced something.

    Only the scalar template stage is read. Building a whole project without the basis would test the saved contracts
    against a gross yield nobody entered (for example the R04 P50 cap) and hide a valid receipt.
    """
    if not any(str(snapshot.get(key) or "").strip() for key in SNAPSHOT_KEYS):
        return applied
    from app.input_adapter import pre_yield_technical
    return pre_yield_technical(dict(snapshot))


def effective_production_basis(pis: Any) -> dict[str, Any] | None:
    """Resolve the same typed settings as a Run and show an annual P50 reference.

    This excludes the contractual calendar, curves, overrides and every price.
    A full first operating year is used solely to demonstrate the two factors;
    the card must not imply a settled quantity for a specific period.
    ``gross_mwh`` is capacity x entered hours; it is gross only when no loss is embedded.
    """
    try:
        tech = pis.to_projectinputs().technical
        capacity = float(tech.capacity_mw)
        hours = float(tech.operating_hours_p50)
        degradation = float(tech.pv_degradation)
        if not (math.isfinite(capacity) and capacity > 0 and math.isfinite(hours) and hours > 0):
            return None
        snapshot = getattr(pis, "snapshot_origin", None) or {}
        basis = resolve(_template_technical(pis, tech, snapshot), snapshot)
        plant, grid = float(tech.plant_availability), float(tech.grid_availability)
        if not all(0 <= v <= 1 for v in (plant, grid, degradation)):
            return None
        # The receipt must describe the factors the engine receives, not a second interpretation of them.
        if (basis["plant_applied"], basis["grid_applied"], basis["degradation"]) != (plant, grid, degradation):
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
        "loss_basis": basis["loss_basis"],
        "loss_basis_explicit": basis["loss_basis_explicit"],
        "plant_assumption": basis["plant_assumption"],
        "plant_explicit": basis["plant_explicit"],
        "plant_embedded": basis["plant_embedded"],
        "grid_assumption": basis["grid_assumption"],
        "grid_explicit": basis["grid_explicit"],
        "grid_embedded": basis["grid_embedded"],
        "degradation_explicit": basis["degradation_explicit"],
    }
