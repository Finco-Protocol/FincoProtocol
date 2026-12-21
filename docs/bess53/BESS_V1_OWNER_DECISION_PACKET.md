# FINCO53B — BESS V1 owner decision packet (standalone merchant Storage)

> Historical decision record. For current source limits, measured staging capacity and rollback criteria, use the [Storage rollout runbook](../operations/STORAGE_D7_ROLLOUT_GATE.md).

Status (current): **SUPERSEDED BY §11 — FINCO53G owner decision of 2026-12-05.** D1–D6 and D8 are approved as recorded in §11; the D7
decision rule is approved and its measured-envelope status is recorded separately there (`D7_HOST_EVIDENCE_MISSING`). **The D7 memory
reserve was replaced by §12 (2026-12-20).** Sections 0–10 are
kept unchanged as the historical record; their "PENDING / nothing approved" wording describes the state at the time they were written.

Historical status (FINCO53B–F): **DECISION PACKET — NOTHING BELOW IS APPROVED.** `app/workbook/bess_config.py::ACTIVATION_ENABLED` was the literal `False`;
registry `storage` stayed `PREVIEW / runnable=False`; `_PILOT_TIER["storage"] == "RELEASE_CLOSED"`; the flag inventory in
`tests/test_financial_activation_flags_closed.py` was unchanged. "Recommended" meant the reviewer-preferred proposal prepared for the
financial owner, not policy. The release proposal (`BESS_V1_RELEASE_PROPOSAL.md`) is evidence, not a decision.

Baseline: `main` `d72db8fada8a722f4c381f7cb2258a76c9e3c969` (tree `e16667f8b2ece3b00d5115b8241e3dd77e645308`), after #496 (FINCO53/53A) and #497 (FINCO55).

## 0. Wording correction (proposal §3 vs §4)

§3 said "one Senior facility, equity-only funding". That referred to `SponsorFundingMode.EQUITY_ONLY` in
`bess_config.native_base_inputs()`: **the sponsor's share of funding is ordinary equity (no shareholder loan); a Senior facility is always
sized.** It is not all-equity (no-debt) financing. All-equity / zero Senior gearing is refused at Save
(`update_service.validate_proposed_financing_horizon_snapshot` → `ZERO_SENIOR_GEARING_NOT_SUPPORTED`) and at Run
(`production_financial_authority` fail-closed prefix). The proposal now says this, and the truthful product copy is "Senior debt + sponsor
equity (no SHL)".

## 1. Decision table

| # | Question for the owner | Options | Recommended (proposal only) | Affected code / policy | Financial effect | Tests / evidence | Release impact if not decided | Status |
|---|---|---|---|---|---|---|---|---|
| D1 | Release the existing standalone merchant slice? | (a) keep closed; (b) release after D2/D3/D4/D6/D7/D8 are each accepted or recorded as an explicit limitation | (b), only once the acceptance list in §4 is satisfied | `bess_config.ACTIVATION_ENABLED`, `product_capability._storage`, `react_workspace_router._PILOT_TIER`, flag inventory (`KNOWN_CLOSED`→`RELEASED`) | none until flipped | `test_financial_activation_flags_closed.py` (closure), FINCO53/53A lifecycle tests, activation overlay outside Git | Storage stays PREVIEW, non-runnable | **PENDING** |
| D2 | Tax basis for Storage Runs | (a) generic template default rate, disclosed; (b) **explicit user-entered CIT rate through the existing reviewed input, 0 % valid**, generic template disclosed, no statutory claim; (c) require a reviewed country policy | (b). The 25 % default may stay only as a labelled generic illustrative value | Existing input `tax.assumptions.cit_rate_pct` (`tax_corporate_rate_pct` → `tax.corporate_rate`, `app/workbook/registry.py`); classification `GENERIC_MVP_POLICY`; 25 % default from `app/project_factories.py::create_default_bess_project`; loss carry-forward 5 y / 100 % cap from the generic `TaxParams` (5-y expiry not exercised by the tests) | rate × taxable profit after losses; losses used FIFO before tax becomes payable | **New, FINCO53B:** `tests/test_finco53b_bess_tax_loss_oracle.py`: 0 % and 10 % rates bind; loss-only Run; loss→profit carry-forward ledger replay. Tax depreciation/loss roll **are persisted** (`financing_evidence.financial_core_v1.tax_provenance_v1`); the earlier "not persisted" statement is corrected | lender-facing numbers carry "generic tax template" limitation | **PENDING**. Option (b) needs no new tax math. Whether the CIT input is shown on the Storage React panel was **not verified in Chromium in this PR** |
| D3 | All-equity (100 % equity, no Senior facility) | (a) keep refusal; (b) narrow Storage-only all-equity authority: `gearing_pct = 0` chosen explicitly, no Senior facility, no DSRA/fees, DSCR/LLCR/PLCR `N/A — no senior debt` (never 0/∞/compliant), project IRR on unlevered flows, equity IRR on dated equity flows, SHL only if explicitly entered | (b) **after owner approval**, kept distinct from `NO_DEBT_CAPACITY` (failed sizing stays a typed refusal) | Shared: `update_service.validate_proposed_financing_horizon_snapshot` (Save gate), `production_financial_authority.run_production_financial_authority` (fail-closed prefix), senior-debt solver entry, `financial_core_evidence` (metrics N/A), S&U / BS serialization. **These overlap FINCO56 shared construction/BS/debt serialization** — sequencing with Gemini required | removes Senior interest/fees/DSRA; changes CFADS→tax interaction; equity contributions = 100 % of uses | existing refusal tests (`test_fable_batch2_f_save_run_consistency.py`, `test_fable_batch3_slice_d_authority_and_save.py`); patch plan §3 | a battery that cannot or should not carry debt cannot be Run | **OWNER_POLICY_BLOCKED** (new shared finance policy; not implemented) |
| D4 | Storage cost taxonomy | (a) approve taxonomy + asset class + book life per category, build on the canonical cost ledger; (b) **total-only CAPEX/OPEX with explicit confirmation before Run** as a marked limitation | (a) is the target; (b) as the interim limitation if D1 is wanted before (a) | Canonical ledger is Solar/Wind/DC/EV only (`costing_wf09b_candidate` closed; C-08/C-09). No approved Storage asset classes/lives exist. **Generic CAPEX binding is FINCO56 (Gemini) scope — not touched here** | (a) changes book/tax depreciation timing per category | taxonomy proposal §2; none implemented | categories not editable; total CAPEX/OPEX editable | **OWNER_POLICY_BLOCKED** (taxonomy, lives) + **coordination with FINCO56** |
| D5 | Keep exclusions closed | augmentation/replacement, non-zero initial/terminal inventory, negative prices, hybrid, tolling/ancillary/commercial candidate, quarterly/dated, junior/floating | keep all closed (typed refusals) | `bess_config.apply_config`, native contract parser, flag inventory | none | refusal-matrix tests (FINCO53/53A) | none | **PENDING** (recommended: confirm closed) |
| D6 | Release label and capabilities | "Limited merchant release": runnable, working-copy-editable, canonical Last Run, statements/scenarios/history, immutable Last Run XLSX; `cloneable=False`, `api_available=False`; no LCOS | as stated | `product_capability._storage` + limitations copy | none | activation overlay (outside Git) | stays PREVIEW | **PENDING** |
| D7 | Capacity | (a) keep 300 000 h contract ceiling and concurrency 2 with ≥ 3 GB per web instance; (b) cap horizon lower (e.g. 25 y) and/or concurrency 1 | decide from the **real production host/cgroup**, not from this container | `FINCO_MODEL_EXECUTION_CONCURRENCY`, contract horizon ceiling (`BESS_HORIZON`) | none (operational) | measured profile (proposal §6): 25 y ≈ 1.07 GB, 34 y ≈ 1.4 GB, 2 × 34 y ≈ 2.9 GB, 3rd Run 429 | release without a capacity decision is not acceptable | **PENDING — operator input missing** (production RAM/cgroup/worker budget not available to the agent) |
| D8 | Dispatch window / day-count convention | (a) **keep** existing contractual point-to-point windows `[previous cash date, cash date)` + ACT/360 interest + inclusive-day fixed OPEX proration; (b) end-inclusive dispatch window (new calendar decision) | (a), disclosed | contractual calendar (all verticals) | (a): last operating day not dispatched ≈ 1/9 132 of 25-y revenue; fixed OPEX uses inclusive days | FINCO53A oracle (period hours from calendar dates) | none — (a) is current behaviour | **PENDING** (recommended: accept (a) as disclosed limitation) |

