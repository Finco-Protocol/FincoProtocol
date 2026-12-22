"""Solar/Wind yield basis: which losses the entered P50/P90 hours already contain.

The engine multiplies hours by plant and grid availability. A study that already reports net energy would be reduced
twice. The saved basis states which of the two factors is embedded; that factor is then 1 for the Run, while the saved
availability itself is kept, so changing the basis back restores it. An availability of 0 % cannot be embedded: a positive
yield cannot already contain a total loss, so that combination is refused. Nothing else (curtailment, wake, electrical
losses, balancing) is modelled here. Every key is optional: an absent or blank value keeps the template value unchanged.
"""
from __future__ import annotations

import math
from typing import Any, Mapping, Optional

DEGRADATION_KEY = "annual_degradation_pct"
PLANT_KEY = "plant_availability_pct"
GRID_KEY = "grid_availability_pct"
BASIS_KEY = "yield_loss_basis"
SNAPSHOT_KEYS = (BASIS_KEY, PLANT_KEY, GRID_KEY, DEGRADATION_KEY)

_PREFIX = "project_setup.technical."
FIELD_IDS = frozenset(_PREFIX + key for key in SNAPSHOT_KEYS)
#: Human percent, never a fraction: 0.4 means 0.4 %.
HUMAN_PERCENT_FIELD_IDS = frozenset(_PREFIX + key for key in (PLANT_KEY, GRID_KEY, DEGRADATION_KEY))

GROSS = "GROSS_BEFORE_AVAILABILITY"
NET_PLANT = "NET_OF_PLANT_AVAILABILITY"
NET_GRID = "NET_OF_GRID_AVAILABILITY"
NET_BOTH = "NET_OF_PLANT_AND_GRID_AVAILABILITY"
BASES = (GROSS, NET_PLANT, NET_GRID, NET_BOTH)
_PLANT_EMBEDDED = frozenset({NET_PLANT, NET_BOTH})
_GRID_EMBEDDED = frozenset({NET_GRID, NET_BOTH})
TECHNOLOGIES = frozenset({"solar", "wind"})


def _text(snapshot: Mapping[str, Any], key: str) -> str:
    raw = snapshot.get(key)
    return "" if raw is None else str(raw).strip()


def percent_fraction(snapshot: Mapping[str, Any], key: str) -> Optional[float]:
    """Saved human percent as a fraction; ``None`` only when nothing was entered (0 is a value)."""
    text = _text(snapshot, key)
    if not text:
        return None
    try:
        value = float(text)
    except ValueError as exc:
        raise ValueError(f"{key}: must be a number in percent (got {text!r}).") from exc
    if not math.isfinite(value) or not 0 <= value <= 100:
        raise ValueError(f"{key}: must be between 0 and 100 percent (got {text!r}).")
    return value / 100.0


def saved_basis(snapshot: Mapping[str, Any]) -> Optional[str]:
    text = _text(snapshot, BASIS_KEY)
    if text and text not in BASES:
        raise ValueError(f"{BASIS_KEY}: YIELD_BASIS_UNKNOWN: {text!r}. Allowed: {', '.join(BASES)}.")
    return text or None


def refuse_embedded_zero(snapshot: Mapping[str, Any], *, factors: tuple[str, ...] = (PLANT_KEY, GRID_KEY)) -> None:
    """Refuse a basis that says the entered yield already contains a 0 % availability (a total loss).

    The message leads with the snapshot key, so the Working Copy recovery view can offer that field for repair.
    """
    basis = saved_basis(snapshot)
    for label, key, bases in (("Plant", PLANT_KEY, _PLANT_EMBEDDED), ("Grid", GRID_KEY, _GRID_EMBEDDED)):
        if key in factors and basis in bases and percent_fraction(snapshot, key) == 0:
            raise ValueError(
                f"{key}: YIELD_BASIS_ZERO_AVAILABILITY_EMBEDDED: {label} availability is 0 %, so the entered yield cannot already "
                f"include it. Enter another {label.lower()} availability, clear it, or choose a basis that does not include it.")


def resolve(technical: Any, snapshot: Mapping[str, Any]) -> dict[str, Any]:
    """Saved assumptions and the factors the Run applies. ``technical`` supplies the template values."""
    refuse_embedded_zero(snapshot)
    basis = saved_basis(snapshot)
    effective = basis or GROSS
    out: dict[str, Any] = {"loss_basis": effective, "loss_basis_explicit": basis is not None}
    for name, key, template, embedded in (
        ("plant", PLANT_KEY, technical.plant_availability, effective in _PLANT_EMBEDDED),
        ("grid", GRID_KEY, technical.grid_availability, effective in _GRID_EMBEDDED),
    ):
        entered = percent_fraction(snapshot, key)
        assumption = float(template) if entered is None else entered
        out[f"{name}_assumption"] = assumption
        out[f"{name}_explicit"] = entered is not None
        out[f"{name}_embedded"] = embedded
        out[f"{name}_applied"] = 1.0 if embedded else assumption
    degradation = percent_fraction(snapshot, DEGRADATION_KEY)
    out["degradation"] = float(technical.pv_degradation) if degradation is None else degradation
    out["degradation_explicit"] = degradation is not None
    return out


def apply_to_inputs(project: Any, snapshot: Mapping[str, Any], *, project_type: str) -> Any:
    """``project`` with the saved basis applied; the same object when none of the keys was entered."""
    if not any(_text(snapshot, key) for key in SNAPSHOT_KEYS):
        return project
    if project_type.strip().lower() not in TECHNOLOGIES:
        raise ValueError("YIELD_BASIS_UNSUPPORTED_VERTICAL: yield basis, availability and degradation inputs apply to "
                         "Solar and Wind only.")
    from dataclasses import replace
    r = resolve(project.technical, snapshot)
    return replace(project, technical=replace(
        project.technical, plant_availability=r["plant_applied"], grid_availability=r["grid_applied"],
        pv_degradation=r["degradation"]))
