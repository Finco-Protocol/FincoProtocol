// N-06: unsaved changes, calculated once and shown beside the last Run. Nothing is stored: the server takes the changes back after reading
// them, and this page keeps the answer only while the box is open. The box is modal, so no value can change under an answer that is shown;
// closing it, or a newer saved version, throws the answer away. Closing it while the model works stops the calculation.
import { useEffect, useRef, useState } from "react";
import { FrameDialog } from "./FrameDialog";
import { PlainText } from "./PlainText";
import type { JointResult } from "./oneSave";

export interface TrialOffer { url: string; csrf_token: string }
export interface TrialRow { key: string; label: string; unit: string; last: string; trial: string; difference: string }
export interface TrialAnswer { ok: true; scenario: string; last_run: { ran_at: string; scenario: string } | null; rows: TrialRow[] }
export type TrialOutcome = { kind: "shown"; answer: TrialAnswer } | { kind: "refused"; message: string; pages?: Array<{ page: string; message: string }> } | { kind: "stopped" };

/** What every editor is told after a trial: its own route was not called and its values stay as they are. */
export const TRIED: JointResult = { kind: "refused", message: "", kept: "Tried, not saved. These values are kept." };
const LOST = "The server did not answer. Nothing was changed. Try again.";

export async function askTrial(offer: TrialOffer, request: object, signal: AbortSignal, fetchImpl: typeof fetch = fetch): Promise<TrialOutcome> {
  try {
    const response = await fetchImpl(offer.url, { method: "POST", credentials: "same-origin", cache: "no-store", signal,
      headers: { "Content-Type": "application/json", Accept: "application/json" }, body: JSON.stringify({ ...request, csrf_token: offer.csrf_token }) });
    const body = await response.json() as Partial<TrialAnswer> & { message?: string; reload?: boolean; problems?: Array<{ page: string; message: string }> };
    if (response.ok && body.ok === true && Array.isArray(body.rows)) return { kind: "shown", answer: body as TrialAnswer };
    if (body.reload) return { kind: "refused", message: "The project was changed elsewhere. Reload it, look at your changes, then try again." };
    return { kind: "refused", message: body.message || LOST, pages: body.problems };
  } catch { return signal.aborted ? { kind: "stopped" } : { kind: "refused", message: LOST }; }
}

interface Props { version: string; outdated: boolean; start: (signal: AbortSignal) => Promise<TrialOutcome>; onClose: () => void }

export function TrialDialog({ version, outdated, start, onClose }: Props) {
  const [outcome, setOutcome] = useState<TrialOutcome | null>(null);
  const stop = useRef(new AbortController());
  const begun = useRef(false);
  const madeFrom = useRef(version);
  useEffect(() => {
    if (!begun.current) { begun.current = true; void start(stop.current.signal).then(setOutcome); }
  }, [start]);
  const close = () => { stop.current.abort(); onClose(); };
  useEffect(() => { if (version !== madeFrom.current) { stop.current.abort(); onClose(); } }, [version, onClose]);
  const shown = outcome?.kind === "shown" ? outcome.answer : null;
  const empty = (r: TrialRow) => r.last === "—" && r.trial === "—";
  const without = shown?.rows.filter(empty).map((r) => r.label) ?? [];
  return (
    <FrameDialog title="Try without saving" onCancel={close} data-trial={outcome?.kind ?? "running"}>
      {!outcome && <p role="status">Calculating your unsaved changes. Nothing is saved.</p>}
      {outcome?.kind === "refused" && <div role="alert"><p><strong>Not calculated.</strong> <PlainText message={outcome.message} /></p>
        {outcome.pages && outcome.pages.length > 1 && <ul>{outcome.pages.map((p, i) => <li key={i}>{p.page && <strong>{p.page}: </strong>}<PlainText message={p.message} /></li>)}</ul>}
        <p>Your changes are kept.</p></div>}
      {shown && <>
        <p role="status">Your changes are not saved and this is not a Run. Scenario: {shown.scenario}.{" "}
          {!shown.last_run ? "This project has no Run yet, so there is nothing to compare with."
            : `Last Run: ${shown.last_run.scenario}, ${shown.last_run.ran_at.slice(0, 16).replace("T", " ")} UTC.`}
          {shown.last_run && outdated && " Values saved after the last Run are also part of the difference."}</p>
        <div className="wsf-trial-scroll" tabIndex={0} role="region" aria-label="Last Run and trial"><table className="wsf-table wsf-trial">
          <thead><tr><th scope="col">Result</th><th scope="col">Last Run</th><th scope="col">Trial</th><th scope="col">Difference</th></tr></thead>
          <tbody>{shown.rows.filter((r) => !empty(r)).map((r) => <tr key={r.key} data-trial-row={r.key}><th scope="row">{r.label}</th><td>{r.last}</td><td>{r.trial}</td><td>{r.difference}</td></tr>)}</tbody>
        </table></div>
        {without.length > 0 && <p data-trial-without="true">Not available here: {without.join(", ")}.</p>}</>}
      <div className="wsf-dialog-foot"><button type="button" className="fm-btn" data-trial-close="true" onClick={close}>{outcome ? "Close" : "Stop"}</button></div>
    </FrameDialog>);
}
