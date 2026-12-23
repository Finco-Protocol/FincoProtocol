// Authorized fetch adapters for the UX-02..06 React workspace.  Same-origin
// only; every mutation stays on the canonical routes (grid/save,
// cost-lines/save, workbook/update, revenue/contracts, library/clone and
// workbook/run — Run initiation goes through the canonical route's own form
// contract (303 on success / ?v2_err= on failure); Save NEVER triggers a Run).

import { inJointSave, sendSave, type SavePart } from "./frame/oneSave";
import type {
  InputsPayload,
  LibraryPayload,
  R04BankCaseReadiness,
  StatementsPayload,
  WorkspacePayload,
} from "./types";

async function getJson<T>(url: string): Promise<T | { ok: false; code: string; message?: string }> {
  let response: Response;
  try {
    response = await fetch(url, { credentials: "same-origin", headers: { Accept: "application/json" } });
  } catch {
    return { ok: false, code: "SERVER_UNREACHABLE", message: "The FINCO Model server is unreachable." };
  }
  let body: unknown;
  try {
    body = await response.json();
  } catch {
    body = null;
  }
  if (!response.ok || !body || typeof body !== "object") {
    const failed = body as { code?: string; message?: string } | null;
    // Typed refusals (e.g. the Working Copy recovery state) carry extra fields: keep them.
    return {
      ...(failed && typeof failed === "object" ? failed : {}),
      ok: false,
      code: (failed && failed.code) || `HTTP_${response.status}`,
      message: (failed && failed.message) || undefined,
    };
  }
  return body as T;
}

const sleep = (ms: number) => new Promise((resolve) => setTimeout(resolve, ms));

/** A Save/Run committing concurrently can invalidate one read snapshot
 *  (WORKSPACE_UNAVAILABLE); retry briefly before surfacing it. */
async function withContentionRetry<T extends { ok: boolean; code?: string }>(
  fetcher: () => Promise<T>,
): Promise<T> {
  let result = await fetcher();
  for (let attempt = 0; result.ok === false && result.code === "WORKSPACE_UNAVAILABLE" && attempt < 3; attempt += 1) {
    await sleep(600 * (attempt + 1));
    result = await fetcher();
  }
  return result;
}

export const fetchLibrary = (search: string, page: number) =>
  getJson<LibraryPayload>(`/v2/model-react/library?search=${encodeURIComponent(search)}&page=${page}`);

export const fetchWorkspace = (project: string) =>
  withContentionRetry(() =>
    getJson<WorkspacePayload>(`/v2/model-react/workspace?project=${encodeURIComponent(project)}`));

export const fetchStatements = (project: string) =>
  withContentionRetry(() =>
    getJson<StatementsPayload>(`/v2/model-react/statements?project=${encodeURIComponent(project)}`));

export const fetchInputs = (project: string) =>
  withContentionRetry(() =>
    getJson<InputsPayload>(`/v2/model-react/inputs?project=${encodeURIComponent(project)}`));

export interface CreateWorkingCopyArgs {
  cloneUrlTemplate: string;
  csrfToken: string;
  sourceProjectId: string;
  requestedName: string;
}

export type CreateWorkingCopyResult =
  | { ok: true; projectCode: string }
  /** The canonical route explicitly refused (4xx with a JSON error) - nothing
   *  was created; the user may adjust and retry. */
  | { ok: false; message: string }
  /** The transport outcome could not be confirmed: the canonical route answers
   *  success with a redirect AFTER creating the copy, so a lost response does
   *  NOT prove that no Working Copy exists.  The caller must reconcile (reload
   *  the Library) and never blind-retry, which could create duplicates. */
  | { kind: "unknown"; message: string };

export function isCloneUnknown(
  result: CreateWorkingCopyResult,
): result is Extract<CreateWorkingCopyResult, { kind: "unknown" }> {
  return "kind" in result;
}

function projectCodeFromRedirectedUrl(url: string): string | null {
  try {
    return new URL(url).searchParams.get("project");
  } catch {
    return null;
  }
}

/** Working-copy creation through the EXISTING canonical `/library/clone/{id}`
 *  route (303 redirect to the new project's workbook on success, 400 JSON on a
 *  refusal, 5xx page on server failure).  Correction-A semantics apply: an
 *  ambiguous transport outcome is classified `unknown` and never retried
 *  automatically, because a retry could create a duplicate Working Copy. */
