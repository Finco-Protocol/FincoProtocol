---
name: finco-ci-and-release-gate
description: >-
  Verify Model CI STANDARD vs FULL classification, enforce test/skip/known-defect
  integrity, run public_safety_scan.py, and interpret model_ci.yml or
  release_gate.yml runs. Use when diagnosing CI, checking PR gate requirements,
  or preparing release-gate evidence.
---

# FINCO Model CI, Safety Scan & Release-Gate Procedure

Manual fallback: if your client does not auto-discover skills, read this file directly alongside `docs/ci/README.md`.

## Canonical Sources
- `docs/ci/README.md` (canonical CI policy — supersedes retired `docs/ci_v3..v5/` and stale workflow names in `docs/VERIFICATION.md` / `README.md`)
- `.github/workflows/model_ci.yml` (single required status check: `Model CI / required`)
- `.github/workflows/model_known_defects.yml` (advisory baseline-defect runner)
- `.github/workflows/release_gate.yml` (manual FULL-mode release gate + `production` approval)
- `scripts/ci/ci_mode.py` & `scripts/ci/full_regression_paths.txt`
- `tests/full_regression_nodes.txt` & `tests/known_defects.txt`
- `tools/public_safety_scan.py`
- `docs/WORKING_METHOD.md`
- `.github/CODEOWNERS` (`.github/`, `scripts/ci/`, `tests/`, `docs/ci/`, `tools/public_safety_scan.py` are owner-protected)

## Bounded Read Strategy
- Inspect `docs/ci/README.md`, `scripts/ci/`, and `.github/workflows/` directly.
- Exclude `archive/ci_governance_2026_11/` and `docs/ci_v3..v5/` from default discovery unless explicitly auditing historical CI migrations.
- When querying GitHub Actions runs via `gh`, always restrict `--json` fields and save full job logs outside chat.

## Live Policy & Documented Exceptions (Do Not Weaken or Invent Absolutes)
1. **Single required check:** `Model CI / required` passes only when every required job concludes `success` (`full-regression` may be skipped **only** in STANDARD mode) and `executed + DEFERRED_TO_FULL + known defects == collected` (`scripts/ci/check_groups.py`).
2. **Strict skips (`FINCO_CI_STRICT_SKIPS=1`):** Missing Python packages, Playwright/Chromium, or axe-core fail closed instead of skipping. Documented intentional/optional-tool skips (e.g. LibreOffice) remain visible as `SKIPPED`, never `PASS`.
3. **Known defects (`tests/known_defects.txt`):** The only deselected baseline tests; CODEOWNERS-protected; run visibly red in `model_known_defects.yml` until fixed. Never add entries without explicit owner/CODEOWNERS approval.
4. **Deferred FULL nodes (`tests/full_regression_nodes.txt`):** Never skipped, xfailed, or listed as known defects; executed unchanged on the exact SHA in FULL mode.
5. **Single visible flake rerun:** Only `model_ci.yml` permits one visible rerun (`R`) specifically for hosted Playwright `TimeoutError` or htmx `assert 303 == 200`; any other failure or a second failure fails the gate. Do not add unauthorized reruns or timeout inflation.
6. **STANDARD vs FULL authority note (do not silently reconcile):**
   - `scripts/ci/ci_mode.py` + `docs/ci/README.md` select FULL automatically for nightly `schedule`, `release_gate.yml`, manual `full_regression: true`, PRs touching `scripts/ci/full_regression_paths.txt`, or unreadable diffs (fail closed to FULL), and STANDARD for other PRs.
   - `docs/ci/README.md` also requires a green FULL run on exact final HEAD for any PR altering goal-seek/valuation/NPV/financial calculation behavior; `docs/WORKING_METHOD.md` states the owner's FULL acceptance requirement for implementation/fix cycles. If uncertain whether a non-triggering PR also needs manual FULL dispatch, ask the owner.

## Procedure

### 1. Classify PR Mode Locally
```bash
python scripts/ci/ci_mode.py --event pull_request --base origin/main --head HEAD
```
Confirm whether `full=true` (FULL) or `full=false` (STANDARD) and check if any changed path affects financial calculations outside `scripts/ci/full_regression_paths.txt`.

### 2. Run Public-Safety Scan (Stage Intended Files First)
`tools/public_safety_scan.py` enumerates `git ls-files --cached --others --exclude-standard` and checks hashed forbidden identifiers, emails (except `noreply@users.noreply.github.com`), local user paths, secret patterns, and forbidden binaries (`.xlsx`, `.db`, `.sqlite`, etc.).
```bash
git add <intended-files>
python tools/public_safety_scan.py
```
If Python sources changed, also run:
```bash
python -m compileall -q -x '(^|/)(node_modules|\.git)/' .
python -m pip check
```

### 3. Inspect Hosted Exact-Head Runs (Bounded)
```bash
gh run list --repo Finco-Protocol/FincoProtocol --branch <branch> --limit 5 \
  --json databaseId,workflowName,event,status,conclusion,headSha,url,createdAt
```
Match `headSha` exactly to the pushed PR head SHA (note `pull_request` events may test a synthetic merge commit—report both PR head SHA and tested SHA when relevant).

### 4. Release Gate
`release_gate.yml` runs `model_ci.yml` with `full_regression: true` and then waits for human `production` environment approval. It contains no deploy step; agents never approve releases or deploy.

## Stop Conditions
- Stop and report if: `public_safety_scan.py` fails, a fix requires modifying `.github/workflows/`, `scripts/ci/`, `tests/known_defects.txt`, or `tests/full_regression_nodes.txt` without explicit owner authorization, or hosted CI fails on an exact-head run.
