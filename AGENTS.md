# FINCO Protocol - Universal Agent Instructions

Canonical core for `Finco-Protocol/FincoProtocol`. Authoritative policies stay in-repo (`docs/INDEX.md`) and supersede convenience rules; report conflicts to the owner instead of silently reconciling.

## 1. Exact-Head Preflight
- Verify live `origin/main` SHA + tree SHA, open PRs, exact-head CI, and live flags via `git`/`gh`/GitHub API before edits; never treat old handovers/docs as live state.
- Use a clean worktree from fetched `origin/main`. Never reset, clean, stash, prune, rebase, or overwrite owner worktrees/edits. Continue an equivalent open PR rather than opening a competing one.

## 2. PUSH FIRST / PARALLEL CI (Standing Owner Rule)
Preserve `docs/WORKING_METHOD.md` verbatim.
- Commit and push coherent, locally verified work immediately to one draft PR so hosted CI starts early; never hold commits for ZIPs, reports, review, or local full suites.
- Run independent review, packaging, targeted checks, and reporting in parallel while CI runs; push verified fixes promptly and track exact HEAD/superseded runs.
- Hand over without waiting for CI: report exact HEAD/tree SHA, PR URL, CI run URL, and honest status (`CI_PENDING` if running; never invent `PASS`). **No agent merge or deploy.**

## 3. Git, PR & Review
- One draft PR per scope; no squash, rebase, history rewrite, force push, or replacement PRs.
- Respect `.github/CODEOWNERS`: human owner approval required (AI comment != review).
- Independent review runs in a fresh context vs exact `git diff` + exact-head CI, not implementer narrative.

## 4. CI & Test Integrity
- Single gate: `Model CI / required` (`.github/workflows/model_ci.yml`, `docs/ci/README.md`).
- No unauthorized skips, xfails, deselections, timeout inflation, baseline copying, allowlists, or blind provenance re-pinning (`FINCO_CI_STRICT_SKIPS=1` fails missing-dependency skips).
- Keep documented exceptions: CODEOWNERS `tests/known_defects.txt`, `tests/full_regression_nodes.txt` (`DEFERRED_TO_FULL`, never skipped/xfailed), visible intentional/optional skips (`SKIPPED`), and the single hosted browser-flake rerun in `model_ci.yml`.
- Classify STANDARD vs FULL via `scripts/ci/ci_mode.py`, `scripts/ci/full_regression_paths.txt`, `docs/ci/README.md`, `docs/WORKING_METHOD.md`.

## 5. Financial, Security & Surface Invariants
- Deterministic math before interpretive text; preserve contractual calendar and native/oracle parity.
- `missing != zero`, `Save != Run`, `preview != Run`, immutable Run history, composite-hash CAS, signed cookies (`itsdangerous`, fail-closed `FINCO_APP_MODE`), CSRF.
- Unreleased switches stay literal `False` (`tests/test_financial_activation_flags_closed.py`).
- `app/product_capability.py` is capability authority; preserve Model/Radar/Verify/Protocol isolation (`CONTRIBUTING.md`).
- Public safety (`SECURITY.md`, `MIGRATION_CONTROL.md`, `tools/public_safety_scan.py`): no secrets, emails, local paths, client IDs, or forbidden binaries.

## 6. Context & Bounded Verification
- Search active dirs (`app/`, `financial_engine/`, `finco_core/`, `domain/`, `frontend/src/`, `finco_radar/`, `finco_yield/`, `tests/`, `scripts/ci/`). Exclude `archive/`, `docs/ci_v3..v5/`, `docs/react_migration/replit_source/`, `OPUS_V1_REVIEW/`, `research/`, `static/react/`, `static/vendor/` from default discovery (not audits/bundle checks).
- Grep symbols, read bounded ranges, save full logs outside chat, report exit code/counts/failing IDs/log paths. Never substitute `--maxfail`/subsets for full required runs.

## 7. Skills (`.agents/skills/<name>/SKILL.md`, manual read fallback)
- `finco-preflight-and-pr`: preflight, clean worktree, PR, handover
- `finco-financial-engine`: math, parity, oracles, flags, FULL triggers
- `finco-react-and-browser`: React build, bundle parity, browser/axe, UI rules
- `finco-ci-and-release-gate`: `Model CI`, STANDARD/FULL, `release_gate.yml`, safety scan
- `finco-security-and-radar`: auth/CSRF/CAS, safety, capabilities, Radar/Verify/MCP
- `finco-independent-review`: fresh-context diff review vs invariant matrix
