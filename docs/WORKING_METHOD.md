# Working Method & Mandatory Verification Protocol

This document records the standing owner governance rules for all `Finco-Protocol/FincoProtocol` implementation, fix, audit, and handover cycles.

## Standing Owner Rule — Exact-Head Preflight

1. Verify live `main` SHA and tree hash, the merged predecessor PR/HEAD, latest push-triggered `main` CI runs, open PRs/branches, and live source/flag values using `git` / `gh` / GitHub API rather than assuming prior preparation notes still match.
2. If live `main` differs from expectations, base on accepted `main` without rewriting history; integrate via ordinary commits/merges only when justified.
3. If an equivalent open PR exists, continue it rather than opening a competing PR.
4. Record commit SHA, tree SHA, and input/output provenance in PR updates and handovers.

## Standing Owner Rule — PUSH FIRST / PARALLEL CI

> Mandatory for all future implementation/fix prompts and handovers. Preserve this rule verbatim in project WORKING_METHOD/PROTOCOL and all future master/delta handovers. No repeated permission requests for already authorized scoped pushes.

- Commit and push completed, coherent implementation immediately after targeted local validation. Open/update the single draft PR early so hosted CI begins as soon as useful. Push each verified correction promptly; avoid needless simultaneous runs on half-written code, but do not hold completed code while writing reports.
- Do NOT delay push for evidence ZIPs, documentation, final reports, independent review, or waiting for comprehensive local FULL. While hosted CI executes, conduct remaining independent review, evidence packaging, targeted tests and reporting in parallel. If new corrective edits are needed, test and push immediately, track new exact head and superseded runs.
- Do NOT wait for hosted CI to finish before handing over. Report exact pushed HEAD/tree, PR URL, run URL and actual status (`CI_PENDING` if not finished); no promise to deliver later and no invented PASS. Owner/reviewer will inspect exact-head CI; acceptance requires actual hosted FULL 23/23 success and functional evidence on final HEAD, not the earlier run. No merge/deploy by agent.

## Non-Negotiable Technical & Integrity Constraints

- No squash, rebase, history rewrite, force push, or replacement PRs.
- No adding pytest skips, xfails, deselections, timeout inflation without evidence, baseline copying, blanket allowlists, or blind provenance re-pinning (`tools/seal_native_successor.py` may only follow real reviewed source changes).
- Preserve all closed production financial activation flags (`False` unless explicitly approved by Owner in a dedicated policy decision) and `tests/known_defects.txt` without unauthorized edits.
- All Python/model/browser checks claiming pass status must be executed after the final relevant edit and reported with exact command, scope, passed/failed/skipped counts, and timestamps/SHAs.
