"""FINCO53D candidate: standalone Storage itemized CAPEX / fixed OPEX cost lines (release closed).

Closed with the Storage release switch (``bess_config.ACTIVATION_ENABLED``, a literal ``False``); this module adds no switch of
its own. It is an INPUT authority only: a strictly typed, versioned document the user edits; it never calculates a financial
result. The canonical engine consumes the ``CapexItem`` / ``OpexItem`` objects built here exactly as it consumes the total-only
items (construction uses / funding / IDC, book and tax depreciation, P&L, balance sheet and cash flow are unchanged code).

Rules (D4-A candidate; the six CAPEX and five fixed-OPEX names are proposed, editable labels, not approved financial mappings):

* ``TOTAL_ONLY`` (or no document): the existing total CAPEX / OPEX inputs are the only authority, byte-for-byte unchanged.
* ``ITEMIZED``: the document REPLACES every hard CAPEX item and every fixed OPEX item (one authority; never added to the totals).
  Every row needs an explicitly entered amount (0 is a valid entry; blank is "not entered" and refused, never read as 0).
  A non-zero CAPEX row needs an explicit treatment, asset class, book life and a payment profile over the project's own
  construction periods; nothing is defaulted. A non-zero fixed OPEX row needs an explicit annual indexation (0 is valid).
* Unsupported requests are refused with a typed code, never approximated:
  - NON_DEPRECIABLE treatment: the generic tax template depreciates every hard CAPEX item for tax
    (``CapexStructure.tax_depreciable_capex_items``), so a book-only exclusion would create an unreviewed book/tax difference.
  - a separate tax life: tax depreciation follows the same straight-line life as book (generic template); no tax-life input.
  - a payment profile whose length differs from the current construction periods (never rescaled).
  - any other CAPEX / OPEX amount authority beside ITEMIZED (generic cost sub-lines, CAPEX monthly profiles, contingency %,
    OPEX annual exceptions or per-line overrides, scenario cost overrides).
* Dispatch-related costs (variable O&M per DC MWh, charging energy, auxiliary energy, import / export grid fees) stay in the
  battery contract and are never a category here; augmentation / replacement is not a category.
"""
from __future__ import annotations

import dataclasses
import hashlib
import json
import math
import re
from decimal import Decimal, InvalidOperation
from typing import Any, Mapping

FIELD_ID = "project_setup.bess.cost_items"
SNAPSHOT_KEY = "bess_cost_items_json"
VERSION = 1
MODE_TOTAL_ONLY = "TOTAL_ONLY"
MODE_ITEMIZED = "ITEMIZED"
DEPRECIABLE = "DEPRECIABLE"
NON_DEPRECIABLE = "NON_DEPRECIABLE"
COST_AUTHORITY_ITEMIZED = "STORAGE_ITEMIZED_COST_LINES_V1"

CAPEX_ROWS: tuple[tuple[str, str], ...] = (
    ("battery", "Battery cells / modules / racks"),
    ("pcs", "PCS / inverters / transformers"),
    ("bop_grid", "Electrical BOP / grid connection"),
    ("civil", "Civil works"),
    ("epc", "EPC / installation"),
    ("development", "Development / other eligible hard costs"),
)
OPEX_ROWS: tuple[tuple[str, str], ...] = (
    ("fixed_om", "Fixed O&M"),
    ("insurance", "Insurance"),
    ("lease_site", "Lease / site"),
    ("grid_fixed", "Grid fixed charges"),
    ("other_fixed", "Other fixed"),
)
# ``CapexStructure`` is a fixed 15-slot schema. A slot is only a container: the row supplies the item's name, amount, asset
# class, life, treatment and payment profile, and the nine remaining slots are zero. No Solar/Wind cost-ledger code (C.NN) or
# factory item is reused; the six slots below carry no field-specific engine semantics (checked by the tests).
CAPEX_SLOT: Mapping[str, str] = {
    "battery": "epc_contract", "pcs": "production_units", "bop_grid": "epc_other",
    "civil": "grid_connection", "epc": "ops_prep", "development": "commissioning",
}
# Existing engine asset classes that describe a standalone battery (Solar/Wind classes and the lender-cost class are excluded).
ASSET_CLASSES: Mapping[str, str] = {
    "bess_cells": "Battery cells (bess_cells)",
    "bess_pe": "Power electronics (bess_pe)",
    "civil_grid": "Civil / grid (civil_grid)",
    "soft_costs": "Soft costs (soft_costs)",
}
MAX_LIFE_YEARS = 50
MAX_AMOUNT_KEUR = Decimal("10000000")
INDEXATION_BOUNDS_PCT = (Decimal("-10"), Decimal("25"))
MAX_DECIMALS = 6
MAX_LABEL = 80
MAX_NOTE = 280
MAX_DOCUMENT_BYTES = 16_384
MAX_CONSTRUCTION_PERIODS = 12
_RESERVED_NAMES = frozenset(n.casefold() for n in (
    "Unused", "IDC (Interest During Construction)", "Commitment Fees", "Bank Fees", "VAT Costs"))
