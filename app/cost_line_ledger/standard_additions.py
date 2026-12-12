"""Standard-line additions: which signed-off catalogue rows an EXISTING project is missing (pure, read-only planner).

The ``WF06B_COST_LEDGER_V1`` taxonomy lists every standard Solar/Wind cost line with a stable code (``B.03.01`` ...). A project only
carries a persisted row for a catalogue line when the reference seed materialised it: for Solar/Wind the seed never created rows for
the OPEX groups that have no reference OPEX item (B.03, B.04, B.05, B.08, B.09, B.10, B.11, B.12), so those groups are empty even
though their standard lines are in the ledger.  This module only *describes* the difference and decides, row by row, what an explicit
user-confirmed "add missing standard lines" action may add.  It writes nothing, changes no amount, no taxonomy and no ledger pin.

Rules (all deterministic, nothing guessed):
  * only ledger rows of kind ``editable_run_bound`` (signed-off mapping) are ever offered; ``unresolved_mapping`` rows (C.04, C.05, C.08,
    C.11, C.13, B.13), derived rows (C.17/C.18) and headings are never offered;
  * a row already persisted under the same stable code - active OR inactive - is ``PRESENT``; it is never re-added or reactivated;
  * a row whose label already exists in the same group under another code is ``LABEL_EXISTS_IN_GROUP`` - an existing (possibly custom)
    line already covers it, so no duplicate is created merely because the code differs;
  * a CAPEX row is ``BLOCKED_FIELD_BASE_RETAINED`` when its canonical field has no ACTIVE saved line: under REPLACE semantics the first
    active line (even at 0) would replace the field's base amount, which is an economic change - never done here;
  * every addable row is created at an explicit amount of 0 (OPEX inflation 0, the same value the existing Add line form defaults to);
    the user enters real amounts afterwards through the normal staged Save.
"""
from __future__ import annotations

import hashlib
import json
import re
from dataclasses import asdict, dataclass
from typing import Any, Iterable, Mapping, Optional

from app.cost_line_ledger.ledger import RowKind, ledger_rows

STANDARD_ADDITIONS_VERSION = "WF06C_STANDARD_ADDITIONS_V1"
STANDARD_ADDITION_SOURCE = "standard_addition"
SUPPORTED_TECHNOLOGIES = ("solar", "wind")

ADD = "ADD"
PRESENT = "PRESENT"
LABEL_EXISTS_IN_GROUP = "LABEL_EXISTS_IN_GROUP"
BLOCKED_FIELD_BASE_RETAINED = "BLOCKED_FIELD_BASE_RETAINED"

_STATUS_TEXT = {
    ADD: "Missing; can be added at 0.",
    PRESENT: "Already in this project (kept as is, active or inactive).",
    LABEL_EXISTS_IN_GROUP: "A line with this name already exists in the group under another code; not added.",
    BLOCKED_FIELD_BASE_RETAINED: ("Not added: this group has no active saved line, so adding one would replace the saved base amount "
                                  "of its canonical field. Add or reactivate a line with an explicit amount first."),
}

_NOTE_NONZERO_TIMING = ("Added at an explicit 0. Enter an amount through the normal staged Save; a CAPEX line with a positive amount "
                        "still needs a complete timing profile before Run.")

_WS = re.compile(r"\s+")


def _norm(label: Any) -> str:
    return _WS.sub(" ", str(label or "").strip()).casefold()


@dataclass(frozen=True)
class StandardLinePlanRow:
    code: str
    label: str
    sheet: str
    parent_group: str
    template_line_id: str
    status: str
    detail: str
    addable: bool
    amount_keur: float
    inflation_pct: Optional[float]
    overlap_note: Optional[str]


def _eligible_rows(technology: str, sheet: str):
    return tuple(r for r in ledger_rows(technology)
                 if r.sheet == sheet and r.row_kind == RowKind.EDITABLE_RUN_BOUND.value and r.taxonomy_signed_off)


def standard_additions_sha256() -> str:
    """Digest of the offered catalogue slice (technology, sheet, code, group, label): changes only when the offering changes."""
    payload = {t: [[r.sheet, r.finco_display_code, r.parent_group, r.label] for s in ("capex", "opex") for r in _eligible_rows(t, s)]
               for t in SUPPORTED_TECHNOLOGIES}
    return hashlib.sha256(json.dumps(payload, sort_keys=True, separators=(",", ":")).encode()).hexdigest()


def _capex_active_by_field(rows: Iterable[Mapping[str, Any]]) -> set[str]:
    from app.persistence.capex_sub_lines import CAPEX_CATEGORY_TO_FIELD

    return {CAPEX_CATEGORY_TO_FIELD[str(r.get("category"))] for r in rows
            if r.get("active") and str(r.get("category")) in CAPEX_CATEGORY_TO_FIELD}


