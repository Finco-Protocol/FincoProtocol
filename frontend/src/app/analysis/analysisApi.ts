// Same-origin fetch adapters for Analysis > Sensitivity / Goal Seek.  The read-only calls carry `X-Finco-React-Request: 1`
// (a custom header a cross-site page cannot send without a CORS preflight).  The single write — Goal Seek Apply — is a JSON POST
// with a signed, project-bound token.  Nothing here retries a write or a first request: a busy or
// ambiguous outcome is shown and the user decides. Only an analysis that has begun waits for its turn (`inPieces`).
import type {
  AdapterFailure, AgreedLoanChoices, AgreedLoanResult, GoalSeekApplied, GoalSeekApplyBinding, GoalSeekCatalog, GoalSeekPreview, GoalSeekTargets, MatrixResult, SensitivityCatalog, StripResult, TornadoResult,
} from "./types";

const BASE = "/v2/model-react/analysis";
const HEADERS = { Accept: "application/json", "X-Finco-React-Request": "1" };

async function read<T extends { ok: true }>(url: string, signal?: AbortSignal, body?: unknown): Promise<T | AdapterFailure> {
  let response: Response;
  try {
    response = await fetch(url, { credentials: "same-origin", headers: HEADERS, signal,
      ...(body === undefined ? {} : { method: "POST", headers: { ...HEADERS, "Content-Type": "application/json" }, body: JSON.stringify(body) }) });
  } catch (error) {
    if ((error as { name?: string })?.name === "AbortError") return { ok: false, code: "CANCELLED", message: "Cancelled. Nothing was changed.", status: 0 };
    return { ok: false, code: "SERVER_UNREACHABLE", message: "The FINCO Model server is unreachable. Nothing was changed.", status: 0 };
  }
  const answer = await response.json().catch(() => null) as (T | { ok?: false; code?: string; message?: string }) | null;
  if (response.ok && answer && (answer as { ok?: boolean }).ok === true) return answer as T;
  const failed = (answer ?? {}) as { code?: string; message?: string };
  return {
    ok: false, status: response.status, code: failed.code || `HTTP_${response.status}`,
    message: failed.message || (response.status === 401 ? "Your session is not authorized. Sign in again." : undefined),
  };
}

/** `total` is null while nobody can know how many cases a search needs. */
export type Progress = (done: number, total: number | null) => void;
type Partial = { ok: true; kind: "partial"; done: number; total: number | null; piece: string };
/** "4 of 15 cases done" for the status line; empty until the first part has come back. */
export const doneText = (p: { done: number; total: number | null } | null) => !p ? "" : p.total === null ? `${p.done} prices tried` : `${p.done} of ${p.total} cases done`;
const BUSY_TRIES = 10, BUSY_WAIT_MS = 3000;

const pause = (ms: number, signal?: AbortSignal) => new Promise<void>((resolve) => {
  const timer = window.setTimeout(resolve, ms);
  signal?.addEventListener("abort", () => { window.clearTimeout(timer); resolve(); }, { once: true });
});

/** A long analysis in several short requests, because the web server ends a request after a minute. The finished cases travel back signed and
 *  unread; the last answer is the one a single request would have given. Another calculation may take its turn in between: then this one waits. */
async function inPieces<T extends { ok: true }>(url: string, signal?: AbortSignal, progress?: Progress): Promise<T | AdapterFailure> {
  const known: string[] = [];
  let answer = await read<T | Partial>(`${url}&pieces=1`, signal);
  for (let busy = 0; ;) {
    if (answer.ok && (answer as Partial).kind === "partial") {
      const part = answer as Partial;
      known.push(part.piece); busy = 0;
      progress?.(part.done, part.total);
    } else if (!answer.ok && answer.code === "MODEL_BUSY" && known.length && busy < BUSY_TRIES) {
      busy += 1;
      await pause(BUSY_WAIT_MS, signal);
    } else return answer as T | AdapterFailure;
    answer = await read<T | Partial>(url, signal, { known });
  }
}

const q = (params: Record<string, string>) => new URLSearchParams(Object.entries(params).filter(([, v]) => v !== "")).toString();

export const fetchSensitivityCatalog = (project: string) =>
  read<SensitivityCatalog>(`${BASE}/sensitivity/catalog?${q({ project })}`);

export const runStrip = (a: { project: string; driver: string; levels: string; scenarioId: string }, signal?: AbortSignal, progress?: Progress) =>
  inPieces<StripResult>(`${BASE}/sensitivity/strip?${q({ project: a.project, driver: a.driver, levels: a.levels, scenario_id: a.scenarioId })}`, signal, progress);

const agreedLoanQuery = (a: { project: string; run: string; driver: string; levels: string }) => q({ ...a });

export const fetchAgreedLoanChoices = (project: string) => read<AgreedLoanChoices>(`${BASE}/agreed-loan/runs?${q({ project })}`);