_CAPEX_KEYS = frozenset({"id", "label", "amount_keur", "treatment", "asset_class", "book_life_years", "payment_profile_pct", "note"})
_OPEX_KEYS = frozenset({"id", "label", "y1_amount_keur", "indexation_pct", "note"})

EXCLUDED_COSTS: tuple[tuple[str, str], ...] = (
    ("Variable O&M (EUR per DC MWh)", "Battery contract (dispatch plan)"),
    ("Charging energy purchases", "Battery contract (dispatch plan)"),
    ("Auxiliary energy purchases", "Battery contract (dispatch plan)"),
    ("Grid import / export fees per MWh", "Battery contract (dispatch plan)"),
    ("Augmentation / replacement", "Not supported in this release (typed refusal)"),
)
TAX_LIFE_DISCLOSURE = (
    "Tax depreciation uses the same straight-line life as the book life you enter (generic tax template: hard CAPEX is "
    "depreciated for tax on the book basis). A separate tax life or a book-only non-depreciable item is not supported and is "
    "refused. Capitalised Senior financing costs (IDC, fees) keep the existing book treatment and are not in the tax basis.")
TIMING_DISCLOSURE = (
    "Payment profile: share of the line paid in each construction period (at the period's end, the existing generic "
    "construction-funding convention). Shares must total exactly 100 %. Fixed OPEX: year-1 amount in kEUR per year, indexed "
    "annually by the rate you enter and prorated by days within each operating period (the existing convention).")


class BessCostError(ValueError):
    """Typed refusal (code first, then an explanation)."""


def _err(code: str, detail: str = "") -> BessCostError:
    return BessCostError(f"{code}: {detail}" if detail else code)


def _decimal(value: Any, what: str, *, allow_none: bool = True) -> Decimal | None:
    if value is None:
        if allow_none:
            return None
        raise _err("BESS_COST_NUMBER", f"{what} is required")
    if isinstance(value, bool) or not isinstance(value, (int, float, Decimal)):
        raise _err("BESS_COST_NUMBER", f"{what} must be a JSON number (text, true/false are refused)")
    try:
        d = Decimal(str(value)) if not isinstance(value, Decimal) else value
    except InvalidOperation:
        raise _err("BESS_COST_NUMBER", f"{what} is not a number") from None
    if not d.is_finite():
        raise _err("BESS_COST_NUMBER", f"{what} must be finite")
    exponent = d.as_tuple().exponent
    if isinstance(exponent, int) and exponent < -MAX_DECIMALS and d != d.quantize(Decimal(1).scaleb(-MAX_DECIMALS)):
        raise _err("BESS_COST_NUMBER", f"{what} has more than {MAX_DECIMALS} decimals")
    return d


def _num_out(d: Decimal | None):
    """JSON number for a validated Decimal (ints stay ints; <= 6 decimals round-trip exactly through float repr)."""
    if d is None:
        return None
    return int(d) if d == d.to_integral_value() else float(d)


def _text(value: Any, what: str, limit: int, *, required: bool) -> str:
    if value is None and not required:
        return ""
    if not isinstance(value, str):
        raise _err("BESS_COST_SCHEMA", f"{what} must be text")
    text = value.strip()
    if required and not text:
        raise _err("BESS_COST_LABEL_REQUIRED", f"{what} is required")
    if len(text) > limit or any(ord(ch) < 32 or ord(ch) == 127 for ch in text):
        raise _err("BESS_COST_SCHEMA", f"{what} must be at most {limit} printable characters")
    return text


