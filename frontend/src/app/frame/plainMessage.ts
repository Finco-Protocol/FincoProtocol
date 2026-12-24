// B1f: what a person reads when the server refuses something (pure). The refusal itself is never changed: the original text and its code
// stay under "Details for support". A known code gives the sentence that says what to do; any other sentence is kept without its code and
// without internal words.
import { friendlyMessage } from "../productLanguage";

const BATTERY: Array<[RegExp, string]> = [
  [/NO_SENIOR_LOAN_NOT_RELEASED/, "A project without a senior loan is not available yet. Choose a senior loan on Funding."],
  [/NO_SENIOR_LOAN_(LENDER_COSTS|RESERVE)/, "The building costs contain interest, fees or a reserve of a senior loan. Remove them on Building costs, or choose a senior loan on Funding."],
  [/BESS_CALENDAR_V2_RELEASE_CLOSED/, "This way of counting the last day is not available yet."],
  [/BESS_LAST_DAY_PRICES_MISSING/, "Add prices for the last day."],
  [/BESS_MINIMUM_SOH_BREACHED|BESS_SOH/, "The battery ages below the lowest allowed capacity before the project ends. Use fewer cycles a day, less ageing or a lower limit on the Battery page."],
  [/BESS_USEFUL_LIFE(_EXCEEDED)?/, "The battery is used longer than its life. Raise the life of the battery or shorten the project."],
  [/BESS_DISPATCH_SOC_INFEASIBLE|BESS_CLOSING_SOC|BESS_OPENING_SOC/, "The daily plan stores or sells more energy than the battery can hold in some year. Ageing makes it smaller every year. Use fewer cycles a day on the Battery page."],
  [/BESS_TERMINAL_SOC(_NOT_MET)?/, "The battery is not empty at the end of the plan. Sell everything that is charged on the same day."],
  [/BESS_INITIAL_SOC|BESS_INVENTORY_FINANCIAL_BASIS_UNRESOLVED|BESS_INITIAL_TERMINAL_INVENTORY/, "The battery has to start and end empty. Set the lowest stored energy to 0 %."],
  [/BESS_SIMULTANEOUS/, "The battery cannot charge and sell in the same hour."],
  [/BESS_POWER/, "An hour uses more power than the battery has. Check the hours against the charge power and the power."],
  [/BESS_GRID_POWER/, "An hour uses more power than the grid limit. The battery's own use counts too."],
  [/BESS_UNAVAILABLE/, "The plan uses an hour in which the battery is not available."],
  [/BESS_CAPACITY/, "The usable energy cannot be more than the installed energy, and the lowest stored energy has to be below the highest."],
  [/BESS_EFFICIENCY/, "Energy returned and the lowest allowed capacity have to be above 0 %."],
  [/BESS_RTE/, "Energy returned does not match its two parts. Enter it again on the Battery page."],
  [/BESS_DURATION/, "The duration does not match the energy and the power. Enter one of them again on the Battery page."],
  [/BESS_NUMBER|BESS_INTEGER/, "A battery value is missing, negative or outside its limits. Prices below zero are not supported."],
  [/BESS_FINANCE_AXIS|BESS_HORIZON/, "The hours of the battery plan do not cover the years of operation. Check the start of operation and the years, then open the Battery page and save the plan again."],
  [/BESS_DISPATCH|BESS_CONTINUITY|BESS_TIME/, "The plan needs 24 daily hours, or one price for every hour of the whole operation, in UTC without gaps."],
  [/BESS_EVIDENCE/, "Say where the plan comes from (at most 200 characters)."],
  [/BESS_OUTAGE/, "The planned outages overlap or lie outside the years of operation."],
  [/BESS_EVENT|BESS_POST_COD|BESS_REPLACEMENT_INVENTORY|BESS_AUGMENTATION_SOC/, "Adding or replacing battery capacity during operation is not available."],
  [/BESS_HYBRID_NOT_SUPPORTED|BESS_VERTICAL/, "A battery together with solar or wind in one project is not available."],
  [/BESS_DUPLICATE_REVENUE_AUTHORITY/, "A battery project earns only from its own plan. Remove the other contracts and prices."],
  [/BESS_RUN_CIT_RATE_NOT_ENTERED/, "Enter the profit tax rate on the Tax page and save. 0 % is a valid rate."],
  [/BESS_RUN_CONFIRMATION_REQUIRED/, "Check the costs and the tax before the run."],
  [/BESS_RUN_CONFIRMATION_STALE/, "The costs or the tax changed. Check them again before the run."],
  [/BESS_RUN_CONFIRMATION/, "The check of costs and tax is no longer valid. Press Run to see the present values."],
  [/BESS_STORAGE_HORIZON_ENVELOPE_EXCEEDED/, "A battery project can run for at most 25 years. Shorten the years on the Project page."],
  [/BESS_STORAGE_CONTRACT_REQUIRED|BESS_CONTRACT_UNAVAILABLE/, "Save the Battery page first."],
  [/BESS_STORAGE_CREATOR_REQUIRED|BESS_NEW_USER_PROJECT_CREATOR|BESS_CANONICAL_CREATOR/, "This battery project was not made with New project, so it cannot run. Make a new one."],
  [/BESS_ALL_EQUITY_REQUIRES_ZERO_GEARING/, "Funding with capital only needs a loan share of 0 %."],
  [/BESS_ALL_EQUITY|BESS_FINANCING_MODE|BESS_FINANCING_STRUCTURE/, "This funding is not available for a battery. Use a senior loan with share capital, or share capital only."],
  [/BESS_EQUITY_COMPONENTS_MISSING/, "Enter the share capital on the Funding page."],
  [/BESS_COST_AMOUNT_NOT_ENTERED/, "Enter an amount for every cost line that is used. 0 is an amount."],
  [/BESS_COST_NON_DEPRECIABLE_UNSUPPORTED/, "Every building cost of a battery has to be written off over its life."],
  [/BESS_COST_(ASSET_CLASS|TREATMENT|LIFE)/, "Choose the kind and the life in years for every building cost."],
  [/BESS_COST_INDEXATION/, "Enter the yearly rise for every yearly cost. 0 % is a valid rise."],
  [/BESS_COST_PAYMENT_PROFILE/, "The payments of every building cost have to add up to 100 % over the building periods."],
  [/BESS_COST_LABEL/, "Every cost line needs its own name."],
  [/BESS_COST_ITEMIZED_CAPEX_REQUIRED/, "Enter at least one building cost."],
  [/BESS_COST_/, "The battery cost lines cannot be used as they are. Check the amounts, the life and the payments on the Battery page."],
  [/BESS_FINANCIAL_(ACTIVATION_)?RELEASE_CLOSED|BESS_[A-Z_]*NOT_RELEASED/, "This is not available for batteries."],
  [/BESS_READ_ONLY_SCOPE/, "This project cannot be changed by you."],
  [/BESS_CSRF_INVALID/, "This page was open too long. Reload it and try again. Nothing was changed."],
  [/BESS_CONTEXT_CHANGED|BESS_STATE_MOVING|BESS_SAVED_PHYSICAL_INPUT_MISMATCH/, "The project changed in the meantime. Reload it and check the battery again."],
  [/BESS_SIZE|BESS_REQUEST_TOO_LARGE/, "The battery plan is too large."],
  [/BESS_/, "The battery values cannot be used as they are. Check the Battery page."],
];
const OTHER: Array<[RegExp, string]> = [
  [/EQUITY_SHL_EXCESS_FUNDING|G2A_FIXED_SOURCES_EXCEED_TOTAL_PROJECT_USES/, "The fixed amounts on the Funding page are more than the project needs. Lower them and leave the rest to the shareholder loan or the share capital."],
  [/EQUITY_SHL_BASE_TOKEN|EQUITY_SHL_CONFLICT/, "The money from the owners was changed elsewhere. Reload the page and enter your change again."],
  [/EQUITY_SHL_UNSUPPORTED_VERTICAL/, "A shareholder loan is available for solar and wind projects only."],
  [/SHL_(MATURITY|REPAYMENT|BULLET|TIMING)/, "The repayment dates of the shareholder loan do not fit the project. Choose dates within the years of operation on the Funding page."],
  [/ZERO_SENIOR_GEARING_NOT_SUPPORTED/, "Solar and wind projects need a senior loan. Enter a loan share above 0 % on the Funding page."],
  [/OPEX_ANNUAL_LINE_UNKNOWN/, "A cost that is no longer used still has amounts by year. Open Running costs by year, remove them and save."],
  [/ADMISSION_REFUSED|MODEL_BUSY|ENGINE_BUSY/, "The model is busy. Try again."],
  [/ENGINE_TIMEOUT/, "The run took too long and was stopped. Try again."],
  [/FINAL_CAS_CONFLICT/, "The project changed during the run, so its results were not stored. Run again."],
  [/CANCELLED/, "The run was stopped."],
];

