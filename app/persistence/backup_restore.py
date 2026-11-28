"""Phase 24F: SQLite Backup/Restore (FINCO49A: consistent-snapshot semantics)

This module provides:
- create_sqlite_backup(): consistent SQLite online-backup snapshot (no raw file / sidecar copying)
- list_sqlite_backups(): list available backups with metadata
- restore_sqlite_backup(): RETIRED (fails closed) -- an in-process restore cannot guarantee quiescent writers;
  use deploy/scripts/restore.sh (finco_db_tool.py restore)
- validate_sqlite_backup(): header check plus a real PRAGMA integrity_check on the file
- get_sqlite_db_path(): resolve current DB path
- get_backup_dir(): resolve backup directory path

Safety:
- Snapshots use sqlite3.Connection.backup(): transactionally consistent, WAL content included, and no -wal/-shm/-journal
  file is ever copied (copying a live database file and its WAL independently can produce an inconsistent pair).
- Written to a unique private temp file, integrity-checked, then published atomically with mode 0600.
- Production scheduling is NOT done here: the supported entrypoint is deploy/systemd/finco-backup.timer, which runs
  deploy/scripts/finco_db_tool.py. This module is not wired to application startup.
- No sensitive data logged
"""

from __future__ import annotations

import hashlib
import os
import sqlite3
import tempfile
import time
from datetime import datetime, timezone
from pathlib import Path
from typing import NamedTuple

from typing import NamedTuple

# Local imports
from app.persistence.db import DB_PATH

# Backup directory — configurable via FINCO_BACKUP_DIR env var.
# Default = <install root>/data/backups/sqlite: the same default the readiness check uses (app/observability.py) and a
# location the production service sandbox may write (ReadWritePaths=/opt/finco_protocol/data). It previously pointed to
# <install root>/app/data, which is read-only under ProtectSystem=strict and disagreed with the readiness check.
_ROOT_DIR = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
DEFAULT_BACKUP_DIR = os.path.join(_ROOT_DIR, "data", "backups", "sqlite")
BACKUP_DIR = os.getenv("FINCO_BACKUP_DIR", DEFAULT_BACKUP_DIR)


class BackupMetadata(NamedTuple):
    """Metadata for a single backup."""
    backup_path: str
    filename: str
    timestamp: str  # ISO format
    size_bytes: int
    checksum: str  # MD5 hex digest (legacy field, kept for API compatibility)
    source_db_path: str
    sha256: str = ""


class BackupListEntry(NamedTuple):
    """Entry returned by list_sqlite_backups()."""
    backup_path: str
    filename: str
    mtime: float  # seconds since epoch
    size_bytes: int


# ─────────────────────────────────────────────────────────────────────────────
# Path resolution
# ─────────────────────────────────────────────────────────────────────────────


def get_sqlite_db_path() -> str:
    """Return the current SQLite DB path."""
    return os.path.abspath(os.path.expanduser(DB_PATH))


def get_backup_dir() -> str:
    """Return the backup directory path, creating it if needed."""
    path = os.path.abspath(os.path.expanduser(BACKUP_DIR))
    os.makedirs(path, exist_ok=True)
    return path


# ─────────────────────────────────────────────────────────────────────────────
# Backup creation
# ─────────────────────────────────────────────────────────────────────────────


def _md5_hexdigest(file_path: str) -> str:
    """Return MD5 hex digest of a file."""
    h = hashlib.md5()
    with open(file_path, "rb") as f:
        for chunk in iter(lambda: f.read(8192), b""):
            h.update(chunk)
    return h.hexdigest()


def _sha256_hexdigest(file_path: str) -> str:
    h = hashlib.sha256()
    with open(file_path, "rb") as f:
        for chunk in iter(lambda: f.read(1 << 20), b""):
            h.update(chunk)
    return h.hexdigest()