def _no_duplicates(pairs):
    keys = [k for k, _ in pairs]
    if len(keys) != len(set(keys)):
        raise _err("BESS_COST_SCHEMA", "duplicate key")
    return dict(pairs)


def _load(raw: Any) -> Any:
    if isinstance(raw, (dict, list)):
        raw = json.dumps(raw)
    if not isinstance(raw, str):
        raise _err("BESS_COST_SCHEMA", "the cost document must be JSON text")
    if len(raw.encode("utf-8")) > MAX_DOCUMENT_BYTES:
        raise _err("BESS_COST_SCHEMA", f"the cost document exceeds {MAX_DOCUMENT_BYTES} bytes")
    try:
        return json.loads(raw, object_pairs_hook=_no_duplicates, parse_float=Decimal, parse_int=Decimal,
                          parse_constant=lambda _c: (_ for _ in ()).throw(_err("BESS_COST_NUMBER", "non-finite number")))
    except BessCostError:
        raise
    except ValueError:
        raise _err("BESS_COST_SCHEMA", "the cost document is not valid JSON") from None


def _capex_row(obj: Any, expected_id: str, itemized: bool) -> dict:
    if not isinstance(obj, dict) or set(obj) != _CAPEX_KEYS:
        raise _err("BESS_COST_SCHEMA", f"CAPEX row {expected_id}: keys must be exactly {sorted(_CAPEX_KEYS)}")
    if obj["id"] != expected_id:
        raise _err("BESS_COST_SCHEMA", f"CAPEX rows must be in the fixed order; expected {expected_id!r}")
    label = _text(obj["label"], f"CAPEX {expected_id} label", MAX_LABEL, required=True)
    note = _text(obj["note"], f"CAPEX {expected_id} note", MAX_NOTE, required=False)
    amount = _decimal(obj["amount_keur"], f"CAPEX {label} amount (kEUR)")
    if amount is None and itemized:
        raise _err("BESS_COST_AMOUNT_NOT_ENTERED",
                   f"CAPEX {label}: enter an amount in kEUR (0 is a valid entry; a blank is never read as 0)")
    if amount is not None and (amount < 0 or amount > MAX_AMOUNT_KEUR):
        raise _err("BESS_COST_NUMBER", f"CAPEX {label} amount must be between 0 and {MAX_AMOUNT_KEUR} kEUR")
    treatment = obj["treatment"]
    if treatment not in (None, DEPRECIABLE, NON_DEPRECIABLE):
        raise _err("BESS_COST_TREATMENT_INVALID", f"CAPEX {label}: treatment must be {DEPRECIABLE} or {NON_DEPRECIABLE}")
    asset_class = obj["asset_class"]
    if asset_class is not None and asset_class not in ASSET_CLASSES:
        raise _err("BESS_COST_ASSET_CLASS_INVALID", f"CAPEX {label}: asset class must be one of {sorted(ASSET_CLASSES)}")
    life_raw = obj["book_life_years"]
    life = None
    if life_raw is not None:
        life_d = _decimal(life_raw, f"CAPEX {label} book life (years)")
        if life_d != life_d.to_integral_value() or not 1 <= life_d <= MAX_LIFE_YEARS:
            raise _err("BESS_COST_LIFE_INVALID", f"CAPEX {label}: book life must be a whole number of years, 1 to {MAX_LIFE_YEARS}")
        life = int(life_d)
    profile_raw = obj["payment_profile_pct"]
    profile = None
    if profile_raw is not None:
        if not isinstance(profile_raw, list) or not 1 <= len(profile_raw) <= MAX_CONSTRUCTION_PERIODS:
            raise _err("BESS_COST_PAYMENT_PROFILE_INVALID", f"CAPEX {label}: payment profile must list one % per construction period")
        profile = [_decimal(v, f"CAPEX {label} payment share", allow_none=False) for v in profile_raw]
        if any(v < 0 or v > 100 for v in profile):
            raise _err("BESS_COST_PAYMENT_PROFILE_INVALID", f"CAPEX {label}: each payment share must be 0 to 100 %")
        if sum(profile, Decimal(0)) != Decimal(100):
            raise _err("BESS_COST_PAYMENT_PROFILE_INVALID",
                       f"CAPEX {label}: payment shares total {sum(profile, Decimal(0))} %, they must total exactly 100 %")
    if amount is not None and amount > 0:
        if treatment is None:
            raise _err("BESS_COST_TREATMENT_REQUIRED", f"CAPEX {label}: choose the depreciation treatment")
        if treatment == NON_DEPRECIABLE:
            raise _err("BESS_COST_NON_DEPRECIABLE_UNSUPPORTED",
                       f"CAPEX {label}: a non-depreciable hard CAPEX line is not supported (the generic tax template "
                       "depreciates every hard CAPEX item for tax, so a book-only exclusion is not modelled)")
        if asset_class is None:
            raise _err("BESS_COST_ASSET_CLASS_REQUIRED", f"CAPEX {label}: choose an asset class")
        if life is None:
            raise _err("BESS_COST_LIFE_REQUIRED", f"CAPEX {label}: enter the book life in years (no default is applied)")
        if profile is None:
            raise _err("BESS_COST_PAYMENT_PROFILE_REQUIRED", f"CAPEX {label}: enter the payment profile over the construction periods")
    return {"id": expected_id, "label": label, "amount_keur": _num_out(amount), "treatment": treatment,
            "asset_class": asset_class, "book_life_years": life,
            "payment_profile_pct": None if profile is None else [_num_out(v) for v in profile], "note": note}


