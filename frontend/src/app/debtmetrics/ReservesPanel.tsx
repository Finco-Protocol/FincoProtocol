import { useSay } from "../frame/say";
import { useMemo } from "react";
import { reportAmount } from "../reportFormatting";
import { brokenPath, labelIndexes, linearScale, niceTicks } from "./format";
import type { DebtMetricsView } from "./types";

const W = 420, H = 200, M = { left: 56, right: 12, top: 12, bottom: 34 };

/** The cash DSRA balance the Run persisted (per-period lock-up status lives in the Period status matrix).  A requirement or a facility the Run did not persist is
 *  stated as missing — no zero balance is drawn and no green OPEN label is shown without the underlying evidence. */
export function ReservesPanel({ view, precision }: { view: DebtMetricsView; precision: number }) {
  const reserves = view.reserves;
  const say = useSay();
  if (!reserves) return null;
  return (
    <section className="dm-card" data-dm-reserves="true" aria-labelledby="dm-res-h">
      <h3 id="dm-res-h" className="rcm-h3">Reserves</h3>
      <div className="dm-res-cols">
        <div data-dm-dsra="true">
          <h4 className="dm-h4">Cash DSRA balance</h4>
          {!reserves.dsra.available ? <p className="dm-na" role="status">{say(reserves.dsra.reason ?? "")}</p>
            : !reserves.dsra.present ? <p className="dm-na" role="status" data-dm-dsra-none="true">{say(reserves.dsra.reason ?? "")}</p>
            : <DsraChart view={view} precision={precision} />}
          <p className="dm-note">{say(reserves.dsra.required?.reason ?? "")}</p>
          <p className="dm-note" data-dm-dsrf="true">{say(reserves.dsrf.reason)}</p>
        </div>
      </div>
      <div data-dm-gaps="true">
        <h4 className="dm-h4">{say("Not evidenced by this Run")}</h4>
        <ul className="dm-gaps">
          {reserves.unavailable_conclusions.map((g) => (
            <li key={g.id} data-dm-gap={g.id}><strong>{g.label}</strong> — <span className="dm-na-badge">{g.status}</span>
              <span className="dm-sub"> Needs: {g.missing.join("; ")}.</span></li>
          ))}
        </ul>
      </div>
    </section>
  );
}

function DsraChart({ view, precision }: { view: DebtMetricsView; precision: number }) {
  const periods = view.periods;
  const say = useSay();
  const g = useMemo(() => {
    const innerW = W - M.left - M.right, innerH = H - M.top - M.bottom;
    const vals = periods.map((p) => p.dsra_balance_keur).filter((v): v is number => v !== null);
    const hi = Math.max(0, ...vals);
    const x = (i: number) => M.left + ((i + 0.5) / Math.max(1, periods.length)) * innerW;
    const y = linearScale([0, hi || 1], [M.top + innerH, M.top]);
    return { x, y, innerH, ticks: niceTicks(0, hi || 1, 4) };
  }, [periods]);
  const line = brokenPath(periods.map((p, i) => ({ x: g.x(i), y: p.dsra_balance_keur === null ? null : g.y(p.dsra_balance_keur) })));
  return (
    <>
      <svg viewBox={`0 0 ${W} ${H}`} role="img" className="dm-chart dm-chart-small" aria-label="Cash DSRA balance by period (kEUR)">
        {g.ticks.map((t) => <g key={t}><line x1={M.left} x2={W - M.right} y1={g.y(t)} y2={g.y(t)} className="dm-grid" /><text x={M.left - 6} y={g.y(t) + 4} textAnchor="end" className="dm-axis">{reportAmount(t, precision)}</text></g>)}
        <path d={line} className="dm-line dm-line-dsra" fill="none" data-dm-series="dsra" />
        {periods.map((p, i) => (p.dsra_release_keur ?? 0) > 0 ? <text key={`r${i}`} x={g.x(i)} y={H - M.bottom - 4} className="dm-mark-rel" textAnchor="middle">▼</text>
          : (p.dsra_funding_keur ?? 0) > 0 ? <text key={`f${i}`} x={g.x(i)} y={H - M.bottom - 4} className="dm-mark-fund" textAnchor="middle">▲</text> : null)}
        {labelIndexes(periods.length, 5).map((i) => <text key={i} x={g.x(i)} y={H - 10} textAnchor="middle" className="dm-axis">{periods[i].label}</text>)}
      </svg>
      <p className="dm-sub">{say("kEUR · ▲ funding · ▼ release (as persisted)")}{view.reserves?.dsra.initial_funding_keur != null ? ` · initial cash DSRA funding ${reportAmount(view.reserves.dsra.initial_funding_keur, precision)}` : ""}</p>
    </>
  );
}