def create_sqlite_backup() -> BackupMetadata:
    """Create a timestamped, consistent backup of the current SQLite DB (SQLite online-backup API).

    The snapshot is written to a unique private temp file in the backup directory, integrity-checked and published
    atomically (mode 0600).  No sidecar is copied.  Fails closed: on any error nothing is published.

    Raises:
        FileNotFoundError: if current DB does not exist.
        RuntimeError: if the snapshot cannot be taken or does not verify.
    """
    db_path = get_sqlite_db_path()
    if not os.path.exists(db_path):
        raise FileNotFoundError(f"SQLite DB not found at {db_path}")

    backup_dir = get_backup_dir()
    ts = datetime.now(timezone.utc).strftime("%Y%m%d_%H%M%S_%f")
    backup_filename = f"finco_runs_{ts}.db"
    backup_path = os.path.join(backup_dir, backup_filename)

    fd, tmp_path = tempfile.mkstemp(prefix=".tmp-snap-", suffix=".db", dir=backup_dir)
    os.close(fd)
    src = dst = None
    try:
        src = sqlite3.connect("file:" + _quote(db_path) + "?mode=rw", uri=True, timeout=30.0)
        dst = sqlite3.connect(tmp_path)
        busy = {"since": None}

        def _progress(status, remaining, total):          # Connection.backup() otherwise retries a locked source forever
            if status in (sqlite3.SQLITE_BUSY, sqlite3.SQLITE_LOCKED):
                busy["since"] = busy["since"] or time.monotonic()
                if time.monotonic() - busy["since"] > 30.0:
                    raise sqlite3.OperationalError("source database stayed busy")
            else:
                busy["since"] = None

        src.backup(dst, sleep=0.1, progress=_progress)
        dst.execute("PRAGMA journal_mode=DELETE")
        dst.commit()
        dst.close(); dst = None
        src.close(); src = None
        ok, why = validate_sqlite_backup(tmp_path)
        if not ok:
            raise RuntimeError(f"Snapshot failed verification: {why}")
        os.chmod(tmp_path, 0o600)
        os.replace(tmp_path, backup_path)
        tmp_path = ""
    except sqlite3.Error as exc:
        raise RuntimeError(f"Snapshot failed: {type(exc).__name__}") from exc
    finally:
        for c in (dst, src):
            if c is not None:
                try:
                    c.close()
                except sqlite3.Error:
                    pass
        if tmp_path and os.path.exists(tmp_path):
            os.unlink(tmp_path)

    return BackupMetadata(
        backup_path=backup_path,
        filename=backup_filename,
        timestamp=datetime.now(timezone.utc).isoformat(),
        size_bytes=os.path.getsize(backup_path),
        checksum=_md5_hexdigest(backup_path),
        source_db_path=db_path,
        sha256=_sha256_hexdigest(backup_path),
    )


def _quote(path: str) -> str:
    from urllib.parse import quote
    return quote(os.path.abspath(path))


# ─────────────────────────────────────────────────────────────────────────────
# Backup listing
# ─────────────────────────────────────────────────────────────────────────────


def list_sqlite_backups() -> list[BackupListEntry]:
    """List all available backups in the backup directory.

    Returns list of BackupListEntry sorted newest-first by mtime.
    """
    backup_dir = get_backup_dir()
    if not os.path.isdir(backup_dir):
        return []

    entries = []
    for fname in os.listdir(backup_dir):
        fpath = os.path.join(backup_dir, fname)
        if not os.path.isfile(fpath):
            continue
        if not fname.startswith("finco_runs_") or not fname.endswith(".db"):
            continue
        st = os.stat(fpath)
        entries.append(BackupListEntry(
            backup_path=fpath,
            filename=fname,
            mtime=st.st_mtime,
            size_bytes=st.st_size,
        ))

    entries.sort(key=lambda e: e.mtime, reverse=True)
    return entries


# ─────────────────────────────────────────────────────────────────────────────
# Validation
# ─────────────────────────────────────────────────────────────────────────────


def validate_sqlite_backup(backup_path: str) -> tuple[bool, str]:
    """Validate a backup: SQLite header AND a real PRAGMA integrity_check (opened immutable, no sidecar can appear).

    Returns (is_valid, message).
    """
    if not os.path.isfile(backup_path):
        return False, f"Backup file not found: {backup_path}"

    size = os.path.getsize(backup_path)
    if size == 0:
        return False, "Backup file is empty"

    with open(backup_path, "rb") as f:
        header = f.read(16)
    if not header.startswith(b"SQLite format 3\x00"):
        return False, "File does not have a valid SQLite header"

    try:
        conn = sqlite3.connect("file:" + _quote(backup_path) + "?mode=ro&immutable=1", uri=True, timeout=5.0)
        try:
            if conn.execute("PRAGMA integrity_check").fetchall() != [("ok",)]:
                return False, "SQLite integrity_check reported problems"
            if conn.execute("SELECT count(*) FROM sqlite_master").fetchone()[0] < 1:
                return False, "Database has no schema"
        finally:
            conn.close()
    except sqlite3.Error as exc:
        return False, f"File is not a readable SQLite database ({type(exc).__name__})"
    return True, "Valid SQLite database"


