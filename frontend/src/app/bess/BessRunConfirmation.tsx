// FINCO53C (closed candidate): confirm the exact effective Storage hard CAPEX, fixed OPEX and CIT that a Run named.
// The values and digest come ONLY from the server's typed Run refusal; this saves the confirmation (Save != Run) and the
// user presses Run again. Nothing here calculates or runs anything.
import { useState } from "react";
import { parseRunConfirmationRefusal, saveRunConfirmation } from "./bessApi";

export function BessRunConfirmation({ project, message, onSaved }: { project: string; message: string; onSaved: (text: string) => void }) {
  const parsed = parseRunConfirmationRefusal(message);
  const [checked, setChecked] = useState(false);
  const [busy, setBusy] = useState(false);
  const [note, setNote] = useState<{ tone: "error"; text: string } | null>(null);
  if (!parsed) return null;
  async function confirm() {
    if (!parsed || !checked || busy) return;
    setBusy(true);
    const result = await saveRunConfirmation(project, parsed.digest);
    setBusy(false);
    if (result.kind === "saved") {
      onSaved("Confirmation saved. Press Run to calculate with exactly these values. Any later change to costs or tax needs a new confirmation.");
    } else {
      setNote({ tone: "error", text: result.message });
    }
  }
  return (
    <section className="fm-info-note" aria-labelledby="bess-run-confirm-title" data-bess-run-confirmation={parsed.code}>
      <h3 id="bess-run-confirm-title">Confirm Storage costs and tax before Run</h3>
      <p data-bess-run-confirmation-values="true">{parsed.summary}</p>
      <p>Storage cost categories are not approved in this version: the totals above are used as entered. The tax rate is the explicit project input (0 % is valid).</p>
      <label>
        <input type="checkbox" checked={checked} onChange={(e) => setChecked(e.target.checked)} data-bess-run-confirm-check="true" />
        {" "}I reviewed these exact values
      </label>
      {" "}
      <button type="button" className="fm-btn fm-btn-primary" disabled={!checked || busy} onClick={confirm} data-bess-run-confirm-save="true">
        {busy ? "Saving…" : "Save confirmation"}
      </button>
      {note && <p role="alert" data-bess-run-confirm-note={note.tone}>{note.text}</p>}
    </section>
  );
}