export async function createWorkingCopy(args: CreateWorkingCopyArgs): Promise<CreateWorkingCopyResult> {
  const url = args.cloneUrlTemplate.replace("{source_project_id}", encodeURIComponent(args.sourceProjectId));
  const body = new URLSearchParams({ csrf_token: args.csrfToken });
  if (args.requestedName.trim()) body.set("requested_name", args.requestedName.trim());
  let response: Response;
  try {
    response = await fetch(url, {
      method: "POST",
      credentials: "same-origin",
      headers: { "Content-Type": "application/x-www-form-urlencoded", Accept: "application/json" },
      body: body.toString(),
    });
  } catch {
    return {
      kind: "unknown",
      message: "The creation result is UNKNOWN: the connection failed before a definitive response. "
        + "The server may have created the Working Copy. Reload the Project Library to reconcile "
        + "before trying again - an immediate retry could create a duplicate.",
    };
  }
  if (response.ok) {
    // Success contract: 303 redirect to the new project's workbook (followed
    // automatically); the new project code travels in the final URL.
    const code = projectCodeFromRedirectedUrl(response.url);
    if (code) return { ok: true, projectCode: code };
    return {
      kind: "unknown",
      message: "The creation result is UNKNOWN: the server accepted the request but the new "
        + "project code could not be read from the response. Reload the Project Library to "
        + "reconcile before trying again - an immediate retry could create a duplicate.",
    };
  }
  if (response.status === 401) {
    return { ok: false, message: "Your session is not authorized. Sign in again; nothing was created." };
  }
  let payload: { error?: string } | null = null;
  try {
    payload = (await response.json()) as { error?: string };
  } catch {
    payload = null;
  }
  if (payload && payload.error) {
    return { ok: false, message: payload.error };
  }
  if (response.status >= 500) {
    return {
      ok: false,
      message: `Working-copy creation failed on the server (HTTP ${response.status}). `
        + "Check the Project Library before retrying so a partially created copy is not duplicated.",
    };
  }
  return { ok: false, message: `Working-copy creation failed (HTTP ${response.status}).` };
}

// ── UX-04/05/06 canonical surface fetchers ──────────────────────────────────

import type {
  CostLineContingencyInfo,
  CostLinesPayload,
  DiagnosticsPayload,
  RevenueContractsPayload,
  RunHistoryEntry,
  RunsPayload,
  SheetFieldsPayload,
  TrustPayload,
} from "./types";

export const fetchSheetFields = (project: string, sheet: string) =>
  withContentionRetry(() =>
    getJson<SheetFieldsPayload>(`/v2/model-react/fields/${encodeURIComponent(sheet)}?project=${encodeURIComponent(project)}`));

export const fetchCostLines = (project: string, sheet: "capex" | "opex") =>
  withContentionRetry(() =>
    getJson<CostLinesPayload>(`/v2/model-react/costlines?sheet=${sheet}&project=${encodeURIComponent(project)}`));

export const fetchRevenueContracts = (project: string) =>
  withContentionRetry(() =>
    getJson<RevenueContractsPayload>(`/v2/model-react/revenue?project=${encodeURIComponent(project)}`));

export const fetchRuns = (project: string) =>
  withContentionRetry(() => getJson<RunsPayload>(`/v2/model-react/runs?project=${encodeURIComponent(project)}`));

export const fetchDiagnostics = (project: string) =>
  withContentionRetry(() =>
    getJson<DiagnosticsPayload>(`/v2/model-react/diagnostics?project=${encodeURIComponent(project)}`));

export const fetchTrust = (project: string) =>
  withContentionRetry(() => getJson<TrustPayload>(`/v2/model-react/trust?project=${encodeURIComponent(project)}`));

export interface RunModelArgs {
  csrfToken: string;
  runUrl: string;
  project: string;
  /** D-029: the Run intent.  `contentHash` / `workbookVersion` are the ORIGINAL submitted binding,
   *  re-sent unchanged on every retry of the same intent. */
  intent: { id: string; contentHash: string; workbookVersion: string };
}

/** Typed server outcomes (`outcome` of the JSON body). */
export type RunOutcome =
  | "COMMITTED" | "REPLAYED" | "IN_PROGRESS" | "FAILED" | "CONFLICT" | "HISTORY_UNAVAILABLE"
  | "INVALID" | "EXPIRED" | "REFUSED" | "UNAVAILABLE";

export type RunModelResult =
  /** The server committed (or had already committed) this exact intent and the exact history row was verified. */
  | { ok: true; outcome: "COMMITTED" | "REPLAYED"; historyId: string; snapshotId: string }
  /** Definitive refusal / failure.  `retain` is true only when the same intent may still be resubmitted. */
  | { ok: false; outcome: RunOutcome | "REJECTED"; message: string; retain: boolean; errorCode?: string; bessConfirmation?: BessConfirmationOffer;
      reasonCode?: string; locator?: RunFailureLocator }
  /** Ambiguous: the intent MUST be kept and retried with its original binding (never a fresh key). */
  | { kind: "unknown"; message: string };

interface RunIntentBody {
  ok?: unknown; outcome?: unknown; history_id?: unknown; runtime_snapshot_id?: unknown; message?: unknown;
  error_code?: unknown; reference?: unknown; bess_run_confirmation?: unknown; reason_code?: unknown; locator?: unknown;
}

/** Batch A: the bounded pointer the server attaches to an allow-listed refusal (`app/v2/run_failure_locator.py`). Presentation only. */
export interface RunFailureLocator {
  kind: "CAPEX_LINES" | "FIELD" | "STORAGE_CONTRACT" | "CAPEX_PROFILE";
  editor: { href: string; label: string };
  categories?: Array<{ category: string; timing_total_pct: number; lines: Array<{ line_id: string; label: string }> }>;
  label?: string;
}

