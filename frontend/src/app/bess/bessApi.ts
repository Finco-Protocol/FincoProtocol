import type { BessConfirmationOffer } from "../api";
// FINCO53 - same-origin adapters for the standalone BESS editor. Reads the server projection; Save posts to the EXISTING
// transactional writer (composite CAS + signed CSRF + base token). Nothing here calculates, defaults or runs anything.

export interface BessProjection {
  ok: true;
  project: { code: string; protected_reference: boolean; read_only: boolean };
  contract: BessContract;
  starting_values: boolean;
  supported_scope: string[];
  unsupported: Array<{ code: string; label: string }>;
  limits: { max_horizon_hours: number; max_contract_bytes: number; calendar: string };
  identity: { project: string; scenario_id: string | null; composite_hash: string; contract_sha256: string | null };
  evidence: {
    present: boolean; input_contract_matches_saved: boolean; periods: Array<Record<string, string | number | null>>;
    freshness: "NOT_RUN" | "CURRENT" | "STALE" | string; snapshot_id: string; last_run_scenario_id: string | null; same_scenario_as_editor: boolean;
  };
  save: { url: string; method: string; csrf_token: string; content_hash: string; workbook_version: string; contracts_base_token: string };
  run_inputs?: BessRunInputs;
  structure_save?: StructureSave | null;
}

/** FINCO53C-A: the Storage financing structure and its gearing are saved TOGETHER in one canonical all-or-none Save All. */
export interface StructureSave {
  url: string; csrf_token: string; content_hash: string; workbook_version: string; scenario_id: string | null;
  mode_field: string; gearing_field: string;
}
export type StructureChoice = { mode: "SENIOR_DEBT" | "ALL_EQUITY"; gearing: string };
export type StructureOutcome = { kind: "saved" } | { kind: "refused"; message: string } | { kind: "unknown"; message: string };

const UNKNOWN_STRUCTURE = "The outcome of saving the financing structure is UNKNOWN (no reliable answer arrived). It may or may not "
  + "have been saved. Run is blocked until you check the saved state.";

/** Read back the committed structure. `null` = could not be read (still unknown). */
export async function readStructure(project: string): Promise<{ mode: string; gearing: string } | null> {
  const read = await fetchBess(project);
  if (read.kind !== "ok" || !read.data.run_inputs) return null;
  const g = read.data.run_inputs.gearing_pct;
  return { mode: read.data.run_inputs.financing_mode, gearing: g === null || g === undefined ? "" : String(g) };
}

export async function verifyStructure(project: string, choice: StructureChoice): Promise<StructureOutcome> {
  const back = await readStructure(project);
  if (back === null) return { kind: "unknown", message: UNKNOWN_STRUCTURE };
  const same = back.mode === choice.mode && back.gearing.trim() !== "" && Number(back.gearing) === Number(choice.gearing);
  return same ? { kind: "saved" }
    : { kind: "refused", message: "The server does not hold this structure, so it was not saved (or the project changed since). Reload and choose again." };
}

/** Save (never Run) mode + gearing in ONE all-or-none Save All, pinned to the composite-hash CAS this panel was read at. */
export async function saveStructure(project: string, save: StructureSave, choice: StructureChoice, requestId: string): Promise<StructureOutcome> {
  const body = {
    project, csrf_token: save.csrf_token, workbook_version: save.workbook_version, content_hash: save.content_hash,
    scenario_id: save.scenario_id, request_id: requestId,
    cells: [{ field_id: save.mode_field, value: choice.mode }, { field_id: save.gearing_field, value: choice.gearing }],
  };
  let response: Response;
  try {
    response = await fetch(save.url, { method: "POST", credentials: "same-origin", redirect: "manual",
      headers: { "Content-Type": "application/json", Accept: "application/json" }, body: JSON.stringify(body) });
  } catch {
    return { kind: "unknown", message: UNKNOWN_STRUCTURE };
  }
  if (response.type === "opaqueredirect" || !(response.headers.get("content-type") || "").includes("application/json")) {
    return { kind: "unknown", message: UNKNOWN_STRUCTURE };
  }
  let payload: { ok?: unknown; code?: unknown; message?: unknown; model_executed?: unknown } | null = null;
  try { payload = await response.json(); } catch { payload = null; }
  if (response.status >= 400 && response.status < 500 && payload && payload.ok === false && typeof payload.code === "string") {
    const text = typeof payload.message === "string" && payload.message ? payload.message : payload.code;
    return { kind: "refused", message: `Not saved (${payload.code}): ${text}` };          // all-or-none: nothing was written
  }
  if (!(response.ok && payload?.ok === true && payload.model_executed === false)) return { kind: "unknown", message: UNKNOWN_STRUCTURE };
  return verifyStructure(project, choice);
}

