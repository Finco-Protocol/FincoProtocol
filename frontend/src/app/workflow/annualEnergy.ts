import { parseStrictDecimal } from "./ModelWorkflowValidation";

const quantity = new Intl.NumberFormat("en-GB", { maximumFractionDigits: 2 });

/** Annual energy to full-load hours for the capacity on screen. Exact decimal text, no rounding to a display format. */
export function hoursFromAnnualMwh(mwhText: string, capacityMw: number): { ok: true; hours: string } | { ok: false; message: string } {
  const parsed = parseStrictDecimal(mwhText.trim());
  if (!parsed.ok) return { ok: false, message: parsed.message };
  if (!(capacityMw > 0) || !Number.isFinite(capacityMw)) return { ok: false, message: "Enter a capacity above zero first." };
  if (parsed.value <= 0) return { ok: false, message: "Enter annual energy above zero." };
  const hours = parsed.value / capacityMw;
  if (hours > 8760) return { ok: false, message: `${quantity.format(hours)} h/yr is more than the 8,760 hours in a year. Check MWh and MW.` };
  return { ok: true, hours: String(hours) };
}
