# Financing in Inputs: working terms and committed funding

Open **Inputs → Financing**. The Sources & Uses panel separates working assumptions from the Last Run. The two Basic cards are Senior loan and Sponsor funding. They sit together on a wide screen and stack in reading order on narrower screens. Both use the same **Save changes** review and atomic workbook transaction. Running the model is a separate action. A previous Run stays immutable when there is a staged edit, a rejected save, or an unsuccessful Run.

| Working term | What it means |
| --- | --- |
| Gearing | Maximum sizing input, not cash funded or the achieved gearing. |
| Senior interest, tenor and sizing DSCR | Existing bound model assumptions. A calibrated schedule or released facility configuration can own a row instead of a Basic scalar. Achieved coverage and contractual covenants remain distinct. |
| Sponsor equity only | No shareholder loan. The existing equity-only model determines any remaining sponsor equity required after prior sources; this is not a recorded cash commitment or a debt-free project. |
| Equity plus shareholder loan | The existing model allocates remaining sponsor funding to the shareholder loan under this elected policy. Equity, share premium and other entered equity are not shareholder debt. Timing, coupon and repayment retain their saved authority. |

Saving never publishes new funding figures, injects a funding source, or changes the sizing rules. The committed summary shows a binding and date where evidenced, Senior commitment rather than proof of a draw, junior/other funding where recorded, legal equity and shareholder-loan cash separately. An absent figure is unavailable, not zero. A signed residual is shown only when the committed Sources & Uses view determines it. A lifetime reconciliation is not proof of timely cash: the Basic form does not establish a new dated uses/financing preview or first shortfall date. A stale or different-case Run is labelled as such; edit-review totals are never added to it.

Advanced lender terms, reserve/fee settings, configured facility information and sponsor valuation/timing remain discoverable without taking over the Basic path. The versioned co-investor agreement retains its separate reviewed Save; it is not part of Basic Save changes. No raw sponsor configuration is editable in Basic. Existing financier authority, saved document, case inheritance, and release flags are not migrated or replaced by opening this screen.

A fixed Solar Senior–Mezzanine–SHL draft is **Advanced → Draft & preview only**. If it is saved, the workspace shows the existing Run restriction and offers a way back to remove the draft; the actual Run endpoint still refuses it before execution. Removing and saving restores the existing financing path. A supported named case does not inherit the Base preview. The UI offers no additional live instrument editor for an unreleased structure. A fixed interest rate, a fixed commitment and an unchanged contractual debt-service schedule describe different things.

**Scenarios** identifies the effective source of supported Sponsor inputs separately from shared Senior sizing. A scoped Sponsor override or explicit inheritance is edited in Financing, not copied into a second editable form. A recorded financing link opens the exact committed History record in read-only **Debt overview**, which links back to Financing. Without a verified Run this path states what is not recorded. Neither setting terms nor opening evidence creates a Run.

This protects existing financial policies and keeps Compare and spreadsheet outputs outside this workflow change.
