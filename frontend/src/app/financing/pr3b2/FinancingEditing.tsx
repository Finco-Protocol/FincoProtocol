import { CapitalStructureSummary } from "../CapitalStructureSummary";
import { SolarLayeredReview } from "../SolarLayeredReview";
import { useCallback, useEffect, useRef, useState } from 'react';
import { fetchSheetFields, fetchWorkspace } from '../../api';
import { useOptionalChanges } from '../../editing/ChangesProvider';
import { SOLAR_FINANCING_DRAFT_KEY } from '../../editing/saveAll';
import type { SheetFieldsPayload } from '../../types';
import { useReportDirty } from '../../workflow/workflowShared';
import { BankabilityEditor } from '../BankabilityEditor';
import { fetchFinancingStudio } from '../financingApi';
import type { FinancingStudioPayload } from '../types';
import { CapitalStackView } from '../FinancingViews';
import { BLOCKS, blockOf, canEdit, structured, type EditingWorkspace } from './blockContract';
import './financingEditing.css';
import { validateSheetField } from '../../workflow/SheetFieldsEditor';
import type { SheetFieldPayload } from '../../types';

type SavedRead = { reloadKey: number; workspace: EditingWorkspace; fields: SheetFieldsPayload; studio: FinancingStudioPayload };

/**
 * Senior debt inputs (B1). Every edit is STAGED in the shell's ONE pending-change store; the one "Save changes" in the top bar reviews and
 * writes them together with the bankability configuration and the Equity & SHL terms in ONE atomic server transaction. This component owns
 * no writer: no block Save, no auto-save, no Run.
 */
