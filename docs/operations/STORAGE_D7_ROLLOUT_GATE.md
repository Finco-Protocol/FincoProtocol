# Storage: source envelope and rollout gate

Use this page for the current operator decision. The [release proposal](../bess53/BESS_V1_RELEASE_PROPOSAL.md) is historical; the [decision packet, §§10–12](../bess53/BESS_V1_OWNER_DECISION_PACKET.md) records the approved selection rule and the current reserve (§12), not a measurement of a running host. A source flag, a successful calculation, or a green CI run does not approve production capacity.

## What this checkout enforces

| Source-controlled setting | Value | Authority |
| --- | --- | --- |
| Storage horizon | 25 years maximum | `STORAGE_MAX_HORIZON_YEARS` |
| Simultaneous Storage Runs | 1 per **web worker process** | `STORAGE_MAX_CONCURRENT_RUNS_PER_PROCESS` |
| Reserved Storage headroom | 0.5 GB per eligible web worker | `STORAGE_REQUIRED_HEADROOM_GB_PER_PROCESS` |
| Default web workers | 2 unless explicitly overridden | `FINCO_WEB_WORKERS` in the [launcher](../../deploy/scripts/run_web.sh) |

[Storage constants and lane](../../app/workbook/bess_config.py) · [global model executor](../../app/runtime/model_execution.py).
The local lane is **not** a host-wide semaphore. Count all live web workers in every replica sharing the budget, not the supervisor or executor child processes. If two workers share one budget, the approved Storage allowance alone is **1.0 GB**. This is additional to other peak usage. It is not the total host size or a claimed measurement. A Storage Run also consumes one of that worker’s existing global execution slots.

## Evidence required before rollout

1. **Identify the candidate and budget.** Record revision, service/replica count, observed eligible web workers, execution mode, configured global slots, timeout and CPU quota. Record host available memory and each applicable cgroup's current and maximum bytes (including a finite ancestor ceiling). Keep the tighter usable headroom, not the physical RAM figure. Record units explicitly; do not compare a GB number directly with a MiB reading.
2. **Measure realistic overlap on staging.** Use disposable, synthetic data on an equivalent topology. Record baseline and peaks for web services and the maximum admitted non-Storage workload that can coexist with Storage. Account for other users of a shared host/cgroup and a documented safety margin. Show the remaining memory after those commitments covers **eligible workers × 0.5 GB** in each shared budget. Do not subtract measured baseline twice; do not count a Storage Run as an extra global slot. If staging limits differ from the target, its result is not target-host acceptance.
3. **Record duration and failure behaviour.** Exercise the 25-year case at the intended concurrency. Record peak memory, execution time versus configured timeout, throttling and OOM events. A further request to the *same* occupied Storage lane must refuse as busy without committing a Run; a different worker has its own lane. Verify Wind/Solar can still complete when their admitted slots are available. No production stress test is part of this procedure.
4. **Decide.** An operator records the measurement date, revision, effective limits, sanitized evidence and decision. Unknown worker count, limit, non-Storage peak, or CPU/timeout result means **not verified**. A measured shortfall means **insufficient**. Neither outcome permits rollout or widening the source envelope. Recheck after any worker/replica, cgroup, executor or workload change. Keep hostnames, raw environment dumps and client data out of Git.

## Optional offline check of memory arithmetic

From the checkout run:

```bash
python tools/storage_memory_sample.py < sanitized-memory-sample.json
```

This helper reads the JSON on stdin only. It does not collect data, contact a service, change settings, or approve rollout. Use `candidate_sha` (full Git SHA), `all_shared_budgets_accounted_for` (explicit true only after mapping the real topology), and a `budgets` array. Use opaque labels (`budget-1`, `budget-2`) and whole **bytes**. Convert MiB × 1,048,576 to bytes; the Storage allowance uses decimal GB (1 GB = 1,000,000,000 bytes).

Each row requires `label`, `kind` (`host` or `cgroup`), `eligible_web_workers` sharing that exact budget, `incremental_non_storage_peak_bytes`, `additional_safety_margin_bytes`, and `overlap_measured`. Use `baseline_mem_available_bytes` for a host, or `effective_limit_bytes` and `baseline_current_bytes` for a finite cgroup. Include every applicable finite ancestor; use the measurements from the budget being evaluated. Use distinct rows even when the budgets overlap; never add the rows together. Zero overlap is valid only when measured and justified. Report growth **above** the baseline (which already includes resident usage), not total RSS. Do not copy hostnames, raw configs, identifiers, or data into the sample.

