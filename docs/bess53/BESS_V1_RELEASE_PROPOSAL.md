# FINCO53 — Standalone merchant BESS: release proposal and owner decisions

Status: **PROPOSAL ONLY. `app/workbook/bess_config.py::ACTIVATION_ENABLED` stays the literal `False`; no `RELEASED` inventory
entry, capability row or tier was changed.** Nothing here is financial-owner approval. Synthetic/generic data only.

## 1. What this PR adds (all inert while the switch is `False`)

| Piece | Where | Closed behaviour |
| --- | --- | --- |
| React JSON projection of the native contract, tokens and committed Last Run evidence | `app/v2/react_bess.py` (`GET /v2/model-react/bess`) | 404 `BESS_FINANCIAL_ACTIVATION_RELEASE_CLOSED` for every caller and project |
| Idempotent request-keyed creator of a NEW user-owned Storage project | `create_storage_project_once` in `app/services/reference_seed_service.py`, wired in `app/v2/react_new_project.py` | `creatable=false`, create refused at validation, nothing written |
| Typed JSON success for React clients on the existing contract writer | `POST /v2/workbook/bess/save` (`Accept: application/json`) | writer itself was already switch-gated |
| React Storage inputs panel (battery, 24-row dispatch + paste, variable O&M, Last Run evidence, STALE marker) | `frontend/src/app/bess/`, mounted for `storage` projects only | panel hides itself on 404/409 |
| Tests | `tests/test_finco53_*` | open the switch and registry row only via `monkeypatch` |

No financial engine, domain, core, persistence or governance file changed. Save still goes through the existing transactional
writer (owner / protected-reference / scenario / composite-CAS / base-token checks inside `BEGIN EXCLUSIVE`); Run is the
existing worker; Run evidence is read back from the committed `last_runtime_summary`.

## 2. Supported slice (proven by tests in this PR when the switch is opened in a test)

* Standalone grid BESS, explicit native contract: battery MW/MWh, SOC limits, efficiencies, degradation, minimum SOH, useful life;
  fixed daily (24 UTC rows) or explicit hourly plan; explicit buy/sell prices, import/export charges and auxiliary load (EUR/MWh);
  variable O&M (EUR/DC MWh, explicit zero allowed). Existing CAPEX/OPEX authorities; one Senior facility, equity-only funding;
  semiannual calendar; plan must cover the complete operating horizon.
* Lifecycle: wizard create (request-keyed, replay/conflict) → Run refused until an explicit contract is Saved → Save (CAS/CSRF)
  → Run → CURRENT → edit+Save → STALE (old Run untouched) → re-run → History; foreign user 404, anonymous 401, protected reference
  immutable, atomic refusal of invalid saves, failed Run leaves Last Run/History unchanged.
* Numerics: independent 40-digit Decimal oracle over all 50 periods of a 10 MW / 25-year (219 000 h) Run — gross sales, charging
  and auxiliary purchases, import/export charges, grid MWh, variable O&M, energy residual = 0 (tolerance 1e-9 kEUR). Existing
  FINCO42 (10 MW / 20 MWh, 2 y) and M7 oracles still pass.

## 3. Policy/scope matrix

| Case | State | Evidence |
| --- | --- | --- |
| Augmentation / replacement events | REFUSED `BESS_POST_COD_ACCOUNTING_RELEASE_CLOSED` | Save refusal test |
| Non-zero initial/terminal stored energy | REFUSED `BESS_INVENTORY_FINANCIAL_BASIS_UNRESOLVED` | Save refusal test |
| Negative prices | REFUSED `BESS_NUMBER` | Save refusal + Chromium |
| Incomplete horizon | REFUSED `BESS_FINANCE_AXIS` | Save refusal test |
| Hybrid generation | REFUSED | Save refusal test, `BESS_HYBRID_NOT_SUPPORTED` |
| CO2 / multistream revenue beside battery | REFUSED `BESS_DUPLICATE_REVENUE_AUTHORITY`; a stray PPA tariff is neutralised to 0 before the engine and the engine independently rejects any PPA | refusal-matrix test |
| Infeasible dispatch | REFUSED at Run; Last Run/History unchanged | refusal-matrix test |
| Zero dispatch / zero debt capacity | REFUSED at Run (`NO_DEBT_CAPACITY`); **no released all-equity path exists** | refusal-matrix test |
| Quarterly / dated axes, junior debt, floating rate, tolling/ancillary stacks, commercial candidate, LCOS | NOT supported; their switches stay closed; LCOS unavailable (no approved methodology in repo) | `test_financial_activation_flags_closed.py` unchanged |
| Institutional XLSX export of a Storage Run | **NOT supported** (refused; see §5) | export boundary-lock test |

## 4. Exact owner decisions required (none is assumed approved)