export interface BessContract {
  version: number;
  variable_om_eur_per_dc_mwh: number;
  configuration: {
    source_ref: string; start: string; end: string; dispatch_mode: string;
    battery: Record<string, number>;
    dispatch?: Array<Record<string, string | number | boolean>>;
    [key: string]: unknown;
  };
}

export type BessRead = { kind: "ok"; data: BessProjection } | { kind: "closed" } | { kind: "aborted" } | { kind: "error"; message: string };

export async function fetchBess(project: string, signal?: AbortSignal): Promise<BessRead> {
  try {
    const response = await fetch(`/v2/model-react/bess?project=${encodeURIComponent(project)}`,
      { credentials: "same-origin", headers: { Accept: "application/json" }, signal });
    const payload = (await response.json()) as BessProjection | { ok: false; code?: string; message?: string };
    const code = (payload as { code?: string }).code ?? "";
    if (code === "BESS_FINANCIAL_ACTIVATION_RELEASE_CLOSED" || code === "BESS_STANDALONE_SCOPE_REQUIRED") return { kind: "closed" };
    if (response.ok && payload.ok === true && isProjection(payload, project)) return { kind: "ok", data: payload };
    if (response.ok) return { kind: "error", message: "The Storage inputs response was incomplete, so nothing is shown from it. Reload to retry." };
    return { kind: "error", message: (payload as { message?: string }).message ?? `The Storage inputs could not be read (HTTP ${response.status}).` };
  } catch (error) {
    if ((error as { name?: string })?.name === "AbortError") return { kind: "aborted" };
    return { kind: "error", message: "The Storage inputs could not be read: the connection failed. Reload to retry." };
  }
}

/** A success payload is trusted only if every field the editor depends on is present and belongs to the requested project. */
export function isProjection(payload: unknown, project: string): payload is BessProjection {
  const p = payload as Partial<BessProjection> | null;
  return !!p && p.ok === true && !!p.contract?.configuration?.battery && Array.isArray(p.contract.configuration.dispatch ?? [])
    && !!p.save?.csrf_token && !!p.save.content_hash && !!p.save.workbook_version && typeof p.save.contracts_base_token === "string"
    && !!p.identity?.composite_hash && p.identity.project === project && p.project?.code === project
    && !!p.evidence && Array.isArray(p.evidence.periods) && typeof p.evidence.freshness === "string";
}

function same(a: unknown, b: unknown): boolean {
  if (typeof a === "number" || typeof b === "number") return Number(a) === Number(b) && a !== null && b !== null && a !== "" && b !== "";
  if (Array.isArray(a) || Array.isArray(b)) return Array.isArray(a) && Array.isArray(b) && a.length === b.length && a.every((v, i) => same(v, b[i]));
  if (a && b && typeof a === "object" && typeof b === "object") {
    const ka = Object.keys(a as object).sort(), kb = Object.keys(b as object).sort();
    return ka.length === kb.length && ka.every((k, i) => k === kb[i] && same((a as Record<string, unknown>)[k], (b as Record<string, unknown>)[k]));
  }
  return a === b;
}
/** Exact structural equality of two contracts (key order ignored; numbers compared as numbers, never coerced from text). */
export const sameContract = (a: unknown, b: unknown): boolean => same(a, b);

/** `refused` is returned ONLY for a typed 4xx JSON refusal of the canonical writer (atomic, guaranteed non-mutating).
 *  Anything else that is not a verified `ok:true` (lost response, 5xx, redirect, non-JSON, malformed success) is `unknown`. */
