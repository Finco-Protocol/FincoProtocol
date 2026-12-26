// The Battery page for a plan with its own values for every hour: read a file, look at what it has, use it, take it out again.
import { useMemo, useState } from "react";
import { HOUR_LABELS, hoursBetween, hoursFile, type HourRow, type PackedHours, packHours, readHours, sumHours, timeOf, unpackHours } from "./hourlyPlan";

const count = (n: number) => n.toLocaleString("en-GB");
const usesComma = () => (1.5).toLocaleString().includes(",");

function Summary({ rows, title }: { rows: readonly HourRow[]; title: string }) {
  const s = useMemo(() => sumHours(rows), [rows]);
  return <><p>{count(rows.length)} hours. Buys {s.charged} MWh for charging and sells {s.sold} MWh. {s.stops ? `The battery stands still in ${count(s.stops)} hours.` : "The battery works in every hour."}</p>
    <div className="wsf-scroll" tabIndex={0} role="region" aria-label={title}><table className="wsf-table" data-hours-summary="true">
      <thead><tr><th scope="col">In one hour</th><th scope="col" data-kind="number">Lowest</th><th scope="col" data-kind="number">Highest</th></tr></thead>
      <tbody>{HOUR_LABELS.map((label, i) => <tr key={label}><th scope="row">{label}</th><td data-kind="number">{s.range[i][0]}</td><td data-kind="number">{s.range[i][1]}</td></tr>)}</tbody></table></div></>;
}

export function BatteryHours({ plan, present, start, end, disabled, maxBytes, onUse, onBack }: {
  /** The hours in the inputs now; null while the plan is one day that repeats. */
  plan: PackedHours | null; present: () => HourRow[]; start: string; end: string; disabled: boolean; maxBytes: number;
  onUse: (hours: PackedHours) => void; onBack: () => void;
}) {
  const [read, setRead] = useState<{ rows: HourRow[]; packed: PackedHours; comma: boolean } | null>(null);
  const [problem, setProblem] = useState("");
  const [note, setNote] = useState("");
  const now = useMemo(() => (plan ? unpackHours(plan) : null), [plan]);
  const needed = hoursBetween(start, end), last = timeOf(Date.parse(end) - 3_600_000);
  const take = async (text: string) => {
    setRead(null); setProblem(""); setNote("");
    const result = readHours(text, start, end);
    if (!result.ok) { setProblem(result.message); return; }
    try {
      const packed = await packHours(result.rows, start, "Own hours");
      if (JSON.stringify(packed).length > maxBytes - 8_000) { setProblem("These hours have too many different digits for one plan. Use fewer decimals."); return; }
      setRead({ rows: result.rows, packed, comma: result.comma });
    } catch (e) { setProblem((e as Error).message); }
  };
  const download = () => {
    const url = URL.createObjectURL(new Blob([hoursFile(now ?? present(), start, usesComma())], { type: "text/csv;charset=utf-8" }));
    const link = document.createElement("a");
    link.href = url; link.download = "battery-hours.csv"; link.click();
    setTimeout(() => URL.revokeObjectURL(url), 10_000);
  };
  return <div data-battery-hours={plan ? "used" : "empty"}>
    {now && <><h3>The hours FINCO will use</h3><Summary rows={now} title="Hours in the plan" /></>}
    <p>The plan needs {count(needed)} hours, from {timeOf(Date.parse(start))} to {last} UTC, each hour once. Take the file with all hours, put in your numbers in Excel and read it back.</p>
    <div className="wsf-dialog-foot"><button type="button" className="fm-btn" data-hours-download="true" onClick={download}>Take the file with all hours</button>
      {plan && <button type="button" className="fm-btn" disabled={disabled} data-hours-back="true" onClick={onBack}>Go back to 24 own hours</button>}</div>
    <div className="wsf-fields">
      <label className="wsf-field"><span>Read the file</span><input type="file" accept=".csv,.txt,.tsv,text/csv,text/plain" disabled={disabled} data-hours-file="true"
        onChange={(e) => { const box = e.target, file = box.files?.[0]; if (file) void file.text().then(take, () => setProblem("The file could not be read.")).then(() => { box.value = ""; }); }} /></label>
      <label className="wsf-field"><span>Or paste the hours here</span><textarea rows={1} value="" disabled={disabled} data-hours-paste="true" onChange={() => undefined}
        onPaste={(e) => { e.preventDefault(); void take(e.clipboardData.getData("text")); }} /></label>
    </div>
    {problem && <p className="wsf-alert" role="alert" data-hours-problem="true">{problem} Nothing was entered.</p>}
    {read && <div className="wsf-proposal" data-hours-check="true"><h3>Check the hours</h3>
      <Summary rows={read.rows} title="Hours in the file" />
      {read.comma && <p>The numbers were read with a comma for decimals.</p>}
      <div className="wsf-dialog-foot"><button type="button" className="fm-btn fm-btn-primary" disabled={disabled} data-hours-use="true"
        onClick={() => { onUse(read.packed); setRead(null); setNote("These hours are now in your inputs. Save to store them."); }}>Use these hours</button>
        <button type="button" className="fm-btn" onClick={() => setRead(null)}>Cancel</button></div></div>}
    {note && <p className="wsf-ok" role="status" data-battery-note="true">{note}</p>}
  </div>;
}
