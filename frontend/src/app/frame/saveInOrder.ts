// B1a: "Save" as an ordered list of the existing server writers (pure, no network).
//
// The combined save goes first, then every separate writer in a fixed order. After each one the next writer waits until it holds
// the new saved version. The first refusal or missing answer stops the list: nothing after it is sent, and the report says what
// was saved and what was not. Nothing here runs the model.

export type StepResult =
  | { kind: "saved"; hash?: string }
  | { kind: "refused"; message: string }
  /** No usable answer: the server may or may not have stored it. */
  | { kind: "unknown"; message: string };

export interface SaveStep {
  key: string;
  /** Page names this step writes ("Costs", "Tax"). */
  labels: string[];
  /** Resolves once the writer holds `hash` (the version the previous step produced); a string is the reason it cannot. */
  ready: (hash: string | null) => Promise<string | null>;
  save: () => Promise<StepResult>;
}

export type SaveReport =
  | { kind: "saved"; hash: string | null; saved: string[] }
  | { kind: "refused" | "unknown"; stoppedAt: string; hash: string | null; saved: string[]; notSaved: string[]; message: string;
    /** B2: every part the server or an editor refused, with its page. */
    problems?: Array<{ page: string; message: string }> };

const unique = (labels: string[]) => Array.from(new Set(labels));

export async function saveInOrder(steps: readonly SaveStep[], onSaved: (hash: string | null) => void = () => undefined,
  /** B2: what the joint Save has just stored; the first step waits for that version too. */
  start: { hash: string | null; saved: string[] } | null = null): Promise<SaveReport> {
  let hash: string | null = start?.hash ?? null;
  const saved: string[] = [...start?.saved ?? []];
  for (let i = 0; i < steps.length; i += 1) {
    const step = steps[i];
    const stop = (kind: "refused" | "unknown", message: string): SaveReport => ({
      kind, stoppedAt: step.key, hash, saved: unique(saved), notSaved: unique(steps.slice(i).flatMap((s) => s.labels)), message,
    });
    if (i > 0 || start) {
      const blocked = await step.ready(hash);
      if (blocked !== null) return stop("refused", blocked);
    }
    let result: StepResult;
    try { result = await step.save(); } catch { result = { kind: "unknown", message: "The server did not answer." }; }
    if (result.kind !== "saved") return stop(result.kind, result.message);
    hash = result.hash ?? null;
    saved.push(...step.labels);
    onSaved(hash);
  }
  return { kind: "saved", hash, saved: unique(saved) };
}

/** The sentence for a report. The reason and the link are shown beside it. */
export function reportText(report: SaveReport): string {
  if (report.kind === "saved") return "Saved. Results are out of date.";
  const partly = report.saved.length > 0;
  const lists = `Saved: ${report.saved.join(", ")}. ${report.kind === "unknown" ? "Not confirmed" : "Not saved"}: ${report.notSaved.join(", ")}.`;
  if (report.kind === "unknown") return partly ? `Partly saved. ${lists} We could not confirm the save.` : "We could not confirm the save.";
  return partly ? `Partly saved. ${lists}` : "Not saved.";
}

/** One status sentence for the header. */
export function statusSentence(s: { saving: boolean; running: boolean; count: number; freshness: string }): string {
  if (s.saving) return "Saving…";
  if (s.running) return "Running…";
  if (s.count > 0) return `${s.count} change${s.count === 1 ? "" : "s"} not saved`;
  if (s.freshness === "CURRENT") return "Saved. Results are up to date";
  if (s.freshness === "STALE") return "Saved. Results are out of date";
  return "Saved. Not run yet";
}