| # | Decision | Alternatives | Impact if unresolved |
| --- | --- | --- | --- |
| D1 | Release switch: set `ACTIVATION_ENABLED=True` and move the entry from `KNOWN_CLOSED` to `RELEASED` in `tests/test_financial_activation_flags_closed.py` (CODEOWNERS path) | keep closed | Storage remains PREVIEW, everything above stays inert |
| D2 | Tax: the baseline uses the existing generic 25 % synthetic cash-tax policy and generic accounting policy; it is **not** a statutory jurisdiction rule | require an explicit reviewed country policy before Run; or release labelled "generic tax" | lender-facing numbers carry the generic-tax limitation |
| D3 | Zero/no-debt capacity: reject (current) vs a reviewed all-equity/no-Senior financing authority | add released all-equity path | a battery that cannot carry debt cannot be Run |
| D4 | CAPEX provenance for Storage: reference-scaled PER_MW seed (visible, editable) vs required blank explicit entry; per-category (cells / power electronics / civil) editing in React is **not available** for Storage (only total CAPEX; React cards read "Unavailable") | build Storage cost-line ledger; or require explicit CAPEX confirmation before Run | hard-CAPEX categories are not independently editable |
| D5 | Inventory basis for non-zero initial/terminal energy; post-COD augmentation accounting/tax/funding (see `docs/model_v2/BESS_COMMERCIAL_CANDIDATE_OWNER_DECISION_PACKET.md` B-08/B-09) | approve policies later | excluded |
| D6 | Release label/tier: proposed "Limited merchant release", registry `PREVIEW` → runnable with `export_available=false`, `api_available=false`, `cloneable=false` | stay PREVIEW non-runnable | users cannot Run Storage |
| D7 | Maximum horizon / memory ceiling (see §6) | cap horizon lower or optimise engine | ~1 GB RSS at 25 years |

## 5. Known implementation gaps (so the verdict is not read as complete)

1. **XLSX export** — `app/export/runtime_summary.py::PROJECT_FACTORIES` has no Storage vertical, so the Last Run export is refused
   ("Last Run required"). A probe adding `generic_storage_reference` produced a workbook whose statements matched the Run (revenue
   146.61/149.04 kEUR = audit gross sales; Run Integrity 9/9 PASS) **but** labelled the project `Technology: Wind`, showed template
   PPA/P50 rows and had no BESS assumption/audit sheet. That is misleading, so it was not shipped; a reviewed BESS workbook
   projection is required. Current-vs-historical export identity is therefore **not proven** for Storage.
2. CAPEX/OPEX per-category editors, Scenarios, History, Debt metrics and Statements screens were exercised through the existing
   server paths (scenario/history in API tests), but only Inputs → Run → CURRENT/STALE is covered in real Chromium for Storage.
3. The registry limitation text for Storage still says "cannot be run or cloned" until D1/D6 are approved.
4. Legacy HTMX `/v2/workbook/bess/*` routes remain; the React panel does not use the HTMX form.

## 6. Performance (this container, synthetic 10 MW, single request)

| Case | Physical hours | Run wall time | Peak RSS (whole test process) | Last Run payload |
| --- | ---: | ---: | ---: | ---: |
| 2-year (M7/FINCO42 shape) | 17 520 | ~2 s | n/a | ~12 KB |
| 25-year semiannual | 219 000 | 14.1 s | ~1 067 MB | 143 658 B (50 period rows) |

Hard limits: ≤ 300 000 physical hours (native contract), ≤ 2 001 000-byte contract, semiannual axis only. No hourly arrays are
stored in Last Run or sent to the UI. Extrapolating to 300 000 h implies ~1.4 GB RSS; not measured.

## 7. Activation diff (NOT applied) and measured test impact

Minimal proposal: (a) `ACTIVATION_ENABLED = True`; (b) registry `storage`: `runnable=True, working_copy_editable=True,
canonical_last_run=True, cloneable=False, export_available=False, api_available=False`, honest limitations; (c) flags test
inventory move (D1); (d) update closure expectations. Applying (a)+(b) in a scratch tree and running every test that mentions
Storage/capability/bess_config changed **~40 closure assertions** (Storage working-copy contract, P0-4 capability contract,
SaaS revamp entry, staging acceptance A, ON-BESS-01, new-project release-posture tests, trust-readiness generated registry
documents, vertical-scope test). Those must be replaced by equivalent-or-stronger lifecycle/boundary assertions in the owner-reviewed
activation PR; the Storage reference must stay read-only and non-clonable.

## 8. Rollback

Because the switch is a literal, rollback is the one-line revert of D1 plus the registry row; projects created while released stay
user-owned drafts, remain readable and are refused at Save/Run once closed (writer and creator re-check the switch).

## 9. Independent review (fresh context, against the exact diff)

First review (head `fc51fd5`): CHANGES_REQUESTED. Fixed in this PR: (1) closed-state storage page lost its revenue editor and fired a
404 — the panel now mounts only when the registry row is runnable and the projection is available; (2) unsaved Storage edits were
overwritten on refresh and bypassed the leave guard — now registered as `bess-contract` dirty state and never overwritten; (3) hourly
plans lost row keys — all row keys preserved, hourly plans sent untouched; (4) illustrative starting values required an explicit
acknowledgement before Save; (5) higher display precision for SOH/residual; (7)/(8) displayed refusal codes aligned, closed
detection uses typed codes; test integrity: typed refusal codes asserted, non-zero variable O&M in the oracle, mislabelled
foreign-user test renamed (real cross-user check is in the Chromium suite). Not changed: creator uses sequential commits with COMPLETE
last (acceptable per reviewer; partial-failure test and `stamp_new_project_date_authority` parity remain open items); duplicate
starting-document logic vs the legacy HTMX handler (drift risk, noted); the 4 legacy `rc2` bit-exact tests need a git commit absent
from shallow clones. A follow-up review of the fix commit has not been run.
