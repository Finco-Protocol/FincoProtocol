#!/usr/bin/env bash
# backup.sh — FINCO Model consistent SQLite backup (FINCO49A).
#
# Thin wrapper around deploy/scripts/finco_db_tool.py: SQLite online-backup API snapshot, integrity check on the
# uncompressed snapshot, xz round-trip check, atomic publish + manifest (sha256/size/UTC time), retention only after a
# verified replacement. No raw cp fallback, no -wal/-shm copy, no shell evaluation of .env.
#
# Usage:   ./backup.sh [--db P] [--backup-dir D] [--retention-days N] [--min-keep N]
# Config:  FINCO_DB_PATH (mandatory), FINCO_BACKUP_DIR (default <install>/data/backups/sqlite),
#          FINCO_BACKUP_RETENTION_DAYS (30), FINCO_BACKUP_MIN_KEEP (3). Legacy BACKUP_DIR / RETENTION_DAYS are still honoured.
# Normally run by finco-backup.timer (see deploy/systemd/finco-backup.*).
set -euo pipefail
HERE="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
PY="python3"
[[ -x /opt/finco_protocol/.venv/bin/python ]] && PY="/opt/finco_protocol/.venv/bin/python"
[[ -z "${FINCO_BACKUP_DIR:-}" && -n "${BACKUP_DIR:-}" ]] && export FINCO_BACKUP_DIR="$BACKUP_DIR"
[[ -z "${FINCO_BACKUP_RETENTION_DAYS:-}" && -n "${RETENTION_DAYS:-}" ]] && export FINCO_BACKUP_RETENTION_DAYS="$RETENTION_DAYS"
exec "$PY" "$HERE/finco_db_tool.py" backup "$@"