def _opex_row(obj: Any, expected_id: str, itemized: bool) -> dict:
    if not isinstance(obj, dict) or set(obj) != _OPEX_KEYS:
        raise _err("BESS_COST_SCHEMA", f"OPEX row {expected_id}: keys must be exactly {sorted(_OPEX_KEYS)}")
    if obj["id"] != expected_id:
        raise _err("BESS_COST_SCHEMA", f"fixed OPEX rows must be in the fixed order; expected {expected_id!r}")
    label = _text(obj["label"], f"OPEX {expected_id} label", MAX_LABEL, required=True)
    note = _text(obj["note"], f"OPEX {expected_id} note", MAX_NOTE, required=False)
    amount = _decimal(obj["y1_amount_keur"], f"Fixed OPEX {label} year-1 amount (kEUR/year)")
    if amount is None and itemized:
        raise _err("BESS_COST_AMOUNT_NOT_ENTERED",
                   f"Fixed OPEX {label}: enter a year-1 amount in kEUR/year (0 is a valid entry; a blank is never read as 0)")
    if amount is not None and (amount < 0 or amount > MAX_AMOUNT_KEUR):
        raise _err("BESS_COST_NUMBER", f"Fixed OPEX {label} amount must be between 0 and {MAX_AMOUNT_KEUR} kEUR/year")
    index = _decimal(obj["indexation_pct"], f"Fixed OPEX {label} indexation (%/year)")
    if index is not None and not INDEXATION_BOUNDS_PCT[0] <= index <= INDEXATION_BOUNDS_PCT[1]:
        raise _err("BESS_COST_INDEXATION_INVALID",
                   f"Fixed OPEX {label}: indexation must be between {INDEXATION_BOUNDS_PCT[0]} and {INDEXATION_BOUNDS_PCT[1]} %/year")
    if amount is not None and amount > 0 and index is None:
        raise _err("BESS_COST_INDEXATION_REQUIRED", f"Fixed OPEX {label}: enter the annual indexation in % (0 is valid)")
    return {"id": expected_id, "label": label, "y1_amount_keur": _num_out(amount), "indexation_pct": _num_out(index), "note": note}


