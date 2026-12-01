---
name: finco-independent-review
description: >-
  Conduct an independent fresh-context review of a FINCO branch, commit, or PR
  against exact git diff, exact-head CI status, CODEOWNERS, and the
  mandatory-invariant matrix rather than implementer prose. Use whenever
  requesting or performing an independent review before human owner approval.
---

# FINCO Independent Fresh-Context Review Procedure

Manual fallback: if your client does not auto-discover skills, read this file directly in a fresh session/subagent before reviewing a PR or diff.

## Canonical Sources
- `AGENTS.md`
- `CONTRIBUTING.md` (Review expectations & Pull-request evidence)
- `.github/CODEOWNERS`
- `.github/pull_request_template.md`
- `docs/WORKING_METHOD.md`
- `docs/ci/README.md`
- `docs/VERIFICATION.md`

## Core Independence Rule
- Always execute in a **fresh/separate context** (new session or clean read-only reviewer subagent) with zero reliance on the implementer's narrative or unverified pass claims.
- Verify every claim directly against `git diff`, actual file contents, command exit codes/logs, and live exact-head GitHub Actions runs.
- Remember `.github/CODEOWNERS`: **an AI agent's review or comment is never human CODEOWNERS approval.**

## Bounded Evidence Inspection Procedure
1. Verify exact base, head, tree SHA, and full path allowlist directly from git:
   ```bash
   git rev-parse origin/main HEAD "HEAD^{tree}"
   git diff --stat origin/main...HEAD
   git diff --name-only origin/main...HEAD
   ```
2. Inspect the actual `git diff origin/main...HEAD` (for large diffs, inspect file-by-file rather than skipping files; never skip verification of generated bundle identity when `frontend/src/` changed).
3. Verify CI mode and exact-head hosted CI runs:
   ```bash
   python scripts/ci/ci_mode.py --event pull_request --base origin/main --head HEAD
   gh run list --repo Finco-Protocol/FincoProtocol --branch <branch> --limit 5 \
     --json databaseId,workflowName,event,status,conclusion,headSha,url,createdAt
   ```
4. Check every row of the **Mandatory-Invariant Review Matrix**:
   - **Scope & Surface Isolation:** Only authorized paths modified; Model / Radar / Verify / Protocol / financial engine / CI boundaries respected; intentionally unchanged surfaces stated accurately.
   - **CODEOWNERS:** Identify all touched protected paths and note required `@Finco-Protocol/owners` human approval.
   - **CI & Test Integrity:** No unauthorized skips, xfails, deselections, timeout inflation, allowlists, or edits to `tests/known_defects.txt` / `tests/full_regression_nodes.txt`. STANDARD vs FULL requirement matches live `docs/ci/README.md` and `scripts/ci/full_regression_paths.txt`.
   - **Financial & State Authority (if applicable):** Deterministic math, contractual calendar, native/oracle parity, `missing != zero`, `Save != Run`, `preview != Run`, immutable Run history, composite-hash CAS, and closed activation switches (`tests/test_financial_activation_flags_closed.py`).
   - **Security & Public Safety:** Fail-closed auth (`itsdangerous`, `FINCO_APP_MODE`), CSRF, zero secrets/emails/local paths/client identifiers/forbidden binaries; `python tools/public_safety_scan.py` verified on staged/tracked files.
   - **Honesty & Provenance:** Exact base/head/tested SHA recorded; pass/fail/skip/rerun counts match logs; unavailable metrics or clients explicitly marked `UNAVAILABLE` / `NOT_RUN`; pending CI marked `CI_PENDING` (never invented `PASS`).
   - **Git & Workspace Hygiene:** Single draft PR, no history rewrite/force push/agent merge/deploy, owner's existing dirty worktrees untouched.

## Required Review Output Format
1. **Disposition:** `READY_FOR_OWNER_REVIEW` | `CHANGES_REQUESTED` | `BLOCKED`
2. **Verified Refs:** base SHA, head SHA, tree SHA, CI run URL(s) & exact-head match (`MATCH` / `STALE` / `PENDING`)
3. **Findings (Severity-Ranked):** `Blocker` / `High` / `Medium` / `Low` — each with exact `path:line`, observed evidence, invariant violated, and concrete fix (or explicit `0 Blocker / 0 High findings`).
4. **Mandatory-Invariant Matrix:** concise Pass / Fail / N/A table grounded in inspected diff/logs.
5. **Human Approval Gate:** explicit note that human CODEOWNERS review remains required before merge.

## Stop Conditions
- Mark `BLOCKED` if the diff cannot be read, exact-head SHA does not match claimed CI/test evidence, or public-safety verification was skipped/failed.
