import { useEffect, useLayoutEffect, useRef, useState, type FormEvent } from "react";
import type { BessCapability, BessPreview, BessResponse } from "./types";
import "./bessSetup.css";

/** Local memory only. This form never addresses a project, scenario or writer. */
function BessSetupEditor({ capability, requestId, csrfToken, creatorReady, onChooseStorage }: {
  capability: BessCapability; requestId: string; csrfToken: string; creatorReady: boolean; onChooseStorage?: () => void;
}) {
  const [cap, setCap] = useState(capability);
  const [open, setOpen] = useState(false);
  const [raw, setRaw] = useState("");
  const [loadedRaw, setLoadedRaw] = useState<string | null>(null);
  const [values, setValues] = useState<Record<string, string>>({});
  const [edits, setEdits] = useState<Record<string, string>>({});
  const [result, setResult] = useState<BessPreview | null>(null);
  const [error, setError] = useState("");
  const [busy, setBusy] = useState(false);
  const revision = useRef(0);
  const pending = useRef<AbortController | null>(null);
  const heading = useRef<HTMLHeadingElement>(null);
  const retainedUrl = useRef(window.location.href);
  const allowLeave = useRef(false);

  function invalidate() {
    revision.current += 1;
    pending.current?.abort(); pending.current = null;
    setResult(null); setError(""); setBusy(false);
  }
  useEffect(() => () => { revision.current += 1; pending.current?.abort(); }, []);
  useEffect(() => {
    setCap(capability);
    revision.current += 1; pending.current?.abort();
    setResult(null); setBusy(false);
  }, [capability, requestId, csrfToken]);
  useEffect(() => { if (open) heading.current?.focus(); }, [open]);
  useLayoutEffect(() => {
    if (!raw) return;
    const warn = (event: BeforeUnloadEvent) => { event.preventDefault(); event.returnValue = ""; };
    const confirmLeave = () => window.confirm("Leave Storage setup? The local BESS input will be lost; nothing has been saved.");
    const click = (event: MouseEvent) => {
      if (!(event.target instanceof Element) || !event.target.closest("[data-wizard-cancel]")) return;
      if (!confirmLeave()) { event.preventDefault(); event.stopImmediatePropagation(); }
      else allowLeave.current = true;
    };
    const changed = (event: Event) => {
      const next = new URL(window.location.href);
      if (next.href === retainedUrl.current) return;
      // Seeded path changes retain this mounted editor and all raw inputs.
      if (allowLeave.current || (next.hash.startsWith("#new-project") && next.searchParams.get("setup") !== "blank")) {
        retainedUrl.current = next.href; return;
      }
      if (!confirmLeave()) {
        event.stopImmediatePropagation();
        window.history.replaceState(window.history.state, "", retainedUrl.current);
        window.dispatchEvent(new HashChangeEvent("hashchange"));
      } else retainedUrl.current = next.href;
    };
    window.addEventListener("beforeunload", warn);
    window.addEventListener("click", click, true);
    window.addEventListener("hashchange", changed, true);
    window.addEventListener("popstate", changed, true);
    return () => {
      window.removeEventListener("beforeunload", warn); window.removeEventListener("click", click, true);
      window.removeEventListener("hashchange", changed, true); window.removeEventListener("popstate", changed, true);
    };
  }, [raw]);

  async function validate(event: FormEvent) {
    event.preventDefault();
    if (!cap.preview_supported || busy) return;
    invalidate();
    const attempt = revision.current;
    const controller = new AbortController(); pending.current = controller;
    setBusy(true);
    try {
      const response = await fetch("/v2/model-react/new-project/bess-preview", {
        method: "POST", credentials: "same-origin", signal: controller.signal,
        headers: { "Content-Type": "application/json", Accept: "application/json" },
        body: JSON.stringify({ request_id: requestId, csrf_token: csrfToken, native_json: raw,
          edits: loadedRaw === raw ? edits : {} }),
      });
      const body: BessResponse | null = await response.json().catch(() => null);
      if (attempt !== revision.current) return;
      if (body?.capability) setCap(body.capability);
      if (!response.ok || !body?.ok || !body.preview || !body.capability?.preview_supported) {
        setError(response.status === 401 || response.status === 403
          ? "Session validation expired. Your local input is retained; sign in and reopen setup to validate."
          : `${body?.code ?? "BESS_PREVIEW_UNAVAILABLE"}: ${body?.message ?? "Validation is unavailable. Your local input is retained."}`);
        return;
      }
      setResult(body.preview);
      if (loadedRaw !== raw) {
        setValues(body.preview.battery); setEdits({}); setLoadedRaw(raw);
      }
    } catch {
      if (attempt === revision.current) setError("The server could not validate this input. Your local input is retained.");
    } finally {
      if (attempt === revision.current) { setBusy(false); pending.current = null; }
    }
  }

  const release = storageRelease(cap, creatorReady);
  return <>{release === "released" && <section className="bess-setup-creator" aria-labelledby="bess-creator-title" data-storage-creator="available">
      <div><h3 id="bess-creator-title">Create a Storage project</h3>
        <p>New project → Approved Defaults → <strong>Storage</strong> → acknowledge the limitations → Next.
          Limited release: standalone grid-merchant Storage only; Solar+BESS and Wind+BESS are not supported.</p></div>
      {onChooseStorage && <button type="button" className="rx-button" data-choose-storage="true" onClick={onChooseStorage}>Choose Storage</button>}
    </section>}
  <section className={`bess-setup${release === "released" ? " bess-setup-optional" : ""}`} aria-labelledby="bess-setup-title"
    data-bess-setup="true" data-storage-release={release}>
    {release === "released" ? <>
      <div className="bess-setup-heading">
        <div><h3 id="bess-setup-title">Optional: native Storage input preview</h3>
          <p>Read-only check of a native BESS JSON in this tab. It is not the Storage creator.</p></div>
        <span className="rcm-tier" data-preview-badge="true">PREVIEW ONLY</span>
      </div>
    </> : <div className="bess-setup-heading">
      <div><h3 id="bess-setup-title">Standalone Storage / BESS</h3>
        <p>{release === "closed" ? "Separate battery storage model · financial lifecycle unavailable"
          : "Storage creator status could not be confirmed. Only the read-only preview is offered here."}</p></div>
      <span className="rcm-tier rcm-tier-release_closed" data-storage-creator={release}>{release === "closed" ? "NOT RELEASED" : "STATUS UNAVAILABLE"}</span>
    </div>}
    <dl className="bess-capabilities" aria-label="What this preview does">
      {([
        ["Registered reference", cap.reference_exists], ["Validate input", cap.preview_supported],
        ["Preview creates a project", cap.create_supported], ["Preview saves inputs", cap.save_supported], ["Preview runs a model", cap.run_supported],
      ] as const).map(([label, supported]) => <div key={label}><dt>{label}</dt><dd>{supported ? "Yes" : "No"}</dd></div>)}
    </dl>
    <p>The protected Storage reference stays read-only and cannot be cloned. This preview keeps input in this browser tab only; it does not create a financial project or save a draft.</p>
    <button type="button" className="rx-button rx-button-secondary" aria-expanded={open} aria-controls="bess-local-preview"
      disabled={!cap.preview_supported || !csrfToken} onClick={() => setOpen(!open)}>
      {open ? "Hide setup preview (keep input)" : "Preview standalone Storage inputs"}
    </button>
    <div id="bess-local-preview" hidden={!open}>
      <h4 ref={heading} tabIndex={-1}>Local BESS setup preview</h4>
      <p id="bess-input-help">Paste your complete native BESS configuration JSON. Declare dispatch, EUR/MWh prices, UTC hourly start/end, battery balance and degradation conventions explicitly. FINCO supplies no assumptions here. Use synthetic inputs for evaluation.</p>
      <form onSubmit={(event) => void validate(event)} noValidate>
        <label htmlFor="bess-native-json">Explicit native configuration (JSON)</label>
        <textarea id="bess-native-json" rows={6} value={raw} spellCheck={false}
          aria-describedby="bess-input-help bess-local-warning" aria-invalid={Boolean(error)}
          onChange={(event) => { invalidate(); setRaw(event.target.value); }} />
        <p id="bess-local-warning" className="rx-note">Input is lost when you leave or reload this page. Hiding this preview or changing the setup path keeps it here until you leave.</p>
        {loadedRaw !== null && <fieldset disabled={loadedRaw !== raw || !cap.preview_supported}>
          <legend>Canonical battery inputs</legend>
          {loadedRaw !== raw && <p role="status">Configuration changed. Validate it to refresh these fields; earlier edits are retained until validation succeeds.</p>}
          <div className="bess-field-grid">{cap.fields.map((field) => <div key={field.name}>
            <label htmlFor={`bess-${field.name}`}>{field.label} ({field.unit})</label>
            <input id={`bess-${field.name}`} type="text" inputMode="decimal" value={values[field.name] ?? ""}
              data-bess-field={field.name} aria-describedby="bess-physical-help"
              onChange={(event) => { invalidate(); setValues({ ...values, [field.name]: event.target.value });
                setEdits({ ...edits, [field.name]: event.target.value }); }} />
            <small>{field.name}</small>
          </div>)}</div>
          <p id="bess-physical-help">Usable DC energy differs from installed energy. Efficiencies and state of health are fractions, not percentages. Round-trip efficiency must match charge × discharge efficiency. Equivalent full cycles come from the explicit dispatch and native DC two-way convention; no cycles/day assumption is added.</p>
        </fieldset>}
        <p><button className="rx-button" type="submit" disabled={!raw.trim() || busy || !cap.preview_supported || !csrfToken}
          aria-busy={busy}>{busy ? "Validating…" : "Validate setup on server"}</button></p>
        <div aria-live="polite" aria-atomic="true">
          {error && <p role="alert" className="rx-status rx-status-error" data-bess-error="true">{error}</p>}
          {result && <div className="bess-validation" data-bess-validated="true">
            <strong>Native schema valid · financial activation blocked</strong>
            <dl><div><dt>Duration (usable MWh ÷ discharge MW)</dt><dd><output>{result.battery.duration_hours} h</output></dd></div>
              <div><dt>Explicit hourly horizon</dt><dd>{result.start} → {result.end}</dd></div>
              <div><dt>Dispatch</dt><dd>{result.dispatch_mode} · {result.dispatch_rows} rows · {result.events} events</dd></div>
              <div><dt>Rated discharge power / usable DC capacity</dt><dd>{result.battery.discharge_power_mw} MW / {result.battery.usable_energy_mwh} MWh (installed {result.battery.installed_energy_mwh} MWh)</dd></div>
              <div><dt>Efficiencies (charge × discharge = RTE)</dt><dd>{result.battery.charge_efficiency} × {result.battery.discharge_efficiency} = {result.battery.round_trip_efficiency}</dd></div>
              <div><dt>State-of-charge bounds</dt><dd>{result.battery.soc_min} – {result.battery.soc_max} (initial {result.battery.initial_energy_mwh} / terminal {result.battery.terminal_energy_mwh} MWh)</dd></div></dl>
            {result.declared_terms && (
              <div className="bess-declared-terms" data-bess-declared-terms="true">
                <p className="rx-note">Declared terms ({result.declared_terms.scope}) · SHA-256 <code>{result.declared_terms.native_input_sha256.slice(0, 16)}…</code></p>
                <dl>
                  <div><dt>Variable O&amp;M</dt><dd>{result.declared_terms.costs.variable_om.value ?? "NOT_AVAILABLE"} {result.declared_terms.costs.variable_om.unit ?? ""}</dd></div>
                  <div><dt>CAPEX / Fixed OPEX / Tax</dt><dd>{result.declared_terms.costs.capex.status} / {result.declared_terms.costs.fixed_opex.status} / {result.declared_terms.costs.tax.status}</dd></div>
                  <div><dt>Funding / Debt / DSCR</dt><dd>{result.declared_terms.financing.funding.status} / {result.declared_terms.financing.debt.status} / {result.declared_terms.financing.dscr.status}</dd></div>
                  <div><dt>Capacity / Ancillary / Tolling</dt><dd>{result.declared_terms.dispatch_and_prices.capacity.status} / {result.declared_terms.dispatch_and_prices.ancillary.status} / {result.declared_terms.dispatch_and_prices.tolling.status}</dd></div>
                </dl>
                {result.declared_terms.dispatch_and_prices.rows.length > 0 && (
                  <details>
                    <summary>Declared dispatch &amp; price rows ({result.declared_terms.dispatch_and_prices.rows.length} of {result.declared_terms.dispatch_and_prices.total_rows})</summary>
                    <div className="bess-table-scroll">
                      <table>
                        <thead><tr><th>Coordinate ({result.declared_terms.dispatch_and_prices.time_basis})</th><th>Charge MW</th><th>Discharge MW</th><th>Aux MW</th><th>Buy EUR/MWh</th><th>Sell EUR/MWh</th></tr></thead>
                        <tbody>
                          {result.declared_terms.dispatch_and_prices.rows.map((r, idx) => (
                            <tr key={idx}>
                              <td>{String(r.coordinate)}</td><td>{String(r.charge_mw)}</td><td>{String(r.discharge_mw)}</td>
                              <td>{String(r.auxiliary_grid_mw)}</td><td>{String(r.buy_price_eur_mwh)}</td><td>{String(r.sell_price_eur_mwh)}</td>
                            </tr>
                          ))}
                        </tbody>
                      </table>
                    </div>
                  </details>
                )}
              </div>
            )}
            <p>Schema validation does not evaluate physical dispatch balance, align a financial period axis, or prove revenue, financing or Results. Nothing was saved or run.</p>
          </div>}
        </div>
      </form>
    </div>
    <details><summary>{release === "released" ? "Preview scope and Storage limitations" : "Why Create, Save and Run are unavailable"}</summary>
      <ul>{cap.blockers.map((blocker) => <li key={blocker.code}>{blocker.message}</li>)}</ul>
    </details>
    <p className="rx-note">Solar+BESS and Wind+BESS setup are outside this standalone preview.</p>
  </section></>;
}

