"""app.v2.save_all_commands — ONE all-or-none Save across Project/PPA/CAPEX/OPEX/Financing-scalar edits.

No new validation authority
---------------------------
This module owns no financial rule and no persistence format.  It composes the three existing guarded
writers, each already split into a *body that runs on the caller's cursor* and its original single-section
wrapper (behaviour of the wrappers is unchanged):

* scalar cells   — ``workspace_repository.v2_apply_batch_draft_update_in_tx`` (C0 batch validators, F3 / senior /
  bankability / capacity guards, side-effect fences);
* revenue contracts — ``revenue_contracts_service.save_contracts_in_tx`` (scenario-aware);
* CAPEX/OPEX lines — ``cost_batch_commands.apply_cost_lines_in_tx`` (row-version verified before the first write).

Transaction contract
--------------------
Shape validation first (nothing opened).  Then exactly one ``BEGIN EXCLUSIVE``, one idempotency lookup, ONE composite
identity CAS, the bodies in the fixed order scalar -> contracts -> cost lines, ONE final identity recompute (hash +
``dirty=1``), the idempotency row, and ONE ``COMMIT``.  Any exception rolls the whole transaction back: no cell, no
contract, no line, no hash, no dirty flag and no ledger row survives.  The model is never run and Run history is
never touched; a persisted change leaves the Last Run STALE through the canonical freshness authority.

Idempotency: ``(user, project, request_id)`` is unique.  The same id with the same canonical body returns the stored
outcome (the committed hash and scenario, never the present ones) without writing; the same id with a different body is refused.
``recorded_outcome`` answers the same question without being able to write.  F3 financing collections are outside Save All.

B1 (Financing one-Save): the structured Equity & SHL document joins the same transaction through its ONE existing writer body
(``react_equity_shl.apply_equity_shl_in_tx``), after the scalar cells; its document token is verified before the first mutation
of any section, exactly like the PPA / profile / annual-OPEX documents.  The raw ``debt.equity_shl.configuration`` cell stays
excluded: the document is only accepted through the typed section.

B2 (one Save for the workspace): every other document of the workspace joins the same transaction through the body of its own writer
(``save_documents.OWNERS``). All saved versions are compared before the first write. Each part runs in its own savepoint, so one Save can
name every part that was refused; any refusal still rolls the whole Save back and raises the first one, exactly as before.
"""
from __future__ import annotations

import hashlib
import json
import os
import re
from contextlib import contextmanager
from dataclasses import dataclass, field
from typing import Any, Callable, Optional, Sequence

from fastapi import HTTPException

from app.persistence._helpers import _now_utc
from app.persistence.db import get_connection
from app.v2.capex_commands import (
    _check_project_allows as _capex_project_allows,
    _check_workbook_version,
    check_identity_in_tx,
    finalize_identity_in_tx,
)
from app.v2.cost_batch_commands import (
    MAX_BATCH_LINES, CostBatchInvalidError, CostLineEdit, apply_cost_lines_in_tx, validate_cost_line_edits,
    verify_cost_lines_in_tx,
)
from app.v2.opex_commands import _check_project_allows as _opex_project_allows
from app.v2.save_documents import (
    AFTER_LINES, CAPACITY, FIRST, OWNERS, PROJECT_NAME, LAST, DocumentsRefused, Problem, Scope, WorkspaceDocument, problem_of,
    read_documents, seed_battery_plan,
)

MAX_ITEMS = 200                 # cells + lines + (1 if a contracts document)
MAX_CELLS = 50                  # the C0 batch bound
MAX_CONTRACTS_BYTES = 200_000   # same bound as the contracts form
MAX_PROFILE_BYTES = 64 * 1024   # the profile document bound (``capex_profiles.config.MAX_BYTES``)
_REQUEST_ID = re.compile(r"^[A-Za-z0-9_-]{8,64}$")

#: Fields with their own, separately authorised editor: never part of a Save All cell list.
EXCLUDED_FIELDS = frozenset({"debt.financing.instruments", "debt.equity_shl.configuration", "revenue.multistream.contracts"})


#: B1: whole-document Financing cells. They travel as ``document_cells`` and are compared with the stored text before any write.
DOCUMENT_FIELDS = frozenset({"debt.bankability.configuration", "debt.valuation.configuration", "tax.assumptions.rules_by_year"})


class SaveAllError(ValueError):
    """Base: stable ``code`` for the HTTP layer; nothing was written."""

    code = "SAVE_ALL_REJECTED"

    def __init__(self, message: str, code: Optional[str] = None, detail: Optional[dict[str, Any]] = None):
        super().__init__(message)
        if code:
            self.code = code
        self.detail = detail or {}


class SaveAllInvalid(SaveAllError):
    code = "SAVE_ALL_INVALID"


class SaveAllProfileNotEnabled(SaveAllInvalid):
    code = "SAVE_ALL_PROFILE_NOT_ENABLED"


def profile_enabled() -> bool:
    """D7 activation switch, read per call, never cached.

    FINCO45B (owner-authorized B2 activation, OD-B2): ON by default for the one supported profile kind (the CAPEX monthly
    profile document, Base case of an editable non-reference project; every other case keeps its typed refusal in
    ``save_profiles_in_tx``). Operator rollback: ``FINCO_SAVE_ALL_PROFILE_ENABLED=0`` (also false/off/no; any
    unrecognised value is treated as OFF) => a profile document is refused before any transaction and the CAPEX read
    payload stays byte-identical to the pre-activation one. Existing saved profiles stay readable either way."""
    from app.utils.workbook_flag import env_flag
    return env_flag("FINCO_SAVE_ALL_PROFILE_ENABLED", default=True)