const LOCATOR_HREFS = new Set(["#inputs/capex/monthly", "#financing", "#inputs/technical"]);

/** Accept only the documented shape and known in-app destinations; anything else is ignored (the reviewed message still shows). */
export function asRunFailureLocator(raw: unknown): RunFailureLocator | undefined {
  if (!raw || typeof raw !== "object") return undefined;
  const value = raw as Record<string, unknown>;
  const editor = value.editor as Record<string, unknown> | undefined;
  if (!editor || typeof editor.href !== "string" || typeof editor.label !== "string" || !LOCATOR_HREFS.has(editor.href)) return undefined;
  if (value.kind !== "CAPEX_LINES" && value.kind !== "FIELD" && value.kind !== "STORAGE_CONTRACT" && value.kind !== "CAPEX_PROFILE") return undefined;
  const text = (v: unknown) => (typeof v === "string" ? v.slice(0, 80) : "");
  const categories = Array.isArray(value.categories)
    ? value.categories.slice(0, 20).map((c) => {
        const cat = (c ?? {}) as Record<string, unknown>;
        return {
          category: text(cat.category),
          timing_total_pct: typeof cat.timing_total_pct === "number" && Number.isFinite(cat.timing_total_pct) ? cat.timing_total_pct : NaN,
          lines: Array.isArray(cat.lines)
            ? cat.lines.slice(0, 20).map((l) => ({ line_id: text((l as Record<string, unknown>)?.line_id), label: text((l as Record<string, unknown>)?.label) }))
            : [],
        };
      })
    : undefined;
  return { kind: value.kind, editor: { href: editor.href, label: text(editor.label) }, categories, label: text(value.label) || undefined };
}

/** FINCO53C (closed candidate): the structured Storage cost/tax confirmation offer of a typed Run refusal. */
export interface BessConfirmationOffer {
  scope: string; content_hash: string; workbook_version: string; digest: string; csrf_token: string; confirm_url: string;
  values: { effective_cit_rate_pct: number; cit_rate_pct: number; cit_rate_source: "ENTERED_BY_USER" | "TEMPLATE_DEFAULT_NOT_ENTERED"; variable_om_eur_per_dc_mwh: number; hard_capex_total_keur: number;
    fixed_opex_y1_total_keur: number; loss_carryforward_years: number; loss_carryforward_cap: number; tax_template: string };
  capex_lines: Array<{ name: string; amount_keur: number; asset_class: string; book_life_years?: number | null; is_depreciable?: boolean;
    y0_share?: number; spending_profile?: number[] }>;
  fixed_opex_lines: Array<{ name: string | null; y1_amount_keur: number | null; indexation_pct?: number }>;
  cost_mode?: "ITEMIZED" | "TOTAL_ONLY"; tax_depreciation_basis?: string | null;
}

/** Trust an offer only if every field the confirmation depends on is present and well-formed (never parsed from text). */
export function asBessConfirmationOffer(raw: unknown): BessConfirmationOffer | undefined {
  const o = raw as Partial<BessConfirmationOffer> | null;
  const finite = (v: unknown) => typeof v === "number" && Number.isFinite(v);
  if (!o || typeof o !== "object" || typeof o.scope !== "string" || !o.scope || typeof o.content_hash !== "string" || !o.content_hash
    || typeof o.workbook_version !== "string" || typeof o.digest !== "string" || !/^[0-9a-f]{64}$/.test(o.digest)
    || typeof o.csrf_token !== "string" || !o.csrf_token || o.confirm_url !== "/v2/workbook/bess/run-confirmation"
    || !o.values || !finite(o.values.effective_cit_rate_pct)
    || (o.values.cit_rate_source !== "ENTERED_BY_USER" && o.values.cit_rate_source !== "TEMPLATE_DEFAULT_NOT_ENTERED") || !finite(o.values.variable_om_eur_per_dc_mwh)
    || !finite(o.values.hard_capex_total_keur) || !finite(o.values.fixed_opex_y1_total_keur)
    || !Array.isArray(o.capex_lines) || !Array.isArray(o.fixed_opex_lines)) return undefined;
  return o as BessConfirmationOffer;
}

const RUN_OUTCOMES: readonly string[] = [
  "COMMITTED", "REPLAYED", "IN_PROGRESS", "FAILED", "CONFLICT", "HISTORY_UNAVAILABLE",
  "INVALID", "EXPIRED", "REFUSED", "UNAVAILABLE",
];

/** Run initiation through the EXISTING canonical `/v2/workbook/run` route.
 *
 *  The user presses Run explicitly; Save never triggers this.  The request carries the Run intent
 *  (`run_intent_id`) and asks for the typed JSON outcome.  The result is established ONLY by the
 *  server's typed outcome plus the EXACT `history_id` / `runtime_snapshot_id` found in the persisted
 *  Run History — never by counting history rows.  A lost connection or any response that is not a
 *  recognised typed outcome is UNKNOWN: the caller keeps the intent and retries with the original
 *  binding, which the server reconciles without running the model a second time. */
