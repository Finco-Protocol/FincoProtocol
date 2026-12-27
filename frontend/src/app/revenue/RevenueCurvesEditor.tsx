// FINCO57: Annual Merchant & CO2 Certificate Price Curve Editor (Solar & Wind).
// Server-authoritative calendar years, phases, CAS/CSRF, paste (no formula eval),
// explicit clear/replace confirmation, and unresolved-lock readback reconciliation.

import { inJointSave, sendSave } from "../frame/oneSave";
import { useCallback, useEffect, useMemo, useRef, useState } from "react";
import { parseCellPrice, parsePastedAnnualPrices } from "./curvePaste";
import {
  StatusNote, useCanonicalRead, useReportDirty, useReportPending, useSingleFlight, useUnresolvedLock,
  type StatusMessage,
} from "../workflow/workflowShared";
import { keepTyped, type Values } from "../frame/keepTyped";
import { useFramed } from "../frame/layout";
import { PricePaste } from "../frame/PricePaste";
import type { StepResult } from "../frame/saveInOrder";
import { type CheckResult, rememberOwnSave, useSeparateWriter, WRITER_ORDER } from "../frame/writers";

interface CurveYearRow {
  year: number;
  phase: "pre_ppa" | "ppa_only" | "ppa_and_residual_merchant" | "post_ppa_merchant";
  ppa_active: boolean;
  residual_merchant: boolean;
  merchant_required: boolean;
  is_partial_year: boolean;
  operating_days: number;
  merchant_saved_eur_mwh: number | null;
  merchant_fallback_eur_mwh: number | null;
  merchant_last_run_eur_mwh: number | null;
  co2_saved_eur_mwh: number | null;
  co2_last_run_eur_mwh: number | null;
}

interface CurvesProjection {
  applicable: boolean;
  reason?: string;
  protected_reference?: boolean;
  project_type?: string;
  calendar_mode?: string;
  date_authority_version?: string;
  cod_date?: string;
  horizon_years?: number;
  ppa_term_years?: number;
  ppa_production_share_pct?: number;
  scope?: {
    label: string;
    scenario_id: string | null;
    is_base_case: boolean;
    merchant_overridden: boolean;
    co2_overridden: boolean;
  };
  multistream_active?: boolean;
  merchant?: {
    authority: string;
    has_saved_schedule: boolean;
    saved_years_count: number;
    required_years: number[];
    missing_early_years: number[];
    uncovered_trailing_years: number[];
    trailing_fallback_note: string;
    raw_json: string;
  };
  co2?: {
    enabled: boolean;
    mode: "scalar" | "annual_schedule";
    scalar_eur_mwh: number;
    has_saved_schedule: boolean;
    unit_note: string;
    all_operating_years: number[];
    raw_schedule_json: string;
  };
  rows?: CurveYearRow[];
  freshness?: { state: string; is_stale: boolean };
  last_run?: {
    available: boolean;
    merchant_mode?: string;
    co2_enabled?: boolean;
    co2_mode?: string;
    totals?: Record<string, number>;
  };
  base_token?: string;
}

interface SaveEnvelope {
  url: string;
  method: string;
  csrf_token: string;
  content_hash: string;
  workbook_version: string;
  base_token: string;
}

interface CurvesApiResponse {
  ok: boolean;
  curves: CurvesProjection;
  save?: SaveEnvelope;
  code?: string;
  message?: string;
}

type ConfirmAction = null | "clear-merchant" | "inherit-merchant" | "clear-co2" | "inherit-co2" | "switch-co2-scalar" | "switch-co2-schedule";

const PHASE_LABEL: Record<CurveYearRow["phase"], string> = {
  pre_ppa: "Pre-PPA (100% PPA)",
  ppa_only: "Contracted PPA (100% PPA)",
  ppa_and_residual_merchant: "PPA + residual merchant",
  post_ppa_merchant: "Post-PPA merchant",
};

function fmtPrice(v: number | null | undefined): string {
  if (v === null || v === undefined || !Number.isFinite(v)) return "—";
  return v.toFixed(4).replace(/\.?0+$/, (m) => (m === "." ? "" : m));
}

function fmtKeur(v: number | undefined): string {
  if (v === undefined || !Number.isFinite(v)) return "—";
  return v.toLocaleString("en-US", { minimumFractionDigits: 2, maximumFractionDigits: 2 });
}

async function fetchRevenueCurves(project: string): Promise<CurvesApiResponse> {
  const response = await fetch(`/v2/model-react/revenue/curves?project=${encodeURIComponent(project)}`, {
    credentials: "same-origin",
    headers: { Accept: "application/json" },
  });
  const body = (await response.json()) as CurvesApiResponse;
  if (!response.ok || !body.ok) {
    throw new Error(body.message || "Could not load annual revenue schedules.");
  }
  return body;
}

function initialMerchantDraft(curves: CurvesProjection): Record<number, string> {
  const out: Record<number, string> = {};
  for (const row of curves.rows ?? []) {
    if (!row.merchant_required) continue;
    out[row.year] = row.merchant_saved_eur_mwh !== null ? String(row.merchant_saved_eur_mwh) : "";
  }
  return out;
}

function initialCo2Draft(curves: CurvesProjection): {
  enabled: boolean;
  mode: "scalar" | "annual_schedule";
  scalar: string;
  schedule: Record<number, string>;
} {
  const co2 = curves.co2;
  const enabled = Boolean(co2?.enabled);
  const mode = co2?.mode === "annual_schedule" ? "annual_schedule" : "scalar";
  const scalar = String(co2?.scalar_eur_mwh ?? 0);
  const schedule: Record<number, string> = {};
  for (const row of curves.rows ?? []) {
    schedule[row.year] = mode === "annual_schedule" && row.co2_saved_eur_mwh !== null ? String(row.co2_saved_eur_mwh) : "";
  }
  return { enabled, mode, scalar, schedule };
}