def parse(raw: Any) -> dict:
    """Strictly validate the document (structure, units, completeness of non-zero rows). Returns the canonical dict."""
    obj = _load(raw)
    if not isinstance(obj, dict) or set(obj) != {"version", "mode", "capex", "fixed_opex"}:
        raise _err("BESS_COST_SCHEMA", "keys must be exactly version, mode, capex, fixed_opex")
    if obj["version"] != VERSION or isinstance(obj["version"], bool):
        raise _err("BESS_COST_SCHEMA", f"version must be {VERSION}")
    if obj["mode"] not in (MODE_TOTAL_ONLY, MODE_ITEMIZED):
        raise _err("BESS_COST_MODE_INVALID", f"mode must be {MODE_TOTAL_ONLY} or {MODE_ITEMIZED}")
    itemized = obj["mode"] == MODE_ITEMIZED
    if not isinstance(obj["capex"], list) or len(obj["capex"]) != len(CAPEX_ROWS):
        raise _err("BESS_COST_SCHEMA", f"capex must list exactly {len(CAPEX_ROWS)} rows")
    if not isinstance(obj["fixed_opex"], list) or len(obj["fixed_opex"]) != len(OPEX_ROWS):
        raise _err("BESS_COST_SCHEMA", f"fixed_opex must list exactly {len(OPEX_ROWS)} rows")
    capex = [_capex_row(row, rid, itemized) for row, (rid, _) in zip(obj["capex"], CAPEX_ROWS)]
    opex = [_opex_row(row, rid, itemized) for row, (rid, _) in zip(obj["fixed_opex"], OPEX_ROWS)]
    for group, rows in (("CAPEX", capex), ("fixed OPEX", opex)):
        seen: set[str] = set()
        for row in rows:
            key = row["label"].casefold()
            if key in seen or key in _RESERVED_NAMES:
                raise _err("BESS_COST_LABEL_DUPLICATE", f"{group} label {row['label']!r} is duplicated or reserved; labels must be unique")
            seen.add(key)
    if itemized and not any((row["amount_keur"] or 0) > 0 for row in capex):
        raise _err("BESS_COST_ITEMIZED_CAPEX_REQUIRED", "itemized mode needs at least one CAPEX line above 0 kEUR")
    return {"version": VERSION, "mode": obj["mode"], "capex": capex, "fixed_opex": opex}


def canonical_json(raw: Any) -> str:
    return json.dumps(parse(raw), sort_keys=True, separators=(",", ":"), allow_nan=False)


def document_sha256(raw: Any) -> str | None:
    if raw in (None, ""):
        return None
    return hashlib.sha256(canonical_json(raw).encode("utf-8")).hexdigest()


def starting_document() -> dict:
    """The proposed labels as an empty TOTAL_ONLY starting document (never saved by a read; no amounts, lives or weights)."""
    return {"version": VERSION, "mode": MODE_TOTAL_ONLY,
            "capex": [{"id": rid, "label": label, "amount_keur": None, "treatment": None, "asset_class": None,
                       "book_life_years": None, "payment_profile_pct": None, "note": ""} for rid, label in CAPEX_ROWS],
            "fixed_opex": [{"id": rid, "label": label, "y1_amount_keur": None, "indexation_pct": None, "note": ""}
                           for rid, label in OPEX_ROWS]}


def effective_document(snapshot: Mapping[str, Any] | None) -> dict | None:
    """The saved document (``None`` when absent). Raises ``BessCostError`` for a stored document that no longer validates."""
    raw = (snapshot or {}).get(SNAPSHOT_KEY)
    if raw in (None, "") or (isinstance(raw, str) and not raw.strip()):
        return None
    return parse(raw)


def mode_of(snapshot: Mapping[str, Any] | None) -> str:
    doc = effective_document(snapshot)
    return doc["mode"] if doc else MODE_TOTAL_ONLY


def construction_periods(project) -> tuple:
    """The construction columns the generic construction funding uses (same PeriodEngine arguments)."""
    from finco_core.engine.date_authority import exact_dates_end
    from finco_core.engine.period_engine import PeriodEngine, PeriodFrequency as EnginePeriodFrequency
    info = project.info
    engine = PeriodEngine(
        financial_close=info.financial_close, construction_months=info.construction_months,
        horizon_years=info.horizon_years, ppa_years=project.revenue.ppa_term_years,
        frequency=EnginePeriodFrequency.SEMESTRIAL, cod_date=info.cod_date,
        period_axis_convention=getattr(info.period_axis_convention, "value", info.period_axis_convention),
        dated_life_end_exclusive=exact_dates_end(info))
    return tuple(p for p in engine.periods() if p.is_construction)


def check_axis(doc: dict, n_periods: int) -> None:
    for row in doc["capex"]:
        if (row["amount_keur"] or 0) > 0 and len(row["payment_profile_pct"]) != n_periods:
            raise _err("BESS_COST_PAYMENT_PROFILE_AXIS_MISMATCH",
                       f"CAPEX {row['label']}: the payment profile has {len(row['payment_profile_pct'])} shares but the project "
                       f"has {n_periods} construction periods (never rescaled; re-enter the profile)")


