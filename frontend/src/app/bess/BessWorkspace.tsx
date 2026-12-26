// FINCO53 - standalone Storage/BESS inputs (limited merchant release). Presentation only: every validation, Save and Run stays
// server-authoritative; values shown after a Run are the committed Last Run's own evidence, never recomputed here.
import { useCallback, useEffect, useMemo, useRef, useState } from "react";
import { useRegisterDiscard, useReportDirty, useReportPending, useSingleFlight, useUnresolvedLock } from "../workflow/workflowShared";
import { BessStructureEditor } from "./BessStructureEditor";
import { BessCostEditor } from "./BessCostEditor";
import { fetchBess, saveBess, sameContract, type BessContract, type BessProjection, type BessRead } from "./bessApi";
import { useFramed } from "../frame/layout";
import { BatteryFunding } from "../frame/BatteryFunding";
import { BatteryDates, useTypedDates } from "../frame/BatteryDates";
import type { PlanWindow } from "../frame/batteryNewDates";
import { BatteryHours } from "../frame/BatteryHours";
import { BatteryInputs } from "../frame/BatteryInputs";
import { HOUR_COLUMNS, hoursBetween, isPacked, type PackedHours, unpackHours } from "../frame/hourlyPlan";
import { yearsBetween } from "../frame/batteryPlan";
import type { PageId } from "../frame/pages";
import { PlainText } from "../frame/PlainText";
import type { StepResult } from "../frame/saveInOrder";
import { type CheckResult, isOwnSave, rememberOwnSave, useSeparateWriter, WRITER_ORDER } from "../frame/writers";
import "./bess.css";

const BATTERY_FIELDS: Array<[string, string, string]> = [
  ["discharge_power_mw", "Discharge power", "MW"], ["charge_power_mw", "Charge power", "MW"],
  ["grid_import_limit_mw", "Grid import limit", "MW"], ["grid_export_limit_mw", "Grid export limit", "MW"],
  ["installed_energy_mwh", "Installed energy", "MWh"], ["usable_energy_mwh", "Usable DC energy", "MWh"],
  ["duration_hours", "Duration (usable MWh / discharge MW)", "hours"], ["soc_min", "Minimum state of charge", "fraction"],
  ["soc_max", "Maximum state of charge", "fraction"], ["charge_efficiency", "Charge efficiency", "fraction"],
  ["discharge_efficiency", "Discharge efficiency", "fraction"], ["round_trip_efficiency", "Round-trip efficiency", "fraction"],
  ["calendar_loss_per_year", "Calendar loss per year", "fraction/year"], ["cycle_loss_per_efc", "Cycle loss per full cycle", "fraction/EFC"],
  ["minimum_soh", "Minimum state of health", "fraction"], ["useful_life_years", "Physical useful life", "years"],
];
const DISPATCH_COLUMNS: Array<[string, string, string]> = [
  ["charge_mw", "Charge", "MW"], ["discharge_mw", "Discharge", "MW"], ["auxiliary_grid_mw", "Auxiliary grid", "MW"],
  ["buy_price_eur_mwh", "Buy price", "EUR/MWh"], ["sell_price_eur_mwh", "Sell price", "EUR/MWh"],
  ["import_charge_eur_mwh", "Import charge", "EUR/MWh"], ["export_charge_eur_mwh", "Export charge", "EUR/MWh"],
];
const EVIDENCE_COLUMNS: Array<[string, string]> = [
  ["gross_sale_revenue_keur", "Gross sales kEUR"], ["charging_purchase_cost_keur", "Charging purchases kEUR"],
  ["auxiliary_purchase_cost_keur", "Auxiliary purchases kEUR"], ["grid_import_charge_keur", "Import charges kEUR"],
  ["grid_export_charge_keur", "Export charges kEUR"], ["variable_om_keur", "Variable O&M kEUR"],
  ["net_after_variable_om_keur", "Net before fixed OPEX kEUR"], ["grid_import_mwh", "Grid import MWh"],
  ["grid_export_mwh", "Grid export MWh"], ["dc_throughput_mwh", "DC throughput MWh"], ["closing_soh", "Closing SOH"],
  ["cumulative_efc", "Cumulative cycles"], ["max_energy_residual_mwh", "Max energy residual MWh"],
];

const RUN_COLUMNS: Array<[string, string]> = [
  ["gross_sale_revenue_keur", "Sales, k€"], ["charging_purchase_cost_keur", "Bought for charging, k€"], ["auxiliary_purchase_cost_keur", "Own use, k€"],
  ["grid_import_charge_keur", "Fees when buying, k€"], ["grid_export_charge_keur", "Fees when selling, k€"], ["variable_om_keur", "Running cost by use, k€"],
  ["net_after_variable_om_keur", "Left before yearly costs, k€"], ["grid_import_mwh", "Bought, MWh"], ["grid_export_mwh", "Sold, MWh"], ["closing_soh", "Capacity left, %"], ["cumulative_efc", "Full cycles so far"],
];

type Draft = { battery: Record<string, string>; rows: Array<Record<string, string>>; rowMeta: Array<Record<string, unknown>>; variableOm: string; sourceRef: string;
  /** Every hour of the plan has its own values: they are kept as they are. null: one day that repeats, which is in ``rows``. */
  hours: BessContract["configuration"]["dispatch"] | null;
  /** New workspace: the plan for operating dates that are typed and not saved. */
  window?: PlanWindow | null };