export async function runModel(args: RunModelArgs): Promise<RunModelResult> {
  const body = new URLSearchParams({
    project: args.project,
    content_hash: args.intent.contentHash,
    workbook_version: args.intent.workbookVersion,
    csrf_token: args.csrfToken,
    run_intent_id: args.intent.id,
  });
  let response: Response;
  try {
    response = await fetch(args.runUrl, {
      method: "POST",
      credentials: "same-origin",
      redirect: "follow",
      headers: { "Content-Type": "application/x-www-form-urlencoded", Accept: "application/json" },
      body: body.toString(),
    });
  } catch {
    return {
      kind: "unknown",
      message: "The Run outcome is UNKNOWN: the connection failed before a definitive response. "
        + "Press Run again to resume the same Run — the server will return its original result without recalculating.",
    };
  }
  if (response.status === 403) {
    return { ok: false, outcome: "REJECTED", retain: false,
      message: "Run was rejected before execution. Reload the workspace to refresh session authorization." };
  }
  const typed = await readTypedOutcome(response);
  if (typed === null) {
    // Not a typed outcome: the pre-ledger redirect contract (validation, stale CAS, expired session) or an opaque error.
    const outcome = classifyFormPostOutcome(response, "/v2/workbook");
    if (outcome.kind === "login") {
      return { ok: false, outcome: "REJECTED", retain: false, message: "Your session has expired — sign in again. No Run was started." };
    }
    if (outcome.kind === "error-redirect") {
      return { ok: false, outcome: "REJECTED", retain: false, message: outcome.v2Err };
    }
    return {
      kind: "unknown",
      message: `The Run outcome is UNKNOWN (HTTP ${response.status}). Press Run again to resume the same Run, `
        + "or reload the workspace to reconcile the persisted Last Run.",
    };
  }
  const message = typeof typed.message === "string" && typed.message ? typed.message : "";
  switch (typed.outcome) {
    case "COMMITTED":
    case "REPLAYED": {
      const historyId = typeof typed.history_id === "string" ? typed.history_id : "";
      const snapshotId = typeof typed.runtime_snapshot_id === "string" ? typed.runtime_snapshot_id : "";
      if (!historyId || !snapshotId) {
        return { ok: false, outcome: "HISTORY_UNAVAILABLE", retain: false,
          message: "The server reported a committed Run without its history record. Reload to reconcile; the model was not recalculated." };
      }
      // Exact reconciliation: the very row the server named must exist in the persisted history.
      const runs = await getJson<RunsPayload>(`/v2/model-react/runs?project=${encodeURIComponent(args.project)}`);
      const row = runs.ok === true ? runs.runs.find((r) => r.history_id === historyId) : undefined;
      if (row && row.runtime_snapshot_id === snapshotId) {
        return { ok: true, outcome: typed.outcome, historyId, snapshotId };
      }
      return { ok: false, outcome: "HISTORY_UNAVAILABLE", retain: false,
        message: "The Run was committed but its history record could not be read back. Reload to reconcile; it was not recalculated." };
    }
    case "IN_PROGRESS":
      return { kind: "unknown", message: message || "This Run is still in progress. Press Run again shortly to resume it." };
    case "EXPIRED":
    case "UNAVAILABLE":
      return { kind: "unknown", message: message || "The Run outcome could not be confirmed. Press Run again to resume, or reload." };
    default: {
      // The server's own user-safe reason, with the ledger reference that also appears in the server log line.
      const reference = typeof typed.reference === "string" && /^[0-9a-z]{6,16}$/i.test(typed.reference) ? ` (Reference ${typed.reference})` : "";
      const reason = message || (typed.outcome === "FAILED"
        ? "The Run did not complete and nothing was saved. The previous Last Run is unchanged."
        : `Run ${typed.outcome.toLowerCase()}.`);
      return { ok: false, outcome: typed.outcome, retain: false, message: `${reason}${reference}`,
        errorCode: typeof typed.error_code === "string" ? typed.error_code : undefined,
        bessConfirmation: asBessConfirmationOffer(typed.bess_run_confirmation),
        reasonCode: typeof typed.reason_code === "string" && /^[A-Z0-9_]{3,64}$/.test(typed.reason_code) ? typed.reason_code : undefined,
        locator: asRunFailureLocator(typed.locator) };
    }
  }
}

async function readTypedOutcome(response: Response): Promise<(RunIntentBody & { outcome: RunOutcome }) | null> {
  if (!(response.headers.get("content-type") ?? "").includes("application/json")) return null;
  try {
    const body = (await response.json()) as RunIntentBody;
    if (typeof body.outcome === "string" && RUN_OUTCOMES.includes(body.outcome)) {
      return body as RunIntentBody & { outcome: RunOutcome };
    }
  } catch { /* malformed JSON is not a typed outcome */ }
  return null;
}

export type HistoryRow = RunHistoryEntry;