## 2. D4 — proposed Storage cost taxonomy (for review; asset lives deliberately blank)

| Category (CAPEX) | Book/tax life | Note |
|---|---|---|
| Battery cells / modules / racks | owner to set | degrades; replacement/augmentation stays excluded (D5) |
| PCS / inverters / transformers | owner to set | |
| Electrical BOP / grid connection | owner to set | |
| Civil works | owner to set | |
| EPC / installation | owner to set (or follow assets) | |
| Development / other eligible hard costs | owner to set | |

OPEX categories: fixed O&M, insurance, lease/site, grid fixed charges, other fixed. **Excluded to avoid double counting:** variable O&M
(already EUR/DC-MWh in the contract), charging energy, auxiliary energy, import/export grid fees (all in the dispatch plan). Augmentation is
not a category. No weights are guessed. Until approved, Storage uses the existing total CAPEX/OPEX inputs.

## 3. D3 — reviewed patch plan (not applied)

1. Save: allow `gearing_pct == 0` **only** for `project_type == Storage` with an explicit `financing_mode = ALL_EQUITY` token; every
   other vertical keeps `ZERO_SENIOR_GEARING_NOT_SUPPORTED`.
2. Run: an all-equity branch that skips Senior sizing (no `NO_DEBT_CAPACITY` path is reachable from it); `NO_DEBT_CAPACITY` under a
   debt mode stays a refusal.
3. Evidence: senior schedules empty with status `NOT_APPLICABLE_NO_SENIOR_DEBT`; DSCR/LLCR/PLCR `N/A` with that reason; DSRA/fees
   absent; S&U equity = total uses; project IRR on unlevered flows; equity IRR on dated equity flows.
4. Tests: explicit all-equity vs failed sizing; no senior rows/reserves/fees; BS/CF identities; S&U; XLSX shows N/A; other verticals
   still refused.
5. Sequencing: steps 2–3 touch the shared runner/serialization that FINCO56 changes — land after FINCO56 or agree symbol ownership first.

## 4. Acceptance list before any activation PR

Explicit D1 approval + accepted D2/D5/D6/D7/D8, D3/D4 either implemented or recorded as approved limitations; exact integrated SHA;
genuine unmonkeypatched PROCESS-executor + Chromium lifecycle (1440/768/390, axe) on that SHA; exact-head FULL Model CI 23/23;
fresh-context financial/security review; CODEOWNERS human approval; real host capacity decision; rollback (§5).

## 5. Rollback (operator)

One commit reverting together: `ACTIVATION_ENABLED = False`, registry row, `_PILOT_TIER`, flag inventory. Runs and history are kept;
Storage projects stay readable and are refused at Save/Run (writer and creator re-check the switch). No automatic DB restore.

## 6. FINCO53C update — closed-flag candidate implementation (completion ≠ approval)

`ACTIVATION_ENABLED` is still the literal `False` and Storage is `RELEASE_CLOSED`. "Implemented" below means code and tests
exist on the FINCO53C draft PR. It does **not** mean the owner approved it.

