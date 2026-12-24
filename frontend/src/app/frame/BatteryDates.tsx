// New operating dates and the battery plan. The dates are typed on the Project page and are not saved yet; the server says which hours of
// the saved plan they keep, add and drop. The plan moves only when the user accepts that, and both leave in the same Save.
import { useEffect, useState } from "react";
import { useOptionalChanges } from "../editing/ChangesProvider";
import { dayText, lastDay, type DatesPreview, type PlanWindow, type Span } from "./batteryNewDates";

const FIELDS = ["cod_date", "construction_months", "horizon_years"] as const;
const count = (n: number) => n.toLocaleString("en-GB");
const spans = (list: readonly Span[]) => list.map((s) => `${dayText(s.start)} to ${lastDay(s.end)}, ${count(s.hours)} hours`).join("; ");
type Read = { for: string; preview: DatesPreview } | { for: string; problem: string } | null;

/** The dates that are typed and not saved, as one text; "" when there are none. */
export function useTypedDates(): string {
  const store = useOptionalChanges();
  const typed = FIELDS.flatMap((key) => { const edit = store?.get("inputs", `project_setup.technical.${key}`); return edit ? [[key, edit.value] as const] : []; });
  const exact = store?.get("inputs", "project_setup.calendar.dates");
  return new URLSearchParams([...typed.map(([k, v]) => [k, v]), ...(exact ? [["calendar", exact.value]] : [])]).toString();
}

