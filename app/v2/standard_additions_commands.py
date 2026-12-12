"""WF06C — explicit, user-confirmed addition of missing STANDARD cost lines (Solar / Wind).

A separate, separately versioned command (never part of the staged Save): it creates only catalogue rows that the pure planner
(``app.cost_line_ledger.standard_additions``) classifies ``ADD``, each at an explicit amount of 0, in ONE exclusive transaction with the
same composite-identity CAS, workbook-version check and protected-reference guards as the existing Add line command.

* idempotent: the plan is recomputed INSIDE the transaction; rows that already exist are never re-added, a repeat creates nothing, leaves
  the composite hash unchanged and does not mark the workspace dirty;
* collision-safe: ``UNIQUE(project_id, business_code)`` backs the in-transaction plan; any other code the caller names is refused
  before anything is written;
* no existing row, UUID, label, amount, row version, scope or history is touched; user lines (``U###``) are never involved;
* nothing is recalculated and nothing is Run.
"""
from __future__ import annotations

from typing import Any, Iterable, Optional, Sequence

from app.cost_line_ledger.standard_additions import (
    ADD, STANDARD_ADDITION_SOURCE, STANDARD_ADDITIONS_VERSION, SUPPORTED_TECHNOLOGIES, plan_standard_additions,
)


class StandardAdditionError(ValueError):
    """A typed, user-facing refusal. ``code`` is the stable machine code, ``status`` the HTTP status it maps to."""

    def __init__(self, code: str, message: str, status: int = 422):
        super().__init__(message)
        self.code = code
        self.status = status


class _NothingToAdd(Exception):
    """Internal: the transaction found no ADD row; raised to roll back without touching the workspace hash."""


def _existing_rows(cur: Any, project_id: str, sheet: str) -> list[dict[str, Any]]:
    if sheet == "capex":
        from app.persistence.capex_sub_lines import list_sub_lines_for_project
    else:
        from app.persistence.opex_sub_lines import list_sub_lines_for_project
    return [{"business_code": r.business_code, "label": r.label, "active": bool(r.is_active),
             "category": getattr(r, "parent_category_code", None) or getattr(r, "parent_group_code", "")}
            for r in list_sub_lines_for_project(cur, project_id, include_inactive=True)]


def preview_standard_additions(project_record: Any, sheet: str) -> dict[str, Any]:
    """Read-only plan for the saved lines of ``project_record`` (never writes)."""
    from app.persistence.db import get_connection

    technology = str(getattr(project_record, "project_type", "") or "").strip().lower()
    with get_connection() as conn:
        cur = conn.cursor()
        rows = _existing_rows(cur, project_record.project_id, sheet)
    return plan_standard_additions(technology, sheet, rows)


def _guards(project_record: Any, sheet: str, workbook_version: str):
    """Protected-reference / storage / technology / workbook-version guards, mapped to ``StandardAdditionError``."""
    if sheet == "capex":
        from app.v2 import capex_commands as c
        err_protected, err_version, check_allows, check_version = (c.CapexProtectedReferenceError, c.CapexVersionMismatchError,
                                                                   c._check_project_allows, c._check_workbook_version)
    else:
        from app.v2 import opex_commands as c
        err_protected, err_version, check_allows, check_version = (c.OpexProtectedReferenceError, c.OpexVersionMismatchError,
                                                                   c._check_project_allows, c._check_workbook_version)
    technology = str(getattr(project_record, "project_type", "") or "").strip().lower()
    if technology not in SUPPORTED_TECHNOLOGIES:
        raise StandardAdditionError("UNSUPPORTED_VERTICAL", "Standard lines are available for Solar and Wind projects only.")
    try:
        check_allows(project_record)
        check_version(workbook_version)
    except err_protected as exc:
        raise StandardAdditionError("PROTECTED_REFERENCE", str(exc), 403) from exc
    except err_version as exc:
        raise StandardAdditionError("STALE_WORKBOOK", str(exc), 409) from exc
    return c


