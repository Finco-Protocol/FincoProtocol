// B2: the one Save. Every open editor still checks its own values, sends its own document and reads it back; during a joint Save the
// documents are collected here and travel in ONE request, which the server stores completely or not at all. Each editor then gets the
// answer for its own part in the shape its own route gives. No React and no network here; without a joint Save nothing changes.
import { startOwnSave, type CheckResult, type SeparateWriter } from "./writers";
import type { StepResult } from "./saveInOrder";

/** One document of the request: a workspace document, or one of the three documents that have their own field there. */
export type JointFields =
  | { workspace_document: { key: string; value: string; base_token?: string } }
  | { profile_json: string; profile_base_token: string }
  | { opex_annual_exceptions_json: string; opex_annual_exceptions_base_token: string }
  | { contracts_json: string; contracts_base_token?: string };

export interface JointRequest {
  workspace_documents?: Array<{ key: string; value: string; base_token?: string }>;
  profile_json?: string; profile_base_token?: string;
  opex_annual_exceptions_json?: string; opex_annual_exceptions_base_token?: string;
  contracts_json?: string; contracts_base_token?: string;
}

/** One refused part, as the server names it. `page` is a page name, or empty for a changed field. */
export interface ServerProblem { document: string; page: string; code: string; message: string; reload: boolean; detail?: Record<string, unknown> }
/** While the parts of one request are read back, only the version THAT request stored was made by this page; a newer one was not. */
let stored: string | null = null;
export const madeHere = (hash: string): boolean => stored === null || stored === hash;
async function only<T>(hash: string | null, task: () => Promise<T>): Promise<T> {
  const before = stored; stored = hash;
  try { return await task(); } finally { stored = before; }
}

export type JointResult = StepResult & { problems?: ServerProblem[]; reload?: boolean; /** Said to every part instead of "another part has to be corrected". */ kept?: string };

/** The name the server uses for the document of an editor; null when the editor cannot join and keeps its own Save. */
export function documentOf(writerKey: string): string | null {
  if (writerKey.startsWith("sheet-tax-interest:")) return "interest_tax";
  if (writerKey.startsWith("cost-contingency-")) return writerKey.endsWith("-capex") ? "contingency_capex" : "contingency_opex";
  return { "revenue-curves:merchant": "merchant_curve", "revenue-curves:co2": "co2_curve", "revenue-ppa": "contracts", "opex-years": "opex_annual_exceptions", "capex-profile": "profile",
    "field-project_setup.identity.project_name": "project_name", "field-project_setup.technical.capacity_mw": "capacity",
    "bess-contract": "bess_contract", "bess-costs": "bess_costs", "scenario-grid": "scenarios", "sheet-debt-investors": "investors" }[writerKey] ?? null;
}

/** Can this editor join? `offered`: the documents the server lists for the project; an older server lists none. The payment plan by month
 *  has a release switch of its own on the server, which its editor reads with the plan (`joins`). */
export const canJoin = ({ key, joins }: Pick<SeparateWriter, "key" | "joins">, offered: readonly string[]): boolean => {
  const name = documentOf(key);
  if (name === "profile") return offered.length > 0 && joins === true;
  return offered.length > 0 && name !== null && (offered.includes(name) || name === "contracts" || name === "opex_annual_exceptions");
};

export interface SavePart {
  key: string;
  /** The saved project version this editor read. */
  hash: string;
  fields: JointFields;
  url: string;
  init: RequestInit;
  /** What the editor's own route answers after a save; by default `{ ok, saved, content_hash }`. */
  saved?: (hash: string) => Promise<unknown>;
  /** The editor's route puts the code in front of the message. */
  coded?: boolean;
}

const HELD = "Nothing was saved, because another part of the project has to be corrected first. These values are kept.";
const CHANGED = "The project was changed by someone else. Nothing was saved.";
const NOT_READ = "The saved values could not be read back.";
type Waiting = { part: SavePart; answer: (response: Response) => void };
let batch: { keys: Set<string>; arrived: (waiting: Waiting) => void } | null = null;

const json = (body: unknown, status: number, url: string): Response => {
  const response = new Response(JSON.stringify(body), { status, headers: { "Content-Type": "application/json" } });
  Object.defineProperty(response, "url", { value: url });       // editors that follow a redirect look at where it ended
  return response;
};
const refusal = (part: SavePart, code: string, message: string, reload: boolean, detail?: Record<string, unknown>): Response => {
  const error = detail?.acknowledge ? code : part.coded ? `${code}: ${message}` : message;
  return json({ ok: false, code, message, detail: message, error, reload, ...detail }, reload || detail?.acknowledge ? 409 : 422, part.url);
};