| # | Implementation status (FINCO53C) | Owner approval |
|---|---|---|
| D1 | Not changed. The activation overlay is kept outside Git (evidence pack) | **PENDING** |
| D2 | Implemented as option (b). The Storage panel shows the CIT input the Run uses (0 % valid; edited through the existing reviewed Tax field). A Run is refused until the user confirms the exact effective CIT/tax inputs (digest; any change invalidates it). Rates 0/10/25 % bind and reload. The FIFO vintage ledger matches an independent oracle, and the 5-year expiry test is non-vacuous (50 kEUR expires). Generic template disclosure; no statutory claim | **PENDING** |
| D3 | Implemented as a Storage-only candidate: `project_setup.bess.financing_mode = ALL_EQUITY`, saved with an explicit 0 % gearing (single and Save All paths). Senior sizing is skipped (`NO_SENIOR_FACILITY`); no SHL/DSRA/fees; DSCR/LLCR/PLCR `None` with `NOT_APPLICABLE_NO_SENIOR_DEBT`; equity = 100 % of uses; project IRR equals the leveraged twin's. Unselected 0 % gearing and failed sizing (`NO_DEBT_CAPACITY`) stay refusals. **Edits the native-pinned `financial_engine/financing/project.py`: a reviewed successor seal of the stage-3 manifest is required (owner action) before the native identity tests pass** | **PENDING** + **seal required** |
| D4 | Total-only fallback implemented. The exact effective hard CAPEX lines and fixed OPEX items are confirmed (digest) before Run; enforced server-side, any change invalidates the confirmation, and the UI shows the values from the server refusal. Categories, asset classes and lives are **not** implemented (no approved taxonomy; generic CAPEX binding is FINCO56 scope) | **OWNER_POLICY_BLOCKED** (taxonomy) |
| D5 | Unchanged: exclusions closed, typed refusals | **PENDING** |
| D6 | Lifecycle verified on the overlay with the real PROCESS executor and Chromium: refusal → confirm → reload → Run → CURRENT, 1440/768/390, keyboard, axe, and rollback keeping history | **PENDING** |
| D7 | Re-profiled with the PROCESS executor (container, 4 CPU): 25 y worker peak ≈ 1.03 GB / 15 s; 34 y ≈ 1.37 GB / 21.5 s. Production host data still missing | **PENDING — operator input missing** |
| D8 | Unchanged (point-to-point windows, final-day exclusion disclosed) | **PENDING** |

## 7. FINCO53C-A update (closed flag; completion ≠ approval)

| # | Change in FINCO53C-A | Owner action needed |
|---|---|---|
| D2 | The confirmation offer and its digest now carry `cit_rate_source`: `ENTERED_BY_USER` (a value typed in Working Copy or the active scenario; a numeric 0 counts as entered) or `TEMPLATE_DEFAULT_NOT_ENTERED` (blank). The panel labels the template default explicitly. Confirming the template default never carries over to the same number typed later. A blank rate is **still accepted after explicit review of the disclosed default**: entering a rate is **not** mandatory | Decide **D2-M**: (i) keep "reviewed default accepted" (current), or (ii) refuse a Storage Run while `cit_rate_source = TEMPLATE_DEFAULT_NOT_ENTERED` (a one-line gate in `require_run_confirmation`, no math change) |
| D3-UI | All equity can now be chosen in the React UI. The Storage panel saves the structure and its gearing in **one** canonical all-or-none Save All (bound token, CAS, idempotent request id; saved / refused / UNKNOWN with committed read-back; Run is blocked while unresolved). Before this, it could not be reached through the UI: neither field is valid on its own, and changing section discards staged edits. **Finding, reproduced in Chromium:** Save All accepted a Storage 0 % gearing under the Senior structure. It is now refused (`ZERO_SENIOR_GEARING_NOT_SUPPORTED`). **Pre-existing, not changed (outside BESS scope):** the Save All writer does not run the full `validate_proposed_financing_horizon_snapshot` (horizon ≤ tenor; 0 % gearing for other verticals), so Run refuses those instead. Tightening it for every vertical changes the existing ON08 test contract | Owner: decide whether Save All must enforce the full E2E-01 check for all verticals (separate scope) |
| D3 | Persisted Senior evidence of an all-equity Run is N/A instead of a computed 0: bankability capacities `None` + `NOT_APPLICABLE_NO_SENIOR_DEBT`, facility `NONE`; debt summary target DSCR / lock-up / DSCR / LLCR `None`. Debt metrics / credit decision are unavailable with the same reason; the XLSX `BESS_Assumptions` sheet has a "Financing structure" section; `Lender_Overview` shows n/a. History is immutable | Successor seal (below) |
| D4 | No change to cost math. The #499 CAPEX sub-line authority already records a **user-entered** asset class and useful life per line, and the confirmation digest covers each folded line (amount, class, life override, timing). **Not implemented:** seeded Storage categories, because each category needs an approved asset class and book/tax life | **D4-A (ready to approve):** seed the six CAPEX names of §2 and the five fixed-OPEX names as **labels only**, each with an amount of 0 and asset class/life required from the user before Run (no default life, no weights); the dispatch-related costs listed in §2 stay excluded. Or **D4-B:** keep total-only as a recorded limitation |
| Seal | `financial_engine/financing/project.py` changed (blob `4d77988d…` → `4055b9a5…`). The report-only seal tool reports that file as the only stage-3 drift. In a scratch copy, `--write` plus the native suites gave 298 passed. With native acceleration OFF, main and the candidate produce identical fingerprints for all 246 Solar/Wind/DC/EV cases (canonical/ODR, feasible and refused). An all-equity Run declines native admission (`SIZING_MODE`) and runs the canonical path | Owner/reviewer approval, then `python -m tools.seal_native_successor --write` in the CI Python (3.12.16), commit the two manifest files |

## 8. FINCO53D update — D4-A candidate and release readiness (closed flag; completion ≠ approval)

Baseline: #500 (FINCO53C) merged at `91dbe7db`. The stage-3 successor seal of `financial_engine/financing/project.py` (blob `4055b9a5…`) is
on main. `python -m tools.seal_native_successor` (report-only) shows no stage-1/2/3 drift on this branch. This PR does not touch that file,
the native kernels, CI config or manifests. Nothing here approves D1–D8, the taxonomy or the seal.

