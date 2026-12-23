"""The workspace documents that join the one Save (B2): one entry per existing writer, and no second set of rules.

Every document below already has its own route with its own checks. That route now calls a body that works on an open transaction,
and the one Save calls the same body. This module only says, per document: for which projects it exists, how its request text is
read, how its saved version is checked, and which body writes it. It opens no transaction, never commits and never runs the model.

Not here, on purpose: the confirmation of battery costs and tax (a step before a Run, not an edit), adding, deleting and moving cost
lines or scenarios, creating or importing a project, and Run.
"""
from __future__ import annotations

import json
from dataclasses import dataclass
from typing import Any, Callable, Mapping, Optional

from fastapi import HTTPException

PROJECT_NAME = "project_setup.identity.project_name"
CAPACITY = "project_setup.technical.capacity_mw"
_AGREEMENT_BYTES = 200_000


@dataclass(frozen=True)
class WorkspaceDocument:
    """One document of the request: its key, its JSON text and the token of the saved document the editor read (where it has one)."""

    key: str
    value: str
    base_token: Optional[str] = None


@dataclass(frozen=True)
class Problem:
    """Why one part of a Save was refused, in the words of its own writer."""

    document: str
    page: str
    status: int
    code: str
    message: str
    reload: bool = False
    detail: Optional[dict[str, Any]] = None

    def public(self) -> dict[str, Any]:
        return {"document": self.document, "page": self.page, "code": self.code, "message": self.message, "reload": self.reload,
                **({"detail": self.detail} if self.detail else {})}


class DocumentRefused(ValueError):
    def __init__(self, problem: Problem):
        super().__init__(problem.message)
        self.problem = problem


@dataclass
class Scope:
    """What a writer body needs. ``cur`` holds the one exclusive transaction."""

    cur: Any
    record: Any
    owner: str

    def workspace(self):
        from app.persistence.records import WorkspaceStateRecord
        row = self.cur.execute("SELECT * FROM workspace_states WHERE user_id=? AND project_id=?", (self.owner, self.record.project_id)).fetchone()
        if row is None:
            raise HTTPException(404, "Workspace unavailable.")
        return WorkspaceStateRecord.from_row(row)

    @property
    def at(self) -> dict[str, str]:
        return {"owner": self.owner, "project_id": self.record.project_id}


@dataclass(frozen=True)
class Owner:
    page: str
    max_bytes: int
    accepts: Callable[[Any], bool]
    #: request text -> what ``verify`` and ``apply`` receive; reads and writes nothing.
    read: Callable[[str], Any]
    verify: Callable[[Scope, Any, Optional[str]], None]
    apply: Callable[[Scope, Any], None]
    needs_token: bool = False


def _object(keys: set[str], optional: set[str] = frozenset()) -> Callable[[str], dict[str, Any]]:
    from app.workbook.interest_tax_config import unique_pairs

    def read(text: str) -> dict[str, Any]:
        try:
            body = json.loads(text, object_pairs_hook=unique_pairs)
        except ValueError as exc:
            raise HTTPException(422, "The request could not be read.") from exc
        if not isinstance(body, dict) or not keys <= set(body) <= keys | set(optional):
            raise HTTPException(422, "The request is not complete.")
        return body
    return read


def _technology(record: Any) -> str:
    return str(getattr(record, "project_type", "") or "").strip().lower()


def _renewable(record: Any) -> bool:
    return _technology(record) in ("solar", "wind")


def _storage(record: Any) -> bool:
    from app.workbook import bess_config
    return _technology(record) == "storage" and bess_config.ACTIVATION_ENABLED and bess_config.storage_creator_provenance(record)


def _investors(record: Any) -> bool:
    from app.workbook import bess_config
    return bess_config.storage_edit_refusal(record) is None


# ── Tax: interest limits ──
def _read_tax(text: str):
    from app.v2.react_interest_tax import read_document
    body = _object({"action", "config"})(text)
    return read_document(body["action"], body["config"])


