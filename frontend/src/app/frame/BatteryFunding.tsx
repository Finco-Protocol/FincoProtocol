// B1c/B1d: how a battery is funded. The choice and the loan share are only valid together, so both go to the shared pending changes and
// leave in the same combined save; the server checks them again. No amount is calculated here.
import { useOptionalChanges } from "../editing/ChangesProvider";
import type { BessRunInputs } from "../bess/bessApi";

const MODE = "project_setup.bess.financing_mode", SHARE = "debt.senior.gearing_pct";

export function BatteryFunding({ project, inputs, disabled }: { project: string; inputs: BessRunInputs; disabled: boolean }) {
  const store = useOptionalChanges();
  const savedMode = inputs.financing_mode_explicit ? inputs.financing_mode : "", savedShare = String(inputs.gearing_pct ?? "");
  const mode = store?.get("inputs", MODE)?.value || inputs.financing_mode;
  const choose = (next: "SENIOR_DEBT" | "ALL_EQUITY") => {
    if (!store || next === mode) return;
    store.stage({ section: "inputs", key: MODE, label: "How the battery is funded", unit: "", baseline: savedMode, value: next,
      meta: { displayBaseline: inputs.financing_mode === "ALL_EQUITY" ? "Share capital only" : "Senior loan and share capital", displayValue: next === "ALL_EQUITY" ? "Share capital only" : "Senior loan and share capital" } });
    const share = store.get("financing", SHARE)?.value ?? savedShare;
    if (next === "ALL_EQUITY") store.stage({ section: "financing", key: SHARE, label: "Loan share", unit: "%", baseline: savedShare, value: "0" });
    else if (share.trim() === "" || Number(share) === 0) {
      if (Number(savedShare) > 0) { const edit = store.get("financing", SHARE); if (edit) store.revert(edit.id); }
      else store.stage({ section: "financing", key: SHARE, label: "Loan share", unit: "%", baseline: savedShare, value: "", error: "Enter the loan share. It has to be above 0 %." });
    }
  };
  return <section className="wsf-panel" data-battery-funding={mode} data-project={project} aria-label="How the battery is funded">
    <fieldset className="wsf-choice" disabled={disabled || !store}><legend>How is the battery funded?</legend>
      <label><input type="radio" name="battery-funding" checked={mode === "SENIOR_DEBT"} data-battery-funding-choice="SENIOR_DEBT" onChange={() => choose("SENIOR_DEBT")} /><span><strong>Senior loan and share capital</strong> The loan follows the terms below. Share capital pays the rest.</span></label>
      <label><input type="radio" name="battery-funding" checked={mode === "ALL_EQUITY"} data-battery-funding-choice="ALL_EQUITY" onChange={() => choose("ALL_EQUITY")} /><span><strong>Share capital only</strong> No loan. The loan terms below stay stored for later. Debt cover does not apply (n/a).</span></label>
    </fieldset>
  </section>;
}