// ── Correction A: truthful mutation-outcome classification ──────────────────
//
// The canonical non-HTMX form routes answer with REDIRECTS (303 success /
// 303 + ?v2_err= failure / 302 → /login on an expired session), and a browser
// fetch follows them, so the FINAL response can be a 200 HTML page whose URL is
// the only honest signal.  HTTP 200 alone is never proof that a financial
// mutation committed: these helpers classify the final destination and, where a
// redirect still cannot prove a commit, reconcile against a fresh canonical
// projection before any success is claimed.  Anything unverifiable is UNKNOWN
// and is never retried automatically.

export type FormPostOutcome =
  | { kind: "login" }
  | { kind: "error-redirect"; v2Err: string }
  | { kind: "clean"; finalPath: string }
  | { kind: "other"; finalPath: string };

export function classifyFormPostOutcome(response: Response, expectedPath: string): FormPostOutcome {
  let url: URL;
  try {
    url = new URL(response.url);
  } catch {
    return { kind: "other", finalPath: "<unreadable>" };
  }
  if (url.pathname === "/login") return { kind: "login" };
  const v2Err = url.searchParams.get("v2_err");
  if (v2Err !== null) return { kind: "error-redirect", v2Err };
  if (url.pathname === expectedPath) return { kind: "clean", finalPath: url.pathname };
  if (expectedPath === "/v2/workbook" && (url.pathname === "/v2/model-react" || url.pathname.startsWith("/v2/model-react/"))) {
    return { kind: "clean", finalPath: url.pathname };
  }
  return { kind: "other", finalPath: url.pathname };
}

export async function fetchJsonEndpoint<T>(url: string): Promise<T | { ok: false; code: string; message?: string }> {
  return getJson<T>(url);
}

export async function signOutSession(): Promise<void> {
  try {
    const response = await fetch("/logout", { method: "POST", credentials: "same-origin", redirect: "follow" });
    if (response.url) {
      window.location.assign(response.url);
      return;
    }
  } catch {
    /* fallback below */
  }
  window.location.reload();
}

async function postForm(url: string, body: URLSearchParams, part?: Pick<SavePart, "key" | "hash" | "fields">): Promise<Response | null> {
  try {
    const init: RequestInit = {
      method: "POST",
      credentials: "same-origin",
      redirect: "follow",
      headers: { "Content-Type": "application/x-www-form-urlencoded" },
      body: body.toString(),
    };
    return await (part ? sendSave({ ...part, url, init }) : fetch(url, init));
  } catch {
    return null;
  }
}

export interface SaveWorkbookFieldArgs {
  updateUrl: string;
  project: string;
  fieldId: string;
  value: string;
  workbookVersion: string;
  contentHash: string;
  csrfToken: string;
  /** Registry sheet the field belongs to (default "debt", the original Financing caller). */
  sheetId?: string;
  /** The bound financing CSRF token — required ONLY by
   *  `debt.financing.instruments` (the canonical route 403s otherwise). */
  financingCsrfToken?: string;
  /** Reconcile a clean canonical redirect against fresh authorized evidence
   *  before success is claimed (e.g. re-read the projection and compare the
   *  persisted field value). */
  verifyCommitted?: () => Promise<boolean>;
}

export type SaveWorkbookFieldResult =
  | { ok: true; verified: boolean }
  | { ok: false; message: string }
  | { kind: "unknown"; message: string };

export async function saveWorkbookField(args: SaveWorkbookFieldArgs): Promise<SaveWorkbookFieldResult> {
  const body = new URLSearchParams({
    project: args.project,
    field_id: args.fieldId,
    value: args.value,
    workbook_version: args.workbookVersion,
    content_hash: args.contentHash,
    sheet_id: args.sheetId ?? "debt",
    // The canonical route requires the BOUND financing token for
    // debt.financing.instruments and the grid token for every other field.
    csrf_token: args.fieldId === "debt.financing.instruments"
      ? (args.financingCsrfToken ?? "")
      : args.csrfToken,
  });
  const response = await postForm(args.updateUrl, body, {
    key: `field-${args.fieldId}`, hash: args.contentHash,
    fields: { workspace_document: { key: args.fieldId === "project_setup.identity.project_name" ? "project_name" : "capacity", value: JSON.stringify({ value: args.value }) } },
  });
  if (response !== null && inJointSave(`field-${args.fieldId}`)) {
    // The joint Save answers in JSON; a value counts as saved only when it is read back, as below.
    if (response.status >= 500) return { kind: "unknown", message: "The server did not confirm the change." };
    if (!response.ok) return { ok: false, message: String(((await response.json()) as { message?: string }).message ?? "Not saved.") };
    return await args.verifyCommitted?.().catch(() => false) ? { ok: true, verified: true } : { kind: "unknown", message: "The saved value could not be read back." };
  }
  if (response === null) {
    return {
      kind: "unknown",
      message: "The Save outcome is UNKNOWN: the connection failed before a definitive response. "
        + "Reload to reconcile — do not re-submit blindly.",
    };
  }
  const outcome = classifyFormPostOutcome(response, "/v2/workbook");
  if (outcome.kind === "login") {
    return { ok: false, message: "Your session has expired — sign in again. The field was NOT saved." };
  }
  if (outcome.kind === "error-redirect") {
    return { ok: false, message: outcome.v2Err };
  }
  if (outcome.kind === "other") {
    return {
      kind: "unknown",
      message: `The Save outcome is UNKNOWN: the server redirected to an unexpected destination (${outcome.finalPath}). `
        + "Reload to reconcile before saving again.",
    };
  }
  // Canonical success redirect.  Where the caller can reconcile, a clean
  // redirect alone is not treated as proof: verify through fresh evidence.
  if (args.verifyCommitted) {
    let committed = false;
    try {
      committed = await args.verifyCommitted();
    } catch {
      committed = false;
    }
    if (!committed) {
      return {
        kind: "unknown",
        message: "The Save outcome is UNKNOWN: the canonical redirect arrived but the fresh projection "
          + "could not confirm the saved value. Reload to reconcile — the edit may or may not be committed.",
      };
    }
    return { ok: true, verified: true };
  }
  return { ok: true, verified: false };
}