def add_standard_lines(
    *,
    project_record: Any,
    user_id: str,
    sheet: str,
    codes: Sequence[str],
    workbook_version: str,
    expected_content_hash: str,
) -> dict[str, Any]:
    """Create the named standard lines (all must be ``ADD`` in the in-transaction plan).

    Returns ``{"created": [...], "already_present": [...], "content_hash": <new or unchanged>}``.  Raises ``StandardAdditionError``.
    """
    if sheet not in ("capex", "opex"):
        raise StandardAdditionError("SHEET_UNKNOWN", f"Unknown sheet {sheet!r}.", 404)
    requested = list(dict.fromkeys(str(c).strip() for c in codes if str(c).strip()))
    if not requested:
        raise StandardAdditionError("NO_LINES_SELECTED", "Select at least one standard line to add.")
    if len(requested) > 64:
        raise StandardAdditionError("TOO_MANY_LINES", "At most 64 standard lines can be added in one request.")
    cmds = _guards(project_record, sheet, workbook_version)
    stale_error = cmds.CapexStaleIdentityError if sheet == "capex" else cmds.OpexStaleIdentityError
    command_error = cmds.CapexCommandError if sheet == "capex" else cmds.OpexCommandError
    technology = str(getattr(project_record, "project_type", "") or "").strip().lower()
    project_id: str = project_record.project_id
    hash_out = cmds._HashOut()
    created: list[dict[str, Any]] = []
    present: list[str] = []
    try:
        with cmds._exclusive_tx(user_id, project_id, expected_content_hash=expected_content_hash, hash_out=hash_out) as cur:
            plan = plan_standard_additions(technology, sheet, _existing_rows(cur, project_id, sheet))
            by_code = {r["code"]: r for r in plan["rows"]}
            unknown = [c for c in requested if c not in by_code]
            if unknown:
                raise StandardAdditionError("UNKNOWN_STANDARD_LINE", f"Not a standard {sheet.upper()} line: {', '.join(unknown)}.")
            blocked = [c for c in requested if by_code[c]["status"] not in (ADD, "PRESENT")]
            if blocked:
                raise StandardAdditionError(
                    "STANDARD_LINE_NOT_ADDABLE",
                    "These lines cannot be added: " + "; ".join(f"{c} ({by_code[c]['status']})" for c in blocked) + ". Nothing was changed.", 409)
            present = [c for c in requested if by_code[c]["status"] == "PRESENT"]
            todo = [by_code[c] for c in requested if by_code[c]["status"] == ADD]
            if not todo:
                raise _NothingToAdd()
            if sheet == "capex":
                from app.persistence.capex_sub_lines import create_sub_line
            else:
                from app.persistence.opex_sub_lines import create_sub_line
            for row in todo:
                meta = {"standard_addition": True, "standard_additions_version": STANDARD_ADDITIONS_VERSION,
                        "template_line_id": row["template_line_id"], "detail_code": row["code"]}
                common = dict(project_id=project_id, label=row["label"], amount_keur=0.0, business_code=row["code"],
                              comments="Standard line added at an explicit 0; enter an amount through the normal staged Save.",
                              source=STANDARD_ADDITION_SOURCE, replay_metadata=meta)
                if sheet == "capex":
                    line = create_sub_line(cur, parent_category_code=row["parent_group"], **common)
                else:
                    line = create_sub_line(cur, parent_group_code=row["parent_group"], inflation_pct=0.0, **common)
                created.append({"code": row["code"], "sub_line_id": line.sub_line_id, "label": row["label"], "parent_group": row["parent_group"]})
    except _NothingToAdd:
        return {"created": [], "already_present": present, "content_hash": expected_content_hash, "changed": False}
    except StandardAdditionError:
        raise
    except stale_error as exc:
        raise StandardAdditionError("STALE_WORKBOOK", str(exc), 409) from exc
    except command_error as exc:
        raise StandardAdditionError("STANDARD_LINES_REFUSED", str(exc), 422) from exc
    return {"created": created, "already_present": present, "content_hash": hash_out.value, "changed": True}


__all__ = ["StandardAdditionError", "add_standard_lines", "preview_standard_additions"]