| # | FINCO53D state | Status |
|---|---|---|
| D1 | Not changed. `ACTIVATION_ENABLED` stays literal `False`; the activation/rollback recipe lives in the evidence pack, outside Git | **PENDING** |
| D2 / D2-M | Unchanged from §7. D2-M (refuse a Run while `cit_rate_source = TEMPLATE_DEFAULT_NOT_ENTERED`) is still an open owner choice | **PENDING** |
| D3 | Unchanged. Itemized costs are tested under both Senior and all-equity financing | **PENDING** |
| D4 | **D4-A implemented as a closed-flag candidate** (details below). D4-B (total-only) remains the default mode, so a project that never opts in is unchanged. Choosing D4-A vs D4-B is the owner's | **PENDING — owner chooses D4-A or D4-B** |
| D5 | Unchanged; augmentation/replacement has no cost category | **PENDING** |
| D6 | Cost editor verified in Chromium (1440/768/390, keyboard, axe panel test) on the closed-flag fixture | **PENDING** |
| D7 | Re-profiled in this container with itemized costs (see release proposal §11). Production host evidence is still missing: **`D7_HOST_EVIDENCE_MISSING`** | **PENDING — operator input missing** |
| D8 | Unchanged | **PENDING** |

### D4-A — what the candidate does

* One field, `project_setup.bess.cost_items` (`bess_cost_items_json`, base case only, `scenario_policy NOT_ALLOWED`). Its mode is
  `TOTAL_ONLY` (default, absent) or `ITEMIZED`. There is a single authoritative amount path. While `ITEMIZED` is active, a Run with any coexisting
  cost authority is refused (`BESS_COST_DUPLICATE_AUTHORITY`). Coexisting authorities are: per-line OPEX overrides, CAPEX monthly profiles, OPEX annual exceptions, scenario
  `capex_*`/`opex_*`/`total_capex_keur`, CAPEX/OPEX sub-lines and contingency.
* There are six CAPEX labels (battery cells/modules/racks; PCS/inverters/transformers; electrical BOP/grid connection; civil works;
  EPC/installation; development/other eligible hard costs) and five fixed-OPEX labels (fixed O&M, insurance, lease/site, grid fixed charges,
  other fixed). For every non-zero CAPEX line the user must choose the asset class (`bess_cells`, `bess_pe`, `civil_grid`, `soft_costs`),
  the book life (1–50 y), the treatment and the payment profile per construction period (sum 100 %). For every OPEX line the user must enter the
  Y1 amount and the indexation. **Nothing is defaulted.** An explicit 0 is a valid row and injects nothing.
* Refused as typed errors: `NON_DEPRECIABLE` treatment, a profile whose length differs from the construction calendar, reserved names,
  over-precision and out-of-range values. Variable O&M, charging, auxiliary load, import/export fees and augmentation are not
  categories.
* Switching modes requires the user to acknowledge the exact before/after preview (`acknowledge == preview_digest`) under CAS. Lines that
  were deactivated are never brought back silently.
* The Run confirmation digest covers every itemized value. Total-only digests are byte-identical to FINCO53C. Each Run records its own
  `bess_cost_authority` (persisted with the Run, shown in "Last Run" and in the XLSX `BESS_Assumptions`). History is immutable.
* Tax: tax depreciation reuses the existing generic engine, which applies **the same life as book**. There is no separate tax-life
  input and no statutory claim. This limitation is disclosed in the panel and in the confirmation.

### Recorded gaps (not fixed here; owner to decide whether each is a release limitation)

1. **Save All horizon ≤ tenor.** The Save All writer still does not run the full `validate_proposed_financing_horizon_snapshot`. A
   horizon shorter than the tenor is accepted at Save and refused at Run (`CleanProductionRunUnavailable`). This was reproduced
   during the D7 profile (2-year horizon, 5-year tenor). The behaviour is shared by all verticals (see §7, D3-UI).
2. **Generic Assumptions grid.** While `ITEMIZED` is active, the shared generic CAPEX/OPEX grid still shows the inactive total-only values.
   The Storage cost editor and the Run confirmation show the active authority. Changing the shared grid is outside BESS scope.
3. **Tax life.** There is no separate tax life and no non-depreciable treatment (land etc.). Such costs must stay outside the itemized lines
   or the Run is refused.
4. **D7 host evidence.** See release proposal §11 for the operator's read-only commands.
5. **Small itemized totals.** Uses below Senior + fixed share capital fail closed in the generic G2A stack (`ENGINE_FAIL_CLOSED`), with no
   Storage-specific message (release proposal §11, gap 2).

## 9. FINCO53E / FINCO53E-A update — release readiness (closed flag; completion ≠ approval)

`ACTIVATION_ENABLED` stays literal `False`. No owner decision below is recorded as taken; an owner request for a fix is not an approval of
any financial policy. Verdict for this PR: **RELEASE_READINESS_PASS_ACTIVATION_BLOCKED** (blocked on D1–D8 and D7 host evidence).

FINCO53D gaps resolved here (closed-flag code, tests in `tests/test_finco53e_bess_release_readiness.py`):

1. **Save All horizon/tenor** — Storage Senior: horizon must be strictly longer than the Senior tenor at Save All too
   (`DEBT_TENOR_EXCEEDS_HORIZON`, nothing written); all-equity is exempt; other verticals keep their existing Save All contract.
2. **Fixed sources > Uses** — typed, actionable refusal with the exact excess for itemized and total-only costs (850 kEUR @ 60 % reproduced);
   nothing is re-sized; previous Last Run unchanged. Boundary proven with an all-equity pair (500 kEUR template share capital vs Uses).
3. **Generic grid while ITEMIZED** — generic CAPEX/OPEX rows are inactive (no amount, read-only, explicit reason) and the generic single,
   batch and Save All writers refuse total-only cost writes (`BESS_COST_TOTAL_ONLY_INACTIVE`); the raw cost document is never a generic field.
4. **Legacy HTMX clone path (new finding)** — `POST /v2/workbook/bess/working-copy` cloned the protected Storage reference into an unkeyed,
   unscaled user project once the switch was open (proven on an enabled scratch tree: 303 + new project). It now refuses
   (`STORAGE_CLONE_NOT_AVAILABLE`, nothing created) whatever the switch says, consistent with FINCO53A and D6 `cloneable=False`.
   `tests/test_m7_bess_workflow.py` expectation changed 303 → 409: **owner to confirm this contract change**.

Unchanged and disclosed: tax life = book life; the Storage creator is not atomic across project + workspace (FINCO53A recovery path).