const CODE = /\b[A-Z][A-Z0-9]*(?:_[A-Z0-9]+)+\b(?:\/v\d+)?|\b[0-9a-f]{12,64}\b|\b[A-Z]{2,}(?:-[A-Z0-9]+)+-\d+\b(?:\/v\d+)?/g;
const WORDS: Array<[RegExp, string]> = [
  [/\bNo Run was committed\b/gi, "Nothing was run"], [/\bcommitted (last )?run\b/gi, "finished run"], [/\buncommitted\b/gi, "unsaved"], [/\bcommitted\b/gi, "saved"], [/\bcommitments\b/gi, "agreed amounts"],
  [/\bcanonical(ly)? ?/gi, ""], [/\b(cost |financial |calculation |capital )?authorit(y|ies)\b/gi, "source"], [/\bevidence\b/gi, "record"], [/\bThe previous Last Run is (preserved|unchanged)\b/g, "Earlier results stay"],
  [/\bphysical envelope\b/gi, "available production"], [/\benvelope\b/gi, "limit"], [/\bworking copy\b/gi, "saved inputs"], [/\b(content |composite )?(digest|hash)(es)?\b/gi, "version"], [/\bsnapshots?\b/gi, "version"],
  [/\bLast Run\b/g, "last run"], [/\bCAPEX\b/g, "building cost"], [/\bOPEX\b/g, "running cost"], [/\bSHL\b/g, "shareholder loan"], [/\bfail(s|ed)? closed\b/gi, "is refused"],
];
export const INTERNAL_WORDS = /\b(digest|committed|canonical|authority|evidence|envelope|working copy|snapshot|composite hash)\b/i;

