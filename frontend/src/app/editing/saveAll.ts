// WS-2 / M-008 — Save All request model and honest availability.
//
// Save All MUST be ONE server transaction that either commits every section or none
// (SAVE_ALL_TRANSACTION_DESIGN.md).  The client therefore never loops over the existing
// per-section writers: it builds a single typed request for a single endpoint and, while
// that endpoint is not released, reports the feature as BLOCKED instead of pretending.

import type { JointRequest, ServerProblem } from "../frame/oneSave";
import { F3_LIMIT_MESSAGE, orderedEdits, sameSource, submitValue, unsupported, type EditIdentity, type PendingState } from "./pendingEdits";
import { buildEquityShlSection, type EquitySection } from "../financing/equityShlDoc";

/** B1: whole-document Financing cells.  They join the same atomic cell batch, through the typed `document_cells` list (a document is
 *  longer than a scalar cell may be).  The server accepts only explicitly owned Financing documents there. */
export const SOLAR_FINANCING_DRAFT_KEY = "debt.financing.solar_layered_draft";
export const DOCUMENT_CELL_KEYS: readonly string[] = [
  "debt.bankability.configuration", "debt.valuation.configuration", SOLAR_FINANCING_DRAFT_KEY, "tax.assumptions.rules_by_year",
];

/** Server capability descriptor.  Absent or `available: false` means Save All is gated. */
export interface SaveAllCapability {
  available: boolean;
  url?: string;
  csrf_token?: string;
  /** Section ids the server will accept in one transaction. */
  sections?: string[];
  /** B1: typed documents written inside the same transaction by their one writer (e.g. `equity_shl`). */
  documents?: string[];
  /** B2: every other workspace document this server writes in the same transaction for this project. */
  workspace_documents?: string[];
  /** B2: says what became of one request that got no answer. It takes the same request and only reads. */
  outcome_url?: string;
  /** Field ids the server refuses as Save All cells (their own editor or typed section owns them). */
  excluded?: string[];
  reason?: string;
}

export const SAVE_ALL_BLOCKED_REASON =
  "Save All is not released yet: it needs one all-or-none server transaction across sections, which is waiting for Financial Owner path authorization. "
  + "Your changes stay staged here; save each section with its own Save button.";

export type SaveAllAvailability =
  | { state: "available"; url: string; csrfToken: string }
  | { state: "blocked"; reason: string };

export function saveAllAvailability(capability: SaveAllCapability | null | undefined): SaveAllAvailability {
  if (!capability || capability.available !== true || !capability.url || !capability.csrf_token) {
    return { state: "blocked", reason: capability?.reason || SAVE_ALL_BLOCKED_REASON };
  }
  return { state: "available", url: capability.url, csrfToken: capability.csrf_token };
}

export interface ScalarCell { field_id: string; value: string }
/** B1: a whole-document Financing cell carries the stored text it was edited against; the server compares it before any write. */
export interface DocumentCell extends ScalarCell { base: string }
export interface CostLineEditWire { kind: "capex" | "opex"; sub_line_id: string; label: string; amount_keur: string; row_version: string; inflation_pct?: string; notes?: string }

/** Wire body of the single Save All request. */
export interface SaveAllRequest {
  project: string;
  csrf_token: string;
  workbook_version: string;
  content_hash: string;
  scenario_id: string | null;
  /** Client-generated; the server returns the stored outcome for a replay of the same id (retry/idempotency). */
  request_id: string;
  cells: ScalarCell[];
  contracts_json: string | null;
  /** O1: token of the persisted PPA document the staged document was authored against; sent only with a document. */
  contracts_base_token?: string;
  cost_lines: CostLineEditWire[];
  /** PR2c (OD-B2 gated): the staged CAPEX monthly profile document, sent only with a real profile mutation. */
  profile_json?: string;
  /** O1 token primitive: the persisted profile document the staged draft was authored against (read with it, never derived). */
  profile_base_token?: string;
  /** B1: the bankability / valuation configuration documents (same cell batch, larger value bound). */
  document_cells?: DocumentCell[];
  /** B1: the structured Equity & SHL document, with the server token of the document it was authored against. */
  equity_shl?: EquitySection & { base_token: string };
  /** B2: documents of the other editors, collected by the one Save. */
  workspace_documents?: JointRequest["workspace_documents"];
  opex_annual_exceptions_json?: string;
  opex_annual_exceptions_base_token?: string;
}

export type BuildResult = { ok: true; request: SaveAllRequest } | { ok: false; reason: string };

/**
 * Builds the single request from the staged edits.  Refuses (never partially builds) when a draft is invalid or
 * conflicted, a CAPEX/OPEX edit has no row version/label, or the PPA section has edits but no serialised document.
 * Scalar edits of the `inputs` and `financing` sections are the C0 grid cells; Financing collections (F3) are not
 * part of this request.
 */
