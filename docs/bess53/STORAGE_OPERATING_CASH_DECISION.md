# Storage: operating cash deficits and statement use

## Safe treatment until a funding policy is approved

A Storage Run can complete its calculation and retain immutable evidence while its statements remain unsuitable for a financing or investment decision. Run freshness is separate. A failed cash or balance check is `DIAGNOSTIC_ONLY` in current and historical Statements and Results; a check that cannot be evaluated is `EVIDENCE_UNAVAILABLE`, not a Pass. The existing hard checks and signed, full-precision values are unchanged. No ledger entry, operating equity, debt, reserve availability or repayment capacity is imputed.

The model's signed distribution-account release can be negative when there is no cash to distribute. The shareholder-waterfall input for that row is floored at zero; it is availability for payment, not an operating cash posting. In a cash-negative all-equity model with no draws, cash or distribution carry, the P&L loss reduces retained earnings but the deficit does not reduce a recognized cash account or create a funded liability. The closing balance-sheet difference can then accumulate each period's deficit. Do not equate any single-period deficit with the cumulative closing imbalance, or call either of them a sponsor-equity requirement without approved timing and funding terms.

Model checks retain the signed cash handoff, the distinction between cash before and after modeled reserve movements, closing balances, and the reported balance-sheet difference where present. Historical Runs without a trace leave those fields unavailable. All operating periods require a full-precision balance residual at the Run Integrity tolerance, even when there is no Senior debt. Missing evidence is not zero. Diagnostic values remain the Run's original evidence, not a basis for a clean lender view.

## Owner decision needed before any accounting change

1. **Keep the non-reportable treatment**, or authorize a hard refusal when no funded source covers a deficit. Decide whether an immutable diagnostics-only Run should still be kept or whether the prior Last Run should remain unchanged on refusal. Define which reviewed outputs, if any, may show the raw failed figures.
2. **Authorize a specific modeled source.** Identify the instrument or documented payable, when it can be drawn or paid, cap and remaining availability, funding priority and restrictions, and how opening cash, reserves, debt service, and equity distributions interact. A sponsor top-up needs dated actual modeled contributions and matching sponsor flows and equity postings. A debt draw requires its own agreement and liability service; a payment deferral requires explicit expense, payable and settlement timing. No default facility, balancing entry, or retroactive cash is permitted.

With a funding policy, test each dated cash and posting identity through all statements and sponsor flows. Any shortfall beyond authorized available funds remains ineligible. Verify viable all-equity and Senior-funded controls separately; a Senior financing failure must not fall through to all equity. No policy here changes the Storage release or capacity gates, comparisons, or spreadsheet outputs.
