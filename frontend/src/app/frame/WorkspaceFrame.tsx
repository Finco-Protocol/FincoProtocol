// B1a: the header of the new workspace. One count, one sentence, one Save. It holds no project value and calculates nothing:
// Save calls the existing server writers in a fixed order, Run is the existing Run control.
import { useCallback, useEffect, useLayoutEffect, useMemo, useRef, useState } from "react";
import { useChanges } from "../editing/ChangesProvider";
import { ReportPrecisionControl } from "../ReportPrecision";
import { RunFailureNotice } from "../RunFailureNotice";
import type { InputsPayload, SheetFieldsPayload, WorkspacePayload } from "../types";
import { useRunControl } from "../workflow/WorkflowBar";
import { describeDirtyKey, StatusNote, useDirtyTotal } from "../workflow/workflowShared";
import type { WorkspaceDestination } from "../workspaceNavigation";
import type { ConfirmedRun } from "../workspaceExtensions";
import { ThemeSelector } from "../../finco/_shared/ThemeSelector";
import { BatteryCheck } from "./BatteryCheck";
import { changeCount, outsideList } from "./count";
import { FrameSearch } from "./FrameSearch";
import { PlainText } from "./PlainText";
import { pageDestination, pageLabel, pageOf, pageOfEdit, pagesFor, type PageId } from "./pages";
import { reportText, saveInOrder, statusSentence, type SaveReport, type SaveStep } from "./saveInOrder";
import { canJoin, checkTogether, saveTogether } from "./oneSave";
import { isSingleField } from "../editing/SingleFieldWriter";
import { SAVE_TRIED, combinedSave, dirtyWriters, publishHeaderSave, separateWriter, type CheckResult } from "./writers";

const WAIT_MS = 15000;
/** The battery costs are an editor of the Costs page. */
const PAGE_OF_LABEL: Record<string, string> = { "Battery costs": "Costs" };
const CHANGED = "The project changed while saving. Check the values, then save again.";

async function until(ready: () => boolean, ms: number): Promise<boolean> {
  const end = Date.now() + ms;
  while (!ready()) {
    if (Date.now() > end) return false;
    await new Promise((r) => window.setTimeout(r, 40));
  }
  return true;
}

const isTextBox = (el: EventTarget | null) => el instanceof HTMLElement
  && (el.isContentEditable || el.tagName === "TEXTAREA" || (el instanceof HTMLInputElement && !["checkbox", "radio", "button"].includes(el.type)));

export interface FrameHeaderProps {
  project: string;
  projectName: string;
  technology: string;
  scenarioName: string;
  protectedReference: boolean;
  freshness: string;
  contentHash: string;
  workbookVersion: string;
  destination: WorkspaceDestination;
  /** The saved project is being read again; nothing may be sent with the older version. */
  refreshing: boolean;
  reconciliationBlocked: boolean;
  financingRunBlock?: WorkspacePayload["financing_run_block"];
  onRan: (run: ConfirmedRun) => Promise<void>;
  onReload: () => void;
  /** Something was stored outside the ordered save: read the project again, without a page reload. */
  onStored: () => void;
  /** The page may not be changed while a save is on its way or not confirmed: the reply speaks for exactly the values that were sent. */
  onLock: (locked: boolean) => void;
  onNavigate: (destination: WorkspaceDestination) => void;
  onLibrary: () => void;
  inputs: InputsPayload | null;
  projectFields: SheetFieldsPayload | null;
  /** Draws the input pages so that search can list their controls. */
  onSearch: () => void;
}

