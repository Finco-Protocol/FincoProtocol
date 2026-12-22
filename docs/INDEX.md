# FINCO Protocol — Documentation & Authority Index

Canonical routing index for humans and coding agents. Historical and archival documents are retained intact for provenance and must not be deleted or moved; exclude them from default discovery unless auditing history.

> **Live state rule:** This index intentionally omits mutable counts, current branch SHAs, test counts, job counts, and active flag tallies. Always verify live repository state via exact-head preflight (`AGENTS.md` and `.agents/skills/finco-preflight-and-pr/SKILL.md`).

## 1. Active Agent Instructions & Standing Rules
- `AGENTS.md` — Universal always-on invariant core (Antigravity, Codex, and compatible agents)
- `CLAUDE.md` — Claude Code entrypoint importing `AGENTS.md` via `@AGENTS.md`
- `docs/WORKING_METHOD.md` — Standing Owner Rules (`Exact-Head Preflight`, `PUSH FIRST / PARALLEL CI`, integrity constraints)
- `.agents/skills/<name>/SKILL.md` — Canonical portable domain procedures (6 skills)
- `.claude/skills/<name>/SKILL.md` — Thin Claude Code discovery entrypoints pointing to `.agents/skills/`

## 2. Active Governance, CI & Verification Authority
- `.github/CODEOWNERS` — Protected paths requiring human owner approval
- `.github/pull_request_template.md` — Required PR evidence structure
- `CONTRIBUTING.md` — Development flow, public-safety boundary, product-surface isolation, review expectations
- `SECURITY.md` — Security policy, vulnerability handling, public-release boundary
- `MIGRATION_CONTROL.md` — Clean-room corporate migration & sanitization boundary
- `docs/ci/README.md` — **Current canonical CI policy** (supersedes retired workflow names still referenced in older sections of `docs/VERIFICATION.md` and `README.md`)
- `.github/workflows/model_ci.yml` — Single required CI gate (`Model CI / required`)
- `.github/workflows/model_known_defects.yml` — Advisory workflow for listed baseline defects
- `.github/workflows/release_gate.yml` — Manual FULL-mode release gate + `production` environment approval
- `scripts/ci/ci_mode.py` & `scripts/ci/full_regression_paths.txt` — STANDARD vs FULL CI mode selector
- `tests/full_regression_nodes.txt` — Exact pytest node(s) deferred to FULL mode (never skipped/xfailed)
- `tests/known_defects.txt` — CODEOWNERS-protected baseline defect list
- `tools/public_safety_scan.py` — Fail-closed public repository safety scanner

## 3. Active Product, Financial & Security Sources
- `app/product_capability.py` — Single source of truth for LIVE / PREVIEW / IN_DEVELOPMENT capabilities and surface boundaries
- `tests/test_financial_activation_flags_closed.py` — AST-enforced registry of `RELEASED` vs `KNOWN_CLOSED` financial activation switches
- `app/auth.py` — Signed cookie session (`itsdangerous`), CSRF, and fail-closed `FINCO_APP_MODE`
- `app/mcp/v1/server.py` — Read-only MCP V1 interface over institutional API v1.1
- [Storage rollout gate: source envelope, measured capacity and rollback](operations/STORAGE_D7_ROLLOUT_GATE.md)
- `docs/FINANCE_INTEGRITY_REBASELINE.md` — Financial integrity domain reference
- `docs/review/PRODUCT_TRUTH_RELEASE_MATRIX.md` — Product truth and release matrix reference
- `docs/model_post_544_open_contracts.md` — Unapproved Model contracts awaiting an owner decision
- `docs/readiness/08_release_readiness_checklist.md` — Release readiness checklist
- `docs/VERIFICATION.md` — Public verification principles and evidence boundaries (note: CI workflow names in `docs/ci/README.md` are authoritative)

## 4. Active Code & Test Directories (Default Discovery Scope)
- Python backend & services: `app/`, `main_web.py`
- Deterministic financial core: `financial_engine/`, `finco_core/`, `domain/`
- Radar & Yield surfaces: `finco_radar/`, `finco_yield/`
- React frontend source: `frontend/src/` (built assets in `static/react/` are verified for bundle identity, not read whole during discovery)
- Active tests & CI scripts: `tests/`, `scripts/ci/`, `tools/`

## 5. Historical, Archival & Generated Subtrees (Retained Intact — Exclude From Default Discovery)
Only read these paths when explicitly auditing history, provenance, or verifying generated bundle identity:
- `archive/` (including `archive/ci_governance_2026_11/` retired CI V3–V5 machinery)
- `docs/ci_v3/`, `docs/ci_v4/`, `docs/ci_v5/` (retired CI policies; superseded by `docs/ci/README.md`)
- `docs/react_migration/` (including `docs/react_migration/replit_source/` historical snapshots)
- `docs/model_v*` & `docs/financial_validation/` (historical validation evidence packets; read specific oracle inputs only when running financial validation)
- `OPUS_V1_REVIEW/` (historical review archive)
- `research/` (exploratory research material)
- Root historical handoffs: `FIN_V2_3_INTEGRATION_HANDOFF.md`, `P00_PR2C.md`
- Generated/vendored bundles: `static/react/`, `static/vendor/`