def apply_document(project, doc: dict | None):
    """Replace hard CAPEX and fixed OPEX by the ITEMIZED document. TOTAL_ONLY / absent returns the SAME object."""
    if doc is None or doc["mode"] != MODE_ITEMIZED:
        return project
    from finco_core.inputs._models import AssetClass, CapexItem, OpexItem
    if getattr(project, "hierarchical_opex_capability", None) is not None:
        raise _err("BESS_COST_DUPLICATE_AUTHORITY", "hierarchical OPEX is active")
    if getattr(project.info, "use_opex_line_item_engine", False):
        raise _err("BESS_COST_DUPLICATE_AUTHORITY", "the OPEX line-item engine is active")
    check_axis(doc, len(construction_periods(project)))
    unused = CapexItem(name="Unused", amount_keur=0.0, asset_class=AssetClass.CIVIL_GRID)
    slots: dict[str, Any] = {name: unused for name in type(project.capex)._CAPEX_ITEM_FIELDS}
    for row in doc["capex"]:
        amount = float(row["amount_keur"] or 0)
        if amount > 0:
            item = CapexItem(name=row["label"], amount_keur=amount, y0_share=0.0,
                             spending_profile=tuple(float(Decimal(str(v)) / 100) for v in row["payment_profile_pct"]),
                             asset_class=AssetClass(row["asset_class"]), useful_life_override=int(row["book_life_years"]),
                             is_depreciable=True)
        else:
            item = CapexItem(name=row["label"], amount_keur=0.0, asset_class=AssetClass.CIVIL_GRID)
        slots[CAPEX_SLOT[row["id"]]] = item
    opex = tuple(OpexItem(name=row["label"], y1_amount_keur=float(row["y1_amount_keur"]),
                          annual_inflation=float(Decimal(str(row["indexation_pct"])) / 100))
                 for row in doc["fixed_opex"] if (row["y1_amount_keur"] or 0) > 0)
    return dataclasses.replace(project, capex=dataclasses.replace(project.capex, **slots), opex=opex)


# Cost keys a scenario or the Working Copy could use to set CAPEX / OPEX amounts outside this document.
_SCENARIO_COST_KEYS = frozenset({"total_capex_keur", "opex_y1_keur", "_capex_sub_line_overrides", "_opex_sub_line_overrides"})


def _is_cost_key(key: str) -> bool:
    """A scenario override that sets a CAPEX / OPEX amount, timing or exception outside the itemized document."""
    return key in _SCENARIO_COST_KEYS or key.startswith(("capex_", "opex_"))


def other_cost_authorities(snapshot: Mapping[str, Any] | None, project_id: str | None,
                           scenario_overrides: Mapping[str, Any] | None) -> list[str]:
    """Every CAPEX / OPEX amount authority that would coexist with ITEMIZED (empty list = the document is the only one)."""
    found: list[str] = []
    snap = snapshot or {}
    from app.v2.opex_assembly import has_per_line_overrides
    if has_per_line_overrides(snap):
        found.append("OPEX_PER_LINE_OVERRIDES")
    from app.capex_profiles.config import SNAPSHOT_KEY as PROFILE_KEY
    if str(snap.get(PROFILE_KEY) or "").strip():
        found.append("CAPEX_MONTHLY_PROFILE")
    from app.opex_annual_exceptions import effective_raw as opex_annual_raw
    try:
        if opex_annual_raw(snap, None):
            found.append("OPEX_ANNUAL_EXCEPTIONS")
    except Exception:  # noqa: BLE001 - an unreadable exception document is itself a coexisting authority
        found.append("OPEX_ANNUAL_EXCEPTIONS")
    for key in sorted(scenario_overrides or {}):
        if _is_cost_key(key) or key == SNAPSHOT_KEY:
            found.append(f"SCENARIO_OVERRIDE:{key}")
    if project_id:
        from app.services.capex_sub_lines_integration import _load_active_sub_lines
        if _load_active_sub_lines(project_id):
            found.append("CAPEX_SUB_LINES")
        from app.persistence.db import get_cursor
        from app.persistence.opex_sub_lines import list_sub_lines_for_project as list_opex
        with get_cursor() as cur:
            if list_opex(cur, project_id):
                found.append("OPEX_SUB_LINES")
        from app.persistence.projects_repository import get_project_by_id
        from app.contingency_authority import resolve_pct
        record = get_project_by_id(project_id)
        replay = getattr(record, "replay_metadata", None) if record else None
        for kind in ("capex", "opex"):
            pct, _src = resolve_pct(replay, scenario_overrides, kind)
            if pct is not None:
                found.append(f"CONTINGENCY_{kind.upper()}")
    return found


