#!/usr/bin/env bash
# restore.sh — FINCO Model SQLite restore (FINCO49A). Run as root on the host. NEVER rehearse on the live database.
#
# Usage:   ./restore.sh <backup_file> [--service finco-web] [--current-db-known-corrupt]
#          disposable rehearsal only: ./restore.sh <backup_file> --db /tmp/x.db --backup-dir /tmp/b --no-service-control --confirm-quiescent
#
# What it does (all fail closed; see finco_db_tool.py):
#   1. validates the backup in an isolated temp dir (format sniff, manifest sha256, real PRAGMA integrity_check);
#      refuses symlinks and ambiguous historical -wal/-shm/-journal sets;
#   2. stops the service via systemctl and CONFIRMS it is stopped and the DB is not in use (no pkill fallback);
#   3. takes a verified pre-restore snapshot (SQLite backup API) and copies the raw current set to <backup-dir>/quarantine/<ts>/;
#   4. removes stale sidecars only now, atomically replaces the database, fixes ownership/mode from the previous file;
#   5. re-verifies the restored file. It does NOT start the service: start it yourself, then check /public-health and your data.
set -euo pipefail
HERE="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
PY="python3"
[[ -x /opt/finco_protocol/.venv/bin/python ]] && PY="/opt/finco_protocol/.venv/bin/python"
[[ -z "${FINCO_BACKUP_DIR:-}" && -n "${BACKUP_DIR:-}" ]] && export FINCO_BACKUP_DIR="$BACKUP_DIR"
exec "$PY" "$HERE/finco_db_tool.py" restore "$@"