type Co2Draft = ReturnType<typeof initialCo2Draft>;
const co2Values = (d: Co2Draft): Values => ({ enabled: String(d.enabled), mode: d.mode, scalar: d.scalar, ...d.schedule });
const co2FromValues = ({ enabled, mode, scalar, ...schedule }: Values): Co2Draft =>
  ({ enabled: enabled === "true", mode: mode === "annual_schedule" ? "annual_schedule" : "scalar", scalar: scalar ?? "", schedule: schedule as Record<number, string> });

const sameNumber = (a: string, b: string) => {
  const x = parseCellPrice(a), y = parseCellPrice(b);
  return x.ok && y.ok ? x.value === y.value : a.trim() === b.trim();
};
const sameValues = (a: Record<number, string>, b: Record<number, string>) =>
  Array.from(new Set([...Object.keys(a), ...Object.keys(b)])).every((y) => sameNumber(a[Number(y)] ?? "", b[Number(y)] ?? ""));
/** Only the part the chosen mode stores is compared. */
const sameCo2 = (a: ReturnType<typeof initialCo2Draft>, b: ReturnType<typeof initialCo2Draft>) =>
  a.enabled === b.enabled && a.mode === b.mode && (a.mode === "scalar" ? sameNumber(a.scalar, b.scalar) : sameValues(a.schedule, b.schedule));