import type { CostLineEditWire } from "./costLinePayload";

export interface SaveCostLinesBatchArgs {
  saveUrl: string;
  project: string;
  csrfToken: string;
  workbookVersion: string;
  contentHash: string;
  sheet: "capex" | "opex";
  edits: ReadonlyArray<CostLineEditWire>;
}

export type SaveCostLinesBatchResult =
  | { ok: true; savedCount: number }
  | { ok: false; message: string }
  | { kind: "unknown"; message: string };

/** Atomic CAPEX/OPEX line batch through the canonical writer.  Success is the
 *  `X-Cost-Batch-Saved` header on the canonical response — a redirect to the
 *  login page or any other HTML answer without the header is NOT a success. */
export async function saveCostLinesBatch(args: SaveCostLinesBatchArgs): Promise<SaveCostLinesBatchResult> {
  const body = new URLSearchParams({
    project: args.project,
    csrf_token: args.csrfToken,
    workbook_version: args.workbookVersion,
    content_hash: args.contentHash,
    sheet: args.sheet,
    payload: JSON.stringify(args.edits),
  });
  const response = await postForm(args.saveUrl, body);
  if (response === null) {
    return {
      kind: "unknown",
      message: "The batch outcome is UNKNOWN: the connection failed before a definitive response. "
        + "Reload to reconcile — do not re-submit blindly.",
    };
  }
  const savedCount = response.headers.get("X-Cost-Batch-Saved");
  if (response.ok && savedCount !== null) return { ok: true, savedCount: Number(savedCount) };
  const outcome = classifyFormPostOutcome(response, "/v2/workbook");
  if (outcome.kind === "login") {
    return { ok: false, message: "Your session has expired — sign in again. No line was saved." };
  }
  let message = `Batch refused (HTTP ${response.status}). No line was saved.`;
  try {
    const payload = (await response.json()) as { message?: string };
    if (payload && payload.message) message = payload.message;
  } catch { /* HTML answers (redirects) keep the generic refusal */ }
  if (outcome.kind === "error-redirect") message = outcome.v2Err;
  return { ok: false, message };
}

// ── UX-07: scenario management & compare + revenue contract writer ──────────

import type { ScenariosPayload, ScenarioComparePayload } from "./types";

export const fetchScenarios = (project: string) =>
  withContentionRetry(() => getJson<ScenariosPayload>(`/v2/model-react/scenarios?project=${encodeURIComponent(project)}`));

export const fetchScenarioCompare = (project: string, scenarioId: string) =>
  withContentionRetry(() =>
    getJson<ScenarioComparePayload>(`/v2/model-react/scenario-compare?project=${encodeURIComponent(project)}&scenario_id=${encodeURIComponent(scenarioId)}`));

export interface RevenueContractsSaveArgs {
  saveUrl: string;
  project: string;
  csrfToken: string;
  contentHash: string;
  /** The canonical revenue payload JSON string (streams + products); the
   *  canonical writer validates it — the client never prices anything. */
  contractsJson: string;
  /** O1: the server token of the persisted document this payload was authored against. */
  baseToken?: string;
}

export type RevenueContractsSaveResult =
  | { ok: true }
  | { ok: false; message: string }
  | { kind: "unknown"; message: string };