| # | FINCO53E state | Status |
|---|---|---|
| D1 | Recommended: limited release. Not applied | **PENDING** |
| D2 / D2-M | Recommended D2-M(ii): blank/default CIT refused before Run, explicit 0 % valid. **Not implemented** (policy change; to be added with tests for both states only after approval) | **PENDING** |
| D3 | Recommended: Senior or explicit all-equity (both rehearsed enabled) | **PENDING** |
| D4 | Recommended: D4-A available, TOTAL_ONLY default (both rehearsed enabled) | **PENDING** |
| D5 | Recommended: keep exclusions closed | **PENDING** |
| D6 | Recommended: LIVE semantics, runnable, working copy, canonical Last Run, export; `cloneable=False`, `api_available=False`. **Conflict found:** the registry invariant "every LIVE model key has a public API reference key" (`tests/test_product_capability_consistency.py::test_live_keys_match_between_registry_and_api`) contradicts `api_available=False`. Owner to choose: (a) narrow that invariant to `api_available` capabilities, or (b) keep `status=PREVIEW` with the runnable capabilities | **PENDING — D6 invariant choice** |
| D7 | Container re-profile on a literally enabled tree (release proposal §12). Production host evidence still missing | **`D7_HOST_EVIDENCE_MISSING`** |
| D8 | Recommended: existing point-to-point calendar, disclosed | **PENDING** |

## 10. FINCO53F continuation — one approval request, D7 host request, rollback-guard findings (closed flag; nothing approved here)

`ACTIVATION_ENABLED` stays literal `False` and the Storage registry row stays PREVIEW / non-runnable. Merging #503/#505, a green Model CI or a request
for a fix is **not** an approval. No row below is recorded as approved; the approval columns are filled by the owner, with source and date, and no
credential or private communication is copied here.

### 10.1 Approval request (answer once; the activation commit follows in the same PR)

| ID | Choice requested (exact) | Approved? / source / date |
|---|---|---|
| D1 | Limited standalone grid-merchant Storage V1, released only after every gate in the FINCO53F acceptance list | PENDING |
| D2 / D2-M | Generic tax template. An explicit effective CIT rate is **mandatory**: 0 % is valid; a blank or `TEMPLATE_DEFAULT_NOT_ENTERED` rate is refused before Run even if the confirmation is ticked. No statutory country claim. Existing FIFO loss rules; tax depreciation = book life | PENDING |
| D3 | Senior debt + ordinary sponsor equity, **or** explicit all-equity with 0 % gearing. No SHL. A failed Senior sizing stays a refusal | PENDING |
| D4 | D4-A: editable six CAPEX / five fixed-OPEX labels with explicit class, life, payment weights, indexation; total-only stays the default. No duplicate authority, no automatic allocation, no separate tax life or non-depreciable hard costs | PENDING |
| D5 | Every exclusion in §7 stays closed | PENDING |
| D6 | LIVE, runnable, editable, canonical Last Run, export enabled; `cloneable=False`, `api_available=False`. `test_live_keys_match_between_registry_and_api` becomes capability-aware (every LIVE key outside the explicit "no public API" set is on the API; Storage is LIVE but not exposed; other keys unchanged). The #503 legacy clone refusal (303 → 409) is confirmed | PENDING |
| D7 | The Run/horizon/concurrency envelope in §10.2, **only after** the operator supplies the §10.2 numbers | **PENDING — `D7_HOST_EVIDENCE_MISSING`** |
| D8 | Existing point-to-point windows `[previous cash date, cash date)`, ACT/360 interest, inclusive-day fixed OPEX; the final-day dispatch exclusion is disclosed. No calendar redesign | PENDING |

### 10.2 D7 — read-only host report requested from the operator

Nothing is changed, restarted, stressed or deployed. Do not send environment dumps or command lines (they can hold secrets). Run on each production web host, once at
normal load, and send the output:

```bash
date -u; nproc; free -m
cat /sys/fs/cgroup/memory.max /sys/fs/cgroup/memory.current /sys/fs/cgroup/memory.peak /sys/fs/cgroup/memory.events 2>/dev/null
cat /sys/fs/cgroup/memory/memory.limit_in_bytes /sys/fs/cgroup/memory/memory.max_usage_in_bytes 2>/dev/null
cat /sys/fs/cgroup/cpu.max 2>/dev/null
systemctl show <web-unit> -p MemoryMax -p MemoryHigh -p TasksMax -p CPUQuotaPerSecUSec -p NRestarts
printenv FINCO_MODEL_EXECUTION_MODE FINCO_MODEL_EXECUTION_CONCURRENCY FINCO_MODEL_EXECUTION_TIMEOUT_SECONDS
ps -eo pid,ppid,rss,comm --sort=-rss | head -20
df -h / <database-dir> <backup-dir>
```

Required in the reply (units, and per host / per instance / shared): CPU count and quota; RAM total and available; effective cgroup memory limit, current, peak and OOM events;
service `MemoryMax` and `TasksMax`; number of web instances **and worker processes per instance** (the admission gate is process-local, so concurrency multiplies by workers);
executor mode, concurrency and timeout; baseline and peak RSS of the web process; other services sharing the memory budget and their RSS; free disk for the database and
backups. Mark each figure observed or estimated.

Budget rule (conservative; container figures are not production evidence). Documented single-Run process-tree peaks: 34 y ≈ 1.84 GB, 25 y ≈ 1.29 GB.

| Horizon | Concurrency | Peak tree (documented × concurrency) | Plus 25 % margin | Must be free **in addition to** OS, web RSS and other services |
|---|---|---|---|---|
| 34 y | 1 | 1.84 GB | 2.30 GB | yes |
| 34 y | 2 | 3.68 GB | 4.60 GB | yes |
| 25 y | 1 | 1.29 GB | 1.61 GB | yes |
| 25 y | 2 | 2.58 GB | 3.23 GB | yes |

Outcome rule: if the free budget per web instance covers the row, that row is the candidate envelope. If it does not, the options are a lower Storage horizon, a Storage-specific
admission cap enforced in every writer and in Run (tested at limit and limit + 1), or an operator-approved global concurrency change with its impact on other verticals. An unlimited
cgroup is not unlimited host RAM. Without this report the verdict stays `D7_HOST_EVIDENCE_MISSING`; with a budget below the smallest row it is `D7_CAPACITY_INSUFFICIENT`.

