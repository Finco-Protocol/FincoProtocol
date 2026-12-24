// The battery plan and the operating dates belong together: what the server says about other dates, and the plan the user accepted for them.
export interface PlanDates { start: string; end: string }
export interface Span extends PlanDates { hours: number }
export interface DatesPreview {
  contract_sha256: string | null; mode: "daily" | "hourly"; present: PlanDates; required: PlanDates; changed: boolean; settlement_policy?: string; blocked: string; own_plans: string[];
  hours: { present: number; required: number; kept: number }; added: Span[]; removed: Span[]; years: number; battery_life_years: number;
  periods: Array<Span & { kept: number }>;
}
/** The accepted proposal, and the typed dates and saved plan it was made for. */
export interface PlanWindow extends PlanDates { made: string; settlement_policy?: string }

export const dayText = (iso: string) => new Date(iso).toLocaleDateString("en-GB", { day: "numeric", month: "short", year: "numeric", timeZone: "UTC" });
/** The end is the hour after the last one: a plan to 1 January 00:00 has its last hours on 31 December. */
export const lastDay = (end: string) => dayText(new Date(Date.parse(end) - 3_600_000).toISOString());