def plan_standard_additions(technology: str, sheet: str, existing: Iterable[Mapping[str, Any]]) -> dict[str, Any]:
    """Row-by-row plan for one project and sheet.

    ``existing`` are the project's persisted rows (ACTIVE and INACTIVE) as ``{"business_code", "category", "label", "active"}``.
    Returns ``{"version", "technology", "sheet", "rows": [...], "counts": {...}}``; never raises for an unsupported technology (it
    returns an empty plan with ``supported=False`` so the caller can say so).
    """
    tech = (technology or "").strip().lower()
    if sheet not in ("capex", "opex"):
        raise ValueError(f"unknown sheet {sheet!r}")
    if tech not in SUPPORTED_TECHNOLOGIES:
        return {"version": STANDARD_ADDITIONS_VERSION, "technology": tech, "sheet": sheet, "supported": False, "rows": [],
                "counts": {ADD: 0, PRESENT: 0, LABEL_EXISTS_IN_GROUP: 0, BLOCKED_FIELD_BASE_RETAINED: 0}, "notes": []}
    existing = list(existing)
    codes_present = {str(r.get("business_code") or "") for r in existing}
    labels_by_group: dict[str, set[str]] = {}
    group_by_label: dict[str, set[str]] = {}
    for r in existing:
        labels_by_group.setdefault(str(r.get("category") or ""), set()).add(_norm(r.get("label")))
        group_by_label.setdefault(_norm(r.get("label")), set()).add(str(r.get("category") or ""))
    capex_fields_with_active = _capex_active_by_field(existing) if sheet == "capex" else set()
    out: list[StandardLinePlanRow] = []
    catalogue_groups_by_label: dict[str, set[str]] = {}
    eligible = _eligible_rows(tech, sheet)
    for r in eligible:
        catalogue_groups_by_label.setdefault(_norm(r.label), set()).add(r.parent_group)
    for r in eligible:
        code = r.finco_display_code
        if code in codes_present:
            status = PRESENT
        elif _norm(r.label) in labels_by_group.get(r.parent_group, set()):
            status = LABEL_EXISTS_IN_GROUP
        elif sheet == "capex":
            from app.persistence.capex_sub_lines import CAPEX_CATEGORY_TO_FIELD

            field = CAPEX_CATEGORY_TO_FIELD.get(r.parent_group)
            status = ADD if field in capex_fields_with_active else BLOCKED_FIELD_BASE_RETAINED
        else:
            status = ADD
        # Same wording elsewhere (another group of the catalogue, or already in this project under another group): flag, never merge.
        other_groups = sorted((catalogue_groups_by_label.get(_norm(r.label), set()) | group_by_label.get(_norm(r.label), set())) - {r.parent_group})
        overlap = (f"Same name also used in {', '.join(other_groups)}; confirm the scopes do not overlap before entering amounts."
                   if other_groups and status == ADD else None)
        out.append(StandardLinePlanRow(
            code=code, label=r.label, sheet=sheet, parent_group=r.parent_group, template_line_id=r.template_line_id, status=status,
            detail=_STATUS_TEXT[status], addable=status == ADD, amount_keur=0.0, inflation_pct=0.0 if sheet == "opex" else None,
            overlap_note=overlap))
    counts = {k: sum(1 for x in out if x.status == k) for k in (ADD, PRESENT, LABEL_EXISTS_IN_GROUP, BLOCKED_FIELD_BASE_RETAINED)}
    notes = [
        "Added lines start at an explicit amount of 0 and never change a total, a debt figure or a Run by themselves.",
        "Adding lines marks the saved workbook as changed, so the Last Run is shown as out of date until the next Run; nothing is recalculated.",
    ]
    if sheet == "opex":
        notes.append("OPEX lines are added with 0% inflation (the Add line default): set the inflation before entering an amount.")
    else:
        notes.append(_NOTE_NONZERO_TIMING)
    return {"version": STANDARD_ADDITIONS_VERSION, "technology": tech, "sheet": sheet, "supported": True,
            "rows": [asdict(x) for x in out], "counts": counts, "notes": notes}


def addable_codes(plan: Mapping[str, Any]) -> tuple[str, ...]:
    return tuple(r["code"] for r in plan.get("rows", ()) if r.get("addable"))


def rows_for_codes(plan: Mapping[str, Any], codes: Iterable[str]) -> tuple[dict[str, Any], ...]:
    wanted = list(dict.fromkeys(str(c) for c in codes))
    by_code = {r["code"]: r for r in plan.get("rows", ())}
    return tuple(by_code[c] for c in wanted if c in by_code)


__all__ = [
    "ADD", "PRESENT", "LABEL_EXISTS_IN_GROUP", "BLOCKED_FIELD_BASE_RETAINED", "STANDARD_ADDITIONS_VERSION", "STANDARD_ADDITION_SOURCE",
    "SUPPORTED_TECHNOLOGIES", "StandardLinePlanRow", "plan_standard_additions", "addable_codes", "rows_for_codes",
    "standard_additions_sha256",
]
