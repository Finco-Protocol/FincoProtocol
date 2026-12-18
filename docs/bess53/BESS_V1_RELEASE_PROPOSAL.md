# FINCO53 / FINCO53A — Standalone merchant BESS: release candidate and owner decisions

> Historical decision record. For current source limits, measured staging capacity and rollback criteria, use the [Storage rollout runbook](../operations/STORAGE_D7_ROLLOUT_GATE.md).

Status: **PROPOSAL / RELEASE CANDIDATE FOR OWNER REVIEW.** Per-decision status: `BESS_V1_OWNER_DECISION_PACKET.md` (FINCO53B). **`app/workbook/bess_config.py::ACTIVATION_ENABLED` stays the literal `False`;
no `RELEASED` inventory entry, capability row or tier was changed in this PR.** Nothing here is financial-owner approval (the repository
policy documents — `docs/model_v2/M7_BESS_SUCCESSOR_PROPOSAL.md`, `WF09B_FINANCIAL_OWNER_DECISIONS.md` — still read "financial release not
approved, activation false"). Synthetic/generic data only. A tested activation patch exists outside Git (evidence pack); it is **not** applied.

## 1. What this PR adds (all inert while the switch is `False`)

| Piece | Where | Closed behaviour |
| --- | --- | --- |
| React JSON projection of the native contract, tokens, full identity and committed Last Run evidence | `app/v2/react_bess.py` (`GET /v2/model-react/bess`) | 404 `BESS_FINANCIAL_ACTIVATION_RELEASE_CLOSED` for every caller and project; 409 `BESS_PROJECT_NOT_READY` while a create is incomplete |
| Idempotent request-keyed creator of a NEW user-owned Storage project | `create_storage_project_once` (`reference_seed_service.py`), `react_new_project.py` | `creatable=false`, create refused, nothing written |
| Typed JSON success/refusal for React clients on the existing contract writer | `POST /v2/workbook/bess/save` (`Accept: application/json`) | writer itself is switch-gated |
| React Storage panel (battery, dispatch plan, variable O&M, Last Run evidence, canonical freshness) pinned to its originating project/scenario/contract/token identity | `frontend/src/app/bess/` | panel hides itself on 404/409 |
| Canonical Last Run XLSX export for Storage (`BESS_Assumptions`, `BESS_Operating_Audit`, Storage Inputs/Revenue, Storage debt wording) | `app/export/bess_reporting.py`, `institutional_workbook.py`, `institutional_reporting_v3.py`, `v2_export_service.py` | export row stays `export_available=false` until D1 |
| Clone refusal of the Storage reference | `app/library/router.py` | refuses regardless of the switch |
| Interrupted Storage creates hidden from library/recent lists | `projects_repository.py` (`_CREATE_VISIBLE_SQL`) | defect found by tests, fixed. **CODEOWNERS path; shared list/recent queries.** The predicate is scoped to `project_type = Storage`: other verticals' keyed creators also write `CREATING`, and their list/recent behaviour is unchanged (pinned by `test_interrupted_create_visibility_predicate_is_scoped_to_storage…`) |

Save still goes through the existing transactional writer; Run is the existing worker; Run evidence is read back from the committed
`last_runtime_summary`. No financial engine, domain, core or governance file changed.

## 2. FINCO53A safety corrections (Part A) — proof

* **A1 dirty-refresh pinning.** The draft is pinned to `{project, scenario_id, composite_hash, contract_sha256, token}`; a newer read is held
  as `latest` and never adopted silently. A competing commit shows an explicit reconcile banner (reload/discard); superseded reads are
  ignored (sequence + abort); project switches reset everything; freshness is the canonical CURRENT/STALE/NOT_RUN and the contract-only
  comparison is labelled as such; another-scenario Runs are labelled. Chromium tests: another-editor commit, competing tab, project switch.
* **A2 Save outcomes.** Only a typed 4xx JSON `error` is "refused"; redirects, non-JSON, 5xx, malformed success and lost responses are
  "unknown": single-flight, persistent unresolved lock, authoritative readback, preserved attempted values. A readback that shows the
  contract is **unchanged never releases the lock and never says "nothing was changed"**: the message is "No change has been observed on the
  server yet, but the earlier Save may still complete", with explicit *Check again* and *Unlock to retry* actions (a retry is protected by the
  server-side composite CAS, so a late first request wins and the retry is refused as a competing commit). A readback that **cannot be read at all** (outage) is reported as unverified, never as "different state", and offers the same recheck/unlock. A readback that matches the
  attempted contract is adopted as "committed". After a successful Save the refreshed inputs are re-read (one retry); if both fail the panel stays
  locked ("committed, but the refreshed inputs could not be read"). Locked/dirty/pending Storage state blocks Run and Save All
  (`ChangesDrawer`, `wsv2Extensions`). Chromium (10 tests, all green on the bundle with SHA-256 in the evidence pack): lost response after
  commit (verified), lost response and unreadable server (stays locked, "could not be read to verify", recheck; red on the previous bundle), lost response before commit (stays locked, recheck, unlock, CAS-protected retry succeeds), a write that lands after the
  first readback (found by *Check again*, never overwritten), malformed success/redirect, double click, competing tab, another-editor pin,
  project switch. Run and the top-bar Save All are asserted disabled while locked; blocking of in-app navigation and scenario switching relies on
  the shared FINCO51 `useUnresolvedLock` guard and is **not** separately exercised in Chromium here. After a scenario-switch remount the lock is restored from the shared context but the panel no longer holds the attempt, so only *Discard and load* is offered (fail-safe, no recheck). A transient read error keeps the legacy revenue editor hidden for a Storage project and offers *Try again* (Chromium-tested; red on the previous bundle).
