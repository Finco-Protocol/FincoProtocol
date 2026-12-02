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
  evidence: { present: boolean; input_contract_matches_saved: boolean; periods: Array<Record<string, string | number | null>> };
  save: { url: string; method: string; csrf_token: string; content_hash: string; workbook_version: string; contracts_base_token: string };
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

export type BessRead = { kind: "ok"; data: BessProjection } | { kind: "closed" } | { kind: "error"; message: string };

export async function fetchBess(project: string): Promise<BessRead> {
  try {
    const response = await fetch(`/v2/model-react/bess?project=${encodeURIComponent(project)}`,
      { credentials: "same-origin", headers: { Accept: "application/json" } });
    const payload = (await response.json()) as BessProjection | { ok: false; code?: string; message?: string };
    const code = (payload as { code?: string }).code ?? "";
    if (code === "BESS_FINANCIAL_ACTIVATION_RELEASE_CLOSED" || code === "BESS_STANDALONE_SCOPE_REQUIRED") return { kind: "closed" };
    if (response.ok && payload.ok === true) return { kind: "ok", data: payload };
    return { kind: "error", message: (payload as { message?: string }).message ?? `The Storage inputs could not be read (HTTP ${response.status}).` };
  } catch {
    return { kind: "error", message: "The Storage inputs could not be read: the connection failed. Reload to retry." };
  }
}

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
    return { kind: "unknown", message: "The Save outcome is UNKNOWN: the connection failed before a definitive answer. Reload to reconcile before trying again." };
  }
  let payload: { ok?: boolean; error?: string } | null = null;
  try { payload = (await response.json()) as { ok?: boolean; error?: string }; } catch { payload = null; }
  if (response.ok && payload?.ok === true) return { kind: "saved" };
  if (payload?.error) return { kind: "refused", message: explainBessRefusal(payload.error) };
  return { kind: "refused", message: `The server refused this Save (HTTP ${response.status}). Nothing was changed.` };
}