/** For the editor this is a lost reply: it keeps what was typed and asks for a check. */
const noAnswer = (part: SavePart): Response => json({ ok: false, code: "UNKNOWN", message: NOT_READ, error: NOT_READ }, 503, part.url);

/** The one way an editor sends its document: into the joint Save when it is part of one, otherwise to its own route as always. */
export function sendSave(part: SavePart): Promise<Response> {
  const open = batch;
  if (!open || !open.keys.has(part.key)) return fetch(part.url, part.init);
  return new Promise((answer) => open.arrived({ part, answer }));
}
export const inJointSave = (key: string): boolean => batch?.keys.has(key) ?? false;

/** Re-reading the workspace waits until every editor has read back its own part; it would otherwise replace what they compare with. */
let held: (() => void) | null = null;
let holding = 0;
export function afterJointSave(run: () => void): boolean {
  if (holding === 0) return false;
  held = run;
  return true;
}
async function holdReads<T>(task: () => Promise<T>): Promise<T> {
  holding += 1;
  try { return await task(); } finally {
    holding -= 1;
    if (holding === 0) { const run = held; held = null; run?.(); }
  }
}

export function joinFields(parts: readonly JointFields[]): JointRequest {
  const request: JointRequest = {};
  for (const part of parts) {
    if ("workspace_document" in part) (request.workspace_documents ??= []).push(part.workspace_document);
    else Object.assign(request, part);
  }
  return request;
}

export interface PageProblem { page: string; message: string }
export type TogetherResult =
  | { kind: "saved"; hash: string | null }
  /** `saved` is filled only when the server stored everything and an editor then could not read its part back. */
  | { kind: "refused" | "unknown"; hash: string | null; message: string; problems: PageProblem[]; saved: string[]; notSaved: string[];
    /** Unknown only: the parts to read again; "changes" is the request itself, which the server recognises by its id. */
    open: string[] };

type Joinable = Pick<SeparateWriter, "key" | "label" | "save">;

/**
 * One Save of `writers` and of the staged changes (`labels` names their pages). `hash` is the saved version the workspace shows;
 * `send` posts the staged changes with the collected documents.
 */
