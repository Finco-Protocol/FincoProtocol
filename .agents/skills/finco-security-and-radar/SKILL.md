---
name: finco-security-and-radar
description: >-
  Enforce FINCO authentication, CSRF/CAS, public-safety sanitization, capability
  registry authority, and strict Model/Radar/Verify/Protocol/MCP surface
  isolation. Use when touching app/auth*, security controls, public_safety_scan,
  app/product_capability.py, finco_radar/, finco_yield/, or app/mcp/v1/.
---

# FINCO Security, Capability Authority & Radar/Verify/MCP Isolation

Manual fallback: if your client does not auto-discover skills, read this file directly alongside `SECURITY.md`, `MIGRATION_CONTROL.md`, and `app/product_capability.py`.

## Canonical Sources
- `SECURITY.md`
- `MIGRATION_CONTROL.md`
- `CONTRIBUTING.md` (public-safety and product-surface boundaries)
- `tools/public_safety_scan.py`
- `app/auth.py` & `app/internal_auth_introspect.py`
- `app/product_capability.py` (single source of truth for supported capabilities)
- `app/mcp/v1/server.py` (read-only institutional MCP V1 contract)
- `.github/CODEOWNERS` (`app/auth*`, `app/protocol/`, `app/persistence/`, `finco_radar/`, `tools/public_safety_scan.py`, `SECURITY.md`, `MIGRATION_CONTROL.md` are owner-protected)

## Bounded Read Strategy
- Inspect only active security/auth/capability/radar modules (`app/auth.py`, `app/product_capability.py`, `app/mcp/v1/`, `finco_radar/`, `finco_yield/`, `tests/`).
- Exclude `archive/`, `research/`, and historical review dumps from default discovery.
- Never copy, log, or inspect secrets, live credentials, production databases, or non-public user directories.

## Mandatory Invariants
1. **Authentication & Sessions (`app/auth.py`):**
   - Stateless signed cookies via `itsdangerous` (`URLSafeTimedSerializer`, **not** JWT), bcrypt password hashing, server-side expiry, per-IP login rate limiting, signed CSRF tokens, and per-visitor isolated demo sessions.
   - `FINCO_APP_MODE`: `pilot` and **any unrecognized value** must fail closed on missing/placeholder/insecure signing secrets; never downgrade unknown modes to `development`.
2. **Public-Safety & Clean-Room Boundary (`SECURITY.md`, `MIGRATION_CONTROL.md`):**
   - Never commit client/counterparty names, real project identifiers, private workbooks, emails (other than the scanner's explicit allowlist), credentials/keys, local user paths, production DBs, or forbidden binary artifacts.
   - Do not broaden fail-closed SHA-256 exemptions in `tools/public_safety_scan.py`.
3. **Single Capability Authority (`app/product_capability.py`):**
   - `LIVE`, `PREVIEW`, and `IN_DEVELOPMENT` status across UI, API, Docs, and Roadmap must agree with `app/product_capability.py`. Never infer capability status from PRs or code presence alone.
4. **Cross-Surface Isolation (`Model` vs `Radar` vs `Verify` vs `Protocol`):**
   - A change to one surface must never silently alter another; PRs must declare affected and explicitly unchanged surfaces.
   - **Radar** (`finco_radar/`): read-only market observation; absence of approved reference or exact execution quote yields `UNAVAILABLE`, **never zero**; no custody, trading, order submission, or wallet signing.
   - **Verify** vs **Validation**: separate authorities (`/validation != /verify`); Verify fails closed when no source-proven binding exists.
   - **MCP V1** (`app/mcp/v1/server.py`): read-only thin wrapper over institutional API v1.1; signed session via `FINCO_SESSION_TOKEN` env var only (never tool args); zero engine reruns, zero history writes on read, no raw stack traces/secrets, no XLSX binary exposure.

## Verification & Stop Conditions
1. Stage intended files and run `python tools/public_safety_scan.py`.
2. Run focused security, capability, Radar, or MCP tests with full logs saved outside chat and `FINCO_CI_STRICT_SKIPS=1`:
   ```bash
   python -m pytest <targeted-security-or-radar-tests> -q -rfEs > <log-dir>/sec-radar.log 2>&1
   ```
3. **Stop and report** if:
   - Any secret, private identifier, email, local user path, or forbidden binary is detected.
   - A requested change weakens fail-closed auth/CSRF/CAS or crosses Model/Radar/Verify/Protocol boundaries without explicit owner approval.
   - Capability status promotion is requested without explicit owner sign-off and full consistency test pass.