/** Replaces internal words in a sentence of the server. Numbers and names stay: what stands in quotes is a name somebody typed. */
export function plainWords(text: string): string {
  const names: string[] = [];
  let out = text.replace(/"[^"]*"|“[^”]*”/g, (name) => `\u0001${names.push(name) - 1}\u0002`).replace(/\(\s*(?:Reference|Code)\s*:\s*[^)]*\)/gi, "").replace(CODE, "");
  for (const [pattern, word] of WORDS) out = out.replace(pattern, word);
  return out.replace(/\(\s*[:;,.]*\s*\)/g, "").replace(/\s+([.,;:])/g, "$1").replace(/([:;,])\s*(?=[.:;,])/g, "").replace(/^\s*(?:error|refused)?\s*[:;,.-]+\s*/i, "").replace(/\s{2,}/g, " ").trim()
    .replace(/\u0001(\d+)\u0002/g, (_, i) => names[Number(i)]);
}

export function plainMessage(message: string | null | undefined, code?: string | null): { text: string; details: string | null } {
  const raw = (message ?? "").trim(), all = `${code ?? ""} ${raw}`;
  const done = (text: string) => ({ text, details: text === raw && !code ? null : [code && !raw.includes(code) ? code : "", raw].filter(Boolean).join(": ") || null });
  for (const [pattern, text] of [...BATTERY, ...OTHER]) if (pattern.test(all)) return done(text);
  if (/^Run committed\. Results come/.test(raw)) return { text: "The run is finished.", details: null };
  const words = plainWords(raw);
  if (/[a-z]{3,}.* .*[a-z]{2,}/i.test(words) && !/^[A-Z0-9 :.-]+$/.test(words)) {
    const sentence = words.charAt(0).toUpperCase() + words.slice(1);
    return done(sentence === raw ? raw : sentence);
  }
  const known = plainWords(friendlyMessage(code ?? raw, null, ""));
  return done(known || "FINCO could not do this. Check the values and try again.");
}