class SaveAllRequestIdReused(SaveAllError):
    code = "SAVE_ALL_REQUEST_ID_REUSED"


class SaveAllDocumentStale(SaveAllError):
    """B1: a whole-document Financing cell (bankability / valuation configuration) was saved elsewhere after this page read it.
    Verified BEFORE the first mutation; nothing is written. The client must reload and review: a document is never replayed
    over a newer one, even when the composite CAS token was refreshed in between."""
    code = "DOCUMENT_BASE_STALE"


class SaveAllEquityShlStale(SaveAllError):
    """B1: the stored Equity & SHL document (or its scope) is not the one the editor loaded; nothing was saved."""
    code = "EQUITY_SHL_BASE_TOKEN_STALE"


@dataclass(frozen=True)
class SaveAllInput:
    request_id: str
    workbook_version: str
    content_hash: str
    scenario_id: Optional[str]
    cells: Sequence[tuple[str, str]] = field(default_factory=tuple)
    contracts_json: Optional[str] = None
    cost_lines: Sequence[CostLineEdit] = field(default_factory=tuple)
    #: O1: token of the persisted contracts document the editor loaded. Part of the idempotency fingerprint ONLY when supplied, so every
    #: body stored before O1 keeps its fingerprint.
    contracts_base_token: Optional[str] = None
    #: D7 (code only, NOT enabled until Owner decision OD-B2): the CAPEX monthly profile document and the token of the persisted one. Part of the
    #: fingerprint ONLY when supplied, so every earlier body keeps its fingerprint.
    profile_json: Optional[str] = None
    profile_base_token: Optional[str] = None
    #: FINCO38: canonical annual OPEX exceptions document and its CAS base token.
    opex_annual_exceptions_json: Optional[str] = None
    opex_annual_exceptions_base_token: Optional[str] = None
    #: B1: the ONE structured Equity & SHL document writer (``react_equity_shl.apply_equity_shl_in_tx``) inside this transaction.
    #: ``action`` is save / clear / inherit; ``config_json`` is the document (save only); ``base_token`` is the document CAS token the
    #: editor read. Part of the fingerprint ONLY when supplied, so every earlier body keeps its fingerprint.
    equity_shl_action: Optional[str] = None
    equity_shl_config_json: Optional[str] = None
    equity_shl_base_token: Optional[str] = None
    #: B1: (field_id, stored text the editor read) for every whole-document Financing cell in ``cells``. Compared with the stored
    #: value inside the transaction before the first mutation. Part of the fingerprint ONLY when supplied.
    document_bases: Sequence[tuple[str, str]] = field(default_factory=tuple)
    # Structured, Base-only Solar financing draft; never an ordinary scalar write.
    solar_financing_draft: Optional[str] = None
    solar_financing_base: Optional[str] = None
    #: B2: the other documents of the workspace, each written by its own existing writer body (``save_documents``). Part of the
    #: fingerprint ONLY when supplied, so every earlier body keeps its fingerprint.
    workspace_documents: Sequence[WorkspaceDocument] = field(default_factory=tuple)

    def canonical_body(self) -> str:
        body = {
            "workbook_version": self.workbook_version, "content_hash": self.content_hash, "scenario_id": self.scenario_id,
            "cells": [list(c) for c in self.cells], "contracts_json": self.contracts_json,
            "cost_lines": [[l.kind, l.sub_line_id, l.label, str(l.amount_keur), l.row_version,
                            None if l.inflation_pct is None else str(l.inflation_pct), l.notes] for l in self.cost_lines],
        }
        if self.contracts_base_token is not None:
            body["contracts_base_token"] = self.contracts_base_token
        if self.profile_json is not None:
            body["profile_json"] = self.profile_json
            body["profile_base_token"] = self.profile_base_token
        if self.opex_annual_exceptions_json is not None:
            body["opex_annual_exceptions_json"] = self.opex_annual_exceptions_json
            body["opex_annual_exceptions_base_token"] = self.opex_annual_exceptions_base_token
        if self.equity_shl_action is not None:
            body["equity_shl"] = [self.equity_shl_action, self.equity_shl_config_json, self.equity_shl_base_token]
        if self.document_bases:
            body["document_bases"] = [list(b) for b in self.document_bases]
        if self.solar_financing_draft is not None:
            body["solar_financing_draft"] = [self.solar_financing_draft, self.solar_financing_base]
        if self.workspace_documents:
            body["workspace_documents"] = sorted(([d.key, d.value, d.base_token] for d in self.workspace_documents),
                                                 key=lambda d: (d[0], d[1], d[2] is not None, d[2] or ""))
        return json.dumps(body, sort_keys=True, separators=(",", ":"))


@dataclass(frozen=True)
class SaveAllResult:
    #: What THIS request stored, also when it is asked for again after later changes of the project.
    content_hash: str
    counts: dict[str, int]
    replayed: bool = False
    #: The scenario that was in use when it was stored.
    scenario_id: Optional[str] = None


def _no_duplicate_keys(pairs: list[tuple[str, Any]]) -> dict[str, Any]:
    out: dict[str, Any] = {}
    for key, value in pairs:
        if key in out:
            raise ValueError(f"duplicate key {key!r}")
        out[key] = value
    return out