# ─────────────────────────────────────────────────────────────────────────────
# Restore
# ─────────────────────────────────────────────────────────────────────────────


def restore_sqlite_backup(backup_filename: str) -> tuple[bool, str]:
    """RETIRED (FINCO49A): always fails closed.

    The previous implementation copied the backup (and its sidecars) over a database that the running application still
    held open and never cleared stale -wal/-shm files.  A safe restore needs confirmed quiescent writers, which an
    in-process call cannot provide.  Call-site evidence: no application code called this function (only tests).
    Use ``deploy/scripts/restore.sh`` (``finco_db_tool.py restore``) on the host.
    """
    return False, "In-process restore is retired; use deploy/scripts/restore.sh with the service stopped"


# ═════════════════════════════════════════════════════════════════════════════
# Phase 24F.1: Auto-Backup Scheduling
# ═════════════════════════════════════════════════════════════════════════════

"""Phase 24F.1: Auto-Backup Scheduling

Automatic SQLite backup scheduling on top of the Phase 24F module.

Functions:
- get_auto_backup_config(): return auto-backup configuration
- should_create_auto_backup(): check if an auto-backup is due
- create_auto_backup_if_due(): create an auto-backup if due
- prune_auto_backups(): remove oldest auto backups beyond max count

Design decisions:
- Auto backups named with auto_ prefix: auto_finco_runs_{ts}.db
  This separates them from manual backups so pruning only touches auto backups.
- Pre-restore safety backups (pre_restore_safety_*) are never pruned by auto-prune.
- Configuration via environment variables with safe defaults.
- Helper-only: does not auto-wire to app startup; call create_auto_backup_if_due() from app startup if desired.
"""

from typing import NamedTuple

# Auto-backup configuration env vars and defaults
_AUTO_BACKUP_ENABLED = os.getenv("FINCO_AUTO_BACKUP_ENABLED", "true").lower() in ("true", "1", "yes")
_AUTO_BACKUP_INTERVAL_HOURS = int(os.getenv("FINCO_AUTO_BACKUP_INTERVAL_HOURS", "24"))
_AUTO_BACKUP_MAX_FILES = int(os.getenv("FINCO_AUTO_BACKUP_MAX_FILES", "10"))

# Auto-backup filename prefix — distinguishes auto from manual backups
_AUTO_BACKUP_PREFIX = "auto_finco_runs_"


class AutoBackupConfig(NamedTuple):
    """Auto-backup configuration."""
    enabled: bool
    interval_hours: int
    max_files: int


def get_auto_backup_config() -> AutoBackupConfig:
    """Return current auto-backup configuration."""
    return AutoBackupConfig(
        enabled=_AUTO_BACKUP_ENABLED,
        interval_hours=_AUTO_BACKUP_INTERVAL_HOURS,
        max_files=_AUTO_BACKUP_MAX_FILES,
    )


def _list_auto_backups() -> list["BackupListEntry"]:
    """List auto-backup files (newest-first)."""
    backup_dir = get_backup_dir()
    if not os.path.isdir(backup_dir):
        return []
    entries = []
    for fname in os.listdir(backup_dir):
        if not fname.startswith(_AUTO_BACKUP_PREFIX) or not fname.endswith(".db"):
            continue
        fpath = os.path.join(backup_dir, fname)
        if not os.path.isfile(fpath):
            continue
        st = os.stat(fpath)
        entries.append(BackupListEntry(
            backup_path=fpath,
            filename=fname,
            mtime=st.st_mtime,
            size_bytes=st.st_size,
        ))
    entries.sort(key=lambda e: e.mtime, reverse=True)
    return entries