export function buildSaveAllRequest(
  state: PendingState, identity: EditIdentity, csrfToken: string, requestId: string,
): BuildResult {
  const edits = orderedEdits(state);
  if (edits.length === 0) return { ok: false, reason: "There are no pending changes." };
  if (unsupported(state).length) return { ok: false, reason: F3_LIMIT_MESSAGE };
  if (edits.some((e) => e.error)) return { ok: false, reason: "At least one pending value is invalid." };
  if (edits.some((e) => e.conflict)) return { ok: false, reason: "At least one pending value is in conflict." };
  if (state.identity && (state.identity.contentHash !== identity.contentHash || state.identity.activeScenario !== identity.activeScenario)) {
    return { ok: false, reason: "The staged changes belong to a different version of the project. Reload and review them." };
  }

  const cells: ScalarCell[] = [];
  const lines = new Map<string, CostLineEditWire>();
  const documentCells: DocumentCell[] = [];
  let ppaEdits = 0;
  let profileEdits = 0;
  let equityEdits = 0;
  for (const edit of edits) {
    if ((edit.section === "inputs" || edit.section === "financing") && DOCUMENT_CELL_KEYS.includes(edit.key)) {
      documentCells.push({ field_id: edit.key, value: submitValue(edit), base: edit.baseline });
    } else if (edit.section === "inputs" || edit.section === "financing") {
      cells.push({ field_id: edit.key, value: submitValue(edit) });
    } else if (edit.section === "equity_shl") {
      equityEdits += 1;
    } else if (edit.section === "ppa") {
      ppaEdits += 1;
    } else if (edit.section === "profile") {
      profileEdits += 1;
    } else {
      const [subLineId, column] = edit.key.split("#");
      const id = `${edit.section}:${subLineId}`;
      if (!subLineId || !edit.rowVersion || !edit.meta?.label) return { ok: false, reason: `Line ${edit.label} is missing its identity; reload and try again.` };
      const line = lines.get(id) ?? {
        kind: edit.section as "capex" | "opex", sub_line_id: subLineId, label: edit.meta.label,
        amount_keur: edit.meta.amount_keur ?? "", row_version: edit.rowVersion,
      };
      if (column === "inflation") line.inflation_pct = submitValue(edit);
      else if (column === "notes") line.notes = edit.value;            // a note is text; it never becomes the amount
      else if (column === "label") line.label = edit.value;
      else line.amount_keur = submitValue(edit);
      lines.set(id, line);
    }
  }
  for (const line of lines.values()) if (line.amount_keur === "") return { ok: false, reason: "A cost line has no amount." };
  const contracts = state.documents.ppa ?? null;
  if (ppaEdits > 0 && contracts === null) return { ok: false, reason: "The PPA changes were not serialised; reopen the PPA section." };
  // The whole PPA document replaces the stored contracts, so it is only valid for the exact version it was serialised from.
  if (ppaEdits > 0 && !sameSource(state.documentSources.ppa, identity)) {
    return { ok: false, reason: "The Revenue & PPA changes were prepared against an older saved contract and cannot be saved over the current one. Reload the saved contract in the PPA section and re-enter them." };
  }
  // PR2c: the profile rides the same whole-document + base-token pattern.  It is sent only with a real
  // profile mutation, only for the identity it was authored against, and only with the server-issued token.
  const profile = state.documents.profile ?? null;
  if (profileEdits > 0 && profile === null) return { ok: false, reason: "The CAPEX monthly profile changes were not serialised; reopen the profile section." };
  if (profileEdits > 0 && !sameSource(state.documentSources.profile, identity)) {
    return { ok: false, reason: "The CAPEX monthly profile was prepared against an older saved version and cannot be saved over the current one. Reload the profile section and re-enter the changes." };
  }
  // B1: the Equity & SHL document is derived from its staged baseline + edits, for the exact identity and server token it was read with.
  let equity: (EquitySection & { base_token: string }) | null = null;
  if (equityEdits > 0) {
    if (!sameSource(state.documentSources.equity_shl, identity)) {
      return { ok: false, reason: "The Equity & SHL changes were prepared against an older saved version. Reopen the Financing page, review them and stage them again." };
    }
    const token = state.documentSources.equity_shl?.baseToken;
    if (!token) return { ok: false, reason: "The Equity & SHL terms have no server token; reload the Financing page and try again." };
    const built = buildEquityShlSection(state.documents.equity_shl, edits);
    if (!built.ok) return { ok: false, reason: built.reason };
    equity = { ...built.section, base_token: token };
  }
  const profileToken = state.documentSources.profile?.baseToken;
  if (profileEdits > 0 && !profileToken) {
    return { ok: false, reason: "The CAPEX monthly profile has no server token; reload the profile section and try again." };
  }

  return {
    ok: true,
    request: {
      project: identity.projectId, csrf_token: csrfToken, workbook_version: identity.workbookVersion,
      content_hash: identity.contentHash, scenario_id: identity.activeScenario, request_id: requestId,
      cells, contracts_json: ppaEdits > 0 ? contracts : null, cost_lines: [...lines.values()],
      ...(ppaEdits > 0 && state.documentSources.ppa?.baseToken ? { contracts_base_token: state.documentSources.ppa.baseToken } : {}),
      ...(profileEdits > 0 && profile !== null ? { profile_json: profile } : {}),
      ...(profileEdits > 0 && profile !== null && profileToken ? { profile_base_token: profileToken } : {}),
      ...(documentCells.length ? { document_cells: documentCells } : {}),
      ...(equity ? { equity_shl: equity } : {}),
    },
  };
}

export type SaveAllOutcome =
  | { kind: "saved"; contentHash: string; runState: string; savedIds: string[];
      /** The project was changed again after this request was stored; `contentHash` is what the request stored. */
      changedSince?: boolean }
  | { kind: "rejected"; code: string; message: string; conflicts: Record<string, { message: string }>; problems?: ServerProblem[] }
  | { kind: "stale"; message: string; problems?: ServerProblem[] }
  /** Network loss / unreadable answer: the commit may or may not have happened.  Reconcile by `request_id`, never re-submit blindly. */
  | { kind: "unknown"; message: string };