export interface R04ReviewYear {
  year: number; available_p50_mwh: number; committed_mwh: number; remaining_p50_mwh: number; utilization_ratio: number;
  warning: boolean; exceeded: boolean; contracts: string[];
}
export interface R04Review {
  cap_envelope_basis: string; selected_yield_scenario: string; selected_case_hours: number; p50_hours: number;
  years: R04ReviewYear[]; blocked: boolean; warning: boolean; horizon_start: string; horizon_end_exclusive: string;
  exceeded_slices: Array<{ year: number; period_start: string; period_end_exclusive: string; available_p50_mwh: number; committed_mwh: number; excess_mwh: number; contracts: string[] }>;
  shortfall_slices: Array<{ year: number; period_start: string; period_end_exclusive: string; selected_available_mwh: number; fixed_commitment_mwh: number; shortfall_mwh: number }>;
  shortfall_error_code: string | null;
  p90_hours: number;
  p90_shortfall_slices: Array<{ year: number; period_start: string; period_end_exclusive: string; p90_available_mwh: number; fixed_commitment_mwh: number; shortfall_mwh: number }>;
}
export type R04ReviewResult =
  | { kind: "ok"; applicable: boolean; stale: boolean; review: R04Review | null; bank_case_readiness?: R04BankCaseReadiness | null }
  | { kind: "refused"; code: string; message: string; stale: boolean }
  | { kind: "unavailable"; message: string };

/** Non-mutating, server-authoritative OD-R04-02 cap review of the UNSAVED contract book (advisory; the canonical writer re-validates on Save). */
export async function reviewRevenueContracts(args: { project: string; csrfToken: string; contentHash: string; contractsJson: string }): Promise<R04ReviewResult> {
  const body = new URLSearchParams({ project: args.project, csrf_token: args.csrfToken, content_hash: args.contentHash, contracts: args.contractsJson });
  const response = await postForm("/v2/model-react/revenue/review", body);
  if (response === null) return { kind: "unavailable", message: "The cap review could not be reached; the server still validates every Save." };
  let payload: Record<string, unknown> | null = null;
  try { payload = (await response.json()) as Record<string, unknown>; } catch { payload = null; }
  if (!payload) return { kind: "unavailable", message: `The cap review returned an unreadable answer (HTTP ${response.status}).` };
  if (payload.ok === true) return { kind: "ok", applicable: payload.applicable === true, stale: payload.stale !== false || payload.saved_content_hash !== args.contentHash, review: (payload.review as R04Review) ?? null, bank_case_readiness: (payload.bank_case_readiness as R04BankCaseReadiness | null) ?? null };
  if (response.status === 422 || response.status === 403) {
    return { kind: "refused", code: String(payload.code ?? "REVIEW_REFUSED"), message: String(payload.message ?? "The proposed contract book was refused."), stale: payload.stale === true };
  }
  return { kind: "unavailable", message: String(payload.message ?? `The cap review is unavailable (HTTP ${response.status}).`) };
}

/** Revenue/PPA contract save through the canonical writer (composite CAS,
 *  bound CSRF, atomic).  Validation errors are the canonical service's own
 *  typed errors — the client displays them verbatim. */
export async function saveRevenueContracts(args: RevenueContractsSaveArgs): Promise<RevenueContractsSaveResult> {
  const body = new URLSearchParams({
    project: args.project,
    csrf_token: args.csrfToken,
    content_hash: args.contentHash,
    contracts: args.contractsJson,
    action: "save",
  });
  if (args.baseToken) body.set("contracts_base_token", args.baseToken);
  const response = await postForm(args.saveUrl, body, { key: "revenue-ppa", hash: args.contentHash,
    fields: { contracts_json: args.contractsJson, ...(args.baseToken ? { contracts_base_token: args.baseToken } : {}) } });
  if (response !== null && inJointSave("revenue-ppa")) {
    if (response.ok) return { ok: true };
    const answer = (await response.json()) as { message?: string };
    return response.status >= 500 ? { kind: "unknown", message: answer.message ?? "The server did not answer." } : { ok: false, message: answer.message ?? "Nothing was saved." };
  }
  if (response === null) {
    return {
      kind: "unknown",
      message: "The contracts-save outcome is UNKNOWN: the connection failed before a definitive response. "
        + "Reload to reconcile — do not re-submit blindly.",
    };
  }
  // The canonical writer answers DIRECT JSON errors (401/403/404/409/422) on
  // its own route — surface them as refusals with the typed message; a success
  // is the clean workbook redirect.
  let payload: { error?: string } | null = null;
  if (!response.ok || response.headers.get("content-type")?.includes("application/json")) {
    try {
      payload = (await response.json()) as { error?: string } | null;
    } catch { payload = null; }
  }
  if (payload && payload.error) return { ok: false, message: payload.error };
  if (!response.ok) return { ok: false, message: `The contracts save was refused (HTTP ${response.status}). Nothing was saved.` };
  const outcome = classifyFormPostOutcome(response, "/v2/workbook");
  if (outcome.kind === "login") {
    return { ok: false, message: "Your session has expired — sign in again. The contracts were NOT saved." };
  }
  if (outcome.kind === "error-redirect") return { ok: false, message: outcome.v2Err };
  if (outcome.kind === "other") {
    return {
      kind: "unknown",
      message: `The contracts-save outcome is UNKNOWN: unexpected destination (${outcome.finalPath}). Reload to reconcile.`,
    };
  }
  return { ok: true };
}

export interface SaveCostContingencyArgs {
  url: string;
  project: string;
  kind: "capex" | "opex";
  contingencyPct: number | null;
  clear: boolean;
  csrfToken: string;
  contentHash: string;
  workbookVersion: string;
}