function toDraft(contract: BessContract): Draft {
  const battery = Object.fromEntries(Object.entries(contract.configuration.battery).map(([k, v]) => [k, String(v)]));
  const saved = contract.configuration.dispatch ?? [], daily = contract.configuration.dispatch_mode === "FIXED_DAILY_PLAN";
  const dispatch = daily && Array.isArray(saved) ? saved : [];
  return {
    hours: daily ? null : saved, battery, variableOm: String(contract.variable_om_eur_per_dc_mwh), sourceRef: contract.configuration.source_ref,
    rows: dispatch.map((row) => Object.fromEntries(DISPATCH_COLUMNS.map(([key]) => [key, String(row[key])]))),
    rowMeta: dispatch.map((row) => Object.fromEntries(Object.entries(row).filter(([key]) => !DISPATCH_COLUMNS.some(([c]) => c === key)))),
  };
}

/** The day of the plan once for each day: what the file with all hours starts from. */
function repeated(draft: Draft, hours: number): string[][] {
  const day = draft.rows.map((row, i) => [...HOUR_COLUMNS.map((key) => row[key]), draft.rowMeta[i]?.available === false ? "0" : "1"]);
  return Array.from({ length: hours }, (_, i) => day[i % 24]);
}

/** One day that repeats, with the numbers of the first day of the present hours. The user sees them and changes them before Save. */
function firstDay(draft: Draft): Draft {
  const day = unpackHours(draft.hours as PackedHours, 0, 24);
  return { ...draft, hours: null, rows: day.map((row) => Object.fromEntries(HOUR_COLUMNS.map((key, i) => [key, row[i]]))),
    rowMeta: day.map((row, hour) => ({ utc_hour: hour, available: row[7] === "1", source_ref: draft.sourceRef.trim() || "Own hours" })) };
}

function isSameIdentity(a: BessProjection, b: BessProjection): boolean {
  return a.identity.project === b.identity.project && a.identity.scenario_id === b.identity.scenario_id;
}

/** Battery contract, scenario and cost lines are the ones the open draft started from. */
function sameStorageInputs(a: BessProjection, b: BessProjection): boolean {
  return isSameIdentity(a, b) && a.identity.contract_sha256 === b.identity.contract_sha256
    && JSON.stringify(a.costs?.document ?? null) === JSON.stringify(b.costs?.document ?? null);
}
/** "2034-07-13T23:00:00Z" as "2034-07-13 23:00". */
const hourText = (value: unknown) => String(value ?? "—").replace("T", " ").replace(/:00Z$/, "");
const costKey = (p: BessProjection) => `${p.identity.project}|${p.identity.scenario_id}|${p.costs?.construction_periods.length}|${JSON.stringify(p.costs?.document ?? null)}`;

function num(text: string): number | null {
  const t = text.trim();
  if (t === "" || !/^[-+]?(\d+\.?\d*|\.\d+)(e[-+]?\d+)?$/i.test(t)) return null;
  const v = Number(t);
  return Number.isFinite(v) ? v : null;
}

/** What is typed as a contract, or what is wrong with it. It never throws: it is also asked while the page is drawn. */
function fromDraft(base: BessContract, draft: Draft): { contract: BessContract } | { error: string } {
  try { return readDraft(base, draft); } catch (e) { return { error: (e as Error).message }; }
}

function readDraft(base: BessContract, draft: Draft): { contract: BessContract } | { error: string } {
  const battery: Record<string, number> = {};
  for (const [key, label] of BATTERY_FIELDS) {
    const v = num(draft.battery[key] ?? "");
    if (v === null) return { error: `${label}: enter a number in the stated unit.` };
    battery[key] = v;
  }
  for (const key of ["initial_energy_mwh", "terminal_energy_mwh"]) battery[key] = base.configuration.battery[key] ?? 0;
  const dispatch = draft.hours !== null ? draft.hours : draft.rows.map((row, i) => {
    const out: Record<string, string | number | boolean> = { ...(draft.rowMeta[i] as Record<string, string | number | boolean>) };
    for (const [key, label] of DISPATCH_COLUMNS) {
      const v = num(row[key] ?? "");
      if (v === null) throw new Error(`Hour ${draft.rowMeta[i].utc_hour} · ${label}: enter a number in the stated unit.`);
      out[key] = v;
    }
    return out;
  });
  const variable = num(draft.variableOm);
  if (variable === null) return { error: "Variable O&M: enter a number in EUR per DC MWh (0 is allowed)." };
  if (!draft.sourceRef.trim()) return { error: "Source reference: describe where the plan comes from (required)." };
  const { window } = draft;
  return { contract: { ...base, variable_om_eur_per_dc_mwh: variable,
    configuration: { ...base.configuration, ...(window ? { start: window.start, end: window.end, ...(window.settlement_policy ? { settlement_policy: window.settlement_policy } : {}) } : {}), source_ref: draft.sourceRef.trim(), battery: { ...base.configuration.battery, ...battery },
      dispatch_mode: draft.hours !== null ? "EXPLICIT_HOURLY" : "FIXED_DAILY_PLAN", dispatch } } };
}

/** Parse an Excel/CSV paste: 24 lines x 7 columns in the table's column order (an optional header line is ignored). */
export function parseDispatchPaste(text: string): { rows: string[][] } | { error: string } {
  const lines = text.split(/\r?\n/).map((l) => l.trim()).filter(Boolean);
  const rows = lines.map((l) => l.split(/\t|;|,(?=\s*[-\d.])/).map((c) => c.trim())).filter((cells) => cells.some((c) => num(c) !== null));
  if (rows.length !== 24) return { error: `Paste exactly 24 data rows (UTC hours 0-23); found ${rows.length}.` };
  for (const [i, cells] of rows.entries()) {
    if (cells.length !== DISPATCH_COLUMNS.length) return { error: `Row ${i + 1} has ${cells.length} columns; expected ${DISPATCH_COLUMNS.length} (${DISPATCH_COLUMNS.map((c) => c[1]).join(", ")}).` };
    const bad = cells.findIndex((c) => num(c) === null);
    if (bad >= 0) return { error: `Row ${i + 1}, ${DISPATCH_COLUMNS[bad][1]}: "${cells[bad]}" is not a number.` };
  }
  return { rows };
}

