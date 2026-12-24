// B1a: the editors that still have their own server writer register it here, so the one Save in the header can call them in
// order. An editor is registered while it is mounted; it keeps its own draft, request and version check. Module state, like the
// Save bridge: one workspace is mounted at a time, and no project value is held here.
import { useEffect, useRef, useSyncExternalStore } from "react";
import type { SaveSupport } from "./capability";
import { madeHere, type JointRequest, type JointResult } from "./oneSave";
import type { StepResult } from "./saveInOrder";

/** `settled`: the saved state was read. "saved" = it holds this draft; "not_saved" = it does not, and the draft is kept. */
export type CheckResult = { kind: "saved"; hash?: string; /** From the server's record of the request. */ recorded?: true } | { kind: "not_saved"; message?: string } | { kind: "unknown"; message: string }
  /** The saved state was read, but there is no longer anything here to compare it with. */
  | { kind: "settled"; message: string; hash?: string; recorded?: true };

export interface SeparateWriter {
  key: string;
  label: string;
  order: number;
  dirty: boolean;
  /** Saved version this editor would send with its request; null while it is reading. */
  hash: string | null;
  /** Only for a document that the server releases apart from its list: it may travel with the others. */
  joins?: boolean;
  /** Why this editor would refuse its Save now; asked before anything of the same Save is sent. */
  refuses?: () => string | null;
  save: () => Promise<StepResult>;
  check: () => Promise<CheckResult>;
}

/** Fixed order of the separate writers, after the combined save. */
export const WRITER_ORDER = {
  singleFields: 1, interestTax: 10, merchantCurve: 20, co2Curve: 21, contracts: 25, costProfile: 30, contingency: 35, costYears: 36, bessContract: 40, bessCosts: 50, scenarios: 55, investors: 60,
} as const;

const writers = new Map<string, () => SeparateWriter>();

export function useSeparateWriter(writer: SeparateWriter | null) {
  const live = useRef(writer); live.current = writer;
  const key = writer?.key ?? null;
  useEffect(() => {
    if (key === null) return undefined;
    const read = () => live.current as SeparateWriter;
    writers.set(key, read);
    return () => { if (writers.get(key) === read) writers.delete(key); };
  }, [key]);
}

export const separateWriter = (key: string): SeparateWriter | null => writers.get(key)?.() ?? null;
export const dirtyWriters = (): SeparateWriter[] =>
  Array.from(writers.values()).map((read) => read()).filter((w) => w.dirty).sort((a, b) => a.order - b.order);

// Versions produced by this page's own confirmed saves. An editor with an open draft may move to such a version without asking:
// the change was made here. Any other new version keeps today's "changed elsewhere" stop.
// Each is kept with the version it was made from: the newest version alone does not say that nothing of someone else lies in between.
const own = new Map<string, Set<string>>();
let from: string | null = null;
/** The next own save starts from this version; the server refuses it when the project is at another one. `null`: not known. */
export const startOwnSave = (hash: string | null) => { from = hash; };
let ordered = false;
/** Set with the frame: only its ordered Save moves open drafts to a version saved by this page. */
export const setOrderedSave = (on: boolean) => { ordered = on; from = null; own.clear(); };
export const rememberOwnSave = (hash: string | null | undefined) => {
  if (!ordered || !hash || !madeHere(hash)) return;
  const starts = own.get(hash) ?? new Set<string>();
  if (from !== null) starts.add(from);
  own.set(hash, starts);
};
export const isOwnSave = (hash: string | null | undefined): boolean => Boolean(hash && own.has(hash));
/** Do only own saves lead from the version `held` to `hash`? */
export function onlyOwnSaves(held: string, hash: string): boolean {
  const seen = new Set<string>(), next = [hash];
  for (let at = next.pop(); at !== undefined; at = next.pop()) {
    if (at === held) return true;
    if (!seen.has(at)) { seen.add(at); next.push(...own.get(at) ?? []); }
  }
  return false;
}

// The combined save lives with the pending changes; the header calls it through this handle.
export interface CombinedSave {
  /** How the server saves the project, version and scenario on the screen. A Save waits while this is loading. */
  support: SaveSupport;
  /** Asks the server again, after a failed answer. */
  ask: () => void;
  /** Why the staged changes cannot be sent now; null when they can. */
  blocked: string | null;
  /** With `joint`: the documents of the open editors travel in the same request. */
  save: (joint?: JointRequest, /** Gets the finished request in place of the Save; nothing is stored. */ instead?: (request: object) => Promise<JointResult>) => Promise<JointResult>;
  check: () => Promise<CheckResult>;
  /** Opens the list of changes. */
  review: () => void;
}
let combined: CombinedSave | null = null;
export const publishCombinedSave = (next: CombinedSave | null) => { combined = next; };
export const combinedSave = () => combined;

/** Sent when a Save is refused because staged values are wrong or missing, so an editor can show every one. */
export const SAVE_TRIED = "finco:save-tried";

// The review's own button uses the same Save as the header.
let headerSave: (() => void) | null = null;
const listeners = new Set<() => void>();
export const publishHeaderSave = (next: (() => void) | null) => { headerSave = next; listeners.forEach((l) => l()); };
export const useHeaderSave = () =>
  useSyncExternalStore((cb) => { listeners.add(cb); return () => { listeners.delete(cb); }; }, () => headerSave, () => null);
