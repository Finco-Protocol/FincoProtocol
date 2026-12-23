import { useFramed } from "./frame/layout";
import { sayPlain } from "./frame/say";
// What the project's vertical is released for.  Text comes from the canonical
// product-capability registry carried by the workspace payload (status, runnable, limitations);
// only the pilot-tier wording is fixed copy.  Presentation only.

import type { VerticalScope } from "./types";

const TIER_TEXT: Record<VerticalScope["pilot_tier"], { badge: string; lead: (name: string) => string }> = {
  PILOT_CANDIDATE: {
    badge: "PILOT CANDIDATE",
    lead: (name) => `${name} is one of the two institutional pilot candidate verticals.`,
  },
  LIVE: {
    badge: "LIVE",
    lead: (name) => `${name} is live for the scope described here.`,
  },
  PREVIEW: {
    badge: "PREVIEW VERTICAL",
    lead: (name) => `${name} is a preview. It runs on the shared model engine through a vertical adapter, and its validation coverage is narrower than Solar and Wind. Treat results as exploratory, not as a validated full-vertical financial model.`,
  },
  RELEASE_CLOSED: {
    badge: "RELEASE CLOSED",
    lead: (name) => `${name} is not released for Runs yet.`,
  },
  UNCLASSIFIED: { badge: "SCOPE UNCONFIRMED", lead: () => "The release scope of this project type could not be confirmed. Do not rely on its results for a pilot." },
};

export function VerticalScopeBanner({ vertical }: { vertical?: VerticalScope }) {
  const framed = useFramed();
  if (!vertical) return null;
  // The new workspace says it once, on the start page and beside the results: what is not covered, in the words of the registry.
  if (framed) return vertical.pilot_tier === "PILOT_CANDIDATE" || vertical.pilot_tier === "LIVE" ? <VerticalLimits vertical={vertical} /> : <div className="wsf-note" role="note" data-vertical={vertical.key || "unknown"} data-pilot-tier={vertical.pilot_tier}>
    <strong>{vertical.pilot_tier === "PREVIEW" ? `${vertical.public_name || "This project type"} is a trial version.` : `${vertical.public_name || "This project type"} is not released.`}</strong>{" "}
    {vertical.pilot_tier === "PREVIEW" ? "It was tested less than solar and wind. Do not rely on the results alone." : "Do not rely on its results."}<VerticalLimits vertical={vertical} /></div>;
  const tier = TIER_TEXT[vertical.pilot_tier] ?? TIER_TEXT.UNCLASSIFIED;
  const name = vertical.public_name || "This vertical";
  return (
    <div className={`rx-vertical rx-vertical-${vertical.pilot_tier.toLowerCase().replace(/_/g, "-")}`} role="note"
      data-vertical={vertical.key || "unknown"} data-pilot-tier={vertical.pilot_tier}>
      <span className="rx-badge">{tier.badge}</span>{" "}
      <span>{tier.lead(name)}</span>
      {vertical.status_note && vertical.pilot_tier !== "PILOT_CANDIDATE" && <span> {vertical.status_note}</span>}
      {vertical.limitations.length > 0 && (
        <details className="rx-vertical-limits">
          <summary>Known limitations</summary>
          <ul>{vertical.limitations.map((item) => <li key={item}>{item}</li>)}</ul>
        </details>
      )}
    </div>
  );
}

function VerticalLimits({ vertical }: { vertical: VerticalScope }) {
  return vertical.limitations.length === 0 ? null : <details data-vertical-limits="true"><summary>What the model does not cover</summary>
    <ul>{vertical.limitations.map((item) => <li key={item}>{sayPlain(item)}</li>)}</ul></details>;
}