export type BessSave = { kind: "saved" } | { kind: "refused"; message: string } | { kind: "unknown"; message: string };

/** Actionable wording for the canonical typed refusals (the server remains the only validator). */
export function explainBessRefusal(raw: string): string {
  const code = raw.split(":", 1)[0].trim();
  const map: Record<string, string> = {
    BESS_CSRF_INVALID: "Your editing session expired. Reload the page, review the inputs and Save again.",
    BESS_READ_ONLY: "This project is read-only for you; nothing was changed.",
    BESS_POST_COD_ACCOUNTING_RELEASE_CLOSED: "Augmentation / replacement events are not released in this version. Remove the events and Save.",
    BESS_INVENTORY_FINANCIAL_BASIS_UNRESOLVED: "Initial and terminal stored energy must be 0 MWh in this version (inventory accounting basis is not approved).",
    BESS_DUPLICATE_REVENUE_AUTHORITY: "Remove PPA, certificate or multistream revenue: the battery's dispatch plan is the only revenue authority.",
    BESS_FINANCE_AXIS: "The dispatch plan must start on the first operating day and end on the last operating day of the project horizon (see Project & Timeline).",
    BESS_NUMBER: "A number is invalid. Use finite, non-negative values in the stated units (explicit 0 is allowed; no negative prices in this version).",
    BESS_DURATION: "Duration must equal usable MWh ÷ discharge MW. Correct one of the three values.",
    BESS_RTE: "Round-trip efficiency must equal charge efficiency × discharge efficiency (enter fractions, e.g. 0.95).",
    BESS_CAPACITY: "Check installed vs usable energy and the state-of-charge limits.",
    BESS_DISPATCH: "Each UTC hour 0-23 needs exactly one row; charge and discharge cannot exceed the stated power or SOC limits.",
    BESS_WORKBOOK_VERSION_MISMATCH: "The workbook changed. Reload and Save again.",
  };
  if (map[code]) return map[code];
  if (/changed|reload/i.test(raw)) return "The project changed since you opened these inputs. Reload, review and Save again. Nothing was saved.";
  return `The inputs were refused and nothing was saved: ${raw}`;
}

const UNKNOWN_SAVE = "The Save outcome is UNKNOWN: no definitive answer was received, so it may or may not have been committed. Your values are kept and editing is locked until the outcome is verified against the server.";

export async function saveBess(save: BessProjection["save"], project: string, contract: BessContract): Promise<BessSave> {
  const body = new URLSearchParams({
    project, content_hash: save.content_hash, csrf_token: save.csrf_token, workbook_version: save.workbook_version,
    configuration: JSON.stringify(contract), contracts_base_token: save.contracts_base_token,
  });
  let response: Response;
  try {
    response = await fetch(save.url, {
      method: "POST", credentials: "same-origin", redirect: "manual",
      headers: { "Content-Type": "application/x-www-form-urlencoded", Accept: "application/json" }, body: body.toString(),
    });
  } catch {
    return { kind: "unknown", message: UNKNOWN_SAVE };
  }
  if (response.type === "opaqueredirect" || !(response.headers.get("content-type") || "").includes("application/json")) {
    return { kind: "unknown", message: UNKNOWN_SAVE };
  }
  let payload: { ok?: boolean; saved?: boolean; error?: string } | null = null;
  try { payload = (await response.json()) as { ok?: boolean; saved?: boolean; error?: string }; } catch { payload = null; }
  if (response.ok && payload?.ok === true && payload.saved === true) return { kind: "saved" };
  if (!response.ok && response.status >= 400 && response.status < 500 && typeof payload?.error === "string" && payload.error) {
    return { kind: "refused", message: explainBessRefusal(payload.error) };
  }
  return { kind: "unknown", message: UNKNOWN_SAVE };
}

/** FINCO53C (closed candidate): the Storage financing structure and tax inputs as saved; edited via the typed fields. */
export interface BessRunInputs {
  financing_mode: "SENIOR_DEBT" | "ALL_EQUITY" | string; financing_mode_explicit: boolean; gearing_pct: string | number | null;
  cit_rate_pct: string | null; tax_template: string; confirmation_saved: boolean; confirm_url: string;
  confirmation?: { scope: string; digest: string | null; readable: boolean };
}