def _verify_tax(scope: Scope, _doc: Any, token: Optional[str]) -> None:
    from app.v2.react_interest_tax import verify_in_tx
    verify_in_tx(scope.cur, base_token=token, **scope.at)


def _apply_tax(scope: Scope, doc: Any) -> None:
    from app.v2.react_interest_tax import apply_in_tx
    apply_in_tx(scope.cur, action=doc[0], raw=doc[1], **scope.at)


# ── Revenue: market price and CO2 schedules ──
def _read_curve(target: str) -> Callable[[str], dict[str, Any]]:
    def read(text: str) -> dict[str, Any]:
        from app.v2.react_revenue_curves import read_document
        body = {**_object({"action"}, {"points", "co2_enabled", "co2_mode", "co2_scalar_eur_mwh"})(text), "target": target}
        read_document(body)
        return body
    return read


def _verify_curve(scope: Scope, _doc: Any, token: Optional[str]) -> None:
    from app.v2.react_revenue_curves import verify_in_tx
    verify_in_tx(scope.cur, base_token=token, **scope.at)


def _apply_curve(scope: Scope, doc: Any) -> None:
    from app.v2.react_revenue_curves import apply_in_tx
    apply_in_tx(scope.cur, document=doc, **scope.at)


# ── Project: the name and the capacity, which also change the project list and the cost lines that came with the example ──
def _read_field(text: str) -> str:
    value = _object({"value"})(text)["value"]
    if not isinstance(value, str):
        raise HTTPException(422, "The value must be sent as text.")
    return value


def _apply_field(field_id: str) -> Callable[[Scope, str], None]:
    def apply(scope: Scope, value: str) -> None:
        from app.workbook.registry import WORKBOOK
        from app.workbook.update_service import WorkbookUpdateService
        WorkbookUpdateService.apply_draft_update(ws=scope.workspace(), field_id=field_id, raw_value=value, content_hash="",
                                                 workbook_version=WORKBOOK.version, project_record=scope.record, cur=scope.cur)
    return apply


# ── Costs: contingency percentages ──
def _read_contingency(text: str) -> Optional[float]:
    from app.contingency_authority import validate_pct
    pct = _object({"pct"})(text)["pct"]                        # null clears it; 0 is a percentage of its own
    try:
        return None if pct is None else validate_pct(pct)
    except ValueError as exc:
        raise HTTPException(422, "The contingency must be a number between 0 and 100.") from exc


def _apply_contingency(kind: str) -> Callable[[Scope, Optional[float]], None]:
    def apply(scope: Scope, pct: Optional[float]) -> None:
        from app.contingency_authority import resolve_pct
        from app.persistence.projects_repository import get_project_by_id
        from app.v2.capex_commands import write_contingency_in_tx
        from app.workbook.scenario_authority import resolve_active_scenario_overrides
        ws = scope.workspace()
        overrides, unavailable = resolve_active_scenario_overrides(scope.record, ws, scope.owner)
        if unavailable:
            raise HTTPException(422, "The active scenario could not be read. Reload the page.")
        record = get_project_by_id(scope.record.project_id) or scope.record
        if resolve_pct(getattr(record, "replay_metadata", None), overrides, kind)[1] == "scenario_override":
            raise HTTPException(409, "The active scenario sets the contingency. Change it in the scenario first.")
        write_contingency_in_tx(scope.cur, project_id=scope.record.project_id, kind=kind, clean=pct)
    return apply


# ── Battery ──
def _read_battery(text: str) -> str:
    from app.workbook.bess_config import writable_json
    writable_json(text)
    return text


def _verify_battery(scope: Scope, _doc: Any, token: Optional[str]) -> None:
    from app.workbook import bess_config
    from app.workbook.revenue_contracts_service import check_base_token_in_tx
    check_base_token_in_tx(scope.cur, base_token=token, field_id=bess_config.FIELD_ID, required=True, **scope.at)


