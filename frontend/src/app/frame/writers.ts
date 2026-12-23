// B1a: the editors that still have their own server writer register it here, so the one Save in the header can call them in
// order. An editor is registered while it is mounted; it keeps its own draft, request and version check. Module state, like the
// Save bridge: one workspace is mounted at a time, and no project value is held here.
import { useEffect, useRef, useSyncExternalStore } from "react";
import type { JointRequest, JointResult } from "./oneSave";
import type { StepResult } from "./saveInOrder";

/** `settled`: the saved state was read. "saved" = it holds this draft; "not_saved" = it does not, and the draft is kept. */
export type CheckResult = { kind: "saved"; hash?: string } | { kind: "not_saved"; message?: string } | { kind: "unknown"; message: string }
  /** The saved state was read, but there is no longer anything here to compare it with. */
  | { kind: "settled"; message: string };

export interface SeparateWriter {
  key: string;
  label: string;
  order: number;
  dirty: boolean;
  /** Saved version this editor would send with its request; null while it is reading. */
  hash: string | null;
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
const own = new Set<string>();
let ordered = false;
/** Set with the frame: only its ordered Save moves open drafts to a version saved by this page. */
export const setOrderedSave = (on: boolean) => { ordered = on; own.clear(); };
export const rememberOwnSave = (hash: string | null | undefined) => { if (ordered && hash) own.add(hash); };
export const isOwnSave = (hash: string | null | undefined): boolean => Boolean(hash && own.has(hash));

// The combined save lives with the pending changes; the header calls it through this handle.
export interface CombinedSave {
  /** False until the server has said how to save; a Save pressed before that waits. */
  ready: boolean;
  /** Why the staged changes cannot be sent now; null when they can. */
  blocked: string | null;
  /** With `joint`: the documents of the open editors travel in the same request. */
  save: (joint?: JointRequest) => Promise<JointResult>;
  /** The documents this server stores in the same request; empty for a server that does not know the joint Save. */
  joins: readonly string[];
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