### 10.3 Rollback-guard review (FINCO53F, reproduced on the pushed head, then fixed)

The #506 guards covered the V2 writers. Driving a Storage project through its committed Run, closing the registry row and the switch in-process, and then replaying still-valid
requests against the real routes found three more paths that still **wrote** (each proven red before the fix and green after, `tests/test_finco53a_bess_export.py::test_closing_storage_blocks_legacy_scenario_state_and_investor_writers`):

* `POST /v2/workbook/investor/agreement` — saved an agreement into the closed project.
* Legacy `POST /scenarios/add|save`, `/scenarios/{id}/duplicate|select|rename|archive|update-overrides` — created, duplicated, selected or archived scenarios; Select also changed the active scenario.
* Legacy `POST /scenarios/state/draft` and `/discard` — rewrote the draft.

They now refuse with `409 BESS_FINANCIAL_ACTIVATION_RELEASE_CLOSED` and leave workspace, scenario and project rows byte-identical (full-row fingerprint). Scenario writers are guarded at the
repository transaction, so any other caller is covered. Writers that go through `WorkbookUpdateService`, `save_all` or the snapshot adapter were already refused (developer economics,
CAPEX profiles, annual exceptions, goal-seek apply, calendar frequency, import apply). Solar/Wind-only writers (interest tax, revenue curves, equity SHL, what-if) and acquisition
(needs acquisition evidence a Storage Run does not carry) are not reachable from a Storage project.

Not proven, stated as such: legacy `POST /run` and `/save-run` were refused by their own "unsaved edits" gate in this fixture and were not driven past it; the closed snapshot adapter
also refuses them, but that was not exercised end to end. The CAPEX spending-profile Save fails closed through the adapter as an unhandled 500 rather than a typed 409 (state unchanged).
The COMPLETE-marker predicate covers wizard-created Storage projects; it was not proven for any other Storage project type, and no such project can exist while the creator has been closed.

### 10.4 What remains after the approvals (same PR, no further phase)

D2-M implementation with tests; literal switch + registry/tier/library/docs/roadmap/readiness alignment and `python tools/render_readiness_docs.py`; capability-aware API/LIVE test; the
flag test moved to RELEASED with its tamper fixture and the enumerated old closure assertions converted to active boundary/rollback assertions; the real-process enabled rehearsal and
rollback/restart rehearsal; exact enabled-head FULL Model CI 23/23; fresh independent review; formal CODEOWNERS approval (human).


### 10.5 Enabled-overlay failure inventory (synthetic, outside Git; not release proof)

A scratch tree of the pushed head with the literal switch `True`, the Storage row LIVE/runnable/editable/canonical Last Run/export (`cloneable=False`, `api_available=False`) and `_PILOT_TIER["storage"] = "PREVIEW"`
was swept over the 230 test files that mention Storage, BESS, the switch, the capability registry, readiness, roadmap, the library or the pilot tier. **38 tests fail** (31 + 7 browser). Nothing was edited, skipped or deselected.
(The earlier FINCO53E count of 43 is not reproduced exactly: files outside this keyword sweep were not run. `test_finco49a_backup_restore_safety.py` fails identically on the closed head in a root-owned container and passes in hosted CI, so it is excluded.)

| Group | Tests (failing on the overlay) | Old assertion | Equivalent-or-stronger active assertion to write at activation |
|---|---|---|---|
| Creator closed | `test_bess_standalone_candidate::test_creator_is_unconditionally_closed…`, `test_finco53_bess_creator_lifecycle::test_closed_switch_hides_storage_and_refuses_create`, `test_finco53a_bess_creator_recovery::test_closed_switch_and_invalid_inputs_write_nothing`, `test_model_react_rcm_new_project_{v1 ×3, atomic, multiprocess}` | Storage create refused / hidden because the switch is closed | Valid create succeeds; invalid input, unknown technology, extra source fields and any other vertical still refuse and write nothing (the invalid-input halves already hold on the overlay) |
| Projection / run closed | `test_finco53_bess_react_projection::test_projection_is_closed…`, `test_bess_standalone_candidate::test_existing_operating_engine_…` (expects `CleanProductionRunUnavailable`), `test_finco42_bess_oracles_and_lifecycle::test_closed_production_gates…` | Projection/Run refused while closed | Projection available, Run admitted only with confirmation + CIT; the rollback test (`test_closing_storage_preserves_committed_history_and_blocks_new_writes` and the §10.3 test) keeps the closed boundary |
| All-equity / confirmation field | `test_finco53c_bess_all_equity::{test_closed_switch_and_other_verticals_refuse_all_equity, test_run_confirmation_field_is_closed…}` | Field/structure refused while closed | Storage accepts explicit all-equity; every other vertical still refuses it (second half kept as is) |
| Flag inventory | `test_financial_activation_flags_closed::test_every_unreleased_financial_candidate_is_literally_inactive`, `test_finco56_track_b…flag_closure[solar, wind, data_center, ev_charging]` | `bess_config` literal `False` among the closed flags | Move only that flag to RELEASED; add released-`False`/computed/deleted rejection and a tamper fixture on a still-closed flag |
| Capability posture | `test_p0_4_capability_contract::{storage_is_preview_not_live, storage_preview_flags, storage_canonical_last_run_false}`, `test_on_bess01_contract_checks::{capability_separates…, storage_create_clone_and_seed_stay_closed}`, `test_product_capability_consistency::{test_storage_is_preview, test_registry_imports_cleanly}`, `test_model_v2_ux_home::…storage_renders_explicit_preview_state`, `test_model_react_overnight_b_v1::…[storage-RELEASE_CLOSED-False]` | Storage PREVIEW / non-runnable / `RELEASE_CLOSED` tier | LIVE posture with `cloneable=False`, `api_available=False`, tier from actual semantics; clone, seed and public API refusal assertions kept verbatim |
| Needs more than a flip | `test_p0_4_capability_contract::{test_live_verticals_have_template_source_in_canonical, test_canonical_last_run_agreement}` (add `generic_storage_reference` to the map); `test_product_capability_consistency::test_live_keys_match_between_registry_and_api` (capability-aware equality with positive/negative controls); `test_trust_readiness_registry::test_generated_documents_are_up_to_date` (`python tools/render_readiness_docs.py`) | — | as described in §10.1 D6 |
| Browser (setup preview) | `test_finco41_42_browser_acceptance::test_bess_setup_preview_five_viewports…`, `test_on_bess01_browser_checks` (4 widths, keyboard, late validation) | Preview page asserted under the closed switch | Same widths/keyboard/late-response checks against the enabled setup preview |