def _validate_shape(data: SaveAllInput) -> list:
    if not _REQUEST_ID.match(data.request_id or ""):
        raise SaveAllInvalid("A request id of 8-64 letters, digits, '-' or '_' is required.", "SAVE_ALL_REQUEST_ID_INVALID")
    n_cells, n_lines = len(data.cells), len(data.cost_lines)
    n_contracts = 1 if data.contracts_json is not None else 0
    n_profile = 1 if data.profile_json is not None else 0
    n_opex_ann = 1 if data.opex_annual_exceptions_json is not None else 0
    n_equity = 1 if data.equity_shl_action is not None else 0
    n_solar = 1 if data.solar_financing_draft is not None else 0
    total = n_cells + n_lines + n_contracts + n_profile + n_opex_ann + n_equity + n_solar + len(data.workspace_documents)
    if total < 1:
        raise SaveAllInvalid("There is nothing to save.", "SAVE_ALL_EMPTY")
    if total > MAX_ITEMS:
        raise SaveAllInvalid(f"At most {MAX_ITEMS} items can be saved together.", "SAVE_ALL_TOO_MANY_ITEMS")
    if n_cells > MAX_CELLS:
        raise SaveAllInvalid(f"At most {MAX_CELLS} scalar cells can be saved together.", "SAVE_ALL_TOO_MANY_CELLS")
    if n_lines > MAX_BATCH_LINES:
        raise SaveAllInvalid(f"At most {MAX_BATCH_LINES} CAPEX/OPEX lines can be saved together.", "SAVE_ALL_TOO_MANY_LINES")
    if data.contracts_json is not None and len(data.contracts_json.encode("utf-8")) > MAX_CONTRACTS_BYTES:
        raise SaveAllInvalid("The contracts document is too large.", "SAVE_ALL_CONTRACTS_TOO_LARGE")
    if data.profile_json is not None and len(data.profile_json.encode("utf-8")) > MAX_PROFILE_BYTES:
        raise SaveAllInvalid("The CAPEX profile document is too large.", "SAVE_ALL_PROFILE_TOO_LARGE")
    if data.opex_annual_exceptions_json is not None and len(data.opex_annual_exceptions_json.encode("utf-8")) > MAX_PROFILE_BYTES:
        raise SaveAllInvalid("The annual OPEX exceptions document is too large.", "SAVE_ALL_OPEX_ANNUAL_TOO_LARGE")
    from app.workbook.solar_financing_draft import FIELD_ID as SOLAR_DRAFT_FIELD, MAX_BYTES as SOLAR_DRAFT_BYTES
    if any(field_id == SOLAR_DRAFT_FIELD for field_id, _ in data.cells):
        raise SaveAllInvalid("Use the Financing document editor.", "SOLAR_DRAFT_DOCUMENT_REQUIRED", {"section": "financing"})
    if bool(n_solar) != (data.solar_financing_base is not None):
        raise SaveAllInvalid("Reload the saved Solar financing draft first.", "SOLAR_DRAFT_BASE_REQUIRED", {"section": "financing"})
    if n_solar and (len(data.solar_financing_draft.encode("utf-8")) > SOLAR_DRAFT_BYTES
                    or len(data.solar_financing_base.encode("utf-8")) > SOLAR_DRAFT_BYTES):
        raise SaveAllInvalid("The Solar financing draft is too large.", "SOLAR_DRAFT_TOO_LARGE", {"section": "financing"})
    if n_equity:
        from app.workbook.equity_shl_config import MAX_BYTES as _EQUITY_MAX_BYTES
        if data.equity_shl_action not in ("save", "clear", "inherit"):
            raise SaveAllInvalid("The Equity & SHL action must be save, clear or inherit.", "EQUITY_SHL_ACTION_INVALID", {"section": "equity_shl"})
        if (data.equity_shl_action == "save") != (data.equity_shl_config_json is not None):
            raise SaveAllInvalid("An Equity & SHL document is sent with a save, and only with a save.", "EQUITY_SHL_CONFIG_REQUIRED",
                                 {"section": "equity_shl"})
        if data.equity_shl_config_json is not None and len(data.equity_shl_config_json.encode("utf-8")) > _EQUITY_MAX_BYTES:
            raise SaveAllInvalid("The Equity & SHL document is too large.", "SAVE_ALL_EQUITY_SHL_TOO_LARGE", {"section": "equity_shl"})
        if not data.equity_shl_base_token:
            raise SaveAllInvalid("The Equity & SHL document token is required; reload the Financing page.", "EQUITY_SHL_BASE_TOKEN_REQUIRED",
                                 {"section": "equity_shl"})
    cell_ids = [f for f, _v in data.cells]
    if len(cell_ids) != len(set(cell_ids)):
        raise SaveAllInvalid("A field appears twice in one Save.", "SAVE_ALL_DUPLICATE_CELL")
    # Document bases (the stored text a Financing document was edited against) are strict when supplied: one per document, only
    # for a document in this Save, and compared in the transaction before any write. The HTTP ``document_cells`` path always
    # carries one (request validation); a document sent as a plain cell keeps the pre-existing composite-CAS contract unchanged.
    base_ids = [f for f, _b in data.document_bases]
    if len(base_ids) != len(set(base_ids)) or not set(base_ids) <= {f for f in cell_ids if f in DOCUMENT_FIELDS}:
        raise SaveAllInvalid("A Financing document base must name exactly one document in this Save.",
                             "SAVE_ALL_DOCUMENT_BASE_INVALID", {"section": "financing"})
    for field_id, _value in data.cells:
        if field_id in EXCLUDED_FIELDS:
            raise SaveAllInvalid(
                f"{field_id} has its own editor and is not part of Save All.", "SAVE_ALL_SECTION_NOT_SUPPORTED",
                {"field_id": field_id})
    # Cost-line shape (duplicates, finite numbers, row versions) BEFORE any transaction is opened.
    return validate_cost_line_edits(data.cost_lines) if n_lines else []