export function FinancingEditing({ project, scenarioId, reloadKey }: {
  project: string; scenarioId: string | null; reloadKey: number; onSaved?: () => void;
}) {
  const store = useOptionalChanges();
  const [read, setRead] = useState<SavedRead | null>(null), [loading, setLoading] = useState(true);
  const [notice, setNotice] = useState('');
  const generation = useRef(0), live = useRef(true);
  const storeRef = useRef(store); storeRef.current = store;
  useEffect(() => { live.current = true; return () => { live.current = false; generation.current++; }; }, []);
  const load = useCallback(async () => {
    const mine = ++generation.current;setLoading(true);setNotice('');
    try {
      const w = await fetchWorkspace(project);
      const [fields, studio] = await Promise.all([fetchSheetFields(project, 'debt'), fetchFinancingStudio(project)]);
      const fence = await fetchWorkspace(project);
      if (!w.ok || !fence.ok || !fields.ok || !studio.ok || w.project.code !== project || fence.project.code !== project
        || fields.project.code !== project || studio.project.code !== project || w.workbook.scenario_id !== scenarioId
        || fence.workbook.scenario_id !== scenarioId || studio.identity.scenario_id !== scenarioId
        || w.workbook.composite_hash !== fence.workbook.composite_hash || fields.save.content_hash !== fence.workbook.composite_hash
        || studio.identity.content_hash !== fence.workbook.composite_hash) throw new Error('Saved inputs changed or are unavailable. Reload to refresh.');
      if (!live.current || mine !== generation.current) return;
      setRead({ reloadKey, workspace: fence as EditingWorkspace, fields, studio });
      const st = storeRef.current;
      // Re-base ONLY the staged edits of fields this sheet owns, against their stored text: a moved value is flagged, never rebased.
      if (st) st.rebase({ projectId: project, activeScenario: scenarioId, workbookVersion: fence.workbook.version,
        contentHash: fence.workbook.composite_hash, lastRunSnapshotId: fence.identity?.snapshot_id ?? null },
      Object.fromEntries(st.edits.filter(e => e.section === 'financing').flatMap(e => {
        if (e.key === SOLAR_FINANCING_DRAFT_KEY) {
          const saved = studio.solar_review?.saved_draft?.stored;
          return typeof saved === 'string' ? [[e.id, { value: saved }]] : [];
        }
        const f = fields.fields.find(x => x.field_id === e.key);
        return f ? [[e.id, { value: String(f.value ?? '') }]] : [];
      })));
    } catch (e) { if (live.current && mine === generation.current) setNotice(e instanceof Error ? e.message : 'Read unavailable.'); }
    finally { if (live.current && mine === generation.current) setLoading(false); }
  }, [project, scenarioId, reloadKey]);
  useEffect(() => { void load(); }, [load]);
  const edits = store?.edits.filter(e => e.section === 'financing' &&
    (read?.fields.fields.some(f => f.field_id === e.key) ||
      (e.key === SOLAR_FINANCING_DRAFT_KEY && read?.studio.solar_review?.saved_draft))) ?? [];
  useReportDirty('sheet-debt-inline', edits.length);
  if (!read) return <section aria-label="Financing inputs"><p role="status">{loading ? 'Loading saved Financing inputs…' : notice}</p><button type="button" onClick={() => void load()}>Reload saved values</button></section>;
  const w = read.workspace, fields = read.fields;
  const doc = fields.fields.find(f => f.field_id === 'debt.bankability.configuration');
  const bankEditable = w.save_all?.available === true && read.studio.editable && doc?.binding_label === 'bound' && !fields.project.protected_reference
    && !(w.save_all.excluded ?? []).includes('debt.bankability.configuration');
  const stage = (f: SheetFieldPayload, value: string) => {
    store?.stage({ section: 'financing', key: f.field_id, label: f.label, unit: f.unit ?? '', baseline: String(f.value ?? ''), value,
      error: validateSheetField(f, value) ?? undefined }, { coalesce: true });
  };
  const draftBaseline = read.studio.solar_review?.saved_draft?.stored;
  const draftEdit = store?.get('financing', SOLAR_FINANCING_DRAFT_KEY);
  const canStageSolar = !!store && !loading && !notice && w.save_all?.available === true
    && w.save_all.sections?.includes('cells') === true && typeof draftBaseline === 'string'
    && !draftEdit?.conflict && read.studio.editable && !fields.project.protected_reference;
  const stageSolar = (value: string) => {
    if (!canStageSolar || typeof draftBaseline !== 'string') return;
    store?.stage({section:'financing', key:SOLAR_FINANCING_DRAFT_KEY, label:'Fixed Solar financing draft',
      unit:'', baseline:draftBaseline, value,
      meta:{displayBaseline:draftBaseline ? 'Saved draft · Run not released' : 'Not set',
            displayValue:value ? 'Senior → Mezzanine → SHL draft · Run not released' : 'Remove draft; use existing financing'}});
  };
  const savedCount = edits.length;
  return <section className="pr3b2" aria-label="Senior debt inputs" data-financing-editing="true" aria-busy={loading}>
    <header><h3>Senior lenders&rsquo; debt <small className="rcm-badge rcm-badge-input">INPUTS</small></h3>
      <button type="button" className="pr3b2-reload" disabled={loading} onClick={() => void load()}>Reload saved values</button></header>
    <p className="pr3b2-note" data-financing-save-hint="true">
      {savedCount ? <><strong>{savedCount} staged</strong> · </> : null}Edits on this page are staged. Press <strong>Save changes</strong> once for all of them, then <strong>Run model</strong>. Saving never runs the model.
    </p>
    <CapitalStructureSummary studio={read.studio} />
    {read.studio.solar_review && read.studio.project.code === project && read.studio.identity.scenario_id === scenarioId &&
      read.studio.identity.workbook_version === w.workbook.version && read.reloadKey === reloadKey &&
      <SolarLayeredReview key={JSON.stringify([project,scenarioId,reloadKey,read.studio.identity.content_hash,read.studio.identity.workbook_version])}
        studio={read.studio} onStage={canStageSolar ? stageSolar : undefined}
        stagedDraft={draftEdit?.conflict ? undefined : draftEdit?.value} stageConflict={draftEdit?.conflict?.message}
        onRevert={draftEdit ? () => { store?.revert(draftEdit.id); } : undefined}
        stale={loading || !!notice || (store?.identity != null &&
          (store.identity.projectId !== project || store.identity.activeScenario !== scenarioId ||
           store.identity.contentHash !== read.studio.identity.content_hash))} />}
    {notice && <p role="alert">{notice}</p>}
    {BLOCKS.map(block => {
      const fs = fields.fields.filter(f => blockOf(f) === block.id && !structured(f.field_id));
      if (!fs.length) return null;
      const pending = edits.filter(e => fs.some(f => f.field_id === e.key));
      return <fieldset key={block.id} data-financing-block={block.id} data-state={pending.some(e => e.conflict || e.error) ? 'error' : pending.length ? 'dirty' : 'clean'} disabled={loading || !store}>
        <legend>{block.label}{pending.length ? <small role="status"> {pending.length} staged</small> : null}</legend>
        <div className="pr3b2-rows" role="group">{fs.map(f => {
          const e = store?.get('financing', f.field_id), persisted = String(f.value ?? '');
          const foreign = !!e && (e.conflict?.code === 'SCOPE_CHANGED' || store?.identity?.projectId !== project || store.identity.activeScenario !== scenarioId);
          const value = foreign ? persisted : e?.value ?? persisted;
          const help = `pr3b2-unit-${f.field_id}`;
          return <div className="pr3b2-row" key={f.field_id} data-row-state={e?.conflict ? 'conflict' : e?.error ? 'invalid' : e ? 'staged' : persisted === '' ? 'missing' : 'saved'}>
            <label className="pr3b2-label" htmlFor={`pr3b2-${f.field_id}`}>{f.label}</label>
            <span className="pr3b2-value">{canEdit(f, w, fields) && store ? <>
              {f.field_type === 'select' && f.options?.length ? <select id={`pr3b2-${f.field_id}`} disabled={foreign} data-field-id={f.field_id} aria-describedby={help} aria-invalid={!!e?.error} value={value} onChange={ev => stage(f, ev.target.value)}>
                {!f.options.includes(value) && <option value={value}>{value || '—'}</option>}{f.options.map(o => <option key={o} value={o}>{f.option_labels?.[o] ?? o}</option>)}</select>
                : <input id={`pr3b2-${f.field_id}`} disabled={foreign} data-field-id={f.field_id} aria-describedby={help} aria-invalid={!!e?.error} autoComplete="off" inputMode="decimal" placeholder="not set" value={value} onChange={ev => stage(f, ev.target.value)} />}
            </> : <output id={`pr3b2-${f.field_id}`} data-field-id={f.field_id} data-locked-value={f.field_id}>{f.display_value ?? (persisted || '—')}</output>}</span>
            <span className="pr3b2-unit" id={help}>{f.unit}{!canEdit(f, w, fields) ? <small> · read-only: {w.save_all?.reason || f.binding_label}</small> : persisted === '' && !e ? <small> · not set</small> : e ? <small> · staged</small> : null}</span>
            {e?.conflict && <small className="pr3b2-msg" role="alert">{e.conflict.message}</small>}
            {e?.error && <small className="pr3b2-msg" role="alert">{e.error}</small>}
          </div>;
        })}</div>
        {pending.length > 0 && <div className="pr3b2-actions" data-block-actions={block.id}>
          <button type="button" onClick={() => { pending.forEach(e => store?.revert(e.id)); }}>Reset {block.label}</button>
          {pending.some(e => e.conflict) && !pending.some(e => e.conflict?.code === 'SCOPE_CHANGED') && <button type="button" onClick={() => { pending.forEach(e => { const f = fs.find(f => f.field_id === e.key)!; store?.revert(e.id); store?.stage({ section: 'financing', key: e.key, label: e.label, unit: e.unit, baseline: String(f.value ?? ''), value: e.value }); }); }}>Keep my draft against these saved values</button>}
        </div>}
      </fieldset>;
    })}
    {read.studio.multisenior?.active && (
      <div className="rcm-callout" data-multisenior-active-notice="true">
        <strong>Two-Senior facility configuration is ACTIVE</strong>
        <p>Facility terms, rates, fees, repayment, and maturity own pricing and sizing. View facility tranches in <strong>Term Sheet &amp; Run Compare</strong>.</p>
      </div>
    )}
    {!read.studio.multisenior?.active && (
      <details className="pr3b2-bank" data-fin-target="bankability" data-fin-advanced="true"><summary>Advanced lender terms <small>— sizing method, lender case, period DSCR targets &amp; all-in rates, day count, fees, reserve</small></summary>
        <p className="pr3b2-note">One configuration document. Where it sets a value, it takes precedence over the matching row above (the row is then read-only). Staged with your other changes.</p>
        <BankabilityEditor project={project} view={read.studio.bankability} editable={bankEditable && !loading} rawBaseline={String(doc?.value ?? '')} />
      </details>
    )}
    <details className="pr3b2-facilities" data-fin-target="facilities" data-fin-advanced="true"><summary>Senior facilities <small>— saved structure, read-only</small></summary>
      <CapitalStackView studio={read.studio} />
    </details>
  </section>;
}