Rule applied at activation: a closed-posture assertion is replaced by its active counterpart in the same commit, never deleted; the genuine closure/rollback tests (this PR) stay isolated and keep driving the closed state explicitly.

(§10.5 was written on the FINCO53F branch after #506 merged and is carried here unchanged as history; FINCO53G applied its conversion
rule — see §11.4.)

## 11. FINCO53G — owner decision record and activation (2026-12-05)

Source: **2026-12-05 owner instruction / FINCO53G** (Financial Owner, Europe/Zagreb). No private communication is copied here. This
record supersedes the PENDING entries of §1, §6–§10 for the choices below only; nothing outside them is approved. This instruction is
not a GitHub review approval: human CODEOWNERS review and merge, and any production deployment, remain separate actions.

### 11.1 Approved choices

| ID | Approved choice (exact scope) | Status / source / date |
|---|---|---|
| D1 | Release limited standalone grid-merchant Storage V1 after the genuine release gates pass | **APPROVED** — 2026-12-05 owner instruction / FINCO53G |
| D2 / D2-M | Generic tax template `GENERIC_MVP_POLICY`. An explicit effective user-entered CIT is mandatory before Run, **0 % valid**. A blank / `TEMPLATE_DEFAULT_NOT_ENTERED` rate is refused even if the confirmation is ticked; the illustrative 25 % default may be shown only as not entered. Existing FIFO loss rules (5 years / 100 % cap), book life = tax life; no statutory country-tax claim; no new tax math | **APPROVED** — 2026-12-05 owner instruction / FINCO53G |
| D3 | One existing supported Senior debt structure + ordinary sponsor equity, or explicitly selected `ALL_EQUITY` with explicit 0 % gearing and no Senior facility. No Storage SHL; no inferred fallback when Senior sizing fails. All-equity: no lender costs/DSRA; DSCR/LLCR/PLCR N/A with `NOT_APPLICABLE_NO_SENIOR_DEBT`; equity covers uses | **APPROVED** — 2026-12-05 owner instruction / FINCO53G |
| D4 | D4-A editable six CAPEX and five fixed-OPEX labels, **TOTAL_ONLY default**, ITEMIZED opt-in; amounts, asset class, life, treatment, payment weights and indexation explicitly entered; no defaults/automatic allocation, no duplicate cost authority, no non-depreciable hard costs, no separate tax life; base-only cost document, exact mode-conversion acknowledgment under CAS; no dispatch-related costs in OPEX | **APPROVED** — 2026-12-05 owner instruction / FINCO53G |
| D5 | All advanced exclusions stay closed: negative prices, hybrid, augmentation/replacement, non-zero opening/terminal inventory, tolling, ancillary services, automated dispatch optimisation, advanced commercial candidate, LCOS, quarterly/dated, junior/floating debt, Storage SHL, other unreleased flags | **APPROVED** — 2026-12-05 owner instruction / FINCO53G |
| D6 | Storage `LIVE`, runnable, working-copy editable, canonical Last Run and export enabled, protected reference immutable, dedicated Create; `cloneable=False`, `api_available=False`. Capability-aware API/LIVE invariant (exact equality for API-enabled keys; Storage LIVE without API). #503 legacy clone refusal (`STORAGE_CLONE_NOT_AVAILABLE`, 303 → 409) confirmed. No new public API or clone route; truthful limited-release label | **APPROVED** — 2026-12-05 owner instruction / FINCO53G |
| D7 | Decision rule approved: conditional safe-envelope selection from the §10.2 table (largest supported horizon, then largest safe concurrency, under the actual aggregate budget, CPU/timeout and provable enforcement) and Storage-only enforcement. No global setting change, no new infrastructure purchase | **RULE APPROVED** — 2026-12-05 owner instruction / FINCO53G. **Measured envelope: `D7_HOST_EVIDENCE_MISSING`** (§11.3) |
| D8 | Existing point-to-point contractual windows `[previous cash date, cash date)`, ACT/360 debt interest, inclusive-day fixed OPEX; the final-day dispatch exclusion is disclosed. No calendar redesign, no parity forcing | **APPROVED** — 2026-12-05 owner instruction / FINCO53G |

### 11.2 What the FINCO53G PR implements

* **D1/D6 switch and posture.** `bess_config.ACTIVATION_ENABLED = True` (literal); registry `storage` LIVE / runnable / working-copy
  editable / canonical Last Run / export, `cloneable=False`, `api_available=False`, limited-release status note and limitations;
  `_PILOT_TIER["storage"] = "PREVIEW"` (the existing tier for a LIVE vertical whose validation coverage is narrower than Solar/Wind);
  flag inventory moves only this switch from `KNOWN_CLOSED` to `RELEASED`, with released-false/computed/deleted and still-closed
  open/computed tamper tests. Readiness docs regenerated with `python tools/render_readiness_docs.py`; ROADMAP / product-truth copy aligned.
* **D2-M.** `bess_config.require_run_confirmation` refuses `BESS_RUN_CIT_RATE_NOT_ENTERED` **before** the confirmation check whenever the
  effective CIT source is not `ENTERED_BY_USER` (so a saved digest of a template default can never Run); the Run route returns it without a
  confirmation offer and guides to Inputs > Tax. 0 % and a typed 25 % (the same number as the default) are entered values. No new tax field,
  no tax math change.