/** FINCO53K: released only when the server projection AND the wizard's own creator options agree; anything else fails closed. */
function storageRelease(cap: BessCapability, creatorReady: boolean): "released" | "closed" | "unconfirmed" {
  const creator = cap.storage_creator;
  if (creator?.scope !== "STORAGE_DEDICATED_CREATOR") return "unconfirmed";
  if (creator.public_release === "LIMITED_RELEASE" && creator.creator_available === true) return creatorReady ? "released" : "unconfirmed";
  if (creator.public_release === "NOT_RELEASED" && creator.creator_available === false) return creatorReady ? "unconfirmed" : "closed";
  return "unconfirmed";
}

/** Dedicated read-only capability surface; the released creator stays unchanged. */
export function BessSetupPreview({ creatorReady = false, onChooseStorage }: { creatorReady?: boolean; onChooseStorage?: () => void }) {
  const [context, setContext] = useState<{ capability: BessCapability; request_id: string; csrf_token: string } | null>(null);
  const [error, setError] = useState("");
  const [attempt, setAttempt] = useState(0);
  useEffect(() => {
    const controller = new AbortController();
    setError("");
    void fetch("/v2/model-react/new-project/bess-options", {
      credentials: "same-origin", cache: "no-store", signal: controller.signal, headers: { Accept: "application/json" },
    }).then(async (response) => {
      const body = await response.json().catch(() => null);
      if (controller.signal.aborted) return;
      if (!response.ok || !body?.ok || !body.capability || !body.request_id || !body.csrf_token) {
        setError("Storage setup preview is unavailable. Check your session and retry."); return;
      }
      setContext(body);
    }).catch(() => { if (!controller.signal.aborted) setError("Storage setup preview could not be loaded."); });
    return () => controller.abort();
  }, [attempt]);
  if (context) return <BessSetupEditor capability={context.capability} requestId={context.request_id} csrfToken={context.csrf_token}
    creatorReady={creatorReady} onChooseStorage={creatorReady ? onChooseStorage : undefined} />;
  return <section className="bess-setup" aria-label="Standalone Storage setup availability">
    <h3>Standalone Storage / BESS</h3>
    {error ? <><p role="alert">{error}</p><button className="rx-button rx-button-secondary" type="button" onClick={() => setAttempt(attempt + 1)}>Retry Storage preview</button></>
      : <p role="status">Loading Storage availability…</p>}
  </section>;
}
