# FINCO backup and restore runbook (FINCO49A)

Scope: the production SQLite database. One tool does all the work: `deploy/scripts/finco_db_tool.py` (stdlib only; `backup.sh` and
`restore.sh` are thin wrappers). It never copies a live database file or its `-wal`/`-shm`/`-journal` sidecars; every backup is a
SQLite online-backup snapshot (WAL content included), integrity-checked, published atomically with mode 0600, with a SHA-256 manifest.
The application does **not** schedule backups itself: the timer below is the supported schedule.

## 0. Identify the real database first (do not trust a documented path)

```bash
PID=$(systemctl show -p MainPID --value finco-web)
systemctl show finco-web -p User -p WorkingDirectory -p FragmentPath      # no environment values are printed
sudo tr '\0' '\n' < /proc/$PID/environ | grep -E '^FINCO_(DB_PATH|BACKUP_DIR)='   # only these two names
sudo ls -l /proc/$PID/fd | grep -E '\.db'                                  # the database the process really has open
```

## 1. Immediate protection without deploying anything (operator, as the service user)

The tool is a single stdlib-only file; run it from any location. Replace `<DB>` with the path confirmed in step 0.

```bash
sudo -u finco python3 /path/to/finco_db_tool.py backup --db <DB> --backup-dir /opt/finco_protocol/data/backups/sqlite
sudo -u finco python3 /path/to/finco_db_tool.py status --db <DB> --backup-dir /opt/finco_protocol/data/backups/sqlite
```

`status` prints the newest backup, its age and a full verification (decompress to an isolated temp file + `PRAGMA integrity_check`).
Success is a listed, verified file — **not** `/readyz` going `ok` (that only proves the directory exists).
Copy the `.db.xz` and its `.manifest.json` off-host to a destination you control and keep the SHA-256 from the manifest.

## 2. Install the daily timer

```bash
sudo install -m 0644 deploy/systemd/finco-backup.service deploy/systemd/finco-backup.timer /etc/systemd/system/
sudo systemctl daemon-reload && sudo systemctl enable --now finco-backup.timer
systemctl list-timers finco-backup.timer
sudo systemctl start finco-backup.service && journalctl -u finco-backup.service -n 20 --no-pager   # one manual run
```

Retention (operator-configurable in `.env`): `FINCO_BACKUP_RETENTION_DAYS` (default 30), `FINCO_BACKUP_MIN_KEEP` (default 3).
Pruning happens only after the new backup is verified, only touches `finco_runs_*.db.xz` + manifest, and never removes the newest
`MIN_KEEP`. If you set `FINCO_BACKUP_DIR` elsewhere, add it to `ReadWritePaths=` of the backup unit (`systemctl edit finco-backup.service`).

## 3. Restore (never rehearse on the live database)

Rehearse on a disposable copy first:

```bash
python3 deploy/scripts/finco_db_tool.py restore <backup.db.xz> --db /tmp/rehearsal/live.db --backup-dir /tmp/rehearsal/b --no-service-control --confirm-quiescent
```

Real restore, as root:

```bash
sudo bash deploy/scripts/restore.sh /opt/finco_protocol/data/backups/sqlite/<finco_runs_…db.xz>
# add --current-db-known-corrupt ONLY if the current database cannot be opened (then no pre-restore snapshot is possible;
# the raw current files are still preserved under <backup-dir>/quarantine/<ts>/)
```

The tool, in order: validates the backup in a **root-private staging directory** (mode 0700, system temp; use `--staging-dir` if `/tmp` is too small) — format, manifest checksum, real integrity check; refuses symlinks and ambiguous historical `-wal`/`-shm`/`-journal` sets beside the backup; stops `finco-web` and **confirms** it is stopped (no `pkill` fallback); scans `/proc` for any other process holding the database files and **fails closed** if the scan cannot be completed (run as root; `--allow-partial-process-scan` is for disposable rehearsals only). Only then does it **drop to the database owner** (fork + `setresuid`/`setresgid`, irreversible) for every operation inside the database and backup directories: it takes the same lock as the backup job (never concurrent with the timer), refuses a database/sidecar that is a symlink, copies the raw current set to `quarantine/` (`O_NOFOLLOW`, fsynced), takes a verified pre-restore snapshot, removes stale sidecars only then, replaces the database atomically (mode kept) and re-verifies. Because the service user can write those directories, root never opens, chowns or chmods anything there. The tool does **not** start the service; if it fails after the stop, the service is left **stopped** and the error says so. Afterwards:

```bash
sudo systemctl start finco-web && curl -fsS http://127.0.0.1:8000/public-health
```

On a fresh host the backup directory is created by the database owner (its parent must be writable by that user, e.g. `install -d -o finco -g finco /opt/finco_protocol/data`). A root-run `backup` also drops to the database owner, so `sudo backup.sh` is safe and leaves nothing root-owned.

### Restore failure states (what each failure leaves behind)

The replacement is **not** a two-file atomic operation. It is staged first, then a short rename sequence with a defined recovery. `restore` returns 0 only after the restored file has been re-verified (SHA-256 + `PRAGMA integrity_check`); anything else is a failure and says whether the service was left stopped.

| Failure happens… | Live database state | What to do |
|---|---|---|
| before the replacement is staged (validation, stop, lock, quarantine copy, pre-restore snapshot) | untouched (sidecars untouched) | fix the cause, retry; start the service if the message says it was stopped |
| while writing/fsyncing/verifying the staged replacement (`ENOSPC`, `EIO`, digest or integrity mismatch) | untouched — sidecars have not been moved yet | free space / fix I/O, retry |
| while moving sidecars aside or renaming the verified file into place | **rolled back** to the exact previous set (renames undone) | retry; the verified pre-restore snapshot and the raw quarantine copy also hold the previous state |
| rollback itself fails | database is the old file; the named sidecars are left as `<name>.restore-aside-<ts>` | **do not start the service**; rename them back, or restore the pre-restore snapshot named in the log lines |
| after the rename: the directory fsync fails, or the process is interrupted (e.g. Ctrl-C) | database is the **new** file; old sidecars kept as `.restore-aside-*` — they are **never** renamed back (that would pair an old WAL with the new file) | reported as FAILURE, never success; verify the database before starting, or restore the pre-restore snapshot |
| after the rename: the post-restore verification (SHA-256 / integrity) fails | database is the new file but unproven; the asides were already removed | reported as FAILURE; **do not start the service**; the verified pre-restore snapshot and the raw quarantine copy hold the previous state |
| the owner child is killed / crashes | unknown until checked | the parent reports `restore_failed_after_stop`; compare against the pre-restore snapshot named in the log lines |
| the service stop could not be proven | **service state UNKNOWN** | run `systemctl status`; nothing was written |

Housekeeping: `.restore-aside-*` files left by a failed restore, and legacy archives without a manifest, are never deleted automatically; remove them by hand once you have verified the database. A `Ctrl-C` that reaches only the parent while the forked owner child is still working can end the parent first — wait for the child's log lines before starting the service.

A backup counts as **complete** only when both the archive and its manifest exist (the manifest is published first, the archive second). `status`, retention and the end of every scheduled backup use complete, verified backups only; an archive without a manifest is never counted as a successful backup (it can still be restored through the legacy path after full isolated validation).

Legacy backups (`.db.xz`, `.db.gz`, raw `.db` from the old scripts) are accepted after the same isolated validation.

**Legacy sets with a `-wal` copy are refused on purpose.** The old `backup.sh` could fall back to a raw `cp` of the live file and saved a `*.db-wal.xz`
beside it; for such a set the main file alone may be *incomplete*. Do not discard the sidecar. Replay the pair in isolation, then restore from the result:

```bash
mkdir /tmp/replay && cd /tmp/replay
xz -dc /path/to/<set>.db.xz     > x.db            # full paths to the legacy files; never decompress inside the backup directory
xz -dc /path/to/<set>.db-wal.xz > x.db-wal
python3 - <<'PY'
import sqlite3
c = sqlite3.connect("x.db")                         # replays x.db-wal into the COPY only (python3 stdlib; no sqlite3 CLI needed)
c.execute("PRAGMA wal_checkpoint(TRUNCATE)"); print(c.execute("PRAGMA integrity_check").fetchone())
PY
python3 /path/to/finco_db_tool.py restore ./x.db --db <DB> --backup-dir <DIR>   # as root, with the usual confirmations
```