def should_create_auto_backup(*, now: "datetime | None" = None) -> bool:
    """Return True if an auto-backup should be created now.

    A backup is due if:
    - Auto-backup is enabled
    - DB file exists
    - No prior auto-backup exists  OR  latest auto-backup is older than interval

    Args:
        now: timezone-aware datetime (UTC). Defaults to utcnow().
    """
    if not _AUTO_BACKUP_ENABLED:
        return False

    db_path = get_sqlite_db_path()
    if not os.path.exists(db_path):
        return False

    auto_backups = _list_auto_backups()
    if not auto_backups:
        return True  # No prior auto-backup — first one is due

    # Check age of the most recent auto backup
    if now is None:
        now_aware = datetime.now(timezone.utc)
    else:
        now_aware = now

    latest = auto_backups[0]
    from datetime import timedelta
    age = timedelta(seconds=(now_aware.timestamp() - latest.mtime))
    return age.total_seconds() >= (_AUTO_BACKUP_INTERVAL_HOURS * 3600)


def create_auto_backup_if_due(*, now: "datetime | None" = None) -> "BackupMetadata | None":
    """Create an auto-backup if one is due, then prune old auto backups.

    Reuses create_sqlite_backup() but with auto_ prefix naming.
    Prunes old auto backups after creation.

    Returns BackupMetadata if a backup was created, or None if not due / skipped.
    Raises exceptions from create_sqlite_backup on actual failure.
    """
    if not should_create_auto_backup(now=now):
        return None

    # Create a backup using the standard function, then rename to auto_ prefix
    import app.persistence.backup_restore as br_module

    # Monkey-patch the filename generation for this call
    original_create = br_module.create_sqlite_backup

    def _auto_backup_create():
        # Call original but capture the path, then rename
        meta = original_create()
        auto_name = meta.filename.replace("finco_runs_", _AUTO_BACKUP_PREFIX, 1)
        auto_path = os.path.join(os.path.dirname(meta.backup_path), auto_name)
        os.rename(meta.backup_path, auto_path)
        # Also rename sidecars if present
        for sidecar in ("-wal", "-shm", "-journal"):
            old_sidecar = meta.backup_path + sidecar
            new_sidecar = auto_path + sidecar
            if os.path.exists(old_sidecar):
                os.rename(old_sidecar, new_sidecar)
        import hashlib
        h = hashlib.md5()
        with open(auto_path, "rb") as f:
            for chunk in iter(lambda: f.read(8192), b""):
                h.update(chunk)
        return br_module.BackupMetadata(
            backup_path=auto_path,
            filename=auto_name,
            timestamp=meta.timestamp,
            size_bytes=os.path.getsize(auto_path),
            checksum=h.hexdigest(),
            source_db_path=meta.source_db_path,
        )

    try:
        meta = _auto_backup_create()
    except FileNotFoundError:
        return None  # DB didn't exist when we tried

    # Prune old auto backups
    prune_auto_backups()

    return meta


def prune_auto_backups(max_backups: "int | None" = None) -> int:
    """Remove oldest auto backups beyond max_files.

    Only removes files with the auto_ prefix.
    Never removes manual backups (finco_runs_*) or pre_restore_safety_* files.

    Args:
        max_backups: Maximum auto backups to retain. Defaults to FINCO_AUTO_BACKUP_MAX_FILES.

    Returns:
        Number of auto backups deleted.
    """
    if max_backups is None:
        max_backups = _AUTO_BACKUP_MAX_FILES

    if max_backups <= 0:
        return 0

    auto_backups = _list_auto_backups()
    if len(auto_backups) <= max_backups:
        return 0

    # Retention only after a verified replacement exists: the newest auto backup must itself validate.
    if not validate_sqlite_backup(auto_backups[0].backup_path)[0]:
        return 0

    to_delete = auto_backups[max_backups:]
    deleted = 0
    for entry in to_delete:
        try:
            os.remove(entry.backup_path)
            deleted += 1
        except OSError:
            pass
        # Also remove sidecars
        for sidecar in ("-wal", "-shm", "-journal"):
            sidecar_path = entry.backup_path + sidecar
            try:
                os.remove(sidecar_path)
            except OSError:
                pass

    return deleted