// Invariant columns (state of health, energy residual) keep up to 9 decimals so a small non-zero value is never displayed as 0 or 1.
const PRECISE_COLUMNS = new Set(["closing_soh", "max_energy_residual_mwh", "cumulative_efc"]);
function fmt(value: unknown, key = ""): string {
  if (value === null || value === undefined || value === "") return "—";
  const n = Number(value);
  return Number.isFinite(n) ? n.toLocaleString("en-US", { maximumFractionDigits: PRECISE_COLUMNS.has(key) ? 9 : 3 }) : String(value);
}

type Notice = { tone: "ok" | "error" | "conflict"; text: string };

export default function BessWorkspace({ project, reloadKey, onSaved, onAvailable, page = "battery" }: {
  /** New workspace: the page on screen. The battery document, its costs and its funding are parts of three pages but one editor. */
  page?: PageId;
  project: string; reloadKey: number; onSaved: () => void; onAvailable?: (available: boolean) => void }) {
  // `data` is the projection the DRAFT was started from (its CAS/base tokens, contract and evidence stay pinned to it).
  // `latest` is the newest projection read; it is NEVER adopted while the draft is dirty or a Save outcome is unresolved.
  const [data, setData] = useState<BessProjection | null>(null);
  const [latest, setLatest] = useState<BessProjection | null>(null);
  const [state, setState] = useState<"loading" | "closed" | "error" | "ok">("loading");
  const [message, setMessage] = useState("");
  const [draft, setDraft] = useState<Draft | null>(null);
  const draftRef = useRef<Draft | null>(null); draftRef.current = draft;
  const [dirty, setDirty] = useState(false);
  const [unchanged, setUnchanged] = useState(false);   // true while an unresolved Save can be rechecked/unlocked (readback unchanged OR unreadable)
  const pendingAttempt = useRef<{ base: BessProjection; submitted: BessContract; message: string } | null>(null);
  const [busy, setBusy] = useState(false);
  const [status, setStatus] = useState<Notice | null>(null);
  const [paste, setPaste] = useState("");
  const [ack, setAck] = useState(false);
  const [resets, setResets] = useState(0);
  const [proposing, setProposing] = useState(false);      // new workspace: typed prices whose hours are not accepted yet
  const [locked, setLocked] = useUnresolvedLock("bess-contract");
  const [costDirty, setCostDirty] = useState(false);     // FINCO53D: an unsaved / unresolved cost edit pins this projection too
  const framed = useFramed();
  const typedDates = useTypedDates();
  const [datesOpen, setDatesOpen] = useState(false);      // new workspace: typed dates the plan does not follow yet
  // New workspace: reviewed starting values are a change to save, although no value was typed.
  const unsaved = dirty || (framed && proposing) || (framed && ack && Boolean(data?.starting_values) && !data?.project.read_only);
  const dirtyRef = useRef(false); dirtyRef.current = unsaved || costDirty;
  const lockedRef = useRef(false); lockedRef.current = locked;
  const dataRef = useRef<BessProjection | null>(null); dataRef.current = data;
  const sequence = useRef(0);
  const controller = useRef<AbortController | null>(null);
  const singleFlight = useSingleFlight();

  // A superseded or aborted read can never overwrite a newer one, and a read for another project is never shown.
  const read = useCallback(async (): Promise<BessRead | null> => {
    const mine = ++sequence.current;
    controller.current?.abort();
    const abort = new AbortController();
    controller.current = abort;
    const result = await fetchBess(project, abort.signal);
    if (mine !== sequence.current || result.kind === "aborted") return null;
    return result;
  }, [project]);

  const adopt = useCallback((next: BessProjection) => {
    dataRef.current = next;
    setData(next); setLatest(next); setDraft(toDraft(next.contract)); setDirty(false); setAck(false); setState("ok"); onAvailable?.(true);
  }, [onAvailable]);

  const load = useCallback(async (force: boolean): Promise<"ok" | "superseded" | "error"> => {
    const result = await read();
    if (!result) return "superseded";
    if (result.kind === "ok") {
      if (!force && (dirtyRef.current || lockedRef.current) && dataRef.current) {
        // A save made on this page that left the battery contract and cost lines alone: the open draft continues on the new version.
        if (!lockedRef.current && isOwnSave(result.data.save.content_hash) && sameStorageInputs(result.data, dataRef.current)) {
          dataRef.current = result.data; setData(result.data);
        }
        setLatest(result.data); setState("ok"); return "ok"; }
      adopt(result.data);
      return "ok";
    }
    if (result.kind === "closed") { setState("closed"); onAvailable?.(false); return "ok"; }
    // A failed refresh must not replace an editor that is already showing (e.g. right after a committed Save).
    if (!dataRef.current) { setState("error"); setMessage("message" in result ? result.message : "The Storage inputs could not be read."); onAvailable?.(true); }   // a transient error never reveals the legacy revenue editor for a Storage project
    return "error";
  }, [read, adopt, onAvailable]);

  // Project switch: nothing of the previous project (draft, tokens, evidence, lock text) survives.
  useEffect(() => {
    sequence.current += 1; controller.current?.abort();
    setData(null); setLatest(null); setDraft(null); setDirty(false); setStatus(null); setPaste(""); setAck(false); setState("loading");
  }, [project]);
  useEffect(() => { void load(false); }, [load, reloadKey]);
  useEffect(() => () => { sequence.current += 1; controller.current?.abort(); }, []);
  useReportDirty("bess-contract", unsaved ? 1 : 0);
  useReportPending("bess-contract", busy || locked);
  const registerDiscard = useRegisterDiscard();
  useEffect(() => registerDiscard((keys) => { if (keys.includes("bess-contract")) { dirtyRef.current = false; lockedRef.current = false; pendingAttempt.current = null; setUnchanged(false); setDirty(false); setLocked(false); void load(true); } }), [registerDiscard, load, setLocked]);

  const readOnly = Boolean(data?.project.read_only);
  // Without a saved plan the example takes the saved dates by itself; only a plan that is already being made has to follow.
  const follows = Boolean(data) && !readOnly && (!data?.starting_values || unsaved);
  // What the comparison last said counts only while there are typed dates and a plan that has to follow them.
  const datesPending = datesOpen && follows && typedDates !== "";
  const edit = (apply: (d: Draft) => Draft) => { if (lockedRef.current) return; setDraft((d) => (d ? apply(d) : d)); setDirty(true); setStatus(null); };

  const takeWindow = useCallback((window: PlanWindow | null) => {
    if (lockedRef.current) return;
    const base = dataRef.current?.contract, next = draftRef.current ? { ...draftRef.current, window } : null;
    if (!base || !next) return;
    setDraft(next); setStatus(null);
    // Taken back with nothing else typed: there is no change left.
    const left = window ? null : fromDraft(base, next);
    setDirty(!(left && "contract" in left && sameContract(left.contract, base)));
  }, []);
  const hourly = (draft?.hours ?? null) !== null;
  // The identity the draft was started from versus the newest server state: any difference (a competing edit, another editor, a
  // scenario switch) means this draft's tokens are no longer authoritative.
  const moved = !!data && !!latest && (latest.identity.composite_hash !== data.identity.composite_hash
    || latest.identity.scenario_id !== data.identity.scenario_id || latest.identity.contract_sha256 !== data.identity.contract_sha256);
  const evidence = data?.evidence;
  const runStale = evidence ? evidence.present && evidence.freshness === "STALE" : false;
  const otherScenarioRun = evidence ? evidence.present && !evidence.same_scenario_as_editor : false;
  const contractDiffers = evidence ? evidence.present && !evidence.input_contract_matches_saved : false;

  const notNow: StepResult = { kind: "refused", message: "The battery inputs cannot be saved now." };
  async function save(): Promise<StepResult> {
    return await singleFlight(runSave) ?? notNow;
  }

  async function runSave(): Promise<StepResult> {
    if (!data || !draft || busy || locked || moved) return notNow;
    let built = fromDraft(data.contract, draft);
    if ("error" in built) { if (framed) built = { error: built.error.replace(/^Discharge power:/, "Power:").replace(/^Usable DC energy:/, "Usable energy:") }; setStatus({ tone: "error", text: built.error }); return { kind: "refused", message: built.error }; }
    const submitted = built.contract;
    const base = data;
    setBusy(true); setStatus(null);
    const result = await saveBess(base.save, project, submitted);
    if (result.kind === "saved") {
      dirtyRef.current = false;
      let refreshed = await load(true);
      if (refreshed !== "ok") refreshed = await load(true);          // one retry: a superseded or failed refresh must not leave stale tokens unexplained
      setBusy(false);
      if (refreshed !== "ok") {
        setLocked(true); lockedRef.current = true;
        if (framed) { pendingAttempt.current = { base, submitted, message: "The battery inputs were saved." }; setUnchanged(true); }
        setStatus({ tone: "conflict", text: "The Save was committed, but the refreshed inputs could not be read. Editing is locked so stale tokens are never reused. Reload the page to continue. This does not Run the model." });
        onSaved();
        return { kind: "unknown", message: "The battery inputs were saved, but the new state could not be read." };
      }
      const hash = dataRef.current?.save.content_hash;
      rememberOwnSave(hash);
      setStatus({ tone: "ok", text: base.evidence.present ? "Saved. This does not Run the model; the last Run is now out of date until you Run again." : "Saved. This does not Run the model; no Run exists yet." });
      onSaved();
      return { kind: "saved", hash };
    }
    if (result.kind === "refused") {
      setStatus({ tone: "error", text: result.message });
      // A typed refusal is atomic; re-read (never adopt) so a competing change that caused it is shown as such.
      const back = await read();
      if (back && back.kind === "ok") setLatest(back.data);
      setBusy(false);
      return { kind: "refused", message: result.message };
    }
    // UNKNOWN: lock editing, keep the attempted values, and reconcile against an authoritative readback.
    setLocked(true); lockedRef.current = true;
    pendingAttempt.current = { base, submitted, message: result.message };
    const back = await read();
    setBusy(false);
    return classify(back) === "saved" ? { kind: "saved", hash: dataRef.current?.save.content_hash }
      : { kind: "unknown", message: "We could not confirm the battery inputs." };
  }

  // Classify an authoritative readback against the unresolved attempt. A readback that still shows the OLD state can never prove
  // the request is not in flight (a slow proxy or a queued write can land later), so it keeps the lock: the user rechecks, or
  // explicitly unlocks to retry (the composite CAS then refuses a stale retry if the first request does land).
  function classify(back: Awaited<ReturnType<typeof read>>): "saved" | "same" | "unread" | "other" {
    const attempt = pendingAttempt.current;
    if (!attempt) return "other";
    const { base, submitted, message: failure } = attempt;
    if (back && back.kind === "ok" && isSameIdentity(back.data, base)) {
      if (sameContract(back.data.contract, submitted) && back.data.identity.contract_sha256 !== base.identity.contract_sha256) {
        pendingAttempt.current = null; setUnchanged(false);
        setLocked(false); lockedRef.current = false; adopt(back.data); rememberOwnSave(back.data.save.content_hash); onSaved();
        setStatus({ tone: "ok", text: "The Save had been committed: verified by reading the contract back from the server. This does not Run the model." });
        return "saved";
      }
      if (back.data.identity.composite_hash === base.identity.composite_hash && back.data.identity.contract_sha256 === base.identity.contract_sha256) {
        setLatest(back.data); setUnchanged(true);
        setStatus({ tone: "conflict", text: "No change has been observed on the server yet, but the earlier Save may still complete (a slow or interrupted request cannot be ruled out). Editing stays locked. Check again, or unlock to retry: a retry is refused by the server if the first request lands first. Your values are kept." });
        return "same";
      }
    }
    if (!back || back.kind !== "ok") {
      // Nothing could be read (outage, or this read was superseded): the outcome is still unknown, so recheck and unlock stay available.
      setUnchanged(true);
      setStatus({ tone: "conflict", text: `${failure} The server could not be read to verify the outcome, so the earlier Save may or may not have been committed. Editing stays locked. Check again, or unlock to retry: a retry is refused by the server if the first request lands first. Your values are kept.` });
      return "unread";
    }
    setUnchanged(false);
    setLatest(back.data);
    setStatus({ tone: "conflict", text: `${failure} The server now holds different state than this draft started from, so it cannot be verified automatically. Discard your edits to reload the current inputs, or keep them for reference.` });
    return "other";
  }

  async function recheck() {
    if (busy) return "unread" as const;
    setBusy(true);
    const back = await read();
    setBusy(false);
    return classify(back);
  }

  useSeparateWriter(framed && data ? {
    key: "bess-contract", label: "Battery", order: WRITER_ORDER.bessContract, dirty: unsaved || datesPending, hash: latest?.save.content_hash ?? null,
    refuses: () => (datesPending ? "The dates of the project changed. On the Battery page, check what that means for the plan and accept it, or undo the dates." : null),
    save: async () => {
      if (proposing) {
        const text = "The prices or cycles you typed are not in the plan yet. On the Battery page press Use these hours or Keep the present hours.";
        setStatus({ tone: "error", text });
        return { kind: "refused", message: text };
      }
      if (data.starting_values && !ack) {
        const text = "Confirm on the Battery page that you reviewed the starting values, then save.";
        setStatus({ tone: "error", text });
        return { kind: "refused", message: text };
      }
      return moved ? { kind: "refused", message: "The battery inputs changed elsewhere. Open the Battery page to compare." } : save();
    },
    check: async (): Promise<CheckResult> => {
      if (!pendingAttempt.current) {
        // The sent values were discarded meanwhile: only the saved state is left to show.
        lockedRef.current = false;
        if (await load(false) !== "ok") { lockedRef.current = locked; return { kind: "unknown", message: "The saved battery inputs could not be read." }; }
        setLocked(false); setStatus(null); onSaved();
        return { kind: "settled", message: "The saved battery inputs are shown." };
      }
      const seen = await recheck();
      if (seen === "saved") return { kind: "saved", hash: dataRef.current?.save.content_hash };
      if (seen === "unread") return { kind: "unknown", message: "The saved battery inputs could not be read." };
      if (seen === "same") unlockForRetry();
      return { kind: "not_saved", message: seen === "other" ? "The battery inputs on the server are different. Open the Battery page to compare." : undefined };
    },
  } : null);

  function unlockForRetry() {
    pendingAttempt.current = null; setUnchanged(false); setLocked(false); lockedRef.current = false;
    setStatus({ tone: "conflict", text: "Unlocked. Saving again is checked by the server against the state this draft started from." });
  }

  function applyPaste() {
    const parsed = parseDispatchPaste(paste);
    if ("error" in parsed) { setStatus({ tone: "error", text: parsed.error }); return; }
    edit((d) => ({ ...d, rows: parsed.rows.map((cells) => Object.fromEntries(DISPATCH_COLUMNS.map(([key], i) => [key, cells[i]]))) }));
    setPaste(""); setStatus({ tone: "ok", text: "Pasted 24 rows into the table. Review them, then Save." });
  }

  const periods = useMemo(() => data?.evidence.periods ?? [], [data]);
  const lastDayIncluded = periods.some((p) => p.battery_hours_method === "BESS_CALENDAR_V2");
  if (state === "closed") return null;
  if (framed && !["battery", "costs", "funding"].includes(page) && (state !== "ok" || !data || !draft)) return null;
  if (state === "loading") return <p className="rx-boot-loading" role="status">Loading the Storage inputs…</p>;
  if (state === "error" || !data || !draft) return <div className="rx-banner" role="alert"><p>{message}</p><button type="button" className="fm-btn" data-bess-retry-read="true" onClick={() => { setState("loading"); void load(true); }}>Try again</button></div>;

  const discard = () => { setResets((n) => n + 1); setProposing(false); dirtyRef.current = false; lockedRef.current = false; pendingAttempt.current = null; setUnchanged(false); setDirty(false); setLocked(false); void load(true); };
  const costEditor = data.costs && (
    <BessCostEditor key={framed ? costKey(data) : `${project}|${data.identity.composite_hash}`} project={project} costs={data.costs}
      variableOm={Number(data.contract.variable_om_eur_per_dc_mwh)} readOnly={readOnly} blocked={(dirty && !framed) || locked || moved}
      onDirtyChange={setCostDirty} together={framed && dirty}
      token={latest?.save.content_hash ?? null}
      onSaved={async (text) => {
        setCostDirty(false); setStatus({ tone: "ok", text });
        if (!framed) { onSaved(); void load(true); return undefined; }
        // Clean here: the battery draft was saved before the cost lines, or was never open.
        if (dirtyRef.current && unsaved) await load(false); else await load(true);
        const hash = dataRef.current?.save.content_hash;
        rememberOwnSave(hash); onSaved();
        return hash;
      }} />);
  const pasteBox = <details className="bess-paste"><summary>{framed ? "Paste 24 rows from Excel" : "Paste 24 rows from Excel / CSV"}</summary>
    <p className="bess-note">{framed ? "One row for each hour from 00:00 UTC, with the columns in the order of the table. Nothing is stored until you press Save."
      : `One line per UTC hour 0-23, columns in this order: ${DISPATCH_COLUMNS.map((c) => `${c[1]} (${c[2]})`).join(", ")}. Nothing is saved until you press Save.`}</p>
    <textarea value={paste} rows={6} aria-label="Paste dispatch rows" onChange={(e) => setPaste(e.target.value)} />
    <button type="button" className="fm-btn" onClick={applyPaste} disabled={!paste.trim()}>{framed ? "Put into the table" : "Apply paste to table"}</button>
  </details>;

  if (framed) {
    const inputsOff = readOnly || busy || locked || moved, dated = draft.window ?? data.contract.configuration;
    const dates = (onProject: boolean) => follows && <BatteryDates project={project} contractKey={data.identity.contract_sha256 ?? "none"} typed={typedDates} window={draft.window ?? null}
      batteryLife={num(draft.battery.useful_life_years ?? "") ?? 0} disabled={inputsOff} onProject={onProject} onAccept={takeWindow} onOpen={setDatesOpen} />;
    return <div id="wf-inputs-bess" tabIndex={-1} data-bess-panel="true">
      {page === "project" && dates(true)}
      <div hidden={page !== "battery"} data-search-page="battery">
        {page !== "project" && dates(false)}
        {data.starting_values && !readOnly && <p className="wsf-panel" role="status" data-bess-starting="true">These are example numbers, not prices from the market. Nothing is stored yet. Check them, change what is different, and tick the box at the end.</p>}
        {(moved || locked) && <div className="wsf-alert" role="alert" data-bess-reconcile="true">
          <p>{locked ? "We could not confirm the last save." : "Someone else changed the battery after you started. Nothing was replaced."} Your values stay here.</p>
          {locked && unchanged && <><button type="button" className="fm-btn" data-bess-recheck="true" disabled={busy} onClick={() => void recheck()}>Check again</button>{" "}
            <button type="button" className="fm-btn" data-bess-unlock="true" disabled={busy} onClick={unlockForRetry}>Change and save again</button>{" "}</>}
          <button type="button" className="fm-btn" data-bess-discard="true" onClick={discard}>Use the saved values</button></div>}
        <BatteryInputs key={`${resets}|${project}|${data.identity.scenario_id}|${data.identity.contract_sha256}`} draft={draft as never} edit={(apply) => edit(apply as unknown as (d: Draft) => Draft)} disabled={inputsOff}
          hourly={hourly ? `${isPacked(draft.hours) ? draft.hours.hours : (draft.hours as unknown[]).length} hours` : null}
          everyHour={data.limits.hourly_plan && (!hourly || isPacked(draft.hours)) ? <BatteryHours plan={isPacked(draft.hours) ? draft.hours : null} start={dated.start} end={dated.end} disabled={inputsOff}
            maxBytes={data.limits.max_contract_bytes} present={() => repeated(draft, hoursBetween(dated.start, dated.end))} onUse={(hours) => edit((d) => ({ ...d, hours }))} onBack={() => edit(firstDay)} /> : null}
          years={yearsBetween(dated.start, dated.end)} paste={pasteBox} onOpenProposal={setProposing} />
        {data.starting_values && !readOnly && <label className="wsf-tick"><input type="checkbox" checked={ack} data-bess-ack="true"
          onChange={(e) => { setAck(e.target.checked); if (!e.target.checked) takeWindow(null); /* not taken: nor are the dates accepted for it */ }} /> I checked these hours and prices. Every day uses this plan.</label>}
        {status && status.tone !== "ok" && <div className="wsf-alert" role="alert" data-bess-status={status.tone}><PlainText message={status.text} /></div>}
        <details className="wsf-panel"><summary><strong>What a battery project can do</strong></summary>
          <ul><li>One battery on the grid that buys, stores and sells electricity by your own plan. FINCO does not predict prices and does not look for the best hours.</li>
            <li>Money comes from a senior loan with share capital, or from share capital only. A shareholder loan is not available.</li>
            <li>One project can run for at most {data.run_inputs?.envelope?.max_horizon_years ?? 25} years. Only one battery run is calculated at a time; another one waits until you try again.</li>
            <li>Not available: prices below zero, adding or replacing batteries during operation, energy in the battery at the start or the end, contracts for fixed payments, and a battery together with solar or wind.</li></ul></details>
        <details className="wsf-panel" data-bess-evidence={data.evidence.present ? "present" : "absent"}><summary><strong>What the last run did with the battery</strong></summary>
          {otherScenarioRun && <p data-bess-other-scenario="true">The last run belongs to another scenario.</p>}
          {runStale && <p data-bess-stale="true">The inputs changed after this run.</p>}
          {!data.evidence.present ? <p>No run yet.</p> : <div className="wsf-scroll" role="region" aria-label="Battery by period" tabIndex={0}><table className="wsf-table" data-bess-evidence-table="true">
            <thead><tr><th scope="col">Period to</th><th scope="col" data-kind="number">Hours</th>{lastDayIncluded && <><th scope="col">First hour (UTC)</th><th scope="col">Last hour (UTC)</th></>}{RUN_COLUMNS.map(([k, l]) => <th key={k} scope="col" data-kind="number">{l}</th>)}</tr></thead>
            <tbody>{periods.map((p) => <tr key={String(p.period_index)}><th scope="row">{String(p.cash_date ?? p.period_index)}</th><td data-kind="number">{fmt(p.hours)}</td>{lastDayIncluded && <><td>{hourText(p.first_hour_utc)}</td><td>{hourText(p.last_hour_utc)}</td></>}
              {RUN_COLUMNS.map(([k]) => <td key={k} data-kind="number">{fmt(k === "closing_soh" && p[k] != null ? Number(p[k]) * 100 : p[k])}</td>)}</tr>)}</tbody></table></div>}
        </details>
      </div>
      <div hidden={page !== "costs"} data-search-page="costs">{costEditor}</div>
      <div hidden={page !== "funding"} data-search-page="funding">{data.run_inputs && <BatteryFunding project={project} inputs={data.run_inputs} disabled={readOnly || !data.structure_save} />}</div>
    </div>;
  }

  return (
    <section className="rx-card bess-panel" id="wf-inputs-bess" tabIndex={-1} data-bess-panel="true" aria-label="Storage battery and dispatch inputs">
      <header className="bess-head">
        <h3>Storage · battery, dispatch and prices <span className="bess-badge" data-bess-release="limited-merchant">Limited merchant release</span></h3>
        <p className="bess-note">Explicit user-declared plan. FINCO does not forecast prices or optimise dispatch. Save does not Run.</p>
        {data.starting_values && <p className="bess-warn" role="status" data-bess-starting="true">These are generic illustrative starting values (a 1 MW example scaled linearly to the declared discharge MW), not saved and not market data. Review every number, then confirm below and Save. A Run needs a Saved plan.</p>}
        {(moved || locked) && <div className="bess-warn" role="alert" data-bess-reconcile="true">
          <p>{locked ? "The outcome of your last Save is unresolved." : "These inputs changed elsewhere (another edit, editor or scenario) after you started editing."} Saving is blocked so a competing change is never overwritten or silently adopted. Your typed values are kept below for reference.</p>
          {locked && unchanged && <><button type="button" className="fm-btn" data-bess-recheck="true" disabled={busy} onClick={() => void recheck()}>Check the server again</button>{" "}
            <button type="button" className="fm-btn" data-bess-unlock="true" disabled={busy} onClick={unlockForRetry}>Unlock and retry Save</button>{" "}</>}
          <button type="button" className="fm-btn" data-bess-discard="true" onClick={() => { dirtyRef.current = false; lockedRef.current = false; pendingAttempt.current = null; setUnchanged(false); setDirty(false); setLocked(false); void load(true); }}>Discard my edits and load the current inputs</button>
        </div>}
        {readOnly && <p className="bess-warn" role="note">Read-only — editing is unavailable for this project.</p>}
      </header>
      <details className="bess-scope"><summary>Supported scope and exclusions</summary>
        <ul>{data.supported_scope.map((s) => <li key={s}>{s}</li>)}</ul>
        <p>Not supported (refused with a typed message, never approximated):</p>
        <ul>{data.unsupported.map((u) => <li key={u.code}>{u.label} <code>{u.code}</code></li>)}</ul>
      </details>

      <fieldset disabled={readOnly || busy || locked || moved} className="bess-fieldset">
        <legend>Battery (explicit units)</legend>
        <div className="bess-grid">
          {BATTERY_FIELDS.map(([key, label, unit]) => (
            <label key={key} className="bess-field"><span>{label} <small>{unit}</small></span>
              <input inputMode="decimal" value={draft.battery[key] ?? ""} data-bess-field={key} aria-label={`${label} (${unit})`}
                onChange={(e) => edit((d) => ({ ...d, battery: { ...d.battery, [key]: e.target.value } }))} />
            </label>))}
          <label className="bess-field"><span>Variable O&amp;M <small>EUR/DC MWh</small></span>
            <input inputMode="decimal" value={draft.variableOm} data-bess-field="variable_om" aria-label="Variable O&M (EUR per DC MWh)"
              onChange={(e) => edit((d) => ({ ...d, variableOm: e.target.value }))} /></label>
          <label className="bess-field"><span>Plan source reference <small>text</small></span>
            <input value={draft.sourceRef} data-bess-field="source_ref" aria-label="Plan source reference"
              onChange={(e) => edit((d) => ({ ...d, sourceRef: e.target.value }))} /></label>
        </div>
        <p className="bess-note">Plan window {data.contract.configuration.start} → {data.contract.configuration.end} (UTC, end exclusive) must cover the full operating horizon. Initial and terminal stored energy are fixed at 0 MWh in this release.</p>
      </fieldset>

      <fieldset disabled={readOnly || busy || locked || moved || hourly} className="bess-fieldset">
        <legend>Daily dispatch plan and prices (UTC hour, repeated every day)</legend>
        {hourly ? <p className="bess-warn">An explicit hourly plan ({data.contract.configuration.dispatch_mode}) is kept unchanged when you Save and is not editable in this table.</p> : <>
          <div className="bess-table-scroll"><table className="bess-table" data-bess-dispatch="true">
            <thead><tr><th scope="col">UTC hour</th>{DISPATCH_COLUMNS.map(([k, l, u]) => <th key={k} scope="col">{l}<small> {u}</small></th>)}</tr></thead>
            <tbody>{draft.rows.map((row, i) => <tr key={i}><th scope="row">{String(draft.rowMeta[i].utc_hour).padStart(2, "0")}:00</th>
              {DISPATCH_COLUMNS.map(([key, label, unit]) => <td key={key}><input inputMode="decimal" value={row[key]} data-bess-cell={`${i}:${key}`}
                aria-label={`Hour ${draft.rowMeta[i].utc_hour} ${label} (${unit})`}
                onChange={(e) => edit((d) => ({ ...d, rows: d.rows.map((r, j) => (j === i ? { ...r, [key]: e.target.value } : r)) }))} /></td>)}</tr>)}</tbody>
          </table></div>
          {pasteBox}</>}
      </fieldset>

      <div className="bess-actions">
        {!framed && <button type="button" className="fm-btn fm-btn-primary" onClick={() => void save()} disabled={readOnly || busy || locked || moved || (!dirty && !data.starting_values) || (data.starting_values && !ack)} data-bess-save="true">{busy ? "Saving…" : "Save Storage inputs"}</button>}
        {data.starting_values && !readOnly && <label className="bess-note"><input type="checkbox" checked={ack} data-bess-ack="true" onChange={(e) => setAck(e.target.checked)} /> I reviewed every price, power and efficiency above; they are my inputs, not market data.</label>}
        {dirty && <span className="bess-note" role="status">Unsaved changes</span>}
        {status && <span className={status.tone === "ok" ? "bess-ok" : "bess-err"} role={status.tone === "ok" ? "status" : "alert"} data-bess-status={status.tone}>{status.text}</span>}
      </div>

      {costEditor}
      {data.run_inputs && (
        <section className="bess-run-inputs" aria-label="Storage financing structure and tax used by Run" data-bess-run-inputs="true"
                 data-bess-financing-mode={data.run_inputs.financing_mode}>
          <h4>Financing structure and tax used by Run</h4>
          <dl>
            <dt>Financing structure</dt>
            <dd data-bess-financing-mode-label="true">{data.run_inputs.financing_mode === "ALL_EQUITY"
              ? "All equity (no Senior facility): DSCR, LLCR and PLCR are not applicable"
              : "Senior debt + sponsor equity (no shareholder loan)"}{data.run_inputs.financing_mode_explicit ? "" : " (default)"}</dd>
            <dt>Senior gearing</dt><dd>{data.run_inputs.gearing_pct ?? "not set"} %</dd>
            <dt>Corporate income tax rate</dt>
            <dd data-bess-cit={data.run_inputs.cit_rate_pct ?? "template"}>{data.run_inputs.cit_rate_pct === null
              ? "not entered: enter the rate under Tax and save it before Run (0 % is valid; the template default is not used)" : `${data.run_inputs.cit_rate_pct} % (entered)`}</dd>
            <dt>Cost and tax confirmation</dt>
            <dd data-bess-confirmation-saved={String(data.run_inputs.confirmation_saved)}>{data.run_inputs.confirmation_saved
              ? "saved; Run checks it against the exact current values" : "not yet confirmed: the first Run shows the values to confirm"}</dd>
            {data.run_inputs.envelope && <>
              <dt>Operating envelope</dt>
              <dd data-bess-envelope={data.run_inputs.envelope.id} data-bess-envelope-max-horizon={data.run_inputs.envelope.max_horizon_years}>
                horizon up to {data.run_inputs.envelope.max_horizon_years} years; {data.run_inputs.envelope.max_concurrent_storage_runs_per_process} Storage Run at a time per server process (memory capacity safety for the limited release)</dd>
            </>}
          </dl>
          {data.structure_save && !data.project.read_only && (dirty || locked || costDirty
            ? <p className="rx-note" data-bess-structure-blocked="true">Save or discard the Storage input changes above before changing the financing structure.</p>
            : <BessStructureEditor key={`${project}|${data.identity.composite_hash}`} project={project} save={data.structure_save}
                mode={data.run_inputs.financing_mode} gearing={data.run_inputs.gearing_pct ?? null}
                onSaved={(text) => { setStatus({ tone: "ok", text }); onSaved(); void load(true); }} />)}
          <p className="rx-note">{data.run_inputs.tax_template} Change the structure here (or the gearing under Debt), and the rate under Tax; Save, then Run.</p>
        </section>
      )}
      <section className="bess-evidence" aria-label="Last Run Storage evidence" data-bess-evidence={data.evidence.present ? "present" : "absent"}>
        <h4>Last Run · merchant dispatch evidence {runStale && <span className="bess-badge bess-stale" data-bess-stale="true">STALE — the workbook changed after this Run</span>}</h4>
        {otherScenarioRun && <p className="bess-warn" role="note" data-bess-other-scenario="true">This Last Run belongs to a different scenario ({evidence?.last_run_scenario_id ?? "Base Case"}) than the inputs shown. It is historical evidence, not the result of these inputs.</p>}
        {contractDiffers && !runStale && <p className="bess-note" data-bess-contract-differs="true">The battery contract recorded by this Run differs from the contract shown. Workbook freshness is {evidence?.freshness}.</p>}
        {!data.evidence.present ? <p className="bess-note">No Run yet. Results appear only after a Run; nothing is estimated here.</p> : <div className="bess-table-scroll" role="region" aria-label="Storage dispatch evidence by period" tabIndex={0}>
          <table className="bess-table" data-bess-evidence-table="true"><thead><tr><th scope="col">Period</th><th scope="col">Hours</th>{lastDayIncluded && <><th scope="col">First hour (UTC)</th><th scope="col">Last hour (UTC)</th></>}{EVIDENCE_COLUMNS.map(([k, l]) => <th key={k} scope="col">{l}</th>)}</tr></thead>
            <tbody>{periods.map((p) => <tr key={String(p.period_index)}><th scope="row">{String(p.cash_date ?? p.period_index)}</th><td>{fmt(p.hours)}</td>{lastDayIncluded && <><td>{hourText(p.first_hour_utc)}</td><td>{hourText(p.last_hour_utc)}</td></>}
              {EVIDENCE_COLUMNS.map(([k]) => <td key={k} title={String(p[k] ?? "")}>{fmt(p[k], k)}</td>)}</tr>)}</tbody></table></div>}
        <p className="bess-note">The STALE badge is the canonical workbook freshness (inputs, costs, financing, scenario and Storage contract); the contract-only comparison is shown separately.</p>
        <p className="bess-note">EBITDA, CFADS, debt service, IRR and checks are in Results / Statements / Debt metrics from the same Run. Gross sales and every purchase/auxiliary/network cost are shown separately; no spread is netted.</p>
      </section>
    </section>
  );
}