export const runAgreedLoan = (a: { project: string; run: string; driver: string; levels: string }, signal?: AbortSignal) =>
  read<AgreedLoanResult>(`${BASE}/agreed-loan?${agreedLoanQuery(a)}`, signal);

/** The same request as an Excel file. The server calculates it again and its digest must be the one on the screen. */
export async function downloadAgreedLoan(a: { project: string; run: string; driver: string; levels: string }, digest: string): Promise<string | null> {
  const response = await fetch(`${BASE}/agreed-loan/export?${agreedLoanQuery(a)}`, { credentials: "same-origin", headers: HEADERS }).catch(() => null);
  if (!response) return "The FINCO Model server is unreachable. No file was made.";
  if (!response.ok) return ((await response.json().catch(() => null)) as { message?: string } | null)?.message ?? "The file could not be made.";
  if (response.headers.get("x-finco-result-digest") !== digest) return "The result has changed since it was shown. Calculate again, then download.";
  const url = URL.createObjectURL(await response.blob());
  const link = document.createElement("a");
  link.href = url;
  link.download = /filename="([^"]+)"/.exec(response.headers.get("content-disposition") ?? "")?.[1] ?? "agreed-loan.xlsx";
  document.body.appendChild(link);
  link.click();
  link.remove();
  window.setTimeout(() => URL.revokeObjectURL(url), 1000);
  return null;
}

export const runTornado = (project: string, signal?: AbortSignal, progress?: Progress) =>
  inPieces<TornadoResult>(`${BASE}/sensitivity/tornado?${q({ project })}`, signal, progress);

export const runMatrix = (
  a: { project: string; driverA: string; driverB: string; metric: string; grid: string; levelsA: string; levelsB: string; threshold: string; scenarioId: string },
  signal?: AbortSignal, progress?: Progress,
) => inPieces<MatrixResult>(`${BASE}/sensitivity/matrix?${q({
  project: a.project, driver_a: a.driverA, driver_b: a.driverB, metric: a.metric, grid: a.grid,
  levels_a: a.levelsA, levels_b: a.levelsB, threshold: a.threshold, scenario_id: a.scenarioId })}`, signal, progress);

export const fetchGoalSeekCatalog = (project: string) => read<GoalSeekCatalog>(`${BASE}/goal-seek/catalog?${q({ project })}`);

export const fetchGoalSeekTargets = (project: string) => read<GoalSeekTargets>(`${BASE}/goal-seek/targets?${q({ project })}`);

/** The target is sent in the unit the server declared for the metric (`percent` | `multiple` | `keur`); the server refuses a mismatch. */
export const solveGoalSeek = (a: { project: string; metric: string; target: string; unit: string }, signal?: AbortSignal, progress?: Progress) =>
  inPieces<GoalSeekPreview>(`${BASE}/goal-seek/solve-typed?${q({ project: a.project, target_metric: a.metric, target_value: a.target, target_unit: a.unit })}`, signal, progress);

export type ApplyOutcome =
  | { kind: "applied"; applied: GoalSeekApplied }
  /** Definitive refusal: the Working Copy was not changed. */
  | { kind: "refused"; code: string; message: string }
  /** Ambiguous: the writer may have committed.  Never retried; the workspace must be reloaded. */
  | { kind: "unknown"; message: string };

export async function applyGoalSeek(project: string, binding: GoalSeekApplyBinding): Promise<ApplyOutcome> {
  const unknown: ApplyOutcome = {
    kind: "unknown",
    message: "Result unknown — the tariff may have been applied. Reload the workspace to check before solving again.",
  };
  let response: Response;
  try {
    response = await fetch(`${BASE}/goal-seek/apply`, {
      method: "POST", credentials: "same-origin", headers: { "Content-Type": "application/json", Accept: "application/json" },
      body: JSON.stringify({ project, field_id: binding.field_id, value: binding.value, content_hash: binding.content_hash,
                             workbook_version: binding.workbook_version, csrf_token: binding.csrf_token }),
    });
  } catch {
    return unknown;
  }
  const body = await response.json().catch(() => null) as (GoalSeekApplied | { ok?: false; code?: string; message?: string }) | null;
  if (response.ok && body && (body as GoalSeekApplied).ok === true) return { kind: "applied", applied: body as GoalSeekApplied };
  if (response.status >= 500 || !body) return unknown;
  const failed = body as { code?: string; message?: string };
  if (response.status === 403) return { kind: "refused", code: failed.code || "CSRF_INVALID", message: "The security token expired. Solve again; nothing was changed." };
  if (response.status === 401) return { kind: "refused", code: "AUTH_REQUIRED", message: "Your session is not authorized. Sign in again; nothing was changed." };
  return { kind: "refused", code: failed.code || `HTTP_${response.status}`, message: failed.message || "The server refused the request. Nothing was changed." };
}
