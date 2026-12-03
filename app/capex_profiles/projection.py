"""Read-only CAPEX item catalogue and construction timeline for the planner.

Reuses the existing authorities and writes nothing:
  * amounts: the workspace input set (category scalar inputs) and the active ``capex_sub_lines`` rows - exactly the rows the
    existing folding adds into the canonical category amounts;
  * timeline: the existing ``PeriodEngine`` fed with the project's own financial-close / construction / COD inputs, using the
    same construction-period convention as ``derive_construction_financing`` (period end exclusive);
  * C.13 contingency, C.17/C.18, IDC, bank/commitment fees, VAT costs and reserves are DERIVED or financing items and are not
    spending-profile eligible.
"""
from __future__ import annotations

from dataclasses import dataclass
from datetime import date, timedelta
from typing import Any, Optional

from app.persistence.capex_sub_lines import (
    ALLOWED_PARENT_CATEGORIES, CAPEX_CATEGORY_TO_FIELD, REJECTED_PARENT_CATEGORIES, get_active_sub_lines_for_project,
)
from app.workbook.registry import WORKBOOK
from app.workbook.specs import FieldKind

KIND_CATEGORY_BASE = "CATEGORY_BASE"
KIND_SUB_LINE = "SUB_LINE"


@dataclass(frozen=True)
class CapexItemView:
    item_key: str
    kind: str                       # CATEGORY_BASE | SUB_LINE
    label: str
    category_code: str
    amount_keur: float
    eligible: bool = True


@dataclass(frozen=True)
class Timeline:
    available: bool
    reason: str
    months: int
    month_start: tuple[date, ...] = ()
    month_to_period: tuple[int, ...] = ()
    period_starts: tuple[date, ...] = ()
    period_ends: tuple[date, ...] = ()          # inclusive last day, as in the construction financing input
    source: str = ""


def _field_to_category() -> dict[str, str]:
    out: dict[str, str] = {}
    for code, field in CAPEX_CATEGORY_TO_FIELD.items():
        out.setdefault(field, code)
    return out


def catalogue(pis, project_id: str) -> tuple[tuple[CapexItemView, ...], tuple[CapexItemView, ...]]:
    """(eligible leaf items, excluded derived/financing items) exactly as the Run folds them.

    The Run folds user sub-lines with REPLACE semantics: a category that has active sub-lines is owned by those sub-lines (its base
    amount is zeroed), otherwise by its base amount.  Eligible items are those LEAF rows only, so a parent and its children are never
    both items and nothing is counted twice.  Item keys: ``base:<CapexStructure field>`` or the sub-line business code.
    """
    import dataclasses

    from app.capex_profiles.runtime import BASE_PREFIX, leaves_for
    from app.services.capex_sub_lines_integration import apply_user_sub_lines_replacing_base
    from app.workbook.service import WorkbookService

    cat_of = _field_to_category()
    pi = WorkbookService.to_projectinputs(pis)
    folded = apply_user_sub_lines_replacing_base(pi.capex, project_id=project_id, scenario_overrides=None)
    if folded is not pi.capex:
        pi = dataclasses.replace(pi, capex=folded)
    subs = {s.business_code: s for s in get_active_sub_lines_for_project(project_id)}
    labels = {}
    for spec in WORKBOOK.all_fields():
        if spec.field_id.startswith("capex."):
            suffix = spec.field_id.rsplit(".", 1)[-1]
            labels["ops_prep" if suffix == "ops_preparation" else suffix] = (spec.label, spec.field_id)
    eligible: list[CapexItemView] = []
    for leaf in leaves_for(pi.capex, project_id):
        if leaf.amount_keur <= 0:
            continue
        if leaf.item_key.startswith(BASE_PREFIX):
            label = labels.get(leaf.category_field, (leaf.category_field, ""))[0]
            eligible.append(CapexItemView(leaf.item_key, KIND_CATEGORY_BASE, label, cat_of.get(leaf.category_field, ""), leaf.amount_keur))
        else:
            sub = subs.get(leaf.item_key)
            eligible.append(CapexItemView(leaf.item_key, KIND_SUB_LINE, sub.label if sub else leaf.item_key,
                                          sub.parent_category_code if sub else "", leaf.amount_keur))
    excluded: list[CapexItemView] = []
    for spec in WORKBOOK.all_fields():
        if not spec.field_id.startswith("capex.") or spec.field_id == "capex.summary.total":
            continue
        suffix = spec.field_id.rsplit(".", 1)[-1]
        field_name = "ops_prep" if suffix == "ops_preparation" else suffix
        if spec.kind != FieldKind.INPUT or not spec.editable:
            value = pis.get(spec.field_id)
            excluded.append(CapexItemView(spec.field_id, "DERIVED", spec.label, cat_of.get(field_name, ""),
                                          float(value) if isinstance(value, (int, float)) else 0.0, False))
    for sub in subs.values():
        if sub.parent_category_code in REJECTED_PARENT_CATEGORIES or sub.parent_category_code not in ALLOWED_PARENT_CATEGORIES \
                or CAPEX_CATEGORY_TO_FIELD.get(sub.parent_category_code) == "contingencies":
            excluded.append(CapexItemView(sub.business_code, "DERIVED", sub.label, sub.parent_category_code, sub.amount_keur, False))
    return tuple(eligible), tuple(excluded)


def build_timeline(snapshot: dict[str, Any], months: int) -> Timeline:
    """Month dates and the existing construction-period index of each month.  Degrades to 'unavailable' rather than inventing dates."""
    try:
        import dataclasses
        from app.capex_profiles.binding import month_grid
        from app.input_adapter import build_projectinputs_from_snapshot
        from finco_core.inputs import PeriodFrequency as InputPeriodFrequency
        from financial_engine.financing.generic_product_policy import derive_construction_financing

        pi = build_projectinputs_from_snapshot(snapshot)
        info = pi.info
        if info.period_frequency != InputPeriodFrequency.SEMESTRIAL:
            return Timeline(False, "UNSUPPORTED_PERIOD_FREQUENCY", months)      # same boundary as the construction financing derivation
        # Positive placeholder amounts with an empty timing vector and zero year-zero
        # share have no default schedule until profiled in the planner; omit them only
        # when asking derive_construction_financing for construction period dates.
        updates = {
            f: dataclasses.replace(getattr(pi.capex, f), amount_keur=0.0)
            for f in pi.capex._CAPEX_ITEM_FIELDS
            if float(getattr(pi.capex, f).amount_keur) > 0.0
            and float(getattr(pi.capex, f).y0_share) == 0.0
            and len(getattr(pi.capex, f).spending_profile) == 0
        }
        pi_dates = dataclasses.replace(pi, capex=dataclasses.replace(pi.capex, **updates)) if updates else pi
        construction = derive_construction_financing(pi_dates)
        grid = month_grid(construction, months)
        starts = tuple(p.start_date for p in construction.periods)
        ends = tuple(p.end_date for p in construction.periods)
        return Timeline(True, "", months, grid.starts, grid.month_to_period, starts, ends, "PeriodEngine (project financial close / construction / COD inputs)")
    except Exception as exc:                                    # noqa: BLE001 - any timeline failure must degrade, never guess
        return Timeline(False, f"TIMELINE_UNAVAILABLE:{type(exc).__name__}", months)

