# FINCO61 — Inputs / Financing / Save field and action coverage matrix

Presentation-only consolidation (frontend). No backend service, calculation module, saved document format, API capability, schema or release switch changed.
Evidence column names the browser test that exercises the new location against the real canonical HTTP path.

## A. Save and Run

| Old surface | Canonical authority (unchanged) | New location | Test |
|---|---|---|---|
| Header **Save changes** executed Save All directly | `POST` Save All (composite CAS, CSRF, request id, idempotency) | Header **Save changes (N)** opens ONE review; its single confirmation sends the same request | `tests/test_finco61_review_browser.py` |
| Inline **Changes** panel + second **Save all N changes** | same pending-change store (`ChangesProvider`) | Removed; the review modal reads the live store | `test_finco61_review_browser.py` (one `[data-save-all]`, no toggle) |
| Specialised typed editors (SHL policy, Storage battery/dispatch, cost contingency, capex profile, merchant/CO2 curves, scenarios, tax) | their own typed writers | Listed in the review as **Saved separately** (action required when they block); never submitted by the review | `test_finco51b_shl_policy_safety.py`, `test_finco53a_bess_save_safety_browser.py`, `test_finco56_track_b_browser.py` |
| Dual balancing basis refusal (`DUAL_BALANCING_COST_BASIS_FORBIDDEN`) | server validation at batch Save | Rows flagged in Revenue and in the review; explicit "Keep …" stages the unused basis at `0` (never saved automatically); server message kept behind *Technical details* | `test_finco61_review_browser.py` (both tests) |
| Run | `POST /v2/workbook/run` | unchanged, separate button; enabled again after the confirmed Save when nothing else blocks it | `test_finco61_review_browser.py` |

## B. Inputs (one editable authority per assumption)

| Assumption group | Visible editor now | Previously duplicated by |
|---|---|---|
| Project identity (name, country), capacity, COD, construction duration (delegated link), derived capacity factor | compact `SheetFieldsEditor` rows (Field / Value / Unit / Status) | wide `wf-grid` form; read-only repeats in the assumption grid |
| P50, P90, horizon, tariff, escalation, PPA term, production share, balancing %, balancing EUR/MWh, CO2 price, tax | `CanonicalInputGrid` (already compact; staged in the shared store, reviewed in the modal) | the same scalar fields in the sheet editors |
| Typed revenue choices / dates / booleans / JSON documents | compact `SheetFieldsEditor` (revenue) rows | read-only "edit on the Revenue sheet" grid rows |
| CAPEX / OPEX | purpose-built workbenches (unchanged) | — |

## C. Financing (old view → new location)

| Old view / alias (`?financing=`) | Writer (unchanged) | New location |
|---|---|---|
| Debt & Bankability / `workspace` / `debt-bankability` / `terms` / `bankability` / `facilities` | `FinancingEditing` blocks + `BankabilityEditor` (existing typed writers; all `debt.*` scalar fields) | Inputs → Financing, group **Senior debt** (`#wf-fin-senior`), same page. `terms` focuses the terms block; `bankability` opens the canonical `details.pr3b2-bank`; `facilities` opens the read-only saved senior structure (`CapitalStackView`, structured instruments are not Save-All fields). Each target opens once per navigation (also on back/forward), never after a Save, and never steals focus from a field being typed in |
| Equity & SHL / `equity-shl` / `investors` | `InvestorsPanel` / `EquityShlEditor` (FINCO58 canonical equity + SHL, agreements, valuation/SHL policy) | Inputs → Financing, group **Equity & shareholder loan** (`#wf-fin-equity`), same page |
| legacy `terms` = `SheetFieldsEditor(debt)` | duplicate writer of the same `debt.*` fields | Removed (fields are covered by `FinancingEditing`; no second writer) |
| Sources & Uses / `sources-uses` | read-only saved-Run evidence | Outputs → **Debt overview** → *Sources & Uses and DSRA (Last Run)* |
| Term Sheet & Run Compare / `term-sheet` | read-only saved-Run evidence, historical Run selection | Outputs → **Debt overview** → *Term sheet and Run compare* |
| Overview / `overview` / `debt-metrics` / Last Run rail | read-only | Outputs → **Debt overview** (KPIs, covenants, DSCR, reserves, schedule) with **Edit financing assumptions** link |

Legacy deep links `?financing=<alias>#financing` still work: input aliases open and focus the matching group or subsection once; output aliases redirect to `#debt-metrics`
(project, scenario and `dm_run` preserved, `dm_section` opens the matching details).

## D. Known remaining separate writers

* `FinancingEditing` keeps its three block-level save buttons (they use the same atomic Save All endpoint for the cells of one block); the unified review also lists those staged cells.
* Structured financing documents (`debt.financing.instruments`, `debt.bankability.configuration`), investor agreements, SHL policy, Storage, cost contingency, capex profile and merchant/CO2 curves are saved by their own writers and are **not** part of the single atomic Save All.
* `SheetFieldsEditor` keeps per-field Save for the typed (non-grid) revenue fields.
