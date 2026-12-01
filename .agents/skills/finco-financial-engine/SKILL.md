---
name: finco-financial-engine
description: >-
  Safely inspect, modify, or verify FINCO deterministic financial engine,
  contractual calendar, valuation/NPV/goal-seek, native V10/V11 parity, oracle
  workbooks, and closed financial activation flags. Use when a task touches
  financial_engine/, finco_core/, domain/, app/model_v2/, or financial math.
---

# FINCO Financial Engine, Parity & Activation-Flag Procedure

Manual fallback: if your client does not auto-discover skills, read this file directly before editing financial code or financial tests.

## Canonical Sources
- `docs/FINANCE_INTEGRITY_REBASELINE.md`
- `tests/test_financial_activation_flags_closed.py`
- `scripts/ci/full_regression_paths.txt`
- `tests/full_regression_nodes.txt`
- `docs/ci/README.md`
- `.github/CODEOWNERS` (`financial_engine/`, `finco_core/`, `domain/`, `tests/` are owner-protected)

## Bounded Read Strategy
- Search active financial code first (`financial_engine/`, `finco_core/`, `domain/`, `app/model_v2/`, `app/services/`, `app/workbook/`, `tests/`).
- Exclude `archive/`, `research/`, `docs/model_v*`, and `docs/financial_validation/` from default discovery; read specific oracle inputs (e.g. `docs/financial_validation/fin_v2_3/ORACLE_COMMITTED_INPUTS.json.gz`) only when executing or auditing that oracle.
- For large files (`financial_engine/orchestrator.py`, `app/v2/router.py`, `main_web.py`), search symbols/line numbers first and read bounded line ranges.

## Mandatory Financial Invariants
1. **Deterministic before interpretive:** Financial values come strictly from deterministic code paths; never invent or interpolate figures in narrative/UI layers.
2. **Contractual calendar & parity:** Preserve exact period-alignment, contractual calendar rules, Decimal/float consistency, and native V10/V11 / FIN-V2.3 oracle parity.
3. **Truthful state semantics:** `missing != zero`; `Save != Run`; `preview != Run`; committed Run history is immutable.
4. **Closed activation switches:** Every module-level `*_ACTIVATION_ENABLED` and `*_CANDIDATE_UI_ENABLED` switch under `app/` and `domain/` must remain a literal `False` unless explicitly listed in `RELEASED` inside `tests/test_financial_activation_flags_closed.py` following an explicit Owner policy decision. Never compute switches dynamically or delete a switch to hide it.
5. **No blind provenance re-pinning:** Do not run `tools/seal_native_successor.py` or copy/update baselines without reviewed, justified source changes.

## Procedure
1. Confirm exact scope and check whether any edited path matches `scripts/ci/full_regression_paths.txt` (or alters goal-seek, valuation, NPV, or underlying financial calculation behavior).
2. Read the target module and its corresponding regression tests using bounded line ranges.
3. Implement minimal, deterministic edits without altering unrelated verticals, closed flags, or `tests/known_defects.txt`.
4. Verify locally with full logs saved outside chat (never use `--maxfail` or subsets to claim complete suite coverage):
   ```bash
   python -m pytest tests/test_financial_activation_flags_closed.py -q > <log-dir>/flags.log 2>&1
   python -m pytest <targeted-financial-tests> -q -rfEs > <log-dir>/finance-targeted.log 2>&1
   ```
   When F01/oracle parity is relevant and runtime prerequisites (Playwright/Docker/XlsxWriter) are installed, run the matching checks from `.github/workflows/model_ci.yml` (`tests/finval_f01_browser_acceptance.py`, `tests/test_finval_f01_native_identity.py`, `tools/fin_v2_3_oracle_workbook.py`), or explicitly mark unavailable checks `NOT_RUN` and rely on hosted `Model CI` `finance` job.
5. Check FULL-mode classification:
   ```bash
   python scripts/ci/ci_mode.py --event pull_request --base origin/main --head HEAD
   ```
   Per `docs/ci/README.md`, any PR changing production goal-seek, valuation, NPV, or underlying financial calculation behavior requires a green **FULL** `Model CI` run on its exact final HEAD before merge (dispatch manually with `full_regression: true` if a touched path is not yet listed in `scripts/ci/full_regression_paths.txt`).

## Stop Conditions
- Stop and escalate to the owner if:
  - A change would open, delete, or dynamically compute any switch tracked by `tests/test_financial_activation_flags_closed.py`.
  - Native V10/V11 or FIN-V2.3 oracle parity drifts unexpectedly.
  - A fix appears to require skipping, xfailing, deselecting, or inflating timeouts on a financial test.
  - Scope expands across product surfaces (e.g. Radar/Verify/Protocol) without explicit authorization.
