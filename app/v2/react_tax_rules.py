"""What the Tax page needs for rules by year: the saved document, the asset classes of the project, and the bridge of its last Run. Read-only."""
from __future__ import annotations

from typing import Any

from fastapi import APIRouter, Request

router = APIRouter()
PATH = "/model-react/tax/rules"
CLASS_NAMES = {"solar_panels": "Solar panels", "wind_turbines": "Wind turbines", "bess_cells": "Battery cells", "bess_pe": "Battery power electronics",
               "civil_grid": "Building work and grid", "soft_costs": "Development and other costs", "financial_costs": "Financing costs"}


@router.get(PATH)
def get_tax_rules(request: Request, project: str) -> Any:
    from app.persistence.workspace_repository import get_workspace_state
    from app.services.project_library_service import is_protected_reference
    from app.v2.react_workspace_router import _json, _resolve_project
    from app.v2.statement_presentation import TAX_RULE_LINES
    from app.workbook import tax_rules
    from app.workbook.service import WorkbookService

    user, record, owner, failure = _resolve_project(request, project)
    if failure is not None:
        return failure
    ws = get_workspace_state(owner, record.project_id)
    if ws is None:
        return _json({"ok": False, "code": "PROJECT_NOT_FOUND"}, 404)
    snapshot = ws.draft_snapshot or {}
    kind = record.project_type or snapshot.get("project_type")
    saved = str(snapshot.get(tax_rules.SNAPSHOT_KEY) or "")
    if not tax_rules.available(kind) and not saved:
        return _json({"ok": True, "offered": False})
    classes, years, stale = [], None, True
    try:
        from app.workbook.runtime_authority import resolve_runtime_freshness
        from financial_engine.tax_rules import _items
        pis = WorkbookService.build_draft_input_set_from_workspace(ws)
        stale = resolve_runtime_freshness(ws, current_composite_hash=getattr(pis, "content_hash", "") or "").is_stale
        project_inputs = pis.to_projectinputs()
        totals: dict[str, float] = {}
        for name, amount in _items(project_inputs):
            totals[name] = totals.get(name, 0.0) + amount
        classes = [{"key": k, "label": CLASS_NAMES.get(k, k), "amount_keur": v} for k, v in totals.items()]
        first = project_inputs.info.cod_date.year
        years = [first, first + int(project_inputs.info.horizon_years)]
    except Exception:  # noqa: BLE001 - inputs that cannot be read are named by the page that owns them; the rules can still be removed here
        pass
    statements = ws.last_financial_statements or {}
    run = statements.get("tax_rules") if isinstance(statements, dict) else None
    return _json({
        "ok": True, "offered": True, "available": tax_rules.available(kind), "field_id": tax_rules.FIELD_ID, "saved": saved,
        "editable": user.user_id == owner and not is_protected_reference(record), "classes": classes, "years": years,
        "run": None if not run else {**run, "stale": stale, "lines": [list(line) for line in TAX_RULE_LINES]}})