* **Consistent projection snapshot.** `GET /v2/model-react/bess` re-reads the identity and base tokens around the contract read and accepts
  the snapshot only if they are unchanged (4 attempts, otherwise `409 BESS_STATE_MOVING`), so an old contract is never paired with a newer
  CAS token. Proven with a competing `save_contracts` commit between the reads (red before, green after).
* **A3 `create_storage_project_once`.** Failure injection at record/workspace/COMPLETE, hidden/not-ready/abandoned-after-lease, replay and
  reused key, foreign owner, no write on closed/invalid input, legacy-calendar parity with `stamp_new_project_date_authority` (Storage is
  refused by OD-TIME-01 and stays on the legacy contractual calendar), protected reference not runnable/cloneable/mutable.

## 3. Supported slice

Standalone grid BESS with an explicit native contract (battery MW/MWh, SOC limits, efficiencies, degradation, minimum SOH, useful life);
fixed daily (24 UTC rows) or explicit hourly plan; explicit buy/sell prices, import/export charges, auxiliary load; variable O&M (EUR/DC
MWh, explicit zero allowed). Existing total CAPEX/OPEX authorities; one Senior facility is always sized, and the sponsor's share is ordinary
equity without a shareholder loan (`SponsorFundingMode.EQUITY_ONLY`); this is **not** all-equity financing (see §4 / D3). Semiannual calendar; plan must
cover the horizon. Lifecycle: wizard create → Run refused until a contract is Saved → Save (CAS/CSRF) → Run → CURRENT → edit+Save → STALE
→ re-run → History → Last Run XLSX export (zero-engine, from the immutable Run).

## 4. Policy/scope matrix

