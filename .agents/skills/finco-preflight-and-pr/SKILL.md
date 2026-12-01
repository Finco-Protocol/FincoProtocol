---
name: finco-preflight-and-pr
description: >-
  Run exact-head preflight on Finco-Protocol/FincoProtocol, create a clean
  worktree from origin/main without disturbing existing checkouts, open/update a
  single draft PR under PUSH FIRST / PARALLEL CI, and write a concise portable
  handover. Use at the start and end of any FINCO implementation, fix, or audit.
---

# FINCO Preflight, Clean Worktree, Draft PR & Handover

Manual fallback: if your client does not auto-discover skills, read this file directly alongside `AGENTS.md` and `docs/WORKING_METHOD.md`.

## Canonical Sources
- `AGENTS.md`
- `docs/WORKING_METHOD.md` (standing owner rules — preserve verbatim)
- `CONTRIBUTING.md`
- `.github/pull_request_template.md`
- `.github/CODEOWNERS`
- `docs/INDEX.md`

## Bounded Read & Command Discipline
- Always bound `gh` JSON queries with explicit `--json` fields and `--limit`; save raw output to a scratch log outside the tracked repo when inspecting large job lists.
- Never paste historical ZIP dumps, full CI logs, or secrets into PR descriptions or handovers.

## Procedure

### 1. Exact-Head Preflight (Read-Only)
1. Inspect existing local status and worktrees without modifying anything:
   ```bash
   git status --short --branch
   git worktree list --porcelain
   ```
2. Fetch remote refs and verify live `origin/main` SHA and tree SHA:
   ```bash
   git fetch origin
   git rev-parse origin/main
   git rev-parse "origin/main^{tree}"
   git log -n 5 --oneline origin/main
   ```
3. Check open PRs and recent exact-head `main` CI runs (bounded fields):
   ```bash
   gh pr list --repo Finco-Protocol/FincoProtocol --state open --limit 20 \
     --json number,title,headRefName,headRefOid,isDraft,url,updatedAt
   gh run list --repo Finco-Protocol/FincoProtocol --branch main --limit 10 \
     --json databaseId,workflowName,event,status,conclusion,headSha,url,createdAt
   ```
4. If an equivalent open PR already exists for the task, continue it rather than opening a competing PR.
5. If live `origin/main` differs from the task prompt baseline, report the discrepancy and base on live `origin/main` without rewriting history.

### 2. Clean Worktree Isolation
- Never `reset`, `clean`, `stash`, `switch`, `overwrite`, `prune`, `delete`, or `rebase` an existing owner worktree or dirty branch.
- Create a dedicated clean worktree from freshly fetched `origin/main` outside the dirty checkout:
  ```bash
  git worktree add -b <branch-name> <clean-worktree-path> origin/main
  ```
- Verify the new worktree is clean and matches `origin/main` SHA + tree SHA before editing.

### 3. PUSH FIRST / PARALLEL CI Draft PR Flow
1. After coherent, locally verified edits, stage intended files and run `python tools/public_safety_scan.py` (see `finco-ci-and-release-gate`).
2. Commit cleanly on the single scoped branch (no squash, rebase, force push, or history rewrite).
3. Push immediately and open (or update) one **draft** PR targeting `main` using the structure in `.github/pull_request_template.md`:
   ```bash
   git push -u origin <branch-name>
   gh pr create --draft --base main --head <branch-name> --title "<title>" --body-file <pr-body-file>
   ```
4. Record the triggered `Model CI` run URL and exact PR head SHA. If the change requires FULL mode per `docs/ci/README.md` or owner instruction and was not auto-triggered by `scripts/ci/full_regression_paths.txt`, dispatch `Model CI` with `-f full_regression=true` on the PR branch.
5. While hosted CI runs, perform independent review, evidence packaging, and handover reporting in parallel. Do **not** hold completed commits while writing reports, and do **not** wait for hosted CI to finish before handing over (`CI_PENDING` is honest and required).
6. Never merge or deploy.

### 4. Concise Portable Handover Template
Include these fields in every handover (omit unavailable telemetry rather than fabricating it):
- **Status:** `DRAFT_PR_READY_CI_PENDING` | `DRAFT_PR_READY_CI_GREEN` | `BLOCKED (<reason>)`
- **Base / Head / Tree:** exact `origin/main` SHA, branch name, pushed commit SHA, tree SHA
- **PR & CI URLs:** draft PR URL, exact-head `Model CI` run URL(s), mode (`STANDARD`/`FULL`), actual conclusion
- **Scope & Changed Files:** exact path list (`git diff --name-only origin/main...HEAD`)
- **Verification Executed:** exact commands, exit codes, pass/fail/skip counts, external log paths
- **Remaining Criteria & Review State:** CODEOWNERS approval pending, independent review state, any `NOT_RUN` / `UNAVAILABLE` items
- **Workspace Preservation:** confirmation that owner worktrees/edits remain intact
- **Next Step:** explicit owner action required

## Verification & Stop Conditions
- Verify `git status --short` is clean in the task worktree after commit, `git diff --stat origin/main...HEAD` matches scope, and `python tools/public_safety_scan.py` exited `0`.
- **Stop and report** if: scope requires modifying CI/app/policy without owner authorization, `public_safety_scan.py` fails, remote auth fails, or an active conflicting PR is found.