def assert_single_authority(snapshot, project_id, scenario_overrides) -> None:
    doc = effective_document(snapshot)
    if doc is None or doc["mode"] != MODE_ITEMIZED:
        return
    found = other_cost_authorities(snapshot, project_id, scenario_overrides)
    if found:
        raise _err("BESS_COST_DUPLICATE_AUTHORITY",
                   "itemized Storage costs must be the only CAPEX/OPEX amount authority; remove or switch back to total-only: "
                   + ", ".join(found))


def refuse_inactive_cost_write(snapshot: Mapping[str, Any] | None, snapshot_keys) -> None:
    """FINCO53E: while ITEMIZED is active, the total-only CAPEX / OPEX inputs are inactive. Writing one through a generic writer
    (single field, batch / grid, Save All) would create a second mutable amount authority, so it is refused with a typed error;
    switch the Storage cost editor back to total-only first (explicit preview + acknowledgment). No-op otherwise."""
    keys = [k for k in (snapshot_keys or ()) if k and k != SNAPSHOT_KEY and _is_cost_key(str(k))]
    if not keys or not str((snapshot or {}).get(SNAPSHOT_KEY) or "").strip():
        return
    try:
        itemized = mode_of(snapshot) == MODE_ITEMIZED
    except BessCostError:
        itemized = True  # an unreadable document never unlocks a second authority
    if itemized:
        from app.workbook.update_service import FieldValidationError, FieldErrorClass
        raise FieldValidationError(
            "BESS_COST_TOTAL_ONLY_INACTIVE: itemized Storage cost lines are the active CAPEX/fixed OPEX authority; "
            f"{', '.join(sorted(set(map(str, keys))))} is an inactive total-only input. Edit the itemized lines, or switch the "
            "Storage cost editor back to total-only first.", FieldErrorClass.INVALID)


def project_has_itemized_costs(project_id: str | None) -> bool:
    """True when any workspace of this project stores an ITEMIZED cost document (draft or saved snapshot)."""
    if not project_id:
        return False
    from app.persistence.db import get_cursor
    with get_cursor() as cur:
        cur.execute("SELECT draft_snapshot_json, saved_snapshot_json FROM workspace_states WHERE project_id=?", (project_id,))
        rows = cur.fetchall()
    for row in rows:
        for raw in (row[0], row[1]):
            try:
                snap = json.loads(raw or "{}")
            except ValueError:
                continue
            if isinstance(snap, dict) and str(snap.get(SNAPSHOT_KEY) or "").strip():
                try:
                    if mode_of(snap) == MODE_ITEMIZED:
                        return True
                except BessCostError:
                    return True  # an unreadable document is never treated as absent (fail closed)
    return False


def refuse_project_authority_with_itemized(project_id: str | None, authority: str) -> None:
    """Shared fold guard: project-level CAPEX/OPEX sub-lines or contingency never stack on itemized Storage costs, on ANY
    engine path (Run, compare, export, save-run, ...). Called only when such an authority actually exists for the project."""
    if project_has_itemized_costs(project_id):
        raise _err("BESS_COST_DUPLICATE_AUTHORITY",
                   f"itemized Storage costs must be the only CAPEX/OPEX amount authority; remove {authority} or switch back to total-only")


def _round(x: float) -> float:
    return round(float(x), 9)