export function saveTogether(writers: readonly Joinable[], labels: readonly string[], hash: string, send: (joint: JointRequest) => Promise<JointResult>): Promise<TogetherResult> {
  return holdReads(async () => {
    const all = Array.from(new Set([...labels, ...writers.map((w) => w.label)]));
    const answered = new Set<string>();
    const waiting = new Map<string, Waiting>(), done = new Map<string, StepResult>();
    let wake: () => void = () => undefined;
    batch = { keys: new Set(writers.map((w) => w.key)), arrived: (w) => { waiting.set(w.part.key, w); wake(); } };
    const runs = new Map(writers.map((w) => [w.key, Promise.resolve().then(() => w.save()).catch((): StepResult => ({ kind: "unknown", message: "The server did not answer." }))
      .then((r) => { done.set(w.key, r); wake(); return r; })]));
    // The answers go out one after the other, last editor first: the battery costs are read back before the battery page is drawn again.
    const answer = async (reply: (w: Waiting) => Promise<Response>) => {
      for (const w of [...writers].reverse()) {
        const mine = waiting.get(w.key);
        if (mine) mine.answer(await reply(mine).catch(() => noAnswer(mine.part)));      // one part that cannot be read never holds the others
        answered.add(w.key);
        await runs.get(w.key);
      }
    };
    const refused = (message: string, problems: PageProblem[], kind: "refused" | "unknown" = "refused"): TogetherResult =>
      ({ kind, hash: null, message, problems, saved: [], notSaved: all, open: [] });
    const stillOpen = () => writers.filter((w) => done.get(w.key)?.kind !== "saved").reverse().map((w) => w.key);
    try {
      while (writers.some((w) => !waiting.has(w.key) && !done.has(w.key))) await new Promise<void>((resolve) => { wake = resolve; });
      const early = writers.filter((w) => done.has(w.key));
      const moved = writers.filter((w) => waiting.has(w.key) && waiting.get(w.key)?.part.hash !== hash);
      if (early.length || moved.length) {
        // An editor found a problem itself, or read an older project than the one on the page: nothing is sent.
        await answer(async ({ part }) => (part.hash !== hash ? refusal(part, "PROJECT_CHANGED", CHANGED, true) : refusal(part, "NOTHING_SAVED", HELD, false)));
        const problems = [...early, ...moved].map((w) => ({ page: w.label, message: messageOf(done.get(w.key)) || CHANGED }));
        const lost = early.filter((w) => done.get(w.key)?.kind === "unknown").map((w) => w.key);
        return { ...refused(problems[0].message, problems, lost.length ? "unknown" : "refused"), open: lost } as TogetherResult;
      }
      const outcome = await send(joinFields([...waiting.values()].map((w) => w.part.fields))).catch((): JointResult => ({ kind: "unknown", message: "We could not confirm the save." }));
      if (outcome.kind === "unknown") {
        await answer(async ({ part }) => json({ ok: false, code: "UNKNOWN", message: outcome.message, error: outcome.message }, 503, part.url));
        return { ...refused(outcome.message, [], "unknown"), open: ["changes", ...stillOpen()] } as TogetherResult;
      }
      if (outcome.kind === "refused") {
        const named = outcome.problems ?? [];
        await answer(async ({ part }) => {
          const mine = named.find((p) => p.document === documentOf(part.key));
          if (mine) return refusal(part, mine.code, mine.message, mine.reload, mine.detail);
          return outcome.reload ? refusal(part, "PROJECT_CHANGED", CHANGED, true) : refusal(part, "NOTHING_SAVED", outcome.kept ?? HELD, false);
        });
        const problems = named.map((p) => {
          const own = writers.find((w) => documentOf(w.key) === p.document);
          // What the editor made of the refusal says what to do next ("Yours are kept, choose which to use").
          return { page: p.page, message: p.reload && own ? messageOf(done.get(own.key)) || p.message : `${p.code}: ${p.message}` };
        });
        return refused(outcome.message, problems);
      }
      const now = outcome.hash ?? "";
      await only(now || null, () => answer(async ({ part }) => json(part.saved ? await part.saved(now) : { ok: true, saved: true, content_hash: now }, 200, part.url)));
      const open = writers.filter((w) => done.get(w.key)?.kind !== "saved");
      if (!open.length) return { kind: "saved", hash: now };
      const notSaved = Array.from(new Set(open.map((w) => w.label)));
      return { kind: "unknown", hash: now, message: messageOf(done.get(open[0].key)), problems: [], saved: all.filter((l) => !notSaved.includes(l)), notSaved, open: stillOpen() };
    } finally {
      batch = null;
      for (const [key, { part, answer: give }] of waiting) if (!answered.has(key)) give(noAnswer(part));
    }
  });
}

export const SAVED_THEN_CHANGED = "The changes were saved. After that, someone else changed some of the same values. Yours are still shown on their page.";
/** The server's own record of the request, not a comparison of values. */
const isRecord = (r: CheckResult): r is Extract<CheckResult, { hash?: string }> => (r.kind === "saved" || r.kind === "settled") && r.recorded === true;

const messageOf = (result: StepResult | undefined): string => (result && result.kind !== "saved" ? result.message : "");

/** `earlier`: what parts already answered in a check that another part did not finish; they are never asked twice.
 *  After a missing answer: the request itself comes first, then every part reads the saved state. When the server's record says that the
 *  request was stored, a part that no longer holds its values was changed after that. It is not "not saved", and its draft is kept. */
export function checkTogether(checks: ReadonlyArray<() => Promise<CheckResult>>, earlier: readonly CheckResult[] = [], onResult: (index: number, result: CheckResult) => void = () => undefined, from: string | null = null): Promise<CheckResult> {
  if (checks.length === 1 && earlier.length === 0) return checks[0]();
  return holdReads(async () => {
    const results: CheckResult[] = [...earlier];
    for (const [index, check] of checks.entries()) {
      const record = results.find(isRecord);
      startOwnSave(record ? from : null);            // the stored request was accepted only on the version it was sent from
      const result = await (record ? only(record.hash ?? null, check) : check()).finally(() => startOwnSave(null));
      onResult(index, result); results.push(result);
    }
    if (results.some(isRecord) && !results.some((r) => r.kind === "unknown")) {
      return results.some((r) => r.kind === "not_saved") ? { kind: "settled", message: SAVED_THEN_CHANGED } : results.find((r) => r.kind === "settled") ?? { kind: "saved" };
    }
    return results.find((r) => r.kind === "unknown") ?? results.find((r) => r.kind === "not_saved") ?? results.find((r) => r.kind === "settled") ?? { kind: "saved" };
  });
}