export function FrameHeader(props: FrameHeaderProps) {
  const { project, technology, protectedReference, contentHash, refreshing, destination, onNavigate } = props;
  const changes = useChanges();
  const { breakdown, getLiveState } = useDirtyTotal();
  const control = useRunControl({ project, protectedReference, contentHash, workbookVersion: props.workbookVersion,
    reconciliationBlocked: props.reconciliationBlocked, identityRefreshing: refreshing, financingRunBlock: props.financingRunBlock, onRan: props.onRan });

  const staged = useMemo(() => ({ profile: changes.bySection.profile > 0, contracts: changes.bySection.ppa > 0 }), [changes.bySection]);
  const count = changeCount(changes.total, breakdown, staged);

  const [saving, setSaving] = useState(false);
  const inFlight = useRef(false);
  const [report, setReport] = useState<SaveReport | null>(null);
  const [unknown, setUnknown] = useState<{ key: string; pages: string[]; /** The parts of a joint Save that are still open, and the page of each. */ parts?: string[]; labels?: Record<string, string>;
    /** Parts that already answered while another one could not be read. Their editors may have moved on, so they are not asked again. */ settled?: Record<string, CheckResult> } | null>(null);
  const [checking, setChecking] = useState(false);
  const [note, setNote] = useState<{ text: string; tone: "ok" | "error" } | null>(null);
  const [runWhen, setRunWhen] = useState<{ hash: string; until: number } | null>(null);
  const live = useRef({ refreshing, contentHash });
  live.current = { refreshing, contentHash };

  const pages = useMemo(() => pagesFor(technology), [technology]);
  const current = pageOf(destination, technology);

  // Values that can never be saved as they are: say how many and where the first one is, and send nothing.
  const faulty = changes.edits.filter((e) => e.error || e.conflict);

  // The report describes the last Save; once nothing is left to save there is nothing left to report.
  useEffect(() => { if (count === 0 && !unknown && !saving) setReport(null); }, [count, unknown, saving]);

  const saveAll = async (thenRun: boolean) => {
    if (inFlight.current || unknown || protectedReference || control.running || runWhen) return;
    setNote(null);
    if (count === 0) { if (thenRun && !control.blockedReason) void control.run(); return; }
    if (faulty.length) { setReport(null); setNote({ text: "Not saved.", tone: "error" }); window.dispatchEvent(new Event(SAVE_TRIED)); return; }
    inFlight.current = true;
    setSaving(true);
    setReport(null);
    try {
      let steps: SaveStep[] = [];
      const together = changes.edits.filter((e) => !isSingleField(e.key));      // the others have their own step below
      if (together.length > 0) {
        steps.push({
          key: "changes", labels: together.map((e) => pageLabel(pageOfEdit(e, technology))), ready: async () => null,
          save: async () => await combinedSave()?.save() ?? { kind: "refused", message: "The changes cannot be saved now." },
        });
      }
      // Everything this server can store in one request goes together: all of it is saved or none. The rest follows in its fixed order.
      const offered = combinedSave()?.joins ?? [];
      const joining = dirtyWriters().filter((w) => canJoin(w.key, offered));
      const joint = joining.length > 0 && joining.length + steps.length > 1 ? joining : [];
      const jointLabels = joint.length ? steps.flatMap((s) => s.labels) : [];
      if (joint.length) steps = [];
      for (const writer of dirtyWriters().filter((w) => !joint.includes(w))) {
        steps.push({
          key: writer.key, labels: [writer.label],
          ready: async (hash) => await until(() => !live.current.refreshing && separateWriter(writer.key)?.hash === hash, WAIT_MS) ? null : CHANGED,
          save: async () => await separateWriter(writer.key)?.save() ?? { kind: "refused", message: `Open ${writer.label} and save again.` },
        });
      }
      const covered = new Set([...steps.map((s) => s.key), ...joint.map((w) => w.key), "revenue-curves"]);
      const left = outsideList(getLiveState().breakdown, staged).filter((e) => !covered.has(e.key));
      const unfinished = Array.from(new Set(left.map((e) => describeDirtyKey(e.key))));
      if (!steps.length && !joint.length) { setNote({ text: `Not saved: ${unfinished.join(", ")}. Finish or cancel it on its page.`, tone: "error" }); return; }
      if (!await until(() => !live.current.refreshing && (changes.total === 0 || combinedSave()?.ready === true), WAIT_MS)) { setNote({ text: "Not saved. The project could not be read again. Try again.", tone: "error" }); return; }
      // An editor that is still reading the last saved version is given time to finish; its own check decides after that.
      let start: { hash: string | null; saved: string[] } | null = null;
      if (joint.length) {
        await until(() => joint.every((w) => separateWriter(w.key)?.hash === live.current.contentHash), WAIT_MS);
        const now = joint.map((w) => separateWriter(w.key) ?? w);
        const done = await saveTogether(now, jointLabels, live.current.contentHash,
          async (request) => await combinedSave()?.save(request) ?? { kind: "refused", message: "The changes cannot be saved now." });
        if (done.kind !== "saved") {
          const notSaved = Array.from(new Set([...done.notSaved, ...steps.flatMap((s) => s.labels)]));
          setReport({ ...done, stoppedAt: "together", notSaved });
          if (done.kind === "unknown") setUnknown({ key: "together", parts: done.open, pages: done.notSaved, labels: Object.fromEntries(now.map((w) => [w.key, w.label])) });
          return;
        }
        start = { hash: done.hash, saved: Array.from(new Set([...jointLabels, ...now.map((w) => w.label)])) };
      } else {
        const first = steps[0].key;
        await until(() => { const w = separateWriter(first); return w === null || w.hash !== null; }, WAIT_MS);
      }
      const result = await saveInOrder(steps, undefined, start);
      if (result.kind !== "saved") {
        setReport(result);
        if (result.kind === "unknown") setUnknown({ key: result.stoppedAt, pages: result.notSaved });
        return;
      }
      if (unfinished.length) { setNote({ text: `Not saved: ${unfinished.join(", ")}. Finish or cancel it on its page.`, tone: "error" }); return; }
      if (thenRun && result.hash) setRunWhen({ hash: result.hash, until: Date.now() + WAIT_MS });
    } finally {
      inFlight.current = false;
      setSaving(false);
    }
  };
  const saveNow = useRef(saveAll);
  saveNow.current = saveAll;
  // The page is closed first and the Save starts a moment later: the last keystroke reaches the shared changes through its editor.
  const [starting, setStarting] = useState(false);
  const started = useRef(false);
  const startSave = useCallback((thenRun: boolean) => {
    if (started.current) return;
    started.current = true; setStarting(true);
    window.setTimeout(() => { void saveNow.current(thenRun).finally(() => { started.current = false; setStarting(false); }); }, 30);
  }, []);
  useEffect(() => { publishHeaderSave(() => startSave(false)); return () => publishHeaderSave(null); }, [startSave]);

  // Save and run: the Run starts once, only after every part is confirmed and the workspace shows exactly that saved version.
  const runRef = useRef(control.run);
  runRef.current = control.run;
  const arrived = runWhen !== null && contentHash === runWhen.hash && !refreshing;
  useEffect(() => {
    if (!runWhen) return undefined;
    if (arrived && !control.blockedReason && count === 0) { setRunWhen(null); void runRef.current(); return undefined; }
    const timer = window.setTimeout(() => {
      setRunWhen(null);
      setNote({ text: `Saved. Not run: ${control.blockedReason || "the saved project could not be read back."}`, tone: "error" });
    }, arrived ? 2000 : Math.max(0, runWhen.until - Date.now()));
    return () => window.clearTimeout(timer);
  }, [runWhen, arrived, control.blockedReason, count]);

  const checkNow = async () => {
    if (!unknown || checking) return;
    const settled = { ...unknown.settled };
    const keys = (unknown.parts ?? [unknown.key]).filter((key) => !settled[key]);
    const parts = keys.map((key) => (key === "changes" ? combinedSave() : separateWriter(key)));
    const missing = keys.find((_, i) => !parts[i]);
    if (missing !== undefined) { setNote({ text: `Open ${unknown.labels?.[missing] ?? unknown.pages[0] ?? "the page"} and check again.`, tone: "error" }); return; }
    setChecking(true); setNote(null);
    try {
      const result = await checkTogether(parts.map((part) => () => (part as NonNullable<typeof part>).check()), Object.values(settled),
        (i, one) => { if (one.kind !== "unknown") settled[keys[i]] = one; });
      if (result.kind === "unknown") { setUnknown({ ...unknown, settled }); setNote({ text: `Not confirmed yet. ${result.message}`, tone: "error" }); return; }
      setUnknown(null); setReport(null);
      setNote(result.kind === "settled" ? { text: `Checked. ${result.message}`, tone: "ok" } : result.kind === "saved" ? { text: "Checked. The change was saved.", tone: "ok" }
        : { text: `Checked. The change was not saved and is kept here. ${result.message ?? ""}`.trim(), tone: "error" });
    } finally { setChecking(false); }
  };

  const holding = starting || saving || unknown !== null || checking;
  const { onLock } = props;
  const focused = useRef<HTMLElement | null>(null);
  useLayoutEffect(() => {
    if (holding) { focused.current = document.activeElement as HTMLElement | null; onLock(true); return; }
    onLock(false);
    const back = focused.current; focused.current = null;
    if (back) window.setTimeout(() => { if (document.contains(back) && (document.activeElement === document.body || document.activeElement === null)) back.focus({ preventScroll: true }); }, 0);
  }, [holding, onLock]);
  const lockedNow = useRef(false);
  lockedNow.current = starting || saving || control.running || runWhen !== null || unknown !== null || checking;

  useEffect(() => {
    const keys = (event: KeyboardEvent) => {
      if (event.defaultPrevented || event.altKey || !(event.ctrlKey || event.metaKey) || document.querySelector('[aria-modal="true"]')) return;
      const key = event.key.toLowerCase();
      if (key === "s" && !event.shiftKey) { event.preventDefault(); startSave(false); return; }
      if (key === "z" && !isTextBox(event.target)) { event.preventDefault(); if (lockedNow.current || inFlight.current) return; if (event.shiftKey) changes.redo(); else changes.undo(); }
    };
    window.addEventListener("keydown", keys);
    return () => window.removeEventListener("keydown", keys);
  }, [changes, startSave]);

  const busy = starting || saving || control.running || runWhen !== null;
  const locked = busy || unknown !== null || checking;
  const sentence = protectedReference ? "Example project. Read only"
    : unknown ? "We could not confirm the save"
      : report && report.saved.length > 0 ? "Partly saved" : statusSentence({ saving: saving, running: control.running || runWhen !== null, count, freshness: props.freshness });
  const runBlock = unknown ? "Check the last save first." : count > 0 ? "Save your changes first, or use Save and run." : control.blockedReason;
  const firstFault = faulty[0];
  // Someone else changed the same field: both values are shown and the user chooses. Keeping one's own starts it again from the value now saved.
  const canKeep = firstFault?.conflict?.code === "CHANGED_ELSEWHERE" && firstFault.conflict.serverValue !== undefined
    && (firstFault.section === "inputs" || firstFault.section === "financing") && firstFault.rowVersion === undefined;
  const keepFault = () => {
    if (!firstFault?.conflict) return;
    const { section, key, label, unit, value, canonical, meta } = firstFault;
    changes.stage({ section, key, label, unit, value, canonical, meta, baseline: firstFault.conflict.serverValue ?? "" });
    setNote(null);
  };
  const faultPage = firstFault ? pageOfEdit(firstFault, technology) : null;
  const go = (id: PageId) => (event: React.MouseEvent) => {
    if (event.button !== 0 || event.metaKey || event.ctrlKey || event.shiftKey || event.altKey) return;
    event.preventDefault(); onNavigate(pageDestination(id));
  };
  const refusedPages = report && report.kind === "refused"
    ? pages.filter((p) => (report.problems?.some((q) => q.page) ? report.problems.map((q) => PAGE_OF_LABEL[q.page] ?? q.page) : report.notSaved).includes(p.label)) : [];
  const review = useCallback(() => combinedSave()?.review(), []);

  return (
    <>
      <header className="wsf-head" data-frame-header="true" data-unsaved={count} data-bar-freshness={props.freshness}>
        <div className="wsf-bar">
          <p className="wsf-name"><a href="/v2/model-react/" data-nav-my-projects="true" onClick={(e) => { e.preventDefault(); props.onLibrary(); }}>FINCO</a>
            <strong data-bar-project="true">{props.projectName}</strong>
            <span>{technology.charAt(0).toUpperCase() + technology.slice(1)}</span>
            {props.scenarioName !== "Base Case" && <span data-frame-scenario="true">{props.scenarioName}</span>}</p>
          <div className="wsf-actions">
            <span className="wsf-status" role="status" data-frame-status="true">{sentence}</span>
            {!protectedReference && <>
              {changes.total > 0 && <button type="button" className="wsf-btn" data-frame-review="true" aria-haspopup="dialog" disabled={locked} onClick={review}>See changes</button>}
              <button type="button" className="wsf-btn" data-frame-undo="true" disabled={!changes.canUndo || locked} onClick={changes.undo}>Undo</button>
              <button type="button" className="wsf-btn" data-frame-redo="true" disabled={!changes.canRedo || locked} onClick={changes.redo}>Redo</button>
              <button type="button" className="wsf-btn" data-frame-save="true" disabled={locked || count === 0} onClick={() => startSave(false)}>Save</button>
              <button type="button" className="wsf-btn" data-frame-run="true" disabled={locked || Boolean(runBlock)} aria-describedby={runBlock ? "wsf-run-why" : undefined}
                onClick={() => void control.run()}>Run</button>
              <button type="button" className="wsf-btn wsf-primary" data-frame-save-run="true" disabled={locked || (count === 0 && Boolean(control.blockedReason))}
                onClick={() => startSave(true)}>Save and run</button>
            </>}
            <details className="wsf-more" onKeyDown={(e) => { if (e.key === "Escape") { e.currentTarget.open = false; e.currentTarget.querySelector("summary")?.focus(); } }}>
              <summary className="wsf-btn">More</summary>
              <div className="wsf-menu">
                <a href="/v2/model-react/" onClick={(e) => { e.preventDefault(); props.onLibrary(); }}>My projects</a>
                <a href="/v2/model-react/#new-project" data-nav-new-project="true">New project</a>
                <a href="/v2/model-react/#guide">Guide</a>
                <a href="/v2/model-react/#account">Account</a>
                <button type="button" data-wf-reload="true" onClick={props.onReload}>Reload</button>
                <ThemeSelector />
                <ReportPrecisionControl />
              </div>
            </details>
          </div>
        </div>
        <FrameSearch project={project} technology={technology} inputs={props.inputs} projectFields={props.projectFields} readOnly={protectedReference} onOpen={props.onSearch} onNavigate={onNavigate} />
        <nav className="wsf-tabs" aria-label="Pages">
          {pages.map((p, i) => (
            <a key={p.id} href={`#${p.parts[0].destination}`} data-page-link={p.id} aria-current={p.id === current ? "page" : undefined}
              className={i > 0 && p.side !== pages[i - 1].side ? "wsf-split" : undefined} onClick={go(p.id)}>{p.label}</a>))}
        </nav>
        <label className="wsf-pick"><span className="fm-sr-only">Page</span>
          <select value={current} data-page-select="true" onChange={(e) => onNavigate(pageDestination(e.target.value as PageId))}>
            {(["inputs", "results"] as const).map((side) => <optgroup key={side} label={side === "inputs" ? "Inputs" : "Results"}>
              {pages.filter((p) => p.side === side).map((p) => <option key={p.id} value={p.id}>{p.label}</option>)}</optgroup>)}
          </select></label>
      </header>
      <section className="wsf-notes" aria-label="Save and run messages">
        {!protectedReference && runBlock && count === 0 && !busy && <p id="wsf-run-why" className="wsf-hint" data-financing-run-gate={props.financingRunBlock?.code}>{runBlock}
          {props.financingRunBlock && runBlock === props.financingRunBlock.message && <> <a href="#financing">Open Funding</a></>}</p>}
        {!protectedReference && runBlock && count > 0 && <p id="wsf-run-why" className="fm-sr-only">{runBlock}</p>}
        {report && report.kind !== "saved" && (
          <div className="wsf-alert" role="alert" data-save-report={report.kind} data-saved={report.saved.join(",")} data-not-saved={report.notSaved.join(",")}>
            <strong>{reportText(report)}</strong> {report.problems && report.problems.length > 1
              ? <ul data-save-problems="true">{report.problems.map((p, i) => <li key={i}>{p.page && <strong>{p.page}: </strong>}<PlainText message={p.message} /></li>)}</ul>
              : report.message !== "" && <span data-save-reason="true"><PlainText message={report.problems?.[0]?.message ?? report.message} /> </span>}
            {report.kind === "refused" && <span>Your changes are kept and nothing was run. </span>}
            {refusedPages.map((p) => <a key={p.id} href={`#${p.parts[0].destination}`} data-save-link={p.id}>Open {p.label}</a>)}
            {report.kind === "unknown" && <button type="button" className="fm-btn" data-check-now="true" disabled={checking} onClick={() => void checkNow()}>{checking ? "Checking…" : "Check now"}</button>}
          </div>)}
        {faulty.length > 0 && faultPage && note?.text === "Not saved." && (
          <div className="wsf-alert" role="alert" data-save-report="faulty">
            <strong>Not saved.</strong> {faulty.length} value{faulty.length === 1 ? "" : "s"} to fix. {firstFault.label}: {firstFault.error ?? firstFault.conflict?.message}{" "}
            {canKeep && <>Saved now: {firstFault.conflict?.serverValue || "empty"}. <button type="button" className="fm-btn" data-keep-mine="true" onClick={keepFault}>Keep {firstFault.value || "empty"}</button>{" "}</>}
            <a href={`#${pageDestination(faultPage)}`} data-save-link={faultPage}>Open {pageLabel(faultPage)}</a>
          </div>)}
        {note && note.text !== "Not saved." && <p className={note.tone === "ok" ? "wsf-ok" : "wsf-alert"} role={note.tone === "ok" ? "status" : "alert"} data-frame-note={note.tone}><PlainText message={note.text} /></p>}
        {!control.failure && <StatusNote status={control.status} />}
        {control.failure?.bessConfirmation && technology.toLowerCase() === "storage" ? <BatteryCheck
          key={`${project}|${control.failure.bessConfirmation.scope}|${control.failure.bessConfirmation.digest}|${control.failure.bessConfirmation.content_hash}`}
          project={project} offer={control.failure.bessConfirmation} blocked={count > 0 || busy} onCancel={() => control.setFailure(null)}
          onConfirmed={(hash) => { control.setFailure(null); props.onStored(); setRunWhen({ hash, until: Date.now() + WAIT_MS }); }} />
          : control.failure && <RunFailureNotice code={control.failure.code} message={control.failure.message} reasonCode={control.failure.reasonCode} locator={control.failure.locator} />}
        {control.resuming && !protectedReference && control.contract && !busy && (
          <p className="wsf-alert"><span>The last Run was not confirmed. Asking for its result does not calculate again. </span>
            <button type="button" className="fm-btn" data-wf-resume="true" onClick={() => void control.run(true)}>Check the last Run</button></p>)}
      </section>
    </>
  );
}
