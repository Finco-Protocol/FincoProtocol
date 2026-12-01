---
name: finco-react-and-browser
description: >-
  Build, typecheck, and verify FINCO React frontend code, static/react bundle
  identity, Playwright/Chromium/axe-core browser tests, and React workspace
  state invariants. Use when editing frontend/src/, UI templates/routers, or
  running browser acceptance checks.
---

# FINCO React Build, Bundle Identity & Browser Verification

Manual fallback: if your client does not auto-discover skills, read this file directly before changing frontend code or running browser tests.

## Canonical Sources
- `frontend/package.json`
- `.github/workflows/model_ci.yml` (`static`, `tests`, and `acceptance` jobs)
- `docs/ci/README.md`
- `CONTRIBUTING.md`

## Bounded Read Strategy
- Search and edit source files under `frontend/src/` and relevant backend routes/templates (`app/v2/`, `app/templates/`).
- Exclude `static/react/*`, `static/vendor/*`, `frontend/dist*`, and `docs/react_migration/replit_source/` from default discovery; never dump minified JS/CSS bundles into conversation context.
- **Exception:** When verifying build outputs or bundle parity, run hash/diff checks (`git diff --exit-code -- ../static/react` or SHA-256 comparison) rather than reading the minified file whole.

## UI & State Invariants
- `Save != Run` and `preview != Run`: saving working inputs or opening previews must never mutate or masquerade as a committed canonical Run.
- Committed Run history is immutable; historical views must stay isolated from later edits and fail closed on invalid/cross-project/foreign `history_id`.
- `missing != zero`: unavailable or missing metrics must render as unavailable/empty, never coerced to `0`.
- Preserve composite-hash CAS concurrency checks and CSRF protection on all state-mutating endpoints.

## Procedure

### 1. Typecheck, Build & Served Bundle Identity
From `frontend/` (mirrors `model_ci.yml` `static` job; redirect verbose build output to a scratch log if large):
```bash
npm run typecheck
npm run build
```
Copy built bundles into `static/react/` when `frontend/src/` changed, then verify bundle identity and non-model checks:
- **Bash:**
  ```bash
  cp dist/finco-react.js dist/finco-react.css ../static/react/
  git diff --exit-code -- ../static/react
  npm run check:nonmodel
  ```
- **PowerShell:**
  ```powershell
  Copy-Item dist/finco-react.js, dist/finco-react.css ../static/react/ -Force
  git diff --exit-code -- ../static/react
  npm run check:nonmodel
  ```
*(Note: after intentionally rebuilding bundles for a frontend change, stage the updated `static/react/` files and verify a second rebuild produces zero diff against the committed bundle.)*

### 2. Bounded Playwright / Chromium & axe-core Execution
- Save full pytest/Playwright stdout to an external log file and report a structured summary (exact command, exit code, passed/failed/skipped counts, failing node IDs, log path).
- Set `FINCO_CI_STRICT_SKIPS=1` when verifying CI parity so missing Playwright/Chromium/axe-core dependencies fail closed rather than silently skipping:
  - **Bash:**
    ```bash
    FINCO_CI_STRICT_SKIPS=1 python -m pytest <browser-tests> -q -rfEs -p no:cacheprovider > <log-dir>/browser.log 2>&1
    ```
  - **PowerShell:**
    ```powershell
    $env:FINCO_CI_STRICT_SKIPS="1"; python -m pytest <browser-tests> -q -rfEs -p no:cacheprovider *> <log-dir>/browser.log
    ```
- Never use `--maxfail` or a subset to claim full browser/acceptance pass, and never add unauthorized skips, xfails, or arbitrary timeout inflation. (Only hosted `model_ci.yml` defines the single visible browser-flake rerun.)

## Verification & Stop Conditions
- Verify `npm run typecheck`, `npm run build`, `npm run check:nonmodel`, served bundle parity (`static/react/`), targeted browser tests, and `python tools/public_safety_scan.py` (no screenshots/exports with private data).
- **Stop and report** if: `static/react/` bundle parity fails unexpectedly, Chromium/axe-core is unavailable locally (mark `NOT_RUN` — never fake pass), or a UI change would alter financial math or capability claims outside `app/product_capability.py`.