| Case | State | Evidence |
| --- | --- | --- |
| Augmentation / replacement | REFUSED `BESS_POST_COD_ACCOUNTING_RELEASE_CLOSED` | Save refusal test |
| Non-zero initial/terminal stored energy | REFUSED `BESS_INVENTORY_FINANCIAL_BASIS_UNRESOLVED` | Save refusal test |
| Negative prices | REFUSED `BESS_NUMBER` | Save refusal + Chromium |
| Incomplete horizon / horizon > 300 000 h | REFUSED `BESS_FINANCE_AXIS` / `BESS_HORIZON` (409, nothing written) | refusal + ceiling tests |
| Hybrid, CO2/multistream beside battery | REFUSED (`BESS_HYBRID_NOT_SUPPORTED`, `BESS_DUPLICATE_REVENUE_AUTHORITY`) | refusal-matrix test |
| Infeasible dispatch, zero dispatch | REFUSED at Run; Last Run/History unchanged | refusal-matrix test |
| Debt sizing yields no capacity (`NO_DEBT_CAPACITY`) | REFUSED at Run, never silent zero/fake debt | refusal-matrix test |
| All-equity / zero Senior gearing | **No released authority** — existing engine/runner fail closed with `ZERO_SENIOR_GEARING_NOT_SUPPORTED` (`app/services/production_financial_authority.py`, tests `test_fable_batch2_f_save_run_consistency.py`, `test_fable_batch3_slice_d_authority_and_save.py`). Not implemented; typed refusal kept | §5 D3 |
| Quarterly / dated axes, junior debt, floating rate, tolling/ancillary, commercial candidate, LCOS | NOT supported; switches closed; LCOS unavailable | `test_financial_activation_flags_closed.py` unchanged |

## 5. Exact owner decisions required (none is assumed approved; sources named)