/** Outcome of a confirmation Save. `saved` is claimed ONLY after the committed scope + digest were read back. */
export type ConfirmationSave =
  | { kind: "saved" }
  | { kind: "refused"; message: string }
  | { kind: "unknown"; message: string };

const UNKNOWN_CONFIRMATION = "The confirmation outcome is UNKNOWN: no verified answer was received, so it may or may not have been saved. Run and Save are locked until you check it against the server.";

/** Read back the committed confirmation of this exact project + scope. `null` = could not be read (still unknown). */
export async function readConfirmation(project: string): Promise<{ scope: string; digest: string | null; composite: string } | null> {
  const read = await fetchBess(project);
  if (read.kind !== "ok" || !read.data.run_inputs?.confirmation || !read.data.run_inputs.confirmation.readable) return null;
  return { scope: read.data.run_inputs.confirmation.scope, digest: read.data.run_inputs.confirmation.digest,
           composite: read.data.identity.composite_hash };
}

/** Save (never Run) EXACTLY the offer the server issued with the Run refusal: its scope, its composite-hash CAS, its digest
 *  and its bound token. No fresh tokens are fetched, so values computed at an older state can never be confirmed. */
export async function saveRunConfirmation(project: string, offer: BessConfirmationOffer): Promise<ConfirmationSave> {
  const body = new URLSearchParams({ project, scope: offer.scope, content_hash: offer.content_hash,
    csrf_token: offer.csrf_token, workbook_version: offer.workbook_version, digest: offer.digest });
  let response: Response;
  try {
    response = await fetch(offer.confirm_url, { method: "POST", credentials: "same-origin", redirect: "manual",
      headers: { "Content-Type": "application/x-www-form-urlencoded", Accept: "application/json" }, body: body.toString() });
  } catch {
    return { kind: "unknown", message: UNKNOWN_CONFIRMATION };
  }
  if (response.type === "opaqueredirect" || !(response.headers.get("content-type") || "").includes("application/json")) {
    return { kind: "unknown", message: UNKNOWN_CONFIRMATION };
  }
  let payload: { ok?: unknown; saved?: unknown; scope?: unknown; digest?: unknown; error?: unknown } | null = null;
  try { payload = await response.json(); } catch { payload = null; }
  if (response.status >= 400 && response.status < 500 && payload && typeof payload.error === "string" && payload.error) {
    return { kind: "refused", message: explainConfirmationRefusal(payload.error) };   // typed, atomic: nothing was written
  }
  if (!(response.ok && payload?.ok === true && payload.saved === true && payload.scope === offer.scope && payload.digest === offer.digest)) {
    return { kind: "unknown", message: UNKNOWN_CONFIRMATION };
  }
  return verifyConfirmation(project, offer);
}

/** Reconcile against the server: saved only if the committed scope + digest equal the offer. */
export async function verifyConfirmation(project: string, offer: BessConfirmationOffer): Promise<ConfirmationSave> {
  const back = await readConfirmation(project);
  if (back === null) return { kind: "unknown", message: UNKNOWN_CONFIRMATION };
  if (back.scope === offer.scope && back.digest === offer.digest) return { kind: "saved" };
  if (back.scope !== offer.scope) {
    return { kind: "refused", message: "The active scenario changed, so this confirmation does not apply here. Nothing is confirmed for the current scenario: press Run to review its values." };
  }
  return { kind: "refused", message: "The server does not hold this confirmation, so it was not saved (or the project changed since). Reload, then press Run to review the current values." };
}

export function explainConfirmationRefusal(code: string): string {
  if (/StaleContentError|SCOPE_CHANGED/.test(code)) {
    return "The project or scenario changed after these values were shown, so they were not confirmed and nothing was saved. Reload, then press Run to review the current values.";
  }
  if (/OFFER_INVALID|CSRF/.test(code)) return "This confirmation offer is no longer valid for your session. Press Run to get a fresh one; nothing was saved.";
  if (/READ_ONLY/.test(code)) return "This project is read-only for you; nothing was saved.";
  return `The confirmation was refused and nothing was saved: ${code}`;
}
