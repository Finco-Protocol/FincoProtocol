# Storage: source envelope and rollout gate

Use this page for the current operator decision. The [release proposal](../bess53/BESS_V1_RELEASE_PROPOSAL.md) is historical; the [decision packet, §§10–11](../bess53/BESS_V1_OWNER_DECISION_PACKET.md) records the approved selection rule, not a measurement of a running host. A source flag, a successful calculation, or a green CI run does not approve production capacity.

## What this checkout enforces

| Source-controlled setting | Value | Authority |
| --- | --- | --- |
| Storage horizon | 25 years maximum | `STORAGE_MAX_HORIZON_YEARS` |
| Simultaneous Storage Runs | 1 per **web worker process** | `STORAGE_MAX_CONCURRENT_RUNS_PER_PROCESS` |
| Reserved Storage headroom | 1.61 GB per eligible web worker | `STORAGE_REQUIRED_HEADROOM_GB_PER_PROCESS` |
| Default web workers | 2 unless explicitly overridden | `FINCO_WEB_WORKERS` in the [launcher](../../deploy/scripts/run_web.sh) |

[Storage constants and lane](../../app/workbook/bess_config.py) · [global model executor](../../app/runtime/model_execution.py).
The local lane is **not** a host-wide semaphore. Count all live web workers in every replica sharing the budget, not the supervisor or executor child processes. If two workers share one budget, the approved Storage allowance alone is **3.22 GB**. This is additional to other peak usage. It is not the total host size or a claimed measurement. A Storage Run also consumes one of that worker’s existing global execution slots.

## Evidence required before rollout

1. **Identify the candidate and budget.** Record revision, service/replica count, observed eligible web workers, execution mode, configured global slots, timeout and CPU quota. Record host available memory and each applicable cgroup's current and maximum bytes (including a finite ancestor ceiling). Keep the tighter usable headroom, not the physical RAM figure. Record units explicitly; do not compare a GB number directly with a MiB reading.
2. **Measure realistic overlap on staging.** Use disposable, synthetic data on an equivalent topology. Record baseline and peaks for web services and the maximum admitted non-Storage workload that can coexist with Storage. Account for other users of a shared host/cgroup and a documented safety margin. Show the remaining memory after those commitments covers **eligible workers × 1.61 GB** in each shared budget. Do not subtract measured baseline twice; do not count a Storage Run as an extra global slot. If staging limits differ from the target, its result is not target-host acceptance.
3. **Record duration and failure behaviour.** Exercise the 25-year case at the intended concurrency. Record peak memory, execution time versus configured timeout, throttling and OOM events. A further request to the *same* occupied Storage lane must refuse as busy without committing a Run; a different worker has its own lane. Verify Wind/Solar can still complete when their admitted slots are available. No production stress test is part of this procedure.
4. **Decide.** An operator records the measurement date, revision, effective limits, sanitized evidence and decision. Unknown worker count, limit, non-Storage peak, or CPU/timeout result means **not verified**. A measured shortfall means **insufficient**. Neither outcome permits rollout or widening the source envelope. Recheck after any worker/replica, cgroup, executor or workload change. Keep hostnames, raw environment dumps and client data out of Git.

## Rollback rehearsal, before rollout

Use the [backup/restore runbook](FINCO49A_BACKUP_RESTORE_RUNBOOK.md) and the [coordinated rollback set, §11.4](../bess53/BESS_V1_OWNER_DECISION_PACKET.md). On a disposable staging copy verify a recoverable backup, the release being rolled back to, and that **all** workers restart with the same reviewed configuration. Check that existing Storage history and its recorded values remain readable; new Storage Create, Save and Run refuse without writing; Solar and Wind still run. Do not delete Storage rows, restore a production DB, or change global worker counts to make a failed gate look green. This runbook changes no release flag and does not attest that any operator has performed the rollout.