#: Page and reason names for the parts of the first combined save; a workspace document names its own page.
_PAGES = {"cells": "", "equity_shl": "Funding", "financing_documents": "Funding", "solar_financing_draft": "Funding", "contracts": "Revenue",
          "cost_lines": "Costs", "profile": "Costs", "opex_annual_exceptions": "Costs"}


class _Parts:
    """The parts of one Save. A refused part is undone to its own savepoint and remembered; the Save then ends with the first one."""

    def __init__(self, cur: Any):
        self._cur = cur
        self._refused: list[tuple[str, Exception]] = []

    @contextmanager
    def part(self, key: str):
        self._cur.execute("SAVEPOINT save_part")
        try:
            yield
        except (ValueError, TypeError, OverflowError, HTTPException) as exc:      # anything else is a fault: the whole Save is rolled back at once
            self._cur.execute("ROLLBACK TO save_part")
            self._refused.append((key, exc))
        self._cur.execute("RELEASE save_part")

    def problems(self) -> list[Problem]:
        out: dict[str, Problem] = {}
        for key, exc in self._refused:
            if key not in out:
                out[key] = problem_of(key, OWNERS[key].page if key in OWNERS else _PAGES[key], exc)
        return list(out.values())

    def stop_if_refused(self) -> None:
        if not self._refused:
            return
        key, exc = self._refused[0]
        problems = self.problems()
        if key in OWNERS:
            raise DocumentsRefused(problems) from exc
        exc.save_problems = problems
        raise exc


@contextmanager
def _on_this_connection(conn: Any):
    """Reads that a writer body makes through the shared repositories see this transaction, not the last committed state."""
    from app.persistence.db import _LIFECYCLE_TRANSACTION
    token = _LIFECYCLE_TRANSACTION.set(conn)
    try:
        yield
    finally:
        _LIFECYCLE_TRANSACTION.reset(token)


def _verify_documents(conn: Any, scope: Scope, documents: dict[str, Any], parts: _Parts) -> None:
    for key, (document, base_token) in documents.items():
        with _on_this_connection(conn), parts.part(key):
            OWNERS[key].verify(scope, document, base_token)


def _apply_documents(conn: Any, scope: Scope, documents: dict[str, Any], parts: _Parts, keys: Sequence[str]) -> None:
    for key in keys:
        if key in documents:
            with _on_this_connection(conn), parts.part(key):
                OWNERS[key].apply(scope, documents[key][0])


#: Fields a document of this Save writes itself. Sent as a cell too, one of the two values would be lost without a word.
_WRITTEN_BY = {
    "merchant_curve": ("revenue.merchant.price_curve_json",),
    "co2_curve": ("revenue.balancing.co2_enabled", "revenue.balancing.co2_price_eur_mwh", "revenue.balancing.co2_price_curve_json"),
    "bess_contract": ("project_setup.bess.configuration",),
    "bess_costs": ("project_setup.bess.cost_items",),
    "investors": ("investor.agreement.common_equity",),
    "project_name": (PROJECT_NAME,),
    "capacity": (CAPACITY,),
}


def _refuse_same_value_twice(documents: dict[str, Any], scenario_id: Optional[str], parts: _Parts, cells: Sequence[tuple[str, str]] = (),
                             fields: Sequence[str] = ()) -> None:
    """One Save never decides between two values of one field: a cell and a document, or a part of the scenario in use changed on its own page
    and in the table of scenarios."""
    sent = {field_id for field_id, _value in cells}
    for key in documents:
        if sent & set(_WRITTEN_BY.get(key, ())):
            with parts.part(key):
                raise SaveAllInvalid("This value was sent twice in one Save. Keep one of the two changes.", "SAVE_ALL_SAME_VALUE_TWICE")
    if "scenarios" in documents and "co2_curve" in documents and any(
            edit["scenario_id"] == scenario_id and "co2" in edit["values"] for edit in documents["scenarios"][0]):
        with parts.part("scenarios"):
            raise SaveAllInvalid("The CO2 price of this scenario was changed on the Revenue page too. Keep one of the two changes.",
                                 "SAVE_ALL_SAME_VALUE_TWICE")
    pages = {"market": "merchant_curve", "contracts": "contracts", "interest": "interest_tax", "shareholder-loan": "equity_shl"}
    held = {pages[row] for edit in documents.get("scenarios", ([],))[0] if edit["scenario_id"] == scenario_id for row in edit["values"] if row in pages}
    if held & (set(documents) | set(fields)):
        with parts.part("scenarios"):
            raise SaveAllInvalid("The scenario in use was changed on another page and set back to the project's values here. Keep one of the two changes.",
                                 "SAVE_ALL_SAME_VALUE_TWICE")


def _recorded(cur: Any, user_id: str, project_id: str, data: SaveAllInput, body_sha: str) -> Optional[SaveAllResult]:
    prior = cur.execute("SELECT body_sha256, outcome_json FROM save_all_requests WHERE user_id=? AND project_id=? AND request_id=?",
                        (user_id, project_id, data.request_id)).fetchone()
    if prior is None:
        return None
    if prior["body_sha256"] != body_sha:
        raise SaveAllRequestIdReused("This request id was already used with different content; nothing was saved.")
    try:
        stored = json.loads(prior["outcome_json"])
    except ValueError as exc:      # it WAS stored: a fault of the record, never a refusal of the Save
        raise RuntimeError("SAVE_ALL_RECORD_UNREADABLE") from exc
    # Rows written before the scenario was kept: a Save is stored only when the scenario in use is the one it names.
    return SaveAllResult(content_hash=stored["content_hash"], counts=stored["counts"], replayed=True,
                         scenario_id=stored.get("scenario_id", data.scenario_id))