export function RevenueCurvesEditor({
  project,
  protectedReference,
  reloadKey = 0,
  onSaved,
}: {
  project: string;
  protectedReference: boolean;
  reloadKey?: number;
  onSaved?: () => void;
}) {
  const fetcher = useCallback(() => fetchRevenueCurves(project), [project]);
  const read = useCanonicalRead<CurvesApiResponse>(fetcher, [project], [reloadKey]);
  const [liveResponse, setLiveResponse] = useState<CurvesApiResponse | null>(null);
  const activeResponse = liveResponse ?? (read.state === "ready" ? read.data : null);
  const curves = activeResponse?.curves ?? null;
  const saveEnv = activeResponse?.save ?? null;

  const [merchantDraft, setMerchantDraft] = useState<Record<number, string>>({});
  const [merchantBaseline, setMerchantBaseline] = useState<Record<number, string>>({});
  const [merchantOpen, setMerchantOpen] = useState(false);
  const [merchantPasteOpen, setMerchantPasteOpen] = useState(false);
  const [merchantPasteText, setMerchantPasteText] = useState("");
  const [merchantPasteError, setMerchantPasteError] = useState<string | null>(null);

  const [co2Enabled, setCo2Enabled] = useState(false);
  const [co2Mode, setCo2Mode] = useState<"scalar" | "annual_schedule">("scalar");
  const [co2Scalar, setCo2Scalar] = useState("0");
  const [co2Schedule, setCo2Schedule] = useState<Record<number, string>>({});
  const [co2Baseline, setCo2Baseline] = useState<{
    enabled: boolean;
    mode: "scalar" | "annual_schedule";
    scalar: string;
    schedule: Record<number, string>;
  } | null>(null);
  const [co2Open, setCo2Open] = useState(false);
  const [co2PasteOpen, setCo2PasteOpen] = useState(false);
  const [co2PasteText, setCo2PasteText] = useState("");
  const [co2PasteError, setCo2PasteError] = useState<string | null>(null);

  const [confirmAction, setConfirmAction] = useState<ConfirmAction>(null);
  const [status, setStatus] = useState<StatusMessage | null>(null);
  const [inFlight, setInFlight] = useState<string | null>(null);
  const [locked, setLocked] = useUnresolvedLock("revenue-curves");
  const [scopeKey, setScopeKey] = useState<string>("");
  const framed = useFramed();
  const singleFlight = useSingleFlight();
  const co2Flight = useSingleFlight();        // both price lists can travel in one joint Save
  const clash = useRef(false);

  // Reset on project switch
  useEffect(() => {
    setLiveResponse(null);
    setMerchantDraft({});
    setMerchantBaseline({});
    setMerchantOpen(false);
    setCo2Baseline(null);
    setCo2Open(false);
    setConfirmAction(null);
    setStatus(null);
    clash.current = false;
    setScopeKey("");
  }, [project]);

  const readyReadData = read.state === "ready" ? read.data : null;
  useEffect(() => {
    if (readyReadData) {
      setLiveResponse(readyReadData);
    }
  }, [readyReadData]);

  const merchantDirty = useMemo(() => {
    const years = new Set([...Object.keys(merchantDraft), ...Object.keys(merchantBaseline)]);
    let count = 0;
    for (const y of years) {
      if ((merchantDraft[Number(y)] ?? "") !== (merchantBaseline[Number(y)] ?? "")) count += 1;
    }
    return count;
  }, [merchantDraft, merchantBaseline]);

  const co2Dirty = useMemo(() => {
    if (!co2Baseline) return 0;
    let count = 0;
    if (co2Enabled !== co2Baseline.enabled) count += 1;
    if (co2Mode !== co2Baseline.mode) count += 1;
    if (co2Scalar !== co2Baseline.scalar) count += 1;
    const years = new Set([...Object.keys(co2Schedule), ...Object.keys(co2Baseline.schedule)]);
    for (const y of years) {
      if ((co2Schedule[Number(y)] ?? "") !== (co2Baseline.schedule[Number(y)] ?? "")) count += 1;
    }
    return count;
  }, [co2Baseline, co2Enabled, co2Mode, co2Scalar, co2Schedule]);

  const acceptMerchant = (next: Record<number, string>) => { setMerchantBaseline(next); setMerchantDraft(next); };
  const acceptCo2 = (next: ReturnType<typeof initialCo2Draft>) => {
    setCo2Baseline(next);
    setCo2Enabled(next.enabled);
    setCo2Mode(next.mode);
    setCo2Scalar(next.scalar);
    setCo2Schedule(next.schedule);
  };

  // Initialize or detect baseline change on server reload/scenario switch (never silently rebase unsaved drafts).
  useEffect(() => {
    if (!curves || !curves.applicable) return;
    const nextScopeKey = `${project}:${curves.scope?.scenario_id ?? "base"}`;
    const nextMerch = initialMerchantDraft(curves);
    const nextCo2 = initialCo2Draft(curves);
    const merchMoved = JSON.stringify(nextMerch) !== JSON.stringify(merchantBaseline);
    const co2Moved = co2Baseline !== null && JSON.stringify(nextCo2) !== JSON.stringify(co2Baseline);

    if (scopeKey !== nextScopeKey || co2Baseline === null) {
      setScopeKey(nextScopeKey);
      setMerchantBaseline(nextMerch);
      setMerchantDraft(nextMerch);
      setCo2Baseline(nextCo2);
      setCo2Enabled(nextCo2.enabled);
      setCo2Mode(nextCo2.mode);
      setCo2Scalar(nextCo2.scalar);
      setCo2Schedule(nextCo2.schedule);
      setConfirmAction(null);
      return;
    }

    if (framed && (merchMoved || co2Moved)) {
      // Typed prices are never replaced. Where someone else saved another value for the same entry, saving waits until it was seen.
      const clashes: string[] = [];
      if (merchMoved) {
        const kept = keepTyped(merchantBaseline, merchantDraft, nextMerch, sameNumber);
        clashes.push(...kept.clashes.map((year) => `${year}: ${nextMerch[Number(year)] || "empty"}`));
        setMerchantBaseline(nextMerch); setMerchantDraft(kept.values as Record<number, string>);
      }
      if (co2Moved && co2Baseline) {
        const saved = co2Values(nextCo2);
        const kept = keepTyped(co2Values(co2Baseline), co2Values({ enabled: co2Enabled, mode: co2Mode, scalar: co2Scalar, schedule: co2Schedule }), saved, sameNumber);
        const words: Record<string, string> = { enabled: "CO2 on or off", mode: "CO2 price type", scalar: "CO2 price" };
        clashes.push(...kept.clashes.map((key) => `${words[key] ?? `CO2 ${key}`}: ${saved[key] || "empty"}`));
        const next = co2FromValues(kept.values);
        setCo2Baseline(nextCo2); setCo2Enabled(next.enabled); setCo2Mode(next.mode); setCo2Scalar(next.scalar); setCo2Schedule(next.schedule);
      }
      if (clashes.length) {
        clash.current = true;
        setLocked(true);
        setStatus({ tone: "conflict", text: `Someone else changed these prices. Your prices are kept and not saved. Saved now: ${clashes.slice(0, 5).join("; ")}${clashes.length > 5 ? `; and ${clashes.length - 5} more` : ""}.` });
      }
      setConfirmAction(null);
      return;
    }

    if (merchMoved || co2Moved) {
      if ((merchMoved && merchantDirty > 0) || (co2Moved && co2Dirty > 0)) {
        setStatus({
          tone: "conflict",
          text: "Saved merchant or CO2 schedules changed on the server while you had unsaved edits. Reloaded values are shown; review before editing.",
        });
      }
      acceptMerchant(nextMerch);
      acceptCo2(nextCo2);
      setConfirmAction(null);
    }
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [curves, project]);

  const rows = curves?.rows ?? [];
  const requiredMerchantYears = curves?.merchant?.required_years ?? [];
  const allOperatingYears = curves?.co2?.all_operating_years ?? [];

  const merchantValidation = useMemo(() => {
    const errs: Record<number, string> = {};
    for (const yr of requiredMerchantYears) {
      const parsed = parseCellPrice(merchantDraft[yr] ?? "");
      if (!parsed.ok) errs[yr] = parsed.message;
    }
    return errs;
  }, [merchantDraft, requiredMerchantYears]);

  const co2Validation = useMemo(() => {
    const errs: Record<number | string, string> = {};
    if (co2Mode === "scalar") {
      const parsed = parseCellPrice(co2Scalar);
      if (!parsed.ok) errs.scalar = parsed.message;
    } else {
      for (const yr of allOperatingYears) {
        const parsed = parseCellPrice(co2Schedule[yr] ?? "");
        if (!parsed.ok) errs[yr] = parsed.message;
      }
    }
    return errs;
  }, [co2Mode, co2Scalar, co2Schedule, allOperatingYears]);

  useReportDirty("revenue-curves", merchantDirty + co2Dirty);
  useReportPending("revenue-curves", inFlight !== null || locked);

  // The two schedules are two server writes. The hooks come before the early returns; the functions are set below.
  const writes = useRef<{ merchant: () => Promise<StepResult>; co2: () => Promise<StepResult> } | null>(null);
  /** What was sent, so that a check compares the saved prices with it and not with the open form. */
  const sent = useRef<{ merchant?: Record<number, string>; co2?: Co2Draft }>({});
  const notReady = async (): Promise<StepResult> => ({ kind: "refused",
    message: locked ? "The saved prices changed. Look at them on the Revenue page first." : "The price schedules cannot be saved now." });
  const checkTarget = async (target: "merchant" | "co2"): Promise<CheckResult> => {
    let latest: CurvesApiResponse;
    try { latest = await fetchRevenueCurves(project); } catch { return { kind: "unknown", message: "The saved prices could not be read." }; }
    const stored = target === "merchant"
      ? sent.current.merchant !== undefined && sameValues(initialMerchantDraft(latest.curves), sent.current.merchant)
      : sent.current.co2 !== undefined && sameCo2(initialCo2Draft(latest.curves), sent.current.co2);
    // A price that someone else changed stays closed until it was seen, whatever became of our own request.
    if (stored || !clash.current) { clash.current = false; setLocked(false); setStatus(null); }
    if (stored) { rememberOwnSave(latest.save?.content_hash); if (target === "merchant") acceptMerchant(initialMerchantDraft(latest.curves)); else acceptCo2(initialCo2Draft(latest.curves)); }
    setLiveResponse(latest);
    if (stored) { onSaved?.(); return { kind: "saved", hash: latest.save?.content_hash }; }
    return { kind: "not_saved" };
  };
  useSeparateWriter(framed ? {
    key: "revenue-curves:merchant", label: "Revenue", order: WRITER_ORDER.merchantCurve, dirty: merchantDirty > 0, hash: saveEnv?.content_hash ?? null,
    save: () => (writes.current?.merchant ?? notReady)(), check: () => checkTarget("merchant"),
  } : null);
  useSeparateWriter(framed ? {
    key: "revenue-curves:co2", label: "Revenue", order: WRITER_ORDER.co2Curve, dirty: co2Dirty > 0, hash: saveEnv?.content_hash ?? null,
    save: () => (writes.current?.co2 ?? notReady)(), check: () => checkTarget("co2"),
  } : null);

  if (read.state === "loading" && !curves) {
    return <p className="rx-note" role="status">Loading annual merchant &amp; CO2 schedules…</p>;
  }
  if (read.state === "error" && !curves) {
    return (
      <div className="rx-card" data-revenue-curves-editor="error">
        <h2>Annual Merchant &amp; CO2 Price Curves</h2>
        <p className="rx-note" role="alert">{read.message}</p>
      </div>
    );
  }
  if (!curves || !curves.applicable) {
    return null;
  }

  const isProtected = Boolean(protectedReference || curves.protected_reference);
  const multistreamActive = Boolean(curves.multistream_active);
  const merchantLocked = isProtected || multistreamActive || locked || inFlight !== null;
  const co2Locked = isProtected || locked || inFlight !== null;
  const isMerchantExpanded = merchantOpen || merchantDirty > 0 || locked;
  const isCo2Expanded = co2Open || co2Dirty > 0 || locked;

  async function commitCurveUpdate(
    target: "merchant" | "co2",
    action: "save" | "clear" | "inherit",
    payloadBody: Record<string, unknown>,
  ): Promise<StepResult> {
    if (!saveEnv || locked || inFlight !== null) return notReady();
    return await (target === "co2" && inJointSave("revenue-curves:co2") ? co2Flight : singleFlight)(async (): Promise<StepResult> => {
      setInFlight(target);
      setStatus(null);
      setConfirmAction(null);
      try {
        const response = await sendSave({
          key: `revenue-curves:${target}`, hash: saveEnv.content_hash, url: saveEnv.url,
          fields: { workspace_document: { key: target === "merchant" ? "merchant_curve" : "co2_curve", value: JSON.stringify({ action, ...payloadBody }), base_token: saveEnv.base_token } },
          saved: () => fetchRevenueCurves(project),           // this route answers with the stored prices
          init: {
          method: "POST",
          credentials: "same-origin",
          headers: { "Content-Type": "application/json", Accept: "application/json" },
          body: JSON.stringify({
            project,
            csrf_token: saveEnv.csrf_token,
            content_hash: saveEnv.content_hash,
            workbook_version: saveEnv.workbook_version,
            scenario_id: curves?.scope?.scenario_id ?? null,
            base_token: saveEnv.base_token,
            target,
            action,
            ...payloadBody,
          }) },
        });

        let body: CurvesApiResponse | null = null;
        try {
          body = (await response.json()) as CurvesApiResponse;
        } catch {
          body = null;
        }

        if (response.ok && body?.ok && body.curves) {
          setLiveResponse(body);
          // The saved schedule is accepted. With the frame, an open draft of the other schedule stays open.
          if (!framed || target === "merchant") acceptMerchant(initialMerchantDraft(body.curves));
          if (!framed || target === "co2") acceptCo2(initialCo2Draft(body.curves));
          rememberOwnSave(body.save?.content_hash);
          setStatus({
            tone: "ok",
            text: `${target === "merchant" ? "Merchant curve" : "CO2 certificate schedule"} saved to working inputs. Run the model to update results.`,
          });
          onSaved?.();
          return { kind: "saved", hash: body.save?.content_hash };
        }

        if (response.status >= 500 || !body || (response.ok && (!body.ok || !body.curves))) {
          setLocked(true);
          try {
            const readback = await fetchRevenueCurves(project);
            setLiveResponse(readback);
            setStatus({
              tone: "conflict",
              text: "Server response was uncertain (5xx or malformed payload). Authoritative readback completed — compare the reloaded saved state below and acknowledge before retrying.",
            });
          } catch {
            setStatus({
              tone: "conflict",
              text: "Server response was uncertain and readback failed. Reload the page to reconcile saved schedules before editing.",
            });
          }
          return { kind: "unknown", message: "We could not confirm the price schedules." };
        }

        if (response.status === 409 && framed) {
          // The typed prices stay. The read below brings the new version; a price changed on both sides locks the form until it was seen.
          const message = "The project was changed by someone else. Your prices are kept. Check them on the Revenue page and save again.";
          setStatus({ tone: "conflict", text: message });
          try { setLiveResponse(await fetchRevenueCurves(project)); } catch { setLocked(true); }
          return { kind: "refused", message };
        }

        if (response.status === 409) {
          setLocked(true);
          try {
            const readback = await fetchRevenueCurves(project);
            setLiveResponse(readback);
          } catch {
            // keep lock
          }
          setStatus({
            tone: "conflict",
            text: body.message || "Saved state changed on the server. Reloaded latest schedules; review and acknowledge before saving.",
          });
          return { kind: "refused", message: body.message || "Saved state changed on the server." };
        }

        setStatus({
          tone: "error",
          text: body.message || "Validation failed; nothing was saved.",
        });
        return { kind: "refused", message: body.message || "Validation failed; nothing was saved." };
      } catch {
        setLocked(true);
        try {
          const readback = await fetchRevenueCurves(project);
          setLiveResponse(readback);
          setStatus({
            tone: "conflict",
            text: "Network outcome was uncertain. Authoritative readback completed — review current saved values and acknowledge before retrying.",
          });
        } catch {
          setStatus({
            tone: "conflict",
            text: "Network outcome was uncertain and readback could not complete. Reload to verify saved schedules.",
          });
        }
        return { kind: "unknown", message: "We could not confirm the price schedules." };
      } finally {
        setInFlight(null);
      }
    }) ?? notReady();
  }

  function handleApplyPaste(target: "merchant" | "co2") {
    if (target === "merchant") {
      const outcome = parsePastedAnnualPrices(merchantPasteText, requiredMerchantYears);
      if (!outcome.ok) {
        setMerchantPasteError(outcome.message);
        return;
      }
      setMerchantPasteError(null);
      setMerchantDraft((prev) => ({ ...prev, ...outcome.values }));
      setMerchantPasteOpen(false);
      setMerchantPasteText("");
      setStatus({
        tone: "ok",
        text: `Loaded ${outcome.count} merchant price row(s) into Draft.${framed ? "" : " Click Save merchant curve to persist."}`,
      });
    } else {
      const outcome = parsePastedAnnualPrices(co2PasteText, allOperatingYears);
      if (!outcome.ok) {
        setCo2PasteError(outcome.message);
        return;
      }
      setCo2PasteError(null);
      setCo2Mode("annual_schedule");
      setCo2Schedule((prev) => ({ ...prev, ...outcome.values }));
      setCo2PasteOpen(false);
      setCo2PasteText("");
      setStatus({
        tone: "ok",
        text: `Loaded ${outcome.count} CO2 price row(s) into Draft.${framed ? "" : " Click Save CO2 settings to persist."}`,
      });
    }
  }

  async function handleSaveMerchant(): Promise<StepResult> {
    if (Object.keys(merchantValidation).length > 0) {
      const message = "Enter valid non-negative prices for every required merchant year before saving.";
      setStatus({ tone: "error", text: message });
      return { kind: "refused", message };
    }
    const points = requiredMerchantYears.map((yr) => {
      const parsed = parseCellPrice(merchantDraft[yr] ?? "");
      return { year: yr, price_eur_mwh: parsed.ok ? parsed.value : 0 };
    });
    sent.current.merchant = { ...merchantDraft };
    return commitCurveUpdate("merchant", "save", { points });
  }

  async function handleSaveCo2(): Promise<StepResult> {
    if (Object.keys(co2Validation).length > 0) {
      const message = "Fix CO2 price validation errors before saving.";
      setStatus({ tone: "error", text: message });
      return { kind: "refused", message };
    }
    sent.current.co2 = { enabled: co2Enabled, mode: co2Mode, scalar: co2Scalar, schedule: { ...co2Schedule } };
    if (co2Mode === "scalar") {
      const parsed = parseCellPrice(co2Scalar);
      return commitCurveUpdate("co2", "save", {
        co2_enabled: co2Enabled,
        co2_mode: "scalar",
        co2_scalar_eur_mwh: parsed.ok ? parsed.value : 0,
      });
    } else {
      const points = allOperatingYears.map((yr) => {
        const parsed = parseCellPrice(co2Schedule[yr] ?? "");
        return { year: yr, price_eur_mwh: parsed.ok ? parsed.value : 0 };
      });
      return commitCurveUpdate("co2", "save", {
        co2_enabled: co2Enabled,
        co2_mode: "annual_schedule",
        points,
      });
    }
  }

  writes.current = { merchant: handleSaveMerchant, co2: handleSaveCo2 };

  function handleAcknowledgeUnlock() {
    clash.current = false;
    setLocked(false);
    setStatus(null);
    read.reload();
  }

  return (
    <section className="rx-card wf-curves-shell" data-revenue-curves-editor="true" aria-label="Annual Merchant and CO2 Price Curves">
      <div className="wf-stream-head">
        <div>
          <h3>Annual Merchant &amp; CO2 Price Curves</h3>
          <p className="rx-note">
            Scope: <strong>{curves.scope?.label ?? "Project inputs / Base"}</strong>
            {!framed && <>{" · "}Calendar: <code>{curves.date_authority_version}</code></>}
            {framed ? "" : " · Saves separately from Save All; Save never runs the model."}
          </p>
        </div>
        <div className="wf-curves-badges">
          {curves.freshness && (
            <span className="wf-class" data-curves-freshness={curves.freshness.state}>
              {framed ? (curves.freshness.state === "CURRENT" ? "Used in the last run" : curves.freshness.state === "NOT_RUN" ? "Not run yet" : "Changed after the last run") : <>Last Run: {curves.freshness.state}</>}
            </span>
          )}
          {(merchantDirty > 0 || co2Dirty > 0) && (
            <span className="wf-dirty" data-curves-dirty={merchantDirty + co2Dirty}>
              Unsaved draft ({merchantDirty + co2Dirty})
            </span>
          )}
        </div>
      </div>

      {isProtected && (
        <p className="rx-note" role="status" data-curves-readonly="protected">
          Protected template project is read-only. Create an editable copy to change annual merchant or CO2 curves.
        </p>
      )}

      {locked && (
        <div className="fm-info-note wf-status" role="alert" data-tone="conflict" data-curves-unresolved-lock="true">
          <span>{framed ? "The saved prices changed. Saving again replaces them with yours. " : "Unresolved save outcome locked to prevent blind retry. Review the saved values below. "}</span>
          <button type="button" className="fm-btn" data-curves-ack-unlock="true" onClick={handleAcknowledgeUnlock}>
            {framed ? "Continue with my prices" : "Acknowledge & reload"}
          </button>
        </div>
      )}

      <StatusNote status={status} />
      {framed && ((merchantPasteOpen && !merchantLocked) || (co2PasteOpen && !co2Locked)) && <PricePaste only={merchantPasteOpen ? "merchant" : "co2"}
        years={{ merchant: merchantLocked ? [] : requiredMerchantYears, co2: allOperatingYears }} now={{ merchant: merchantDraft, co2: co2Schedule }}
        onCancel={() => { setMerchantPasteOpen(false); setCo2PasteOpen(false); }}
        onApply={(values) => {
          if (values.merchant) { setMerchantDraft((prev) => ({ ...prev, ...values.merchant })); setMerchantOpen(true); }
          if (values.co2) { setCo2Mode("annual_schedule"); setCo2Schedule((prev) => ({ ...prev, ...values.co2 })); }
          setMerchantPasteOpen(false); setCo2PasteOpen(false);
          setStatus({ tone: "ok", text: "The prices are entered and not saved yet." });
        }} />}

      {curves.last_run?.available && curves.last_run.totals && (
        <div className="wf-curves-lastrun-bar" data-curves-lastrun-summary="true">
          <span><strong>Last Run Totals (kEUR):</strong></span>
          <span>PPA: {fmtKeur(curves.last_run.totals.ppa_revenue_keur)}</span>
          <span>Merchant: {fmtKeur(curves.last_run.totals.gross_merchant_revenue_keur)}</span>
          <span>CO2: {fmtKeur(curves.last_run.totals.co2_certificate_revenue_keur)}</span>
          <span>Net Revenue: {fmtKeur(curves.last_run.totals.net_revenue_keur)}</span>
        </div>
      )}

      {/* ── Merchant Price Curve Panel ── */}
      <div className="wf-stream" data-merchant-curve-panel="true">
        <div className="wf-curves-summary-row">
          <div>
            <h4>1. Annual Merchant Price Curve (Nominal EUR/MWh)</h4>
            <p className="wf-hint">
              {curves.merchant?.has_saved_schedule
                ? `Saved curve covers ${curves.merchant.saved_years_count} of ${requiredMerchantYears.length} required merchant ${requiredMerchantYears.length === 1 ? "year" : "years"}. Explicit 0 is valid.`
                : `No saved calendar-year merchant curve (${requiredMerchantYears.length} ${requiredMerchantYears.length === 1 ? "year" : "years"} with merchant exposure). Uses project fallback price until saved.`}
            </p>
          </div>
          <button
            type="button"
            className="fm-btn"
            data-merchant-toggle="true"
            aria-expanded={isMerchantExpanded}
            aria-controls="wf-merchant-curve-body"
            onClick={() => setMerchantOpen((v) => !v)}
          >
            {isMerchantExpanded ? "Hide merchant curve" : "Edit / view merchant curve"}
          </button>
        </div>

        <div id="wf-merchant-curve-body" className="wf-stream-body" hidden={!isMerchantExpanded}>
          <div className="wf-stream-head">
            <p className="wf-hint">
              Explicit nominal EUR/MWh by calendar year (never re-escalated). Required for all years with residual or post-PPA merchant generation ({requiredMerchantYears.length} year(s)). Explicit 0 is valid.
            </p>
            <div className="wf-stream-actions">
              {!merchantLocked && requiredMerchantYears.length > 0 && (
                <button
                  type="button"
                  className="fm-btn"
                  data-merchant-paste-toggle="true"
                  onClick={() => { setMerchantPasteOpen((v) => !v); setMerchantPasteError(null); }}
                >
                  {framed ? "Paste from Excel" : merchantPasteOpen ? "Close paste" : "Paste TSV / CSV"}
                </button>
              )}
              {!merchantLocked && merchantDirty > 0 && (
                <button
                  type="button"
                  className="fm-btn"
                  data-merchant-discard="true"
                  onClick={() => { setMerchantDraft(merchantBaseline); setStatus(null); }}
                >
                  Discard draft
                </button>
              )}
              {!merchantLocked && (curves.merchant?.has_saved_schedule || curves.scope?.merchant_overridden) && (
                <button
                  type="button"
                  className="fm-btn"
                  data-merchant-clear-btn="true"
                  onClick={() => setConfirmAction(curves.scope?.is_base_case ? "clear-merchant" : "inherit-merchant")}
                >
                  {curves.scope?.is_base_case ? "Clear saved curve" : "Inherit Base / Clear"}
                </button>
              )}
              {!framed && !merchantLocked && requiredMerchantYears.length > 0 && (
                <button
                  type="button"
                  className="fm-btn fm-btn-primary"
                  data-merchant-save-btn="true"
                  disabled={merchantDirty === 0 || Object.keys(merchantValidation).length > 0}
                  onClick={() => void handleSaveMerchant()}
                >
                  {inFlight === "merchant" ? "Saving…" : "Save merchant curve"}
                </button>
              )}
            </div>
          </div>

          {multistreamActive && (
            <p className="rx-note" role="status" data-merchant-multistream-lock="true">
              Explicit Revenue &amp; PPA contracts are active on this project and govern merchant pricing. Remove or edit streams in Revenue &amp; PPA contracts above.
            </p>
          )}

          {curves.merchant?.trailing_fallback_note && (
            <div className="fm-info-note wf-status" role="status" data-tone="conflict" data-merchant-fallback-note="true">
              {curves.merchant.trailing_fallback_note}
            </div>
          )}

          {(confirmAction === "clear-merchant" || confirmAction === "inherit-merchant") && (
            <div className="fm-info-note wf-status" role="alert" data-tone="conflict" data-merchant-confirm="true">
              <span>
                {confirmAction === "inherit-merchant"
                  ? "Clear scenario merchant override or inherit Base Case curve? "
                  : "Confirm clearing the saved calendar-year merchant curve (reverts to fallback pricing)? "}
              </span>
              <button
                type="button"
                className="fm-btn wf-btn-danger"
                data-merchant-confirm-yes="true"
                onClick={() => void commitCurveUpdate("merchant", "clear", {})}
              >
                Confirm clear
              </button>
              {confirmAction === "inherit-merchant" && (
                <button
                  type="button"
                  className="fm-btn"
                  data-merchant-confirm-inherit="true"
                  onClick={() => void commitCurveUpdate("merchant", "inherit", {})}
                >
                  Inherit from Base
                </button>
              )}
              <button type="button" className="fm-btn" data-merchant-confirm-cancel="true" onClick={() => setConfirmAction(null)}>
                Cancel
              </button>
            </div>
          )}

          {!framed && merchantPasteOpen && !merchantLocked && (
            <div className="wf-curves-paste" data-merchant-paste-box="true">
              <label htmlFor="merchant-paste-input" className="wf-hint">
                Paste from Excel (2 columns <code>Year&lt;TAB&gt;EUR/MWh</code> or 1 column covering all {requiredMerchantYears.length} required years). Formulas are rejected.
              </label>
              <textarea
                id="merchant-paste-input"
                className="fm-input"
                rows={5}
                value={merchantPasteText}
                onChange={(e) => setMerchantPasteText(e.target.value)}
                placeholder={"2042\t85.50\n2043\t87.10"}
              />
              {merchantPasteError && <p className="wf-error" role="alert" data-merchant-paste-error="true">{merchantPasteError}</p>}
              <div className="wf-stream-actions">
                <button type="button" className="fm-btn fm-btn-primary" data-merchant-paste-apply="true" onClick={() => handleApplyPaste("merchant")}>
                  Apply pasted prices
                </button>
              </div>
            </div>
          )}

          <div
            className="wf-table-wrap wf-curves-table-wrap"
            role="region"
            aria-label="Annual merchant price curve table"
            tabIndex={0}
          >
            <table className="fm-table wf-curves-table" data-merchant-curve-table="true">
              <thead>
                <tr>
                  <th scope="col">Year</th>
                  <th scope="col">Contract Phase</th>
                  <th scope="col">Saved (EUR/MWh)</th>
                  <th scope="col">Draft (EUR/MWh)</th>
                  <th scope="col">Last Run (EUR/MWh)</th>
                </tr>
              </thead>
              <tbody>
                {rows.map((row) => {
                  const draftVal = merchantDraft[row.year] ?? "";
                  const err = row.merchant_required ? merchantValidation[row.year] : undefined;
                  const rowDirty = row.merchant_required && draftVal !== (merchantBaseline[row.year] ?? "");
                  return (
                    <tr key={row.year} data-curve-year={row.year} data-curve-phase={row.phase}>
                      <th scope="row">
                        <strong>{row.year}</strong>
                        {row.is_partial_year && <span className="wf-hint"> (partial)</span>}
                      </th>
                      <td>
                        <span className="wf-class">{PHASE_LABEL[row.phase]}</span>
                      </td>
                      <td>
                        {row.merchant_saved_eur_mwh !== null
                          ? fmtPrice(row.merchant_saved_eur_mwh)
                          : (row.merchant_required && row.merchant_fallback_eur_mwh !== null
                            ? `${fmtPrice(row.merchant_fallback_eur_mwh)} (fallback)`
                            : "—")}
                      </td>
                      <td>
                        {row.merchant_required ? (
                          <div className="wf-field" data-invalid={Boolean(err)}>
                            <input
                              type="text"
                              inputMode="decimal"
                              className="fm-input wf-curves-input"
                              aria-label={`Merchant price EUR/MWh for ${row.year}`}
                              data-merchant-year-input={row.year}
                              data-dirty={rowDirty ? "true" : "false"}
                              disabled={merchantLocked}
                              value={draftVal}
                              onChange={(e) => {
                                const v = e.target.value;
                                setMerchantDraft((prev) => ({ ...prev, [row.year]: v }));
                              }}
                            />
                            {err && draftVal !== "" && <span className="wf-error">{err}</span>}
                          </div>
                        ) : (
                          <span className="wf-hint">100% contracted PPA</span>
                        )}
                      </td>
                      <td>{fmtPrice(row.merchant_last_run_eur_mwh)}</td>
                    </tr>
                  );
                })}
              </tbody>
            </table>
          </div>
        </div>
      </div>

      {/* ── CO2 Certificate Price Curve Panel ── */}
      <div className="wf-stream" data-co2-curve-panel="true">
        <div className="wf-curves-summary-row">
          <div>
            <h4>2. CO2 Certificate Price (EUR/MWh on Total Generation)</h4>
            <p className="wf-hint">
              {!curves.co2?.enabled
                ? "CO2 revenue is disabled (0.00 kEUR)."
                : curves.co2.mode === "annual_schedule"
                  ? `Annual curve enabled across ${allOperatingYears.length} operating year(s). ${curves.co2.unit_note ?? ""}`
                  : `Flat rate enabled: ${fmtPrice(curves.co2.scalar_eur_mwh)} EUR/MWh on total generation.`}
            </p>
          </div>
          <button
            type="button"
            className="fm-btn"
            data-co2-toggle="true"
            aria-expanded={isCo2Expanded}
            aria-controls="wf-co2-curve-body"
            onClick={() => setCo2Open((v) => !v)}
          >
            {isCo2Expanded ? "Hide CO2 settings" : "Edit / view CO2 settings"}
          </button>
        </div>

        <div id="wf-co2-curve-body" className="wf-stream-body" hidden={!isCo2Expanded}>
          <div className="wf-stream-head">
            <p className="wf-hint">{curves.co2?.unit_note ?? "EUR/MWh applied to total generation (not EUR/tCO2)."}</p>
            <div className="wf-stream-actions">
              {!co2Locked && co2Dirty > 0 && (
                <button
                  type="button"
                  className="fm-btn"
                  data-co2-discard="true"
                  onClick={() => {
                    if (co2Baseline) {
                      setCo2Enabled(co2Baseline.enabled);
                      setCo2Mode(co2Baseline.mode);
                      setCo2Scalar(co2Baseline.scalar);
                      setCo2Schedule(co2Baseline.schedule);
                    }
                    setStatus(null);
                  }}
                >
                  Discard draft
                </button>
              )}
              {!co2Locked && (
                <button
                  type="button"
                  className="fm-btn"
                  data-co2-clear-btn="true"
                  onClick={() => setConfirmAction(curves.scope?.is_base_case ? "clear-co2" : "inherit-co2")}
                >
                  {curves.scope?.is_base_case ? "Disable & clear CO2" : "Inherit Base / Clear"}
                </button>
              )}
              {!framed && !co2Locked && (
                <button
                  type="button"
                  className="fm-btn fm-btn-primary"
                  data-co2-save-btn="true"
                  disabled={co2Dirty === 0 || Object.keys(co2Validation).length > 0}
                  onClick={() => void handleSaveCo2()}
                >
                  {inFlight === "co2" ? "Saving…" : "Save CO2 settings"}
                </button>
              )}
            </div>
          </div>

          {(confirmAction === "clear-co2" || confirmAction === "inherit-co2") && (
            <div className="fm-info-note wf-status" role="alert" data-tone="conflict" data-co2-confirm="true">
              <span>
                {confirmAction === "inherit-co2"
                  ? "Clear scenario CO2 override or inherit from Base Case? "
                  : "Confirm disabling CO2 certificate revenue and clearing any saved CO2 rate or curve? "}
              </span>
              <button
                type="button"
                className="fm-btn wf-btn-danger"
                data-co2-confirm-yes="true"
                onClick={() => void commitCurveUpdate("co2", "clear", {})}
              >
                Confirm clear
              </button>
              {confirmAction === "inherit-co2" && (
                <button
                  type="button"
                  className="fm-btn"
                  data-co2-confirm-inherit="true"
                  onClick={() => void commitCurveUpdate("co2", "inherit", {})}
                >
                  Inherit from Base
                </button>
              )}
              <button type="button" className="fm-btn" onClick={() => setConfirmAction(null)}>Cancel</button>
            </div>
          )}

          <div className="wf-inline-form">
            <div className="wf-field">
              <label htmlFor="co2-enabled-select">CO2 Revenue Status</label>
              <select
                id="co2-enabled-select"
                className="fm-input"
                data-co2-enabled-select="true"
                disabled={co2Locked}
                value={co2Enabled ? "true" : "false"}
                onChange={(e) => setCo2Enabled(e.target.value === "true")}
              >
                <option value="false">Disabled (0.00 kEUR)</option>
                <option value="true">Enabled</option>
              </select>
            </div>

            <div className="wf-field">
              <label htmlFor="co2-mode-select">CO2 Pricing Mode</label>
              <select
                id="co2-mode-select"
                className="fm-input"
                data-co2-mode-select="true"
                disabled={co2Locked}
                value={co2Mode}
                onChange={(e) => {
                  const next = e.target.value === "annual_schedule" ? "annual_schedule" : "scalar";
                  setCo2Mode(next);
                }}
              >
                <option value="scalar">Flat price (EUR/MWh)</option>
                <option value="annual_schedule">Annual curve (EUR/MWh by calendar year)</option>
              </select>
            </div>

            {co2Mode === "scalar" && (
              <div className="wf-field" data-invalid={Boolean(co2Validation.scalar)}>
                <label htmlFor="co2-scalar-input">Flat CO2 Price (EUR/MWh)</label>
                <input
                  id="co2-scalar-input"
                  type="text"
                  inputMode="decimal"
                  className="fm-input"
                  data-co2-scalar-input="true"
                  disabled={co2Locked}
                  value={co2Scalar}
                  onChange={(e) => setCo2Scalar(e.target.value)}
                />
                {co2Validation.scalar && <span className="wf-error">{co2Validation.scalar}</span>}
                <span className="wf-hint">
                  Saved: {curves.co2?.mode === "scalar" ? fmtPrice(curves.co2.scalar_eur_mwh) : "—"} EUR/MWh
                </span>
              </div>
            )}
          </div>

          {co2Mode === "annual_schedule" && (
            <>
              <div className="wf-stream-actions">
                {!co2Locked && (
                  <button
                    type="button"
                    className="fm-btn"
                    data-co2-paste-toggle="true"
                    onClick={() => { setCo2PasteOpen((v) => !v); setCo2PasteError(null); }}
                  >
                    {framed ? "Paste from Excel" : co2PasteOpen ? "Close paste" : "Paste CO2 TSV / CSV"}
                  </button>
                )}
              </div>

              {!framed && co2PasteOpen && !co2Locked && (
                <div className="wf-curves-paste" data-co2-paste-box="true">
                  <label htmlFor="co2-paste-input" className="wf-hint">
                    Paste from Excel (2 columns <code>Year&lt;TAB&gt;EUR/MWh</code> or 1 column covering all {allOperatingYears.length} operating years). Formulas are rejected.
                  </label>
                  <textarea
                    id="co2-paste-input"
                    className="fm-input"
                    rows={5}
                    value={co2PasteText}
                    onChange={(e) => setCo2PasteText(e.target.value)}
                    placeholder={"2030\t4.10\n2031\t3.75"}
                  />
                  {co2PasteError && <p className="wf-error" role="alert" data-co2-paste-error="true">{co2PasteError}</p>}
                  <div className="wf-stream-actions">
                    <button type="button" className="fm-btn fm-btn-primary" data-co2-paste-apply="true" onClick={() => handleApplyPaste("co2")}>
                      Apply pasted CO2 prices
                    </button>
                  </div>
                </div>
              )}

              <div
                className="wf-table-wrap wf-curves-table-wrap"
                role="region"
                aria-label="Annual CO2 certificate price curve table"
                tabIndex={0}
              >
                <table className="fm-table wf-curves-table" data-co2-curve-table="true">
                  <thead>
                    <tr>
                      <th scope="col">Year</th>
                      <th scope="col">Saved (EUR/MWh)</th>
                      <th scope="col">Draft (EUR/MWh)</th>
                      <th scope="col">Last Run (EUR/MWh)</th>
                    </tr>
                  </thead>
                  <tbody>
                    {rows.map((row) => {
                      const draftVal = co2Schedule[row.year] ?? "";
                      const err = co2Validation[row.year];
                      return (
                        <tr key={row.year} data-co2-year={row.year}>
                          <th scope="row"><strong>{row.year}</strong></th>
                          <td>{curves.co2?.mode === "annual_schedule" ? fmtPrice(row.co2_saved_eur_mwh) : "—"}</td>
                          <td>
                            <div className="wf-field" data-invalid={Boolean(err)}>
                              <input
                                type="text"
                                inputMode="decimal"
                                className="fm-input wf-curves-input"
                                aria-label={`CO2 price EUR/MWh for ${row.year}`}
                                data-co2-year-input={row.year}
                                disabled={co2Locked}
                                value={draftVal}
                                onChange={(e) => {
                                  const v = e.target.value;
                                  setCo2Schedule((prev) => ({ ...prev, [row.year]: v }));
                                }}
                              />
                              {err && draftVal !== "" && <span className="wf-error">{err}</span>}
                            </div>
                          </td>
                          <td>{fmtPrice(row.co2_last_run_eur_mwh)}</td>
                        </tr>
                      );
                    })}
                  </tbody>
                </table>
              </div>
            </>
          )}
        </div>
      </div>
    </section>
  );
}
