// WS-2 / M-008 — the single Save All HTTP call and honest classification of its outcome.
//
// One POST, one response.  The server is idempotent by `request_id`, so an UNKNOWN outcome (lost response) is
// reconciled by re-sending the IDENTICAL request: a committed request returns its stored outcome, an uncommitted one
// is applied exactly once.  Nothing here saves a section on its own or runs the model.

import type { ServerProblem } from "../frame/oneSave";
import type { SaveAllOutcome, SaveAllRequest } from "./saveAll";

type Json = Record<string, unknown>;

/** `content_hash` and `scenario_id` are what the request stored; `current` is the project now. An older server sends no `current`. */
function stored(body: Json): SaveAllOutcome {
  const now = body.current as { content_hash?: unknown; scenario_id?: unknown } | undefined;
  const changedSince = Boolean(now) && (now?.content_hash !== body.content_hash || (now?.scenario_id ?? null) !== (body.scenario_id ?? null));
  return { kind: "saved", contentHash: String(body.content_hash ?? ""), runState: String(body.run_state ?? ""), savedIds: [], ...(changedSince ? { changedSince } : {}) };
}

/** What became of `request`, from the server's own record of it. Never sends the changes again as a save. */
export async function askOutcome(url: string, request: SaveAllRequest, fetchImpl: typeof fetch = fetch): Promise<SaveAllOutcome | { kind: "not_stored"; contentHash: string }> {
  const unknown: SaveAllOutcome = { kind: "unknown", message: "The server could not say what became of the save. Check again." };
  try {
    const response = await fetchImpl(url, { method: "POST", credentials: "same-origin", cache: "no-store",
      headers: { "Content-Type": "application/json", Accept: "application/json" }, body: JSON.stringify(request) });
    const body = (await response.json()) as Json | null;
    if (!response.ok || body?.ok !== true) return unknown;
    if (body.state === "STORED" && typeof body.content_hash === "string") return stored(body);
    const now = body.current as { content_hash?: unknown } | undefined;
    return body.state === "NOT_STORED" ? { kind: "not_stored", contentHash: String(now?.content_hash ?? "") } : unknown;
  } catch { return unknown; }
}

/** `repeated`: an earlier answer to this very request was lost. A refusal then proves something about that attempt only when the server says that
 *  it looked for this request (`not_stored`). A refusal at the door (sign-in, token, project not found, too many requests) does not. */
export async function postSaveAll(url: string, request: SaveAllRequest, fetchImpl: typeof fetch = fetch, repeated = false): Promise<SaveAllOutcome> {
  let response: Response;
  try {
    response = await fetchImpl(url, {
      method: "POST", credentials: "same-origin", cache: "no-store",
      headers: { "Content-Type": "application/json", Accept: "application/json" },
      body: JSON.stringify(request),
    });
  } catch {
    return { kind: "unknown", message: "The connection failed before the server answered. Use “Check and retry”: the same request is safe to repeat and is applied at most once." };
  }
  let body: Json | null = null;
  try { body = (await response.json()) as Json; } catch { body = null; }
  if (response.ok && body && body.ok === true) {
    return stored(body);
  }
  // A fault can come after the changes were stored, whatever its text says. Only a refusal (4xx) proves that nothing was.
  if (response.status >= 500) return { kind: "unknown", message: "The server had a fault and did not confirm the save. Use “Check and retry”: the same request is safe to repeat." };
  if (repeated && body?.not_stored !== true) {
    return { kind: "unknown", message: response.status === 401 || response.status === 403
      ? "The server cannot confirm the earlier save because you are signed out or have no access. Sign in again in another tab, then check once more."
      : response.status === 429 ? "The server is busy and could not confirm the earlier save. Wait a moment, then check again."
        : "The server refused before it looked for the earlier save, so it may have been stored. Check again." };
  }
  if (!body) {
    // An unreadable answer (proxy page, redirect to login) is not proof of either outcome.
    return response.status === 401 || response.status === 403
      ? { kind: "rejected", code: "AUTH", message: "Your session has expired or the request was refused. Nothing was saved.", conflicts: {} }
      : { kind: "unknown", message: "The server answer could not be read. Use “Check and retry”: the same request is safe to repeat." };
  }
  const code = String(body.code ?? "SAVE_ALL_REJECTED");
  const message = String(body.message ?? "Save All was refused. Nothing was saved.");
  const problems = Array.isArray(body.problems) ? body.problems as ServerProblem[] : [];
  if (response.status === 409 && body.reload === true) return { kind: "stale", message, problems };
  const conflicts: Record<string, { message: string }> = {};
  const lines = Array.isArray(body.lines) ? (body.lines as Json[]) : [];
  for (const line of lines) {
    if (line && line.ok === false && typeof line.sub_line_id === "string" && typeof line.kind === "string") {
      conflicts[`${line.kind}:${line.sub_line_id}#amount`] = { message: String(line.message ?? "This line was rejected.") };
    }
  }
  return { kind: "rejected", code, message, conflicts, problems };
}
