// Batch C1 — "Standard lines": read-only preview + explicit, separately saved addition of the missing standard catalogue lines.
//
// Presentation adapter over two server routes (see app/v2/standard_additions_commands.py):
//   GET  /v2/model-react/costlines/standard-additions   read-only plan (writes nothing)
//   POST /v2/model-react/costlines/standard-additions   explicit, confirmed creation at an explicit amount of 0
// The planner, the idempotency, the CAS and every guard live on the server; nothing here decides what may be added.

export type StandardRowStatus = "ADD" | "PRESENT" | "LABEL_EXISTS_IN_GROUP" | "BLOCKED_FIELD_BASE_RETAINED";

export interface StandardPlanRow {
  code: string;
  label: string;
  sheet: "capex" | "opex";
  parent_group: string;
  template_line_id: string;
  status: StandardRowStatus;
  detail: string;
  addable: boolean;
  amount_keur: number;
  inflation_pct: number | null;
  overlap_note: string | null;
}

export interface StandardAdditionsPayload {
  ok: true;
  sheet: "capex" | "opex";
  plan: { version: string; technology: string; sheet: "capex" | "opex"; supported: boolean; rows: StandardPlanRow[]; counts: Record<StandardRowStatus, number>; notes: string[] };
  can_apply: boolean;
  /** OPEX groups whose saved group base amount (non-zero, used by the Run) is ADDED to the group's lines: a cost entered in both counts twice. */
  /** True when the group base amounts could not be read: the double-count check is then unknown, not "clear". */
  group_bases_unavailable?: boolean;
  group_bases?: Array<{ group: string; field_id: string; value: string }>;
  refusal: string | null;
  apply: { url: string; method: "form"; csrf_token: string; content_hash: string; workbook_version: string };
  disclosure: string;
}

export interface StandardAdditionsFailure { ok: false; code: string; message?: string }

export type AddStandardResult =
  | { kind: "ok"; changed: boolean; created: ReadonlyArray<{ code: string; sub_line_id: string; label: string; parent_group: string }>; alreadyPresent: string[] }
  | { kind: "refused"; code: string; message: string; status: number }
  | { kind: "unknown"; message: string };

const UNKNOWN_ADD = "The outcome is UNKNOWN: the connection failed or the answer could not be read. Nothing is retried automatically. Reload the lines to see whether the standard lines were added before trying again (a repeat never duplicates a line).";

export async function fetchStandardAdditions(project: string, sheet: "capex" | "opex"): Promise<StandardAdditionsPayload | StandardAdditionsFailure> {
  let response: Response;
  try {
    response = await fetch(`/v2/model-react/costlines/standard-additions?sheet=${sheet}&project=${encodeURIComponent(project)}`, { credentials: "same-origin", headers: { Accept: "application/json" } });
  } catch {
    return { ok: false, code: "SERVER_UNREACHABLE", message: "The FINCO Model server is unreachable." };
  }
  let body: unknown = null;
  try { body = await response.json(); } catch { /* handled below */ }
  const parsed = body as { ok?: boolean; code?: string; message?: string } | null;
  if (!response.ok || !parsed || parsed.ok !== true) return { ok: false, code: parsed?.code || `HTTP_${response.status}`, message: parsed?.message };
  return body as StandardAdditionsPayload;
}

/** POST the explicit confirmation. A transport failure or an unreadable answer is UNKNOWN and is never retried here. */
export async function addStandardLines(args: { project: string; sheet: "capex" | "opex"; codes: string[]; apply: StandardAdditionsPayload["apply"] }): Promise<AddStandardResult> {
  const body = new URLSearchParams();
  body.set("project", args.project);
  body.set("sheet", args.sheet);
  body.set("confirm", "1");
  body.set("csrf_token", args.apply.csrf_token);
  body.set("content_hash", args.apply.content_hash);
  body.set("workbook_version", args.apply.workbook_version);
  for (const code of args.codes) body.append("codes", code);
  let response: Response;
  try {
    response = await fetch(args.apply.url, { method: "POST", credentials: "same-origin", redirect: "manual", headers: { "Content-Type": "application/x-www-form-urlencoded", Accept: "application/json" }, body: body.toString() });
  } catch {
    return { kind: "unknown", message: UNKNOWN_ADD };
  }
  if (response.type === "opaqueredirect" || !(response.headers.get("content-type") || "").toLowerCase().includes("application/json")) return { kind: "unknown", message: UNKNOWN_ADD };
  let payload: Record<string, unknown> | null = null;
  try { payload = (await response.json()) as Record<string, unknown>; } catch { payload = null; }
  if (!payload) return { kind: "unknown", message: UNKNOWN_ADD };
  if (response.ok && payload.ok === true) {
    return { kind: "ok", changed: payload.changed === true, created: (Array.isArray(payload.created) ? payload.created : []) as never, alreadyPresent: Array.isArray(payload.already_present) ? (payload.already_present as string[]) : [] };
  }
  return { kind: "refused", status: response.status, code: String(payload.code ?? `HTTP_${response.status}`), message: String(payload.message ?? `The server refused this request (HTTP ${response.status}). Nothing was changed.`) };
}

/** Rows grouped by parent group, in the server's order; only the addable rows are selectable. */
export function groupAddable(rows: ReadonlyArray<StandardPlanRow>): Array<{ group: string; rows: StandardPlanRow[] }> {
  const out: Array<{ group: string; rows: StandardPlanRow[] }> = [];
  for (const row of rows) {
    if (!row.addable) continue;
    const last = out[out.length - 1];
    if (last && last.group === row.parent_group) last.rows.push(row);
    else out.push({ group: row.parent_group, rows: [row] });
  }
  return out;
}

/** After an `ok` answer the fresh saved projection must contain every created line (by its server-issued id); otherwise the outcome is not proven. */
export function allCreatedPresent(created: ReadonlyArray<{ sub_line_id: string }>, savedLines: ReadonlyArray<{ sub_line_id: string }>): boolean {
  const have = new Set(savedLines.map((l) => l.sub_line_id));
  return created.every((c) => have.has(c.sub_line_id));
}

export function selectedAddable(rows: ReadonlyArray<StandardPlanRow>, selected: ReadonlySet<string>): string[] {
  return rows.filter((r) => r.addable && selected.has(r.code)).map((r) => r.code);
}