export type SaveCostContingencyResult =
  | { kind: "saved"; contingency: CostLineContingencyInfo; contentHash: string; workbookVersion: string }
  | { kind: "refused"; status: number; code: string; message: string }
  | { kind: "unknown"; message: string };

export function isValidContingencyInfo(raw: unknown, expectedKind: "capex" | "opex"): raw is CostLineContingencyInfo {
  if (!raw || typeof raw !== "object") return false;
  const c = raw as Partial<CostLineContingencyInfo>;
  const expectedTarget = expectedKind === "capex" ? "C.13" : "B.13";
  if (c.kind !== expectedKind || c.target !== expectedTarget) return false;
  if (c.pct !== null && (typeof c.pct !== "number" || !Number.isFinite(c.pct) || c.pct < 0 || c.pct > 100)) return false;
  if (c.source !== "project" && c.source !== "scenario_override" && c.source !== "reference_amount") return false;
  if (c.reference_pct !== null && (typeof c.reference_pct !== "number" || !Number.isFinite(c.reference_pct))) return false;
  if (typeof c.basis_mode !== "string" || !c.basis_mode) return false;
  if (typeof c.editable !== "boolean") return false;
  return true;
}

export function contingencyMatchesAttempt(
  c: CostLineContingencyInfo,
  attempt: { clear: boolean; pct: number | null },
): boolean {
  if (attempt.clear) return c.pct === null && c.source !== "project";
  return (
    attempt.pct !== null
    && c.pct !== null
    && Math.abs(c.pct - attempt.pct) <= 1e-9
    && c.source === "project"
  );
}

const UNKNOWN_CONTINGENCY_SAVE =
  "The Save outcome is UNKNOWN: no definitive answer was received, so the contingency save may or may not have been committed. Your value is kept and contingency editing is locked until reconciled against the server.";

/** Save or clear the typed C.13 / B.13 percentage contingency (never runs the model). */
export async function saveCostContingency(args: SaveCostContingencyArgs): Promise<SaveCostContingencyResult> {
  const body = new URLSearchParams({
    project: args.project,
    kind: args.kind,
    contingency_pct: args.clear || args.contingencyPct === null ? "" : String(args.contingencyPct),
    clear: args.clear ? "true" : "false",
    csrf_token: args.csrfToken,
    content_hash: args.contentHash,
    workbook_version: args.workbookVersion,
  });
  let response: Response;
  try {
    response = await sendSave({
      key: `cost-contingency-${args.project}-${args.kind}`, hash: args.contentHash, url: args.url,
      fields: { workspace_document: { key: `contingency_${args.kind}`, value: JSON.stringify({ pct: args.clear ? null : args.contingencyPct }) } },
      saved: async (hash) => {                                   // this route answers with the stored percentage
        const now = await fetchCostLines(args.project, args.kind);
        return { ok: true, contingency: (now as { contingency?: unknown }).contingency, save: { content_hash: hash, workbook_version: args.workbookVersion } };
      },
      init: {
      method: "POST",
      credentials: "same-origin",
      redirect: "manual",
      headers: {
        "Content-Type": "application/x-www-form-urlencoded",
        Accept: "application/json",
      },
      body: body.toString(),
      },
    });
  } catch {
    return { kind: "unknown", message: UNKNOWN_CONTINGENCY_SAVE };
  }
  if (response.type === "opaqueredirect" || !(response.headers.get("content-type") || "").toLowerCase().includes("application/json")) {
    return { kind: "unknown", message: UNKNOWN_CONTINGENCY_SAVE };
  }
  let payload: Record<string, unknown> | null = null;
  try {
    payload = (await response.json()) as Record<string, unknown>;
  } catch {
    payload = null;
  }
  if (!payload) {
    return { kind: "unknown", message: UNKNOWN_CONTINGENCY_SAVE };
  }
  if (response.ok && payload.ok === true) {
    const saveMeta = (payload.save && typeof payload.save === "object" ? payload.save : null) as Record<string, unknown> | null;
    const contentHash = String(saveMeta?.content_hash ?? "");
    const workbookVersion = String(saveMeta?.workbook_version ?? "");
    if (
      isValidContingencyInfo(payload.contingency, args.kind)
      && contingencyMatchesAttempt(payload.contingency, { clear: args.clear, pct: args.contingencyPct })
      && contentHash.length > 0
      && workbookVersion.length > 0
    ) {
      return {
        kind: "saved",
        contingency: payload.contingency,
        contentHash,
        workbookVersion,
      };
    }
    return { kind: "unknown", message: UNKNOWN_CONTINGENCY_SAVE };
  }
  if (!response.ok && response.status >= 400 && response.status < 500 && payload.ok === false && typeof payload.code === "string" && payload.code) {
    return {
      kind: "refused",
      status: response.status,
      code: payload.code,
      message: String(payload.message ?? `Could not save contingency (HTTP ${response.status}).`),
    };
  }
  return { kind: "unknown", message: UNKNOWN_CONTINGENCY_SAVE };
}