def _apply_battery(scope: Scope, text: str) -> None:
    from app.workbook import bess_config
    from app.workbook.revenue_contracts_service import save_contracts_in_tx
    save_contracts_in_tx(scope.cur, expected_hash="", raw=text, field_id=bess_config.FIELD_ID, skip_cas=True, check_token=False, **scope.at)


def seed_battery_plan(scope: Scope, text: str) -> None:
    """The hours of the battery plan and the years of operation belong together. When both are in one Save, the new plan stands beside
    the new years while the fields are checked; ``_apply_battery`` then writes it through its own full check."""
    from app.persistence._helpers import _to_json
    from app.workbook import bess_config
    ws = scope.workspace()
    if ws.active_scenario_id:
        row = scope.cur.execute("SELECT is_base_case FROM scenarios WHERE scenario_id=? AND project_id=?",
                                (ws.active_scenario_id, scope.record.project_id)).fetchone()
        if row is None or not row["is_base_case"]:
            return
    draft = {**dict(ws.draft_snapshot or {}), bess_config.SNAPSHOT_KEY: bess_config.writable_json(text)}
    scope.cur.execute("UPDATE workspace_states SET draft_snapshot_json=? WHERE workspace_id=? AND user_id=?",
                      (_to_json(draft), ws.workspace_id, scope.owner))


def _read_battery_costs(text: str) -> dict[str, Any]:
    from app.workbook import bess_costs
    body = _object({"document"}, {"acknowledge"})(text)
    if not isinstance(body["document"], str) or not isinstance(body.get("acknowledge"), (str, type(None))):
        raise HTTPException(422, "The request is not complete.")
    bess_costs.parse(body["document"])
    return body


def _apply_battery_costs(scope: Scope, body: dict[str, Any]) -> None:
    from app.v2.bess_workspace_router import save_cost_document
    save_cost_document(record=scope.record, owner=scope.owner, ws=scope.workspace(), document=body["document"],
                       acknowledge=body.get("acknowledge"), content_hash="", cur=scope.cur)


# ── Scenarios: values typed in the grid, which exists only in the new workspace ──
def _scenario_grid(record: Any) -> bool:
    from app.v2.react_poc_router import workspace_frame_on
    return workspace_frame_on() and _renewable(record)


def _read_scenarios(text: str) -> list[dict[str, Any]]:
    from app.v2.react_scenario_grid import read_edits
    return read_edits(_object({"edits"})(text)["edits"])


def _verify_scenarios(scope: Scope, edits: Any, _token: Optional[str]) -> None:
    from app.v2.react_scenario_grid import verify_in_tx
    verify_in_tx(scope.cur, edits=edits, **scope.at)


def _apply_scenarios(scope: Scope, edits: Any) -> None:
    from app.v2.react_scenario_grid import apply_in_tx
    apply_in_tx(scope.cur, edits=edits, check_owner_terms=False, **scope.at)       # checked when every part of the Save is written


# ── Funding: co-investors, with their own version ledger in the same database ──
def _read_agreement(text: str) -> Any:
    from app.model_v2.investor_f4 import InvestorAgreementInputError, parse_terms
    body = _object({"action"}, {"agreement"})(text)
    if body["action"] == "remove" and body.get("agreement") in (None, ""):
        return None
    if body["action"] != "save" or not isinstance(body.get("agreement"), str):
        raise HTTPException(422, "Choose to save or to remove the co-investor terms.")
    terms = parse_terms(body["agreement"])
    if terms is None:
        raise InvestorAgreementInputError("An explicit agreement is required")
    return terms


def _verify_agreement(scope: Scope, terms: Any, _token: Optional[str]) -> None:
    from app.workbook.investor_agreement_service import check_agreement_version_in_tx
    check_agreement_version_in_tx(scope.cur, terms=terms, **scope.at)


