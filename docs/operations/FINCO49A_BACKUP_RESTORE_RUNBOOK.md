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

The tool: validates the backup in an isolated temp dir (format, manifest checksum, integrity); refuses symlinks and ambiguous historical
`-wal`/`-shm`/`-journal` sets next to a backup; takes the same lock as the backup job (never runs concurrently with the timer); stops
`finco-web` and **confirms** it is stopped (no `pkill` fallback); scans `/proc` for any other process holding the database files and
**fails closed** if the scan cannot be completed (run as root; `--allow-partial-process-scan` exists for disposable rehearsals only); then
copies the raw current set to `quarantine/` (fsynced), takes a verified pre-restore snapshot, removes stale sidecars only then, replaces the
database atomically keeping owner and mode, and re-verifies. It does **not** start the service. Afterwards:

```bash
sudo systemctl start finco-web && curl -fsS http://127.0.0.1:8000/public-health
```

If you restore on a fresh host with no backup directory yet, the tool creates it owned like the database directory so `finco-backup.service` keeps working.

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