def recorded_outcome(*, project_record: Any, user_id: str, data: SaveAllInput) -> Optional[SaveAllResult]:
    """What became of exactly this request: its stored outcome, or None when it was never stored. Reads only."""
    if not _REQUEST_ID.match(data.request_id or ""):
        raise SaveAllInvalid("A request id of 8-64 letters, digits, '-' or '_' is required.", "SAVE_ALL_REQUEST_ID_INVALID")
    conn = get_connection()
    cur = conn.cursor()
    try:
        conn.execute("BEGIN IMMEDIATE")          # waits for a Save that is still being written; nothing is written here
        return _recorded(cur, user_id, project_record.project_id, data, hashlib.sha256(data.canonical_body().encode("utf-8")).hexdigest())
    finally:
        if conn.in_transaction:
            conn.execute("ROLLBACK")
        cur.close()
        conn.close()


def _still_open(project_record: Any, data: SaveAllInput) -> Any:
    """The rules that can be closed or changed while a request is under way. The Storage refusal is given back, the others are raised."""
    from app.workbook import bess_config
    storage_refusal = bess_config.storage_edit_refusal(project_record)
    if storage_refusal is None:
        _capex_project_allows(project_record)
        _opex_project_allows(project_record)
    _check_workbook_version(data.workbook_version)
    if data.profile_json is not None and not profile_enabled():
        raise SaveAllProfileNotEnabled("Saving the CAPEX profile together with other sections is not enabled; save the profile in the CAPEX planner.")
    return storage_refusal


def _checked_before_the_lock(project_record: Any, data: SaveAllInput) -> tuple[Any, ...]:
    """Everything that is checked without the write lock: rules, shape and the reading of the documents. Reads only."""
    _still_open(project_record, data)
    parsed_lines = _validate_shape(data)
    documents = read_documents(project_record, data.workspace_documents)
    from app.workbook import solar_financing_draft as solar
    solar_text = None
    if data.solar_financing_draft is not None:
        from finco_core.inputs.solar_layered_preview import SolarReviewError
        try:
            solar_text = solar.canonical_text(data.solar_financing_draft)
        except (solar.SolarDraftError, SolarReviewError) as exc:
            raise SaveAllInvalid(str(exc), exc.code, {"section": "financing", "field_id": solar.FIELD_ID}) from exc

    counts = {"cells": len(data.cells), "contracts": 1 if data.contracts_json is not None else 0, "cost_lines": len(data.cost_lines)}
    if solar_text is not None:
        counts["solar_financing_draft"] = 1
    if data.profile_json is not None:
        counts["profile"] = 1
    if data.opex_annual_exceptions_json is not None:
        counts["opex_annual_exceptions"] = 1
    if data.equity_shl_action is not None:
        counts["equity_shl"] = 1
        from app.workbook.equity_shl_config import ADMITTED_TECHNOLOGIES as _EQUITY_TECH
        if str(getattr(project_record, "project_type", "") or "").strip().lower() not in _EQUITY_TECH:
            raise SaveAllInvalid("Editable Equity & SHL terms apply to Solar and Wind projects only.", "UNSUPPORTED_VERTICAL",
                                 {"section": "equity_shl"})
    counts.update({key: 1 for key in documents})
    equity_config: Any = None
    if data.equity_shl_config_json is not None:
        try:
            equity_config = json.loads(data.equity_shl_config_json, object_pairs_hook=_no_duplicate_keys)
        except ValueError as exc:
            raise SaveAllInvalid(f"The Equity & SHL document is not valid JSON: {exc}", "EQUITY_SHL_INVALID_JSON", {"section": "equity_shl"}) from exc

    return parsed_lines, documents, solar_text, equity_config, counts


def try_save_all(*, project_record: Any, user_id: str, data: SaveAllInput, read: Callable[[str], Any]) -> Any:
    """What ``read`` finds in the project as this Save would leave it. The Save goes through every step and check and is then taken back
    in every case: no value, version, request record or freshness mark is stored. ``read`` gets the version the Save would have made."""
    return save_all(project_record=project_record, user_id=user_id, data=data, read_and_undo=read)