export function BatteryDates({ project, contractKey, typed, window: accepted, batteryLife, disabled, onProject, onAccept, onOpen }: {
  project: string; contractKey: string; typed: string; window: PlanWindow | null; batteryLife: number; disabled: boolean; onProject: boolean;
  onAccept: (window: PlanWindow | null) => void;
  /** True while the plan does not follow the typed dates, so a Save would be refused. */
  onOpen: (open: boolean) => void;
}) {
  const [read, setRead] = useState<Read>(null);
  const [again, setAgain] = useState(0);
  // What an answer belongs to: this project, its saved plan and the typed dates. An answer for anything else is never shown or accepted.
  const asked = JSON.stringify([project, contractKey, typed]);
  useEffect(() => {
    if (!typed) { setRead(null); return undefined; }
    const controller = new AbortController();
    const wait = setTimeout(() => void (async () => {
      try {
        const response = await fetch(`/v2/model-react/bess/plan-dates?project=${encodeURIComponent(project)}&${typed}`, { credentials: "same-origin", headers: { Accept: "application/json" }, signal: controller.signal });
        const body = await response.json() as ({ ok: true; contract_sha256: string | null } & DatesPreview) | { ok: false; message?: string };
        if (controller.signal.aborted) return;
        if (body.ok && (body.contract_sha256 ?? "none") !== contractKey) { setRead({ for: asked, problem: "The saved battery plan was changed elsewhere. Reload the page to compare the dates with it." }); return; }
        setRead(body.ok ? { for: asked, preview: body } : { for: asked, problem: body.message || "The new dates could not be compared with the battery plan." });
      } catch { if (!controller.signal.aborted) setRead({ for: asked, problem: "The new dates could not be compared with the battery plan." }); }
    })(), 250);
    return () => { clearTimeout(wait); controller.abort(); };
  }, [project, typed, contractKey, asked, again]);

  const current = read?.for === asked ? read : null;
  const preview = current && "preview" in current ? current.preview : null;
  const made = `${typed}|${contractKey}`, done = accepted !== null && accepted.made === made;
  const open = typed !== "" && !done && (preview === null || preview.changed);
  useEffect(() => { onOpen(open); }, [open, onOpen]);
  // The proposal was accepted for other dates: those are gone, so is the plan for them.
  useEffect(() => { if (accepted && accepted.made !== made) onAccept(null); }, [accepted, made, onAccept]);

  if (!typed) return null;
  if (onProject) return open ? <p className="wsf-note" role="status" data-battery-dates-note="true">The battery plan has to follow the new dates. <a href="#inputs/technical">Check it on the Battery page</a> before you save.</p> : null;
  if (!current) return <p role="status">Comparing the new dates with the battery plan…</p>;
  if (!preview) return <div className="wsf-alert" role="alert" data-battery-dates="problem"><p>{"problem" in current ? current.problem : ""}</p>
    <button type="button" className="fm-btn" onClick={() => setAgain((n) => n + 1)}>Try again</button></div>;
  if (!preview.changed) return null;
  const daily = preview.mode === "daily", { hours } = preview;
  return <section className="wsf-panel" data-battery-dates={done ? "accepted" : "open"} aria-label="New dates and the battery plan">
    <h2>{done ? "The plan follows the new dates" : "The dates of the project changed"}</h2>
    <div className="wsf-scroll" tabIndex={0} role="region" aria-label="Battery plan before and after"><table className="wsf-table"><thead><tr><th scope="col">Battery plan</th><th scope="col">First day</th><th scope="col">Last day with hours</th><th scope="col" data-kind="number">Hours</th></tr></thead><tbody>
      <tr data-dates-row="present"><th scope="row">Saved</th><td>{dayText(preview.present.start)}</td><td>{lastDay(preview.present.end)}</td><td data-kind="number">{count(hours.present)}</td></tr>
      <tr data-dates-row="required"><th scope="row">For the new dates</th><td>{dayText(preview.required.start)}</td><td>{lastDay(preview.required.end)}</td><td data-kind="number">{count(hours.required)}</td></tr></tbody></table></div>
    <ul>
      <li data-dates-kept={hours.kept}>{count(hours.kept)} hours stay as they are.</li>
      {preview.added.length > 0 && <li data-dates-added="true">{daily ? "Your 24 hours and prices repeat on the new days" : "Hours without a price"}: {spans(preview.added)}.</li>}
      {preview.removed.length > 0 && <li data-dates-removed="true">No longer part of the plan: {spans(preview.removed)}.</li>}
    </ul>
    <details><summary>Hours in each period</summary><div className="wsf-scroll" tabIndex={0} role="region" aria-label="Hours in each period"><table className="wsf-table" data-dates-periods="true"><thead><tr><th scope="col">From</th><th scope="col">To</th><th scope="col" data-kind="number">Hours</th><th scope="col" data-kind="number">Of these in the saved plan</th></tr></thead>
      <tbody>{preview.periods.map((p) => <tr key={p.start}><th scope="row">{dayText(p.start)}</th><td>{lastDay(p.end)}</td><td data-kind="number">{count(p.hours)}</td><td data-kind="number">{count(p.kept)}</td></tr>)}</tbody></table></div></details>
    {batteryLife > 0 && batteryLife < preview.years && <p className="wsf-note" data-dates-life="true">The battery lasts {batteryLife} years and the project {preview.years}. FINCO does not change the life of the battery. Change it under Limits and fees, or the run is refused.</p>}
    {preview.own_plans.length > 0 && !preview.blocked && <p className="wsf-note" data-dates-own-plans="true">{preview.own_plans.length > 1 ? "Scenarios" : "Scenario"} with a battery plan of {preview.own_plans.length > 1 ? "their" : "its"} own: {preview.own_plans.join(", ")}. FINCO does not change {preview.own_plans.length > 1 ? "those plans" : "that plan"}. It has to get the new dates before that scenario can run.</p>}
    {preview.blocked ? <p className="wsf-alert" role="alert" data-dates-blocked="true">{preview.blocked}</p>
      : done ? <p className="wsf-actions"><span role="status">Save stores the dates and the plan together. It does not run the model.</span> <button type="button" className="fm-btn" disabled={disabled} data-dates-undo="true" onClick={() => onAccept(null)}>Take back</button></p>
        : <p className="wsf-actions"><button type="button" className="fm-btn fm-btn-primary" disabled={disabled} data-dates-accept="true" onClick={() => onAccept({ ...preview.required, ...(preview.settlement_policy ? { settlement_policy: preview.settlement_policy } : {}), made })}>Use the same 24 hours for the new dates</button>{" "}
          <span>To keep the present dates, undo them on the <a href="#inputs/project">Project page</a>.</span></p>}
  </section>;
}