def _apply_agreement(scope: Scope, terms: Any) -> None:
    from app.workbook.investor_agreement_service import save_agreement_in_tx
    save_agreement_in_tx(scope.cur, expected_hash="", terms=terms, skip_cas=True, **scope.at)


def _no_token(_scope: Scope, _doc: Any, _token: Optional[str]) -> None:
    """The saved version of the whole project covers this document; it has no version of its own."""


#: Before the contracts, the cost lines and the documents of the first combined save.
FIRST = ("interest_tax", "merchant_curve", "co2_curve")
#: After the cost lines, before the plan by month and the costs by year are checked against them.
AFTER_LINES = ("project_name", "capacity", "contingency_capex", "contingency_opex")
#: The owners' money and loan are checked after the last of these.
LAST = ("bess_contract", "bess_costs", "scenarios", "investors")
ORDER = FIRST + AFTER_LINES + LAST


def _any(_record: Any) -> bool:
    return True


OWNERS: Mapping[str, Owner] = {
    "interest_tax": Owner("Tax", 4_096, _renewable, _read_tax, _verify_tax, _apply_tax, needs_token=True),
    "merchant_curve": Owner("Revenue", 65_536, _renewable, _read_curve("merchant"), _verify_curve, _apply_curve, needs_token=True),
    "co2_curve": Owner("Revenue", 65_536, _renewable, _read_curve("co2"), _verify_curve, _apply_curve, needs_token=True),
    "project_name": Owner("Project", 2_000, _any, _read_field, _no_token, _apply_field(PROJECT_NAME)),
    "capacity": Owner("Project", 2_000, _any, _read_field, _no_token, _apply_field(CAPACITY)),
    "contingency_capex": Owner("Costs", 200, _renewable, _read_contingency, _no_token, _apply_contingency("capex")),
    "contingency_opex": Owner("Costs", 200, _renewable, _read_contingency, _no_token, _apply_contingency("opex")),
    "bess_contract": Owner("Battery", 2_100_000, _storage, _read_battery, _verify_battery, _apply_battery, needs_token=True),
    "bess_costs": Owner("Costs", 65_536, _storage, _read_battery_costs, _no_token, _apply_battery_costs),
    "scenarios": Owner("Scenarios", 65_536, _scenario_grid, _read_scenarios, _verify_scenarios, _apply_scenarios),
    "investors": Owner("Funding", _AGREEMENT_BYTES, _investors, _read_agreement, _verify_agreement, _apply_agreement),
}
assert tuple(OWNERS) == ORDER


def accepted_documents(record: Any) -> list[str]:
    """The documents the one Save writes for this project (the capability the workspace answer publishes)."""
    return [key for key, owner in OWNERS.items() if owner.accepts(record)]


def _split(text: str, fallback: str) -> tuple[str, str]:
    head, sep, rest = text.partition(":")
    head = head.strip()
    if head and head.replace("_", "").isalnum() and head.upper() == head and not head.isdigit():
        return head, rest.strip() if sep and rest.strip() else text
    return fallback, text


