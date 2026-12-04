// FINCO61 — exclusive balancing-cost basis: a presentation-only reading of the server's own rule.
//
// The server forbids a nonzero merchant balancing percentage together with a nonzero per-MWh balancing cost
// (DUAL_BALANCING_COST_BASIS_FORBIDDEN, finco_core/revenue/generation.py).  This module never decides an outcome and never derives an
// economic value: it only compares the TWO canonical scalar inputs the user staged against what is saved, so the review can point at the
// offending rows BEFORE the request, and can name them after a server refusal.  The server stays the authority: when the effective values are
// not knowable here (a project-template per-MWh default is not an entered value), no conflict is claimed and the server validates.
import type { PendingEdit } from "./pendingEdits";

export const BALANCING_PCT_FIELD = "revenue.balancing.merchant_pct";
export const BALANCING_PER_MWH_FIELD = "revenue.balancing.cost_eur_per_mwh";
export const BALANCING_FIELDS: readonly string[] = [BALANCING_PCT_FIELD, BALANCING_PER_MWH_FIELD];
export const DUAL_BASIS_CODE = "DUAL_BALANCING_COST_BASIS_FORBIDDEN";

export const BALANCING_CHOOSE_ONE =
  "Choose one balancing cost method. Both a percentage of spot sales and a per-MWh cost are entered. Set the unused method to 0.";

/** Saved value text of a canonical field (what the inputs read returned), or `undefined` when it is not known. */
export type SavedLookup = (fieldId: string) => string | undefined;

export interface BalancingSide {
  fieldId: string;
  label: string;
  unit: string;
  /** Effective value text (staged when staged, else saved), `null` when unknown. */
  value: string | null;
  staged: boolean;
}

export interface BalancingReading {
  /** `proven`: both scalar inputs are known and positive.  `none`: no conflict is visible.  `server`: the server reported it (values may not be visible here). */
  state: "none" | "proven" | "server";
  pct: BalancingSide;
  perMwh: BalancingSide;
}

export const isPositiveDecimal = (text: string | null | undefined): boolean => {
  if (text === null || text === undefined) return false;
  const trimmed = text.trim().replace(",", ".");
  if (trimmed === "") return false;
  const n = Number(trimmed);
  return Number.isFinite(n) && n > 0;
};

export const isDualBasisMessage = (text: string | undefined | null): boolean => !!text && text.includes(DUAL_BASIS_CODE);

/**
 * Reads the two balancing inputs.  Only an edit to one of them can create a conflict through this review, so with neither staged the
 * reading is `none` unless the server said otherwise.
 */
export function readBalancing(edits: readonly PendingEdit[], saved: SavedLookup | null, serverReported = false): BalancingReading {
  const side = (fieldId: string, label: string, unit: string): BalancingSide => {
    const edit = edits.find((e) => e.key === fieldId);
    const known = saved ? saved(fieldId) : undefined;
    return {
      fieldId, label: edit?.label || label, unit: edit?.unit || unit,
      value: edit ? edit.value : known === undefined ? null : known, staged: !!edit,
    };
  };
  const pct = side(BALANCING_PCT_FIELD, "Merchant balancing", "% of spot sales");
  const perMwh = side(BALANCING_PER_MWH_FIELD, "Balancing cost", "EUR/MWh");
  const anyStaged = pct.staged || perMwh.staged;
  const proven = anyStaged && isPositiveDecimal(pct.value) && isPositiveDecimal(perMwh.value);
  return { state: proven ? "proven" : serverReported ? "server" : "none", pct, perMwh };
}

export interface BalancingResolution {
  /** Which basis is kept. */
  keep: "pct" | "perMwh";
  /** The canonical field the explicit zero is staged on. */
  zeroField: string;
  label: string;
}

/** The two explicit corrections.  Each one only stages "0" on the unused basis: the user sees it as an ordinary staged edit and nothing is saved. */
export function balancingResolutions(reading: BalancingReading): BalancingResolution[] {
  const show = (side: BalancingSide) => (side.value !== null && side.value.trim() !== "" ? `${side.value} ${side.unit}` : side.label);
  return [
    { keep: "pct", zeroField: BALANCING_PER_MWH_FIELD, label: `Keep ${show(reading.pct)}` },
    { keep: "perMwh", zeroField: BALANCING_PCT_FIELD, label: `Keep ${show(reading.perMwh)}` },
  ];
}

/** Rows that carry the conflict (used to mark them in the review and to focus the first one). */
export const balancingConflictKeys = (reading: BalancingReading): string[] =>
  reading.state === "none" ? [] : [reading.pct.fieldId, reading.perMwh.fieldId];