* **D7 enforcement (smallest approved row, pending host evidence).** Storage-only, process-local: project horizon ≤ 25 years
  (`BESS_STORAGE_HORIZON_ENVELOPE_EXCEEDED`, typed, before any reservation or write) and one Storage Run at a time per web worker process
  (an `AdmissionLane` inside the existing admission gate; limit + 1 is the existing typed `MODEL_EXECUTION_BUSY` 429; the lane slot is
  held until the calculation actually ends, also after a caller timeout). Global concurrency, execution mode, timeout and other verticals are
  unchanged; the 300,000-hour native ceiling is unchanged. The envelope is shown in the Storage panel and the registry limitations.
* **Rollback gaps (§10.3).** Legacy `/run` and `/save-run` never compute a Storage project (`LEGACY_RUN_STORAGE_UNSUPPORTED`, or
  `BESS_FINANCIAL_ACTIVATION_RELEASE_CLOSED` after a rollback), proven past the unsaved-edits gate with full-row fingerprints. The legacy CAPEX
  spending-profile planner (page / preview / save) and the React CAPEX profile read / preview answer every Storage project after a
  rollback, the protected reference included, with the typed `BESS_FINANCIAL_ACTIVATION_RELEASE_CLOSED` 409 instead of the unhandled 500
  (both reproduced red before the fix).
* **Closure tests.** Every assertion written while Storage was closed is kept verbatim and driven through the documented rollback
  (`tests/bess_rollback.py`), with an enabled counterpart that asserts the limited-release posture; no skip, xfail or deselection.
* **Evidence (outside Git).** Browser lifecycle and layout at 1440 / 1280 / 768 / 390 with axe-core (pinned 4.10.2) under strict skips,
  including the D2-M browser path (blank rate refused with a Tax link and no confirmation; 0 % entered through the Tax grid and the one Save
  review, then confirmation and Run to CURRENT); the senior / all-equity × TOTAL_ONLY / ITEMIZED matrix; and a three-process
  rollback/restart rehearsal on one database (released Run → restart rolled back: data and Last Run unchanged and readable, Run refused →
  restart released: the same project re-runs).

### 11.3 D7 — measured envelope status: `D7_HOST_EVIDENCE_MISSING`

No sanitized production host report was available to this PR (no authorized host session or FINCO61B deploy report reachable from the
implementing agent). Nothing about the production host is inferred. The release therefore enforces the **smallest approved row** (25 years /
1 Storage Run per process). Required free headroom, in addition to baseline web, OS and other services, is **1.61 GB × the number of web
worker processes that can run a Storage Run** (aggregate, per host/cgroup; the cap is process-local, so it multiplies by workers and
instances). Other verticals' concurrent Runs (up to `workers × FINCO_MODEL_EXECUTION_CONCURRENCY`) must already fit the existing budget; a
Storage Run occupies one of those global slots, it does not add one. The PR stays **not merge-ready for production** until the operator
supplies the §10.2 read-only report and it shows that budget (and CPU/timeout headroom); then a larger approved row may be selected by
changing only the literal constants in `bess_config` (no new owner decision for a covered row). If even 25 y / 1 does not fit:
`D7_CAPACITY_INSUFFICIENT`.

### 11.4 Rollback (operator)

One reviewed commit reverting together: `ACTIVATION_ENABLED = False`, the registry row (PREVIEW / not runnable), `_PILOT_TIER["storage"] =
"RELEASE_CLOSED"`, the flag inventory (`bess_config` back to `KNOWN_CLOSED`) and the regenerated readiness docs; then the normal deployment.
Committed Runs, history and historical XLSX stay readable; every Storage writer, Create and Run refuses
(`BESS_FINANCIAL_ACTIVATION_RELEASE_CLOSED`), pre-closure tokens included. No automatic DB restore or data deletion; take the documented
database backup before deploying either direction (`docs/operations/FINCO49A_BACKUP_RESTORE_RUNBOOK.md`). Previous release pointer: the
merge commit before the FINCO53G merge on `main`.

## 12. D7 memory reserve — owner decision of 2026-12-20

**Decision.** The Storage reserve is **0.5 GB per eligible web worker** (two workers sharing a budget: 1.0 GB), replacing 1.61 GB. It applies
to the unchanged envelope: 25 years, one Storage Run per web worker process. Concurrency, workers, execution mode, timeout, the activation
switch and every financial convention are unchanged. The §10.2 and §11.3 figures above stay as the historical record.

**Reason.** 1.61 GB was 1.29 GB × 1.25, measured before FINCO53H (`f107c55a`, 2026-12-08). Until then a Run kept every hour of the project
life in memory; it now folds the hours one at a time, so the earlier peak no longer describes the released code.

**Measurement (2026-12-20, `e8c4621b`).** Synthetic projects, PROCESS executor, V11 native path, the dependency versions in
`constraints.txt`, memory-capped disposable instances, one calculation at a time per instance. Tree = anonymous memory of every process.

| Operation | Wall time | Tree peak |
|---|---|---|
| Storage 25 y, Senior | 13.9–20.4 s | 240 MB |
| Storage 25 y, all equity | 13.9 s | 232 MB |
| Storage 25 y, itemized costs | 13.9 s | 236 MB |
| Storage 25 y, 1000 outages (contract maximum), 219 144 h | 14.6 s | 241 MB |
| Solar / Wind / Data Center / EV Run | 1.6–11.9 s | 239 MB |
| Solar / Wind 5×5 sensitivity | 54–59 s | 250 MB |
| Solar / Wind goal seek | 54–58 s | 243 MB |
| Workbook export (Storage, Solar, Wind) | 3–4 s | 246 MB |

**Derivation.** Same rule as before: peak process tree + 25 %. Calculation process 121 MB + largest web process observed in service 243 MB +
helper process 12 MB (kernel RSS high-water marks) = 376 MB; × 1.25 = 470 MB; rounded up to 500 MB.

**Not proven.** Concurrent Storage on every worker with overlapping non-Storage work, two real web workers, dependency versions other than
those in `constraints.txt`, and memory growth over many different projects. The value is a planning reserve for the capacity check; it does
not cap a Run.

**Status.** `D7_CAPACITY_UNRESOLVED`. This decision does not approve a rollout. The measured overlap, the staging witness and the separate
operator decision in the [rollout runbook](../operations/STORAGE_D7_ROLLOUT_GATE.md) are still required. If the mixed measurement exceeds
0.5 GB per worker, this reserve must be reviewed again.