def problem_of(key: str, page: str, exc: Exception) -> Problem:
    """One refusal in the words and with the code of the writer that refused; anything else is not a refusal and is raised again."""
    from app.v2.bess_workspace_router import CostConversionUnconfirmed

    fallback = f"{key.upper()}_REFUSED"
    if isinstance(exc, DocumentRefused):
        return exc.problem
    if isinstance(exc, CostConversionUnconfirmed):
        return Problem(key, page, 409, exc.answer["error"], exc.answer["message"], False,
                       {"preview": exc.answer["preview"], "acknowledge": exc.answer["acknowledge"]})
    if isinstance(exc, HTTPException):
        body = exc.detail if isinstance(exc.detail, dict) else {"message": str(exc.detail)}
        return Problem(key, page, exc.status_code, str(body.get("code") or fallback), str(body.get("message") or "Not saved."),
                       bool(body.get("reload", exc.status_code == 409)),
                       {k: v for k, v in body.items() if k not in ("ok", "code", "message", "reload")} or None)
    if isinstance(exc, OverflowError):
        return Problem(key, page, 422, f"{key.upper()}_NUMBER_TOO_LARGE", "A number is too large to save.")
    if isinstance(exc, UnicodeError):
        return Problem(key, page, 422, f"{key.upper()}_TEXT_INVALID", "The text has a character that cannot be saved.")
    if not isinstance(exc, (ValueError, TypeError)):
        raise exc
    from app.capex_profiles.service import ProfileDocumentError
    from app.v2.cost_batch_commands import CostBatchConflictError
    from app.v2.save_all_commands import SaveAllDocumentStale, SaveAllEquityShlStale
    from app.workbook.update_service import StaleContentError
    if isinstance(exc, (StaleContentError, CostBatchConflictError, SaveAllDocumentStale, SaveAllEquityShlStale, ProfileDocumentError)):
        code = _split(str(exc), "")[0] or str(getattr(exc, "code", "") or fallback)
        return Problem(key, page, 409, code, "These values were changed elsewhere after this page read them. Nothing was saved.", True)
    from app.v2.react_revenue_curves import _CurvesConflict
    from app.workbook.investor_agreement_service import InvestorAgreementConflict
    from app.workbook.revenue_contracts_service import RevenueContractConflict
    changed = isinstance(exc, (_CurvesConflict, InvestorAgreementConflict, RevenueContractConflict))
    code, message = _split(str(exc), fallback)
    return Problem(key, page, 409 if changed else 422, str(getattr(exc, "code", "") or code), message, changed)


def read_documents(record: Any, documents) -> dict[str, tuple[Any, Optional[str]]]:
    """Shape, size and applicability of every submitted document, before a transaction is opened. All problems are reported together."""
    parsed: dict[str, tuple[Any, Optional[str]]] = {}
    problems: list[Problem] = []
    for item in documents:
        owner = OWNERS.get(item.key)
        if owner is None or item.key in parsed or any(p.document == item.key for p in problems):
            twice = owner is not None
            problems.append(Problem(item.key, owner.page if owner else "", 422, "SAVE_ALL_DUPLICATE_DOCUMENT" if twice else "SAVE_ALL_DOCUMENT_UNKNOWN",
                                    "A part of the project appears twice in one Save." if twice else "This part of the project cannot be saved here."))
            continue
        try:
            if not owner.accepts(record):
                raise HTTPException(422, {"code": "SAVE_ALL_DOCUMENT_NOT_APPLICABLE", "message": "This part does not exist for this project."})
            if len(item.value.encode("utf-8")) > owner.max_bytes:
                raise HTTPException(413, {"code": "SAVE_ALL_DOCUMENT_TOO_LARGE", "message": "This part is too large to save."})
            if owner.needs_token and not item.base_token:
                raise HTTPException(409, {"code": "SAVE_ALL_DOCUMENT_TOKEN_REQUIRED", "message": "Reload the page before saving."})
            parsed[item.key] = (owner.read(item.value), item.base_token)
        except Exception as exc:  # noqa: BLE001 - anything that is not a typed refusal is raised again by ``problem_of``
            problems.append(problem_of(item.key, owner.page, exc))
    if problems:
        raise DocumentsRefused(problems)
    return parsed


class DocumentsRefused(ValueError):
    """One or more documents refused the Save; nothing was written."""

    def __init__(self, problems: list[Problem]):
        super().__init__(problems[0].message)
        self.problems = problems
        self.code = problems[0].code


__all__ = ["AFTER_LINES", "FIRST", "LAST", "OWNERS", "DocumentRefused", "DocumentsRefused", "Problem", "Scope", "WorkspaceDocument",
           "accepted_documents", "problem_of", "read_documents", "seed_battery_plan"]