def save_all(*, project_record: Any, user_id: str, data: SaveAllInput, read_and_undo: Optional[Callable[[str], Any]] = None) -> Any:
    """Apply every submitted section atomically.  Raises on ANY failure with nothing persisted.

    A request that was stored before is answered from its record first: what it stored does not depend on switches, versions or
    rules that changed since. Only a request without a record goes through them, and its record is looked up once more under the
    write lock. That also holds for a refusal before the lock: the same request may have been stored in the meantime by another worker
    that read the earlier rules. ``not_stored`` is set on a refusal only after that last look."""
    prior = recorded_outcome(project_record=project_record, user_id=user_id, data=data)
    if prior is not None:
        return prior
    from app.persistence.workspace_repository import v2_apply_batch_draft_update_in_tx
    from app.workbook.revenue_contracts_service import check_base_token_in_tx, save_contracts_in_tx
    from app.workbook import solar_financing_draft as solar
    try:
        parsed_lines, documents, solar_text, equity_config, counts = _checked_before_the_lock(project_record, data)
    except Exception as exc:
        prior = recorded_outcome(project_record=project_record, user_id=user_id, data=data)
        if prior is not None:
            return prior
        exc.not_stored = True
        raise
    project_id: str = project_record.project_id
    body_sha = hashlib.sha256(data.canonical_body().encode("utf-8")).hexdigest()

    conn = get_connection()
    conn.execute("BEGIN EXCLUSIVE")
    cur = conn.cursor()
    parts = _Parts(cur)
    scope = Scope(cur=cur, record=project_record, owner=user_id)
    looked = False
    try:
        prior = _recorded(cur, user_id, project_id, data, body_sha)
        if prior is not None:
            conn.execute("ROLLBACK")          # read-only replay: nothing to commit
            return prior
        looked = True

        # Read again here, so that nothing is stored under a rule that was closed after the first check.
        storage_refusal = _still_open(project_record, data)
        if storage_refusal:
            raise SaveAllInvalid(storage_refusal.message, storage_refusal.code)

        try:
            ws_row = check_identity_in_tx(cur, user_id, project_id, data.content_hash)      # the ONE composite CAS
        except Exception as exc:
            # Refused already. Where a document has its own version, say which one was changed.
            _verify_documents(conn, scope, documents, parts)
            exc.save_problems = parts.problems()
            raise
        ws_full = cur.execute("SELECT workspace_id, active_scenario_id, draft_snapshot_json FROM workspace_states WHERE user_id=? AND project_id=?",
                              (user_id, project_id)).fetchone()
        if ws_full["active_scenario_id"] != data.scenario_id:
            from app.workbook.update_service import StaleContentError
            raise StaleContentError("SAVE_ALL_SCENARIO_MISMATCH")

        if solar_text is not None:
            with parts.part("solar_financing_draft"):
                import hmac
                try:
                    solar.require_base_owner_in_tx(cur, owner=user_id, project_id=project_id, scenario_id=data.scenario_id)
                except solar.SolarDraftError as exc:
                    raise SaveAllInvalid(str(exc), exc.code, {"section": "financing", "field_id": solar.FIELD_ID}) from exc
                current_solar = solar.stored_text(json.loads(ws_full["draft_snapshot_json"] or "{}"))
                if not hmac.compare_digest(current_solar.encode("utf-8"), data.solar_financing_base.encode("utf-8")):
                    raise SaveAllDocumentStale(
                        "The saved Solar financing draft changed.",
                        code="SOLAR_DRAFT_BASE_STALE",
                        detail={"section": "financing", "field_id": solar.FIELD_ID, "reload": True})

        if data.contracts_json is not None:
            with parts.part("contracts"):
                # O1: the whole-document version is verified BEFORE the first mutation of any section (cells run before contracts below).
                check_base_token_in_tx(cur, owner=user_id, project_id=project_id, base_token=data.contracts_base_token)

        if data.profile_json is not None:
            with parts.part("profile"):
                # D7: the profile-document version is verified before the first mutation of ANY section too (typed STALE_PROFILE_DOCUMENT).
                from app.capex_profiles.service import ProfileDocumentError, profile_document_token, stored_profile_text_in_tx
                import hmac
                if not data.profile_base_token or not hmac.compare_digest(
                        str(data.profile_base_token), profile_document_token(project_id, stored_profile_text_in_tx(cur, user_id, project_id))):
                    raise ProfileDocumentError("STALE_PROFILE_DOCUMENT" if data.profile_base_token else "PROFILE_DOCUMENT_TOKEN_REQUIRED",
                                               "the saved CAPEX profile changed after this page loaded; reload; nothing was saved")

        if data.opex_annual_exceptions_json is not None:
            with parts.part("opex_annual_exceptions"):
                from app.opex_annual_exceptions import SNAPSHOT_KEY as _OPEX_ANN_KEY, document_token as _opex_ann_token
                import hmac
                _draft_pre = json.loads(ws_full["draft_snapshot_json"] or "{}")
                _stored_ann = _draft_pre.get(_OPEX_ANN_KEY) or ""
                if data.scenario_id:
                    _sc_row = cur.execute("SELECT is_base_case, overrides_json FROM scenarios WHERE scenario_id=? AND project_id=?",
                                          (data.scenario_id, project_id)).fetchone()
                    if _sc_row and not _sc_row["is_base_case"]:
                        _sc_ov = json.loads(_sc_row["overrides_json"] or "{}")
                        if _OPEX_ANN_KEY in _sc_ov:
                            _stored_ann = _sc_ov.get(_OPEX_ANN_KEY) or ""
                if not data.opex_annual_exceptions_base_token or not hmac.compare_digest(
                        str(data.opex_annual_exceptions_base_token), _opex_ann_token(_stored_ann)):
                    from app.workbook.update_service import StaleContentError
                    raise StaleContentError("STALE_OPEX_ANNUAL_EXCEPTIONS")

        if data.equity_shl_action is not None:
            with parts.part("equity_shl"):
                # B1: the Equity & SHL document version is verified before the first mutation of ANY section too.
                from app.v2.react_equity_shl import _EquityShlConflict, verify_equity_shl_token_in_tx
                try:
                    verify_equity_shl_token_in_tx(cur, owner=user_id, project_id=project_id, base_token=data.equity_shl_base_token)
                except _EquityShlConflict as exc:
                    raise SaveAllEquityShlStale(str(exc), exc.code, {"section": "equity_shl", "reload": True}) from exc

        if data.document_bases:
            with parts.part("financing_documents"):
                # B1: every whole-document Financing cell is compared with the stored text its editor read (the same projection the
                # fields endpoint serves), before the first mutation of ANY section. A document saved elsewhere meanwhile is refused.
                import hmac
                from app.workbook.input_set import ProjectInputSet
                _pis_pre = ProjectInputSet.from_snapshot(snapshot=json.loads(ws_full["draft_snapshot_json"] or "{}"))
                for _fid, _base in data.document_bases:
                    _now = _pis_pre.get(_fid)
                    _now_text = "" if _now is None else str(_now)
                    if not hmac.compare_digest(_now_text.encode("utf-8"), str(_base).encode("utf-8")):
                        raise SaveAllDocumentStale(
                            "This Financing document was saved elsewhere after this page loaded.", None,
                            {"section": "financing", "field_id": _fid, "reload": True})

        if parsed_lines:
            with parts.part("cost_lines"):
                verify_cost_lines_in_tx(cur, project_id, parsed_lines)
        _verify_documents(conn, scope, documents, parts)
        _refuse_same_value_twice(documents, data.scenario_id, parts, data.cells,
                                 [name for name, sent in (("contracts", data.contracts_json), ("equity_shl", data.equity_shl_action)) if sent is not None])
        parts.stop_if_refused()             # every version was compared; nothing is written yet

        if "bess_contract" in documents and data.cells:
            seed_battery_plan(scope, documents["bess_contract"][0])
        if data.cells:
            with parts.part("cells"):
                from app.workbook.update_service import find_line_owned_cost_fields
                _owned = find_line_owned_cost_fields(project_id, [f for f, _v in data.cells], cur=cur)
                if _owned:
                    raise SaveAllInvalid(
                        f"Line-owned cost scalar field(s) cannot be edited directly while active sub-lines exist: {', '.join(sorted(_owned))}",
                        "LINE_OWNED_COST_SCALAR_REFUSED",
                        {"fields": sorted(_owned)},
                    )
                v2_apply_batch_draft_update_in_tx(
                    cur, user_id=user_id, project_id=project_id, expected_workspace_id=ws_full["workspace_id"],
                    expected_scenario_id=data.scenario_id, expected_content_hash=data.content_hash,
                    expected_workbook_version=data.workbook_version, updates=[(f, v) for f, v in data.cells], skip_cas=True)
        parts.stop_if_refused()             # the other parts are checked against these fields; without them their answers would mislead
        if data.equity_shl_action is not None:
            with parts.part("equity_shl"):
                # After the scalar cells. The owners' money is checked at the end, when the contracts and costs of this Save are written.
                from app.v2.react_equity_shl import _EquityShlConflict, apply_equity_shl_in_tx
                try:
                    apply_equity_shl_in_tx(cur, owner=user_id, project_id=project_id, action=data.equity_shl_action, config=equity_config,
                                           check_stack=False)
                except _EquityShlConflict as exc:
                    raise SaveAllEquityShlStale(str(exc), exc.code, {"section": "equity_shl", "reload": True}) from exc
                except (ValueError, TypeError) as exc:
                    msg = str(exc)
                    raise SaveAllInvalid(msg, msg.split(":", 1)[0].strip() if ":" in msg else "EQUITY_SHL_INVALID", {"section": "equity_shl"}) from exc
        _apply_documents(conn, scope, documents, parts, FIRST)
        if data.contracts_json is not None:
            with parts.part("contracts"):
                save_contracts_in_tx(cur, owner=user_id, project_id=project_id, expected_hash=data.content_hash,
                                     raw=data.contracts_json, skip_cas=True, check_token=False)
        if parsed_lines:
            with parts.part("cost_lines"):
                apply_cost_lines_in_tx(cur, project_id, parsed_lines)
        _apply_documents(conn, scope, documents, parts, AFTER_LINES)
        if data.opex_annual_exceptions_json is not None:
            with parts.part("opex_annual_exceptions"):
                from app.opex_annual_exceptions import (
                    SNAPSHOT_KEY as _OPEX_ANN_KEY,
                    OpexAnnualExceptionError,
                    keep_active_years,
                    validate_and_canonicalize,
                )
                from app.services.opex_sub_lines_integration import opex_fold_provenance
                from app.persistence.opex_sub_lines import OpexSubLine
                from app.persistence.scenarios_repository import resolve_scenario_snapshot
                _draft_now_row = cur.execute("SELECT draft_snapshot_json FROM workspace_states WHERE user_id=? AND project_id=?",
                                             (user_id, project_id)).fetchone()
                _draft_now = json.loads(_draft_now_row["draft_snapshot_json"] or "{}")
                _effective_snap = dict(_draft_now)
                _sc_row_now = None
                if data.scenario_id:
                    _sc_row_now = cur.execute(
                        "SELECT is_base_case, overrides_json FROM scenarios WHERE scenario_id=? AND project_id=?",
                        (data.scenario_id, project_id),
                    ).fetchone()
                    if _sc_row_now and not _sc_row_now["is_base_case"]:
                        _effective_snap = resolve_scenario_snapshot(
                            _draft_now, json.loads(_sc_row_now["overrides_json"] or "{}")
                        )
                _raw_h = _effective_snap.get("horizon_years")
                try:
                    _horizon = int(float(_raw_h))
                except (TypeError, ValueError) as exc:
                    raise OpexAnnualExceptionError(
                        "OPEX_ANNUAL_HORIZON_UNRESOLVED",
                        f"Effective project horizon_years is missing or invalid: {_raw_h!r}",
                    ) from exc
                if _horizon <= 0:
                    raise OpexAnnualExceptionError(
                        "OPEX_ANNUAL_HORIZON_UNRESOLVED",
                        f"Effective project horizon_years must be positive, got {_horizon}",
                    )
                _sub_rows = cur.execute(
                    "SELECT * FROM opex_sub_lines WHERE project_id=? AND is_active=1", (project_id,)
                ).fetchall()
                _active_subs = [OpexSubLine.from_row(r) for r in _sub_rows]
                _prov = opex_fold_provenance(_active_subs)
                _allowed_keys = [s.business_code for s in _active_subs]
                _canonical_ann = validate_and_canonicalize(
                    keep_active_years(data.opex_annual_exceptions_json, _stored_ann, _allowed_keys),
                    horizon_years=_horizon,
                    allowed_line_keys=_allowed_keys,
                    replaced_canonical_keys=_prov.get("replaced_canonical_keys") or (),
                    project_type=str(_effective_snap.get("project_type") or ""),
                )
                _write_to_scenario = False
                if _sc_row_now and not _sc_row_now["is_base_case"]:
                    _write_to_scenario = True
                    _sc_ov = json.loads(_sc_row_now["overrides_json"] or "{}")
                    _sc_ov[_OPEX_ANN_KEY] = _canonical_ann
                    cur.execute("UPDATE scenarios SET overrides_json=?, updated_at=? WHERE scenario_id=? AND project_id=?",
                                (json.dumps(_sc_ov, sort_keys=True), _now_utc().isoformat(), data.scenario_id, project_id))
                if not _write_to_scenario:
                    if _canonical_ann:
                        _draft_now[_OPEX_ANN_KEY] = _canonical_ann
                    else:
                        _draft_now.pop(_OPEX_ANN_KEY, None)
                    cur.execute("UPDATE workspace_states SET draft_snapshot_json=?, updated_at=? WHERE user_id=? AND project_id=?",
                                (json.dumps(_draft_now, sort_keys=True), _now_utc().isoformat(), user_id, project_id))
        if data.profile_json is not None:       # LAST: the candidate profile is proved bindable against the final, uncommitted lines and cells
            with parts.part("profile"):
                from app.capex_profiles.service import save_profiles_in_tx
                save_profiles_in_tx(conn, cur, owner=user_id, project_id=project_id, raw=data.profile_json, base_token=data.profile_base_token)
        let_go: dict[str, str] = {}
        if "scenarios" in documents:
            from app.v2.react_scenario_grid import owner_terms_let_go_in_tx
            let_go = owner_terms_let_go_in_tx(cur, owner=user_id, project_id=project_id, edits=documents["scenarios"][0])
        _apply_documents(conn, scope, documents, parts, LAST)

        if solar_text is not None:
            with parts.part("solar_financing_draft"):
                # Assess the final combined document and lender inputs on this cursor.
                # A conflict rolls back ALL sections before changing the final identity.
                final_row = cur.execute("SELECT draft_snapshot_json FROM workspace_states WHERE user_id=? AND project_id=?",
                                        (user_id, project_id)).fetchone()
                final_draft = json.loads(final_row["draft_snapshot_json"] or "{}")
                try:
                    solar.apply_to_snapshot(final_draft, solar_text)
                except ValueError as exc:
                    raise SaveAllInvalid("The Solar draft cannot replace other financing authority.",
                        getattr(exc, "code", "SOLAR_DRAFT_CONFLICT"), {"section": "financing", "field_id": solar.FIELD_ID}) from exc
                cur.execute("UPDATE workspace_states SET draft_snapshot_json=? WHERE user_id=? AND project_id=?",
                            (json.dumps(final_draft, sort_keys=True), user_id, project_id))
        parts.stop_if_refused()             # with a refused part the checks below would judge another project
        # Everything is written: the owners' money and loan are judged against exactly what this Save stores, once for each case they changed in.
        if data.equity_shl_action is not None:
            with parts.part("equity_shl"):
                from app.v2.react_equity_shl import check_equity_stack_in_tx
                try:
                    check_equity_stack_in_tx(cur, owner=user_id, project_id=project_id)
                except (ValueError, TypeError) as exc:
                    msg = str(exc)
                    raise SaveAllInvalid(msg, msg.split(":", 1)[0].strip() if ":" in msg else "EQUITY_SHL_INVALID", {"section": "equity_shl"}) from exc
        if let_go:
            with parts.part("scenarios"):
                from app.v2.react_scenario_grid import check_owner_terms_in_tx
                check_owner_terms_in_tx(cur, owner=user_id, project_id=project_id, scenarios=let_go)
        parts.stop_if_refused()
        new_hash = finalize_identity_in_tx(cur, user_id, project_id, ws_row)               # ONE final identity
        if read_and_undo is not None:
            with _on_this_connection(conn):
                found = read_and_undo(new_hash)
            conn.execute("ROLLBACK")
            return found
        cur.execute(
            "INSERT INTO save_all_requests (user_id, project_id, request_id, body_sha256, outcome_json, created_at) VALUES (?,?,?,?,?,?)",
            (user_id, project_id, data.request_id, body_sha,
             json.dumps({"content_hash": new_hash, "counts": counts, "scenario_id": data.scenario_id}, sort_keys=True), _now_utc().isoformat()))
        conn.execute("COMMIT")
        return SaveAllResult(content_hash=new_hash, counts=counts, scenario_id=data.scenario_id)
    except Exception as exc:
        try:
            conn.execute("ROLLBACK")
        except Exception:
            pass
        if looked:
            exc.not_stored = True
        raise
    finally:
        cur.close()
        conn.close()


__all__ = ["MAX_ITEMS", "MAX_CELLS", "MAX_CONTRACTS_BYTES", "MAX_PROFILE_BYTES", "SaveAllError", "SaveAllInvalid", "SaveAllProfileNotEnabled",
           "SaveAllRequestIdReused", "SaveAllEquityShlStale", "SaveAllInput", "SaveAllResult", "profile_enabled", "recorded_outcome",
           "save_all", "try_save_all"]
