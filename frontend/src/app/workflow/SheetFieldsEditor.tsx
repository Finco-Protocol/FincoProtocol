// WF-React-2 — registry-sheet field editor (Project setup, Financing, Tax).
//
// One component over the canonical `GET /v2/model-react/fields/{sheet}`
// projection and the canonical per-field writer `POST /v2/workbook/update`.
// That writer accepts a single field per request (there is no atomic multi-field
// batch for registry sheets), so each field has its own Save / Cancel.  Fields
// labelled anything other than `bound` stay read-only with their reason; the
// server remains the validation authority.

import { useCallback, useEffect, useMemo, useState } from "react";
import { fetchSheetFields, saveWorkbookField } from "../api";
import { useOptionalChanges } from "../editing/ChangesProvider";
import { useFramed } from "../frame/layout";
import { sayNote } from "../frame/say";
import { editsOfSheet, sectionOfField } from "../editing/fieldSection";
import type { EditSection } from "../editing/pendingEdits";
import type { SheetFieldPayload, SheetFieldsPayload } from "../types";
import { isIsoDate, parseStrictDecimal } from "./ModelWorkflowValidation";
import { BINDING_PLAIN, STRUCTURED_PLAIN, plainFieldHelp, plainOptionLabel } from "../plainCopy";
import { requestTimingFocus } from "../timing/timingFocus";
import { splitLabelUnit } from "../fieldLabel";
import { AnnualEnergyConverter, EffectiveProductionBasis } from "./EffectiveProductionBasis";
import {
  LoadingNote, StatusNote, UnavailableNote, useCanonicalRead, useReportDirty, useReportPending, useSingleFlight,
  useUnresolvedLock, type StatusMessage,
} from "./workflowShared";

const NUMERIC = new Set(["float", "int", "keur", "pct", "bps", "years", "months", "mwh", "mw"]);
const INTEGER = new Set(["int", "years", "months"]);

const BINDING_REASON = BINDING_PLAIN;

/** Sheets whose scalar fields stage into the shared pending-change store (WS-2); other sheets keep their own drafts. */
const SHEET_SECTION: Partial<Record<Props["sheet"], EditSection>> = { project_setup: "inputs", debt: "financing" };

/** Structured configuration payloads owned by dedicated typed editors (Capital
 *  Stack proposal, bankability configuration). They are stored as JSON documents;
 *  a free-text box would be raw JSON mutation, so they stay read-only here. */
const STRUCTURED_PAYLOAD_FIELDS = new Set([
  "debt.financing.instruments",
  "debt.bankability.configuration",
  "revenue.merchant.price_curve_json",
  "revenue.balancing.co2_price_curve_json",
]);
/** ONE link to the single Construction timing editor (on the duration row); COD is a read-only reflection with no second link. */
const TIMING_LINK_FIELD = "project_setup.technical.construction_months";
const TIMELINE_DELEGATED_FIELDS = new Set(["project_setup.technical.cod_date", "project_setup.technical.construction_months"]);
/** Delegated to the typed Valuation & SHL timing policy editor in Financing -> Investors & sponsor. */
const INVESTOR_POLICY_DELEGATED_FIELDS = new Set(["debt.valuation.configuration"]);
const STRUCTURED_REASON = STRUCTURED_PLAIN;

/** The revenue sheet stages only in the new workspace frame, where this is asked only when it does. */
const stagedOf = <T extends { key: string }>(edits: readonly T[], sheet: Props["sheet"]): T[] =>
  sheet === "revenue" ? edits.filter((e) => e.key.startsWith("revenue.")) : editsOfSheet(edits, sheet);

export function validateSheetField(field: SheetFieldPayload, value: string): string | null {
  const text = value.trim();
  if (text === "") return field.required ? "A value is required." : null;
  if (field.field_type === "date") return isIsoDate(text) ? null : "Use a real date in YYYY-MM-DD form.";
  if (field.field_type === "select") {
    return !field.options?.length || field.options.includes(text) ? null : "Choose one of the listed options.";
  }
  if (field.field_type === "bool") return text === "true" || text === "false" ? null : "Choose yes or no.";
  if (NUMERIC.has(field.field_type ?? "")) {
    const parsed = parseStrictDecimal(text);
    if (!parsed.ok) return parsed.message;
    if (INTEGER.has(field.field_type ?? "") && !Number.isInteger(parsed.value)) return "Enter a whole number.";
    if (field.min_value !== null && field.min_value !== undefined && parsed.value < field.min_value) return `The value cannot be below ${field.min_value}.`;
    if (field.max_value !== null && field.max_value !== undefined && parsed.value > field.max_value) return `The value cannot exceed ${field.max_value}.`;
  }
  return null;
}