| # | Decision | Source / state | Alternatives | Impact if unresolved |
| --- | --- | --- | --- | --- |
| D1 | Release switch `ACTIVATION_ENABLED=True` + inventory move `KNOWN_CLOSED`→`RELEASED` (CODEOWNERS path) | `M7_BESS_SUCCESSOR_PROPOSAL.md` ("financial release not approved"), `react_workspace_router._PILOT_TIER` comment ("Storage stays closed" is the Financial Owner's stated posture) | keep closed | Storage stays PREVIEW; everything above stays inert |
| D2 | Tax: Storage Runs use the generic tax template (`GENERIC_MVP_POLICY`; default 25 %, the existing reviewed CIT input binds, 0 % valid — FINCO53B), not a statutory country rule; tax depreciation / loss roll **are persisted** in `financing_evidence.financial_core_v1.tax_provenance_v1` (FINCO53B correction; `last_tax_schedule` does not carry them) | `docs/model_v2/WF09B_FINANCIAL_OWNER_DECISIONS.md` (tax candidates closed), `Tax` sheet | require a reviewed country policy before Run; or release labelled "generic synthetic tax" | lender-facing numbers carry the limitation (stated in the workbook; the registry limitation copy exists only in the activation overlay outside Git) |
| D3 | Zero/no-Senior capacity: reject (current) vs a reviewed **all-equity / no-Senior financing authority**. Exact narrow decision: *"May a Storage Run with explicit 100 % equity (no Senior facility) be released, with which sources-and-uses, DSRA, DSCR/LLCR not-applicable statuses and equity-IRR basis?"* A failed DSCR sizing must stay a typed refusal and must never become zero debt | engine fail-closed code above | add an explicit all-equity mode distinct from failed sizing | a battery that cannot carry debt cannot be Run |
| D4 | Hard-CAPEX/OPEX category editing for Storage: no Storage cost taxonomy, asset classes or book lives exist; the canonical cost-line ledger is Solar/Wind/DC/EV only (`costing_wf09b_candidate` is a closed candidate; `C-08/C-09`). Exact decision: *categories (cells / power electronics / BOP / civil / grid / development), asset class and book life per category, and whether augmentation reserve is a category* | none approved | (a) approve a taxonomy then build it on the canonical ledger; (b) keep total-only CAPEX/OPEX with an explicit required confirmation of the reference-scaled seed before Run | categories are not editable; total CAPEX/OPEX is a visible, editable reference-scaled seed |
| D5 | Inventory basis for non-zero initial/terminal energy; post-COD augmentation accounting/tax/funding; negative-price settlement; advanced tolling/ancillary | `BESS_COMMERCIAL_CANDIDATE_OWNER_DECISION_PACKET.md` B-08/B-09, `WF09B` C-08/C-09 | approve later | excluded, typed refusals + product copy |
| D6 | Release label/tier: proposed "Limited merchant release", registry `PREVIEW` → runnable, working-copy-editable, canonical Last Run, **export true only after D1**, `cloneable=false`, `api_available=false` | this PR's activation patch (outside Git) | stay PREVIEW non-runnable | users cannot Run Storage |
| D7 | Capacity: contract ceiling 300 000 physical hours (≈ 34 y) is enforced at Save; measured limits in §6; production container size and executor concurrency are the owner's call | §6 | cap lower / optimise engine | up to ≈ 1.4 GB RSS per Run |
| D8 | Calendar convention (NEW): Storage dispatch windows are `[previous cash date, cash date)` (point-to-point); the final operating day (Dec 31 of the last year) is not dispatched and the first window excludes the COD period-end day; the engine's fixed-OPEX proration uses inclusive days / days in year while interest uses ACT/360 on point-to-point days. This is the existing contractual calendar used by all verticals, shown here because the oracle exposes it | oracle table | an explicit end-inclusive dispatch window (calendar decision) | ≈ 1/9 132 of revenue over 25 y is not modelled |

## 6. Performance (this container, synthetic 10 MW, one request, in-process thread executor, process-tree RSS sampled every 50 ms)

| Horizon | Physical hours | Run wall time | Process-tree peak RSS | Last Run summary | Projection payload |
| --- | ---: | ---: | ---: | ---: | ---: |
| 2 y | 17 520 | 1.5 s | 205 MB | 33 KB | 11 KB |
| 10 y | 87 648 | 6.9 s | 505 MB | 72 KB | 20 KB |
| 15 y | 131 472 | 8.2 s | 692 MB | 96 KB | 26 KB |
| 25 y | 219 144 | 14.5 s | 1 067 MB | 144 KB | 37 KB |
| 34 y (maximum, 298 032 h) | 298 032 | 21.5 s | 1 405 MB | 187 KB | 47 KB |
| 35 y (> 300 000 h) | — | refused at Save (409, nothing written) | 83 MB | — | — |

Real PROCESS executor (production mode: concurrency 2, 180 s timeout), measured on the scratch activation tree where the switch is genuinely `True`
(worker processes do not see test overrides): two simultaneous 25-year Runs finish in ≈ 15 s each with a 2.2 GB process-tree peak; two
simultaneous 34-year (maximum) Runs in ≈ 21 s each with 2.9 GB; a **third** simultaneous Run is refused by the existing admission control
(HTTP 429, no queueing, nothing written). Worst measured Run is ≈ 12 % of the timeout. Production container size is not known to this PR: the
owner must provision ≥ ~3 GB per web instance for the default concurrency (or lower `FINCO_MODEL_EXECUTION_CONCURRENCY`, or cap the horizon).
Capacity is not asserted beyond these measurements.

## 7. Independent arithmetic oracle

`tests/test_finco53a_bess_independent_oracle.py` shares no code with the engine: period hours from calendar dates, DC throughput and
variable O&M from the contract, indexed fixed OPEX, ACT/360 interest, sculpted debt service, PV debt sizing, balance identities and an
independent Act/365 XIRR (336 comparisons, all PASS; CSV in the evidence pack). Acknowledged limits of independence: (i) tax depreciation and the
loss roll are not persisted for this Run, so the tax check is an annual rate check against the persisted taxable profit within a stated
tolerance; (ii) book depreciation and cash tax feed CFADS/debt service/DSCR, so those checks inherit the engine's tax result within the
stated tolerances (operating audit 1e-9 kEUR; debt sizing 1e-4 kEUR, i.e. 0.1 EUR solver residual; annual cash tax 0.3 kEUR; taxable-vs-profit-before-tax 5% + 0.5 kEUR; statement lines 0.006 kEUR (one 2 dp rounding) and 0.011 kEUR (sum/difference of two rounded values, 0.017 for EBIT); sponsor XIRR 1e-6 and MOIC 1e-9; senior-debt integrity identities 1e-9; bank CFADS and CFADS/DSCR-derived debt service 0.02 kEUR; reported DSCR 5e-4; hours and energy residual exact (0); see the `tolerance` column of the oracle CSV);
(iii) the OPEX day-proration (inclusive days / days in year, 2% indexation) was inferred from the engine's behaviour and then fixed in the
oracle, not derived from an external authority; (iv) only a profitable case is exercised, so the loss carry-forward is not tested. The
export's own observational reconciliation uses `0.02 + 0.005 × periods` kEUR (2-dp rounding per period) and is labelled as such in the sheet.
The 25-year (219 000 h) Decimal oracle and the FINCO42/M7 oracles still pass.

## 8. Activation diff (NOT applied in this PR)

Minimal activation (verified on a scratch tree, patch in the evidence pack): (a) `ACTIVATION_ENABLED = True`; (b) registry `storage`:
`runnable=True, working_copy_editable=True, canonical_last_run=True, cloneable=False, api_available=False`, `export_available=True` only if the
owner accepts the export, honest limitations; (c) `_PILOT_TIER["storage"]`; (d) flags-test inventory move `KNOWN_CLOSED`→`RELEASED`;
(e) closure assertions updated to equivalent-or-stronger lifecycle/boundary assertions. All other switches (commercial candidate, quarterly,
junior debt, advanced products, tax/financing/credit candidates) stay closed.

## 9. Rollback

The switch is a literal: rollback is a one-line revert plus the registry row. Projects created while released stay user-owned drafts, remain
readable and are refused at Save/Run once closed (writer and creator re-check the switch).

## 10. Known gaps (so the verdict is not read as complete)

0. The Storage creator is **not atomic**: it commits the record, the workspace and the COMPLETE marker sequentially; recovery relies on the CREATING/ABANDONED lease and the hidden-until-COMPLETE predicate, not on a single transaction.
1. Category-level CAPEX/OPEX editing: blocked on D4 (no canonical Storage taxonomy); total CAPEX/OPEX only.
2. No all-equity path (D3).
3. (Corrected in FINCO53B) Tax depreciation/loss roll are persisted in `tax_provenance_v1`; the loss case is now tested (`test_finco53b_bess_tax_loss_oracle.py`). Debt metrics/legacy sheets are populated from the Run's persisted summary.
4. Legacy HTMX `/v2/workbook/bess/*` routes remain; the React panel does not use the HTMX form.
5. The real-PROCESS-executor concurrency profile and the unmonkeypatched Chromium acceptance (3 viewports, axe) were run on the scratch activation tree only; one pre-existing, vertical-independent axe finding (`.fm-sw-row-select`, contrast 4.25:1, shared statements workbench) is recorded and excluded there.
6. The 4 legacy `rc2` bit-exact tests need a git commit absent from shallow clones.

## 11. FINCO53D — itemized costs, capacity re-profile, readiness (closed flag; nothing approved here)

Itemized Storage cost lines (D4-A candidate) are described in the decision packet §8. Known gap 1 above (category-level CAPEX/OPEX) is now
**implemented as a closed-flag candidate**. Choosing D4-A or D4-B is still the owner's decision.

### D7 re-profile (this container; NOT the production host)

Method: a scratch activation tree (the activation patch applied outside Git), the real **PROCESS** executor (`FINCO_MODEL_EXECUTION_MODE=process`),
and an itemized 5 000 kEUR Storage project (3 lines, 2 OPEX lines, Senior 60 %), confirmed and Run through the production route. RSS was
sampled every 50 ms from `/proc` (worker = largest child; sum = all children). Host: 4 vCPU, 15 GB RAM, no cgroup memory limit. Every Run committed.

| Horizon | Concurrency | Wall (s) | Peak worker RSS | Peak workers sum | Web process RSS |
|---|---|---|---|---|---|
| 2 y | 1 | 2.6 | 169 MB | 183 MB | 147 MB |
| 2 y | 2 | 2.3 | 169 MB | 352 MB | 158 MB |
| 10 y | 1 | 6.2 | 469 MB | 483 MB | 162 MB |
| 10 y | 2 | 7.0 | 469 MB | 952 MB | 168 MB |
| 25 y | 1 | 14.6 | 1 031 MB | 1 046 MB | 172 MB |
| 25 y | 2 | 14.6 | 1 031 MB | 2 077 MB | 175 MB |
| 34 y | 1 | 20.5 | 1 369 MB | 1 383 MB | 176 MB |
| 34 y | 2 | 29.2 | 1 369 MB | 2 752 MB | 181 MB |

The figures match FINCO53C (25 y ≈ 1.03 GB, 34 y ≈ 1.37 GB). Itemized costs add no measurable memory. At 34 y with concurrency 2, ≈ 2.75 GB of
workers plus the web process needs > 3 GB per web instance.

**`D7_HOST_EVIDENCE_MISSING`.** The agent has no production host access. Operator, read-only, on each production web host:

    nproc; free -m
    cat /sys/fs/cgroup/memory.max 2>/dev/null || cat /sys/fs/cgroup/memory/memory.limit_in_bytes
    cat /sys/fs/cgroup/cpu.max 2>/dev/null
    printenv FINCO_MODEL_EXECUTION_MODE FINCO_MODEL_EXECUTION_CONCURRENCY FINCO_MODEL_EXECUTION_TIMEOUT_SECONDS
    ps -eo pid,ppid,rss,cmd --sort=-rss | head -20          # web workers and their current RSS
    # number of web worker processes/instances (gunicorn/uvicorn command line or platform setting)

Decision rule (proposal): allow concurrency 2 with the 34-year contract ceiling only if (memory limit − web RSS) ≥ 3 GB per instance.
Otherwise use concurrency 1 (≥ 1.6 GB headroom), or cap the Storage horizon lower (25 y ≈ 1.05 GB per Run).

### Gaps recorded by FINCO53D (owner decides whether each is a release limitation)

1. **Save All horizon ≤ tenor.** Not enforced at Save All. Reproduced: 2-year horizon with a 5-year tenor → Run refused
   `DEBT_TENOR_EXCEEDS_HORIZON` (typed, nothing written).
2. **Small itemized totals vs fixed sponsor sources.** If the itemized uses fall below Senior + the template's fixed share capital
   (500 kEUR), the generic G2A stack fails closed: `G2A_FIXED_SOURCES_EXCEED_TOTAL_PROJECT_USES`, shown as `ENGINE_FAIL_CLOSED`. Reproduced: 850 kEUR
   with 60 % gearing. It is fail-closed (nothing written), but the message is not Storage-specific. Total-only can hit the same thing.
3. **Generic Assumptions grid** shows the inactive total-only values while ITEMIZED is active (Storage panel and confirmation show the
   active authority).
4. **Tax life = book life.** There is no non-depreciable treatment (refused).
5. **Shared guard placement.** The single-authority rule is enforced in the snapshot adapter (every engine caller) and in the shared CAPEX/OPEX
   sub-line and contingency folds, as well as in the Run route and the Save endpoint (independent-review finding M1, fixed).
6. Shallow clones lack the commits used by the `rc2` bit-exact and D029 trust-registry tests. `git fetch origin <sha>` restores them.
   This is not a code defect.

Activation and rollback recipe: evidence pack (`FINCO53D_ACTIVATION_AND_ROLLBACK_RECIPE.md`, `FINCO53D_ACTIVATION_RECIPE.patch`), not committed.

## 12. FINCO53E / FINCO53E-A — enabled rehearsal, activation inventory, UI focus fixes (closed flag; nothing approved here)

### Enabled scratch rehearsal (outside Git)

Tree: PR head plus the activation overlay (literal `ACTIVATION_ENABLED = True`; Storage registry row LIVE, runnable, working copy,
canonical Last Run, export; `cloneable=False`, `api_available=False`; `_PILOT_TIER` PREVIEW; flags test moves `bess_config` to RELEASED).
Server: `uvicorn main_web:app` as a separate process, `FINCO_APP_MODE=pilot` with random secrets and admin password (pilot refused to start
without one), isolated SQLite DB, `FINCO_MODEL_EXECUTION_MODE=process`, concurrency 2, built React assets, Chromium, real signed session
and CSRF. Synthetic data only. 15/15 passed:

* Senior/all-equity × total-only/itemized: create → contract Save → confirm → Run CURRENT → edit STALE → re-run; historical XLSX of the
  first Run identical except its live "Run state" label (CURRENT → HISTORICAL).
* Refusals: negative price (nothing written); fixed sources > Uses in the browser with the exact excess (all-equity 400 kEUR vs 500 kEUR
  share capital → 100.00 kEUR), no Run; foreign user cannot read; legacy clone route refused, nothing created.
* Layout 1440/768/390: no horizontal overflow; axe-core 4.10.2 (wcag2a/aa) on the Storage panel: 0 violations.
* Busy at limit + 1 (three concurrent Runs, limit 2): React Run with an intent key → `409 FAILED / ADMISSION_REFUSED` (existing typed
  ledger contract, `tests/test_pr394_f4_run_failure_reason_v1.py`); Run without an intent key → `429 MODEL_EXECUTION_BUSY`,
  `Retry-After: 5`. The refused Run commits nothing; the other two commit.

| Horizon (process executor, one Run, real HTTP) | Wall | Peak worker RSS | Peak process tree RSS |
|---|---|---|---|
| 2 y | 1.5 s | 169 MB | 273 MB |
| 10 y | 5.5 s | 469 MB | 605 MB |
| 25 y | 14.1 s | 1 049 MB | 1 287 MB |
| 34 y | 21.1 s | 1 387 MB | 1 840 MB |

Three concurrent 25-year Runs (limit 2): peak process tree ≈ 2.1 GB. This container is **not** the production host:
**`D7_HOST_EVIDENCE_MISSING`** (operator commands in §11).

### Activation commit inventory (not applied)

On the enabled tree, 43 tests fail that pass with the switch closed. They must be converted together with the activation commit: closed-switch
and PREVIEW-posture assertions (Storage creator/projection/all-equity/run-confirmation closure, `_PILOT_TIER`, registry PREVIEW flags,
library card counts, FINCO56 flag-closure sub-assertions), plus three that need more than a flip:

1. `test_product_capability_consistency.py::test_live_keys_match_between_registry_and_api` — LIVE vs `api_available=False` (decision packet §9, D6).
2. `test_p0_4_capability_contract.py` template-source map — Storage's `generic_storage_reference` is already canonical; the test map needs it.
3. `test_trust_readiness_registry.py::test_generated_documents_are_up_to_date` — regenerate `docs/readiness/*` with
   `python tools/render_readiness_docs.py`.

### UI focus fixes (FINCO53E-A; all verticals; no financial effect)

* Delegated "Edit in Construction timing" links now record one focus intent that ConstructionTiming consumes once its start input is
  mounted and ready (previously a 15-frame poll that gave up on a slow read — the hosted FINCO51 failure).
* An `#inputs/<group>` route focuses its group once per navigation, not again on every Inputs refresh after a Save (previously stole focus
  mid-typing — the intermittent FINCO53D keyboard failure, also present on main).
