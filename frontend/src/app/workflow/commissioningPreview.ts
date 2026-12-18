import { isIsoDate } from "./ModelWorkflowValidation";
import type { Window } from "./contractCoverage";

export type UnbookedTestSale = { date: string; mwh: string; price: string; relatedCost: string };

export function commissioningMargin(sale: UnbookedTestSale, construction: Window): {
  gross: number; relatedCost: number; margin: number;
} | {error: string} | null {
  if (sale.date && (!isIsoDate(sale.date) || sale.date < construction.start || sale.date >= construction.end)) {
    return {error:"The metered delivery date must be during the saved construction window, strictly before COD."};
  }
  if (![sale.date,sale.mwh,sale.price,sale.relatedCost].every(s=>s.trim())) return null;
  const number = (text:string) => /^-?\d+(?:\.\d+)?$/.test(text.trim()) ? Number(text) : NaN;
  const mwh=number(sale.mwh), price=number(sale.price), relatedCost=number(sale.relatedCost);
  const gross=mwh*price, margin=gross-relatedCost;
  if (!(mwh>0) || !(relatedCost>=0) || ![gross,relatedCost,margin].every(Number.isFinite)) {
    return {error:"Use a positive MWh quantity, a realized price and an explicit non-negative related cost. Use a decimal point without separators."};
  }
  if (Math.max(Math.abs(gross),relatedCost,Math.abs(margin))>=1e12) {
    return {error:"The amount is outside this preview's display range."};
  }
  return {gross,relatedCost,margin};
}