interface Props {
  project: string;
  sheet: "project_setup" | "debt" | "revenue";
  title: string;
  /** Called after a verified Save so the workspace refreshes its Run freshness. */
  onSaved?: () => void;
  /** Bumped when ANY editor committed a change: re-read the CAS tokens and values. */
  reloadKey?: number;
  /** Canonical assumption grid rows on the same page (field id -> grid row editable). A field the grid already shows is not rendered a second time here, unless only this editor can edit it (typed dates/selects, identity, capacity). */
  coveredByGrid?: ReadonlyMap<string, boolean>;
  /** New workspace: the fields of the page that is shown (stable identity expected). */
  showField?: (fieldId: string) => boolean;
  /** Optional read-only consumer of the same settled canonical projection. */
  onProjection?: (data: SheetFieldsPayload | null) => void;
}

export function SheetFieldsEditor({ project, sheet, title, onSaved, reloadKey = 0, coveredByGrid, showField, onProjection }: Props) {
  const fetcher = useCallback(() => fetchSheetFields(project, sheet), [project, sheet]);
  const read = useCanonicalRead<SheetFieldsPayload>(fetcher, [project, sheet], [reloadKey]);
  const store = useOptionalChanges();
  const framed = useFramed();
  // In the new workspace the revenue choices are staged like every other field, so the one Save writes them.
  const section = SHEET_SECTION[sheet] ?? (framed && sheet === "revenue" ? "inputs" as const : undefined);
  const staged = store && section ? store : null;
  const [localDrafts, setLocalDrafts] = useState<Record<string, string>>({});
  const storeDrafts = useMemo<Record<string, string>>(() => {
    if (!staged || !section) return {};
    return Object.fromEntries(stagedOf(staged.edits, sheet).map((e) => [e.key, e.value]));
  }, [staged, section, sheet]);
  const drafts = staged ? storeDrafts : localDrafts;
  const setDrafts = (update: (prev: Record<string, string>) => Record<string, string>) => setLocalDrafts(update);
  const [errors, setErrors] = useState<Record<string, string>>({});
  const [status, setStatus] = useState<StatusMessage | null>(null);
  const [inFlight, setInFlight] = useState<string | null>(null);
  const [locked, setLocked] = useUnresolvedLock(`sheet-${sheet}`);
  // The persisted value each draft was started from: a draft whose field changed
  // underneath it (another tab, another editor) is dropped, never rebased silently.
  const [baselines, setBaselines] = useState<Record<string, string>>({});

  useEffect(() => { setLocalDrafts({}); setErrors({}); setStatus(null); setBaselines({}); }, [project, sheet]);
  useReportDirty(`sheet-${sheet}`, Object.keys(drafts).length);
  useReportPending(`sheet-${sheet}`, inFlight !== null || locked);
  const singleFlight = useSingleFlight();

  const data = read.state === "ready" ? read.data : null;
  useEffect(() => { onProjection?.(read.refreshing ? null : data); }, [onProjection, read.refreshing, data]);
  useEffect(() => {
    if (!data) return;
    if (staged && section) {
      // Staged edits live in the shared store: a moved baseline is FLAGGED there (conflict), never silently dropped or rebased.
      const mine = stagedOf(staged.edits, sheet);
      if (mine.length && staged.identity) {
        staged.rebase(staged.identity, Object.fromEntries(mine.map((e) => {
          const field = data.fields.find((f) => f.field_id === e.key);
          return [e.id, { value: String(field?.value ?? "") }];
        })));
      }
      return;
    }
    const lost = Object.keys(drafts).filter((id) => {
      const field = data.fields.find((f) => f.field_id === id);
      return !field || String(field.value ?? "") !== baselines[id];
    });
    if (!lost.length) return;
    setDrafts((prev) => { const next = { ...prev }; lost.forEach((id) => delete next[id]); return next; });
    setStatus({ tone: "conflict", text: `${lost.length} unsaved edit(s) were discarded because the saved value changed since you started editing. Review the reloaded value and edit again.` });
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [data]);
  const sections = useMemo(() => {
    const map = new Map<string, { label: string; fields: SheetFieldPayload[] }>();
    for (const field of data?.fields ?? []) {
      if (showField && !showField(field.field_id)) continue;
      if (sheet === "project_setup" && INVESTOR_POLICY_DELEGATED_FIELDS.has(field.field_id)) continue;
      if (framed && field.field_id === "revenue.multistream.contracts") continue;      // the contracts table is its editor there
      if (coveredByGrid?.get(field.field_id) === true && !(sheet === "project_setup" && TIMELINE_DELEGATED_FIELDS.has(field.field_id))) continue;
      const id = field.section_id ?? "other";
      const entry = map.get(id) ?? { label: field.section_label ?? "Other", fields: [] };
      entry.fields.push(field);
      map.set(id, entry);
    }
    return Array.from(map.values());
  }, [data, sheet, coveredByGrid, showField, framed]);

  const setDraft = (field: SheetFieldPayload, value: string, persisted: string) => {
    const fieldId = field.field_id;
    if (staged && section) {
      const problem = framed ? validateSheetField(field, value) : null;
      staged.stage({ section: sectionOfField(fieldId), key: fieldId, label: field.label, unit: field.unit ?? "", baseline: persisted, value,
        ...(problem ? { error: problem } : {}) }, { coalesce: true });
      setErrors((prev) => { const next = { ...prev }; delete next[fieldId]; return next; });
      setStatus(null);
      return;
    }
    setBaselines((prev) => (fieldId in prev ? prev : { ...prev, [fieldId]: persisted }));
    setDrafts((prev) => {
      const next = { ...prev };
      if (value === persisted) delete next[fieldId]; else next[fieldId] = value;
      return next;
    });
    setErrors((prev) => { const next = { ...prev }; delete next[fieldId]; return next; });
    setStatus(null);
  };

  async function saveField(field: SheetFieldPayload) {
    if (locked || inFlight !== null) return;
    await singleFlight(() => runSaveField(field));
  }

  async function runSaveField(field: SheetFieldPayload) {
    if (!data) return;
    const value = drafts[field.field_id];
    if (value === undefined) return;
    const problem = validateSheetField(field, value);
    if (problem) {
      setErrors((prev) => ({ ...prev, [field.field_id]: problem }));
      setStatus({ tone: "error", text: `${field.label}: ${problem} Nothing was saved.` });
      return;
    }
    const startBaseline = staged && section
      ? (staged.get(sectionOfField(field.field_id), field.field_id)?.baseline ?? String(field.value ?? ""))
      : (baselines[field.field_id] ?? String(field.value ?? ""));
    setInFlight(field.field_id);
    setStatus(null);
    let activeData = data;
    if (read.refreshing) {
      const settled = await read.whenSettled();
      if (!settled) {
        setInFlight(null);
        setStatus({ tone: "error", text: "Could not refresh the latest saved state before saving. Reload and try again; nothing was saved." });
        return;
      }
      const freshField = settled.fields.find((f) => f.field_id === field.field_id);
      if (!freshField || String(freshField.value ?? "") !== startBaseline) {
        setInFlight(null);
        setStatus({ tone: "conflict", text: `${field.label} changed on the server while you were editing. Review the reloaded value and edit again.` });
        return;
      }
      activeData = settled;
    }
    const result = await saveWorkbookField({
      updateUrl: activeData.save.url, project, fieldId: field.field_id, value, sheetId: sheet,
      workbookVersion: activeData.save.workbook_version, contentHash: activeData.save.content_hash,
      csrfToken: activeData.save.csrf_token, financingCsrfToken: activeData.save.financing_csrf_token,
      verifyCommitted: async () => {
        const fresh = await fetchSheetFields(project, sheet);
        if (fresh.ok !== true) return false;
        const persisted = fresh.fields.find((f) => f.field_id === field.field_id);
        if (!persisted) return false;
        const a = String(persisted.value ?? "").trim(), b = value.trim();
        if (a === b) return true;
        const na = Number(a), nb = Number(b);
        return Number.isFinite(na) && Number.isFinite(nb) && na === nb;
      },
    });
    setInFlight(null);
    if ("kind" in result) {
      setLocked(true);
      setStatus({ tone: "conflict", text: result.message });
    } else if (result.ok) {
      setStatus({ tone: "ok", text: `${field.label} saved and ${result.verified ? "verified in the fresh projection" : "accepted"}. The results are now out of date (STALE); the model was not run.` });
      if (staged && section) staged.revert(`${sectionOfField(field.field_id)}:${field.field_id}`);
      else setDrafts((prev) => { const next = { ...prev }; delete next[field.field_id]; return next; });
      read.reload();
      onSaved?.();
    } else {
      // Server verdicts (including stale-content 409s) keep the typed draft on screen.
      setErrors((prev) => ({ ...prev, [field.field_id]: result.message }));
      setStatus({ tone: "error", text: result.message });
    }
  }

  if (read.state === "loading") return <LoadingNote label={`Loading ${title.toLowerCase()}…`} />;
  if (read.state === "error") return <UnavailableNote message={read.message} onRetry={read.reload} />;
  const protectedRef = read.data.project.protected_reference;
  const isDelegatedTimeline = (f: SheetFieldPayload) => sheet === "project_setup" && TIMELINE_DELEGATED_FIELDS.has(f.field_id);
  const editable = (f: SheetFieldPayload) => f.binding_label === "bound" && !protectedRef && !STRUCTURED_PAYLOAD_FIELDS.has(f.field_id) && !isDelegatedTimeline(f);
  if (showField && sections.length === 0) return null;
  const showBasis = !showField || showField("project_setup.technical.p50_hours");
  const dirtyCount = Object.keys(drafts).length;
  const fieldById = (id: string) => read.data.fields.find((f) => f.field_id === id);
  const p50Field = fieldById("project_setup.technical.p50_hours");
  const capacityField = fieldById("project_setup.technical.capacity_mw");

  return (
    <section className="fm-card fm-section wf-section" aria-label={title} data-sheet-editor={sheet}>
      <div className="fm-card-title">
        <h2>{title}</h2>
        {!framed && <span className="rx-save-scope" data-save-scope={sheet}><strong>Saves:</strong> one field at a time</span>}
        {dirtyCount > 0 && <span className="wf-dirty" data-unsaved={dirtyCount}>{dirtyCount} unsaved</span>}
      </div>
      {protectedRef && <div className="fm-banner" role="note"><span className="fm-demo-label">READ-ONLY TEMPLATE</span><span className="fm-banner-copy">Read-only. Start a project from this template to edit.</span></div>}
      {locked && <div className="fm-banner" role="alert"><span className="fm-demo-label">RECONCILE</span><span className="fm-banner-copy">The last save outcome is unknown. Reload the workspace before saving again.</span></div>}
      <StatusNote status={status} />
      {showBasis && sheet === "project_setup" && data?.production_basis !== undefined &&
        <EffectiveProductionBasis basis={data.production_basis} refreshing={read.refreshing} />}
      {showBasis && sheet === "project_setup" && data?.production_basis !== undefined && p50Field && capacityField && editable(p50Field) &&
        <AnnualEnergyConverter capacityMw={Number(drafts[capacityField.field_id] ?? capacityField.value ?? NaN)}
          disabled={locked || inFlight !== null || read.refreshing}
          staged={drafts[p50Field.field_id] !== undefined && drafts[p50Field.field_id] !== String(p50Field.value ?? "")}
          onHours={(hours) => setDraft(p50Field, hours, String(p50Field.value ?? ""))} />}
      {sections.map((section) => (
        <div key={section.label} className="wfx-group">
          <p className="wf-group-head">{section.label}</p>
          <table className="wfx-table" aria-label={section.label}>
            <thead><tr><th scope="col">Field</th><th scope="col">Value</th><th scope="col">Unit</th><th scope="col">Status</th></tr></thead>
            <tbody>
            {section.fields.map((field) => {
              const persisted = String(field.value ?? "");   // the registry projection may carry a JSON number
              const current = drafts[field.field_id] ?? persisted;
              const id = `wf-${sheet}-${field.field_id.replace(/[^a-z0-9]+/gi, "-")}`;
              const delegated = isDelegatedTimeline(field);
              const canEdit = editable(field);
              const dirty = drafts[field.field_id] !== undefined;
              const help = plainFieldHelp(field.field_id, field.help_text);
              const shown = splitLabelUnit(field.label, field.unit ?? undefined);
              const error = errors[field.field_id] ?? (framed && staged ? staged.get(sectionOfField(field.field_id), field.field_id)?.error : undefined);
              const reason = delegated ? "" : canEdit ? "" : STRUCTURED_PAYLOAD_FIELDS.has(field.field_id) ? STRUCTURED_REASON : BINDING_REASON[field.binding_label] ?? help.hint ?? "";
              const detail = [canEdit ? help.hint : "", framed ? sayNote(help.technical ?? "") : help.technical].filter(Boolean).join(" ");
              const errorId = `${id}-error`;
              const reasonId = `${id}-hint`;
              const describedBy = [error ? errorId : "", reason ? reasonId : ""].filter(Boolean).join(" ") || undefined;
              const p = { id, "aria-describedby": describedBy, "aria-invalid": error ? (true as const) : undefined };
              const numeric = NUMERIC.has(field.field_type ?? "");
              return (
                <tr key={field.field_id} className="wfx-row" data-field-binding={field.binding_label} data-dirty={dirty || undefined}
                    data-timeline-reflected={delegated || undefined} data-invalid={error ? "true" : undefined} data-sheet-row={field.field_id}>
                  <th scope="row" className="wfx-label"><label htmlFor={id}>{shown.label}</label></th>
                  <td className="wfx-value" data-numeric={numeric || undefined}>
                    {canEdit ? (
                      field.field_type === "select" && field.options?.length ? (
                        <select {...p} data-field-id={field.field_id} className="fm-input" value={current} disabled={locked || inFlight !== null}
                                onChange={(e) => setDraft(field, e.target.value, persisted)}>
                          {!field.options.includes(current) && <option value={current}>{current || "—"}</option>}
                          {field.options.map((o) => <option key={o} value={o}>{field.option_labels?.[o] ?? plainOptionLabel(field.field_id, o) ?? o}</option>)}
                        </select>
                      ) : (
                        <input {...p} data-field-id={field.field_id} className="fm-input" type="text" autoComplete="off"
                               inputMode={numeric ? "decimal" : undefined}
                               value={current} disabled={locked || inFlight !== null}
                               onChange={(e) => setDraft(field, e.target.value, persisted)}
                               onKeyDown={(e) => { if (e.key === "Enter") { e.preventDefault(); if (!framed) void saveField(field); } }} />
                      )
                    ) : (
                      <output {...p} data-field-id={field.field_id} data-locked-value={field.field_id} className="fm-field-value">{field.display_value ?? field.value ?? "—"}</output>
                    )}
                  </td>
                  <td className="wfx-unit">{shown.unit}</td>
                  <td className="wfx-status">
                    {delegated && field.field_id === TIMING_LINK_FIELD && (
                      <a className="ci-link" href="#wf-inputs-timing" data-open-timing-from-setup={field.field_id} onClick={(e) => {
                        e.preventDefault();
                        requestTimingFocus(project);
                      }}>Edit COD &amp; duration in Construction timing ↓</a>
                    )}
                    {delegated && field.field_id !== TIMING_LINK_FIELD && <span className="wfx-note">Set in Construction timing</span>}
                    {canEdit && dirty && (
                      <span className="wfx-actions">
                        {!framed && <button type="button" className="fm-btn fm-btn-primary" disabled={locked || inFlight !== null}
                                aria-label={`Save ${field.label}`} onClick={() => void saveField(field)}>
                          {inFlight === field.field_id ? "Saving…" : "Save"}
                        </button>}
                        <button type="button" className="fm-btn" disabled={inFlight !== null} aria-label={`Cancel edit of ${field.label}`}
                                onClick={() => setDraft(field, persisted, persisted)}>Cancel</button>
                      </span>
                    )}
                    {error && <small id={errorId} className="wf-error" role="alert">{error}</small>}
                    {reason && <small id={reasonId} className="wf-hint">{reason}</small>}
                    {detail && <details className="wfx-help rx-tech"><summary>Info<span className="rx-sr-only"> about {shown.label}</span></summary><p className="wf-hint">{detail}</p></details>}
                  </td>
                </tr>
              );
            })}
            </tbody>
          </table>
        </div>
      ))}
      {!framed && <p className="fm-info-note" data-save-scope-note={sheet}>Single-field save (never runs the model). Calculated, fixed, and delegated timing fields are read-only here.</p>}
    </section>
  );
}