The helper exits `0` for `SUFFICIENT_IN_SUBMITTED_SAMPLE`, `1` for a known deficit and `2` for incomplete/invalid evidence without a known deficit. Positive output verifies only the arithmetic and completeness of the submitted memory figures, not their accuracy or the target topology. CPU, timeout, measurements under maximum overlap, busy refusal, rollback, and operator sign-off from the rollout gate are still required.

## Optional offline check of the staging witness

An authorized operator can check a sanitized, equivalent-staging witness without inspecting or changing a host from this checkout:

```bash
python tools/storage_d7_witness.py --expected-candidate FULL_REVIEWED_GIT_SHA < sanitized-d7-witness.json
```

| Witness section | What to provide |
| --- | --- |
| Identity | `candidate_sha`, `measured_utc` (`YYYY-MM-DDTHH:MM:SSZ`), `source: "STAGING_MEASURED"`, `authorized_staging`, `still_applicable`, matching `target_profile_sha256` and `staging_profile_sha256`. |
| `memory` | Complete sample from the memory checker above; use the same `candidate_sha`. Baseline means before the mixed workload starts. Account for all workers by host, all applicable finite cgroups and tighter ancestors. |
| `execution` (effective configuration) | `mode` (`process` or `thread`), `worker_count`, `replica_count`, `slots_per_worker`, `effective_cpu_millicores`, `timeout_ms` from the actual deployment configuration. Record the tightest applicable effective CPU allowance in millicores, considering quotas, ancestors and CPU set restrictions. |
| `execution` (one aligned measurement) | `horizon_years`, `simultaneous_storage_workers`, `concurrent_non_storage_runs`, `slowest_storage_ms`, `oom_events_delta`, `throttled_ms_delta`, `throttling_within_reviewed_budget`, `busy_code`, and `mixed_peaks` mapping each budget label to `{"remaining_bytes": N}`. |
| `checks` | `same_worker_lane_busy`, `refused_run_no_write`, `wind_completed`, `solar_completed`, `same_worker_storage_recovered`, `recoverable_backup_verified`, `rollback_revision_verified`, `all_workers_rollback_config_match`, `storage_history_unchanged`, `new_storage_create_save_run_refused_no_write`, `wind_and_solar_after_rollback`. Use `true` only from direct evidence, `false` for observed failure, `null` for unknown. |

Build the two profile digests independently from the same ordered, sanitized configuration facts: candidate runtime mode, worker and replica allocation by host/shared budget, per-worker slot limit and timeout, normalized effective memory and CPU restrictions, and other relevant deployment limits. Exclude host names, service names, environment dumps, account details and client data. The digest does not collect or verify those facts: the operator must confirm source and equivalence before attesting. Set `still_applicable` only when topology, source revision, configuration and workload are unchanged at decision time; an old timestamp by itself proves nothing.

For `mixed_peaks`, use the minimum host available bytes under the aligned workload and, for each finite cgroup, effective ceiling minus maximum measured current bytes over the same run. Include the maximum admitted non-Storage workload alongside one 25-year Storage run on each eligible worker; record request overlap from actual observations, not the sum of separate peaks or configured concurrency. When a worker has one global slot, concurrent non-Storage count is zero; still prove Wind and Solar complete separately with slots available. For shared budgets, include background and other services. Require the remaining bytes at the mixed peak to cover each measured additional safety margin. Keep raw counters and observations outside Git.

Probe busy behavior against the **same occupied worker**, not a load-balanced request that may land elsewhere. Record `MODEL_EXECUTION_BUSY`, no committed Run or data change from the refused attempt, and a successful subsequent Storage run once that worker's lane is released. Review CPU throttling, timeout and OOM outcomes without inflating timeouts to make a run pass. Exercise this sequence and rollback only on authorized disposable staging, never production.

Exit `0` means the **submitted staging witness** reconciles; `1` means documented failure on the submitted equivalent staging; `2` means unverified, including synthetic or unmatched staging evidence. The checker only reads stdin and does not discover, authenticate, benchmark, modify, or approve any host. Keep operator approval and rollout decision outside this checker. If no authorized equivalent staging and target profile are available, D7 remains open.

## Rollback rehearsal, before rollout

Use the [backup/restore runbook](FINCO49A_BACKUP_RESTORE_RUNBOOK.md) and the [coordinated rollback set, §11.4](../bess53/BESS_V1_OWNER_DECISION_PACKET.md). On a disposable staging copy verify a recoverable backup, the release being rolled back to, and that **all** workers restart with the same reviewed configuration. Check that existing Storage history and its recorded values remain readable; new Storage Create, Save and Run refuse without writing; Solar and Wind still run. Do not delete Storage rows, restore a production DB, or change global worker counts to make a failed gate look green. This runbook changes no release flag and does not attest that any operator has performed the rollout.