def effective_cost_lines(project) -> dict:
    """Read-only view of the hard CAPEX / fixed OPEX items a ProjectInputs carries (no calculation beyond sums)."""
    n = len(construction_periods(project))
    capex = []
    for item in project.capex.capex_items():
        weights = [0.0] * n
        if n:
            weights[0] += float(item.y0_share)
            for i, share in enumerate(item.spending_profile):
                if i < n:
                    weights[i] += float(share)
        capex.append({"name": item.name, "amount_keur": _round(item.amount_keur),
                      "asset_class": getattr(item.asset_class, "value", str(item.asset_class)),
                      "book_life_years": item.useful_life_override, "is_depreciable": bool(item.is_depreciable),
                      "payment_weights_pct": [_round(w * 100) for w in weights]})
    opex = [{"name": i.name, "y1_amount_keur": _round(i.y1_amount_keur), "indexation_pct": _round(i.annual_inflation * 100)}
            for i in (project.opex or ())]
    return {"capex": capex, "fixed_opex": opex,
            "hard_capex_total_keur": _round(sum(r["amount_keur"] for r in capex)),
            "fixed_opex_y1_total_keur": _round(sum(r["y1_amount_keur"] for r in opex)),
            "construction_periods": n}


def transition_preview(old_mode: str, old_lines: dict | None, new_doc: dict, new_lines: dict | None) -> dict:
    """What a mode conversion changes (both directions). Nothing is allocated, discarded or resurrected silently."""
    def totals(lines):
        return (None, None) if lines is None else (lines["hard_capex_total_keur"], lines["fixed_opex_y1_total_keur"])
    oc, oo = totals(old_lines)
    nc, no = totals(new_lines)
    return {
        "from_mode": old_mode, "to_mode": new_doc["mode"],
        "old": {"hard_capex_total_keur": oc, "fixed_opex_y1_total_keur": oo, "lines": old_lines},
        "new": {"hard_capex_total_keur": nc, "fixed_opex_y1_total_keur": no, "lines": new_lines},
        "difference": {"hard_capex_keur": None if oc is None or nc is None else _round(nc - oc),
                       "fixed_opex_y1_keur": None if oo is None or no is None else _round(no - oo)},
        "notes": ("Old amounts are not allocated to the new lines and are not deleted: the inactive authority stays stored and "
                  "becomes effective again only through another acknowledged conversion.",
                  TAX_LIFE_DISCLOSURE, TIMING_DISCLOSURE),
    }


def preview_digest(preview: dict) -> str:
    text = json.dumps(preview, sort_keys=True, separators=(",", ":"), allow_nan=False, default=str)
    return hashlib.sha256(b"finco53d-storage-cost-conversion-v1\0" + text.encode("utf-8")).hexdigest()


def run_cost_record(project, mode: str, doc_sha: str | None) -> dict:
    """Run-bound record of the cost lines THIS Run used (read from the same inputs; persisted with the Run, never recomputed)."""
    lines = effective_cost_lines(project)
    return {"mode": mode, "authority": COST_AUTHORITY_ITEMIZED if mode == MODE_ITEMIZED else "TOTAL_ONLY_EXISTING_INPUTS",
            "document_sha256": doc_sha, **lines,
            "excluded_dispatch_costs": [label for label, _ in EXCLUDED_COSTS[:4]],
            "tax_life_disclosure": TAX_LIFE_DISCLOSURE, "timing_disclosure": TIMING_DISCLOSURE,
            "limitation": (None if mode == MODE_ITEMIZED else
                           "Total-only CAPEX/OPEX: Storage cost categories, asset classes and lives are not itemized for this Run.")}


def finite(x) -> bool:
    return isinstance(x, (int, float)) and not isinstance(x, bool) and math.isfinite(x)


import contextlib as _contextlib
import contextvars as _contextvars

_COST_WRITE_GATE = _contextvars.ContextVar("bess_cost_items_write_gate", default=False)


@_contextlib.contextmanager
def cost_write_gate():
    """Open ONLY inside ``POST /v2/workbook/bess/costs`` (owner, scope, bound CSRF, CAS, conversion acknowledgment).

    Every other writer (generic field update, batch, Save All, import) validates the field with the gate closed and is
    refused, so the conversion preview / acknowledgment and the single-authority check can never be bypassed."""
    token = _COST_WRITE_GATE.set(True)
    try:
        yield
    finally:
        _COST_WRITE_GATE.reset(token)


def cost_write_open() -> bool:
    return bool(_COST_WRITE_GATE.get())
