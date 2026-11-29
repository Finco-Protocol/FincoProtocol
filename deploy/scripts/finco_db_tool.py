#!/usr/bin/env python3
"""FINCO SQLite backup / verify / restore tool (FINCO49A) -- stdlib only, no application imports.

Why this exists: a live SQLite database in WAL mode must never be copied as raw files.  Every backup is taken with the
SQLite online-backup API (a transactionally consistent snapshot that already contains the WAL content); no ``-wal`` /
``-shm`` / ``-journal`` file is ever copied, and no ``cp`` fallback exists.  Every restore is validated in isolation
first, requires confirmed quiescent writers, preserves a verified pre-restore snapshot, quarantines stale sidecars and
replaces the database atomically.  Nothing here prints environment values, SQL data or secrets.

Subcommands
  backup   [--db P] [--backup-dir D] [--retention-days N] [--min-keep N] [--busy-timeout S] [--env-file F]
  verify   <backup-file>
  status   [--backup-dir D]           newest backup, its age and a full verification (operator evidence)
  restore  <backup-file> [--db P] [--backup-dir D] [--service NAME] [--systemctl CMD]
           [--no-service-control --confirm-quiescent] [--current-db-known-corrupt]
           Never starts the service; never uses pkill.  Run as root on the host (needs systemctl and chown).

Configuration (first match wins): command line, process environment (systemd EnvironmentFile), then the whitelisted keys
of ``--env-file`` (default /opt/finco_protocol/.env), parsed as plain KEY=VALUE text -- never evaluated by a shell.
FINCO_DB_PATH is mandatory (the tool refuses to guess a database).  FINCO_BACKUP_DIR defaults to
``<install-root>/data/backups/sqlite`` (the same default the application readiness check uses and a path the service
sandbox may write).  Retention: FINCO_BACKUP_RETENTION_DAYS (default 30), FINCO_BACKUP_MIN_KEEP (default 3).

Exit codes: 0 success, 1 failure (fail closed, nothing published), 2 usage, 75 another backup is running.
"""
from __future__ import annotations

import argparse
import errno
import fcntl
import gzip
import hashlib
import json
import lzma
import os
import re
import shutil
import sqlite3
import stat
import subprocess
import sys
import tempfile
import time
import urllib.parse
import zlib
from datetime import datetime, timezone
from pathlib import Path

ENV_KEYS = ("FINCO_DB_PATH", "FINCO_BACKUP_DIR", "FINCO_BACKUP_RETENTION_DAYS", "FINCO_BACKUP_MIN_KEEP")
DEFAULT_ENV_FILE = "/opt/finco_protocol/.env"
def _install_root() -> Path:
    """<install>/deploy/scripts/finco_db_tool.py -> <install>.  A copy elsewhere (e.g. /tmp) falls back to the production root."""
    parents = Path(__file__).resolve().parents
    if len(parents) > 2 and parents[0].name == "scripts" and parents[1].name == "deploy":
        return parents[2]
    return Path("/opt/finco_protocol")


INSTALL_ROOT = _install_root()
SQLITE_MAGIC = b"SQLite format 3\x00"
XZ_MAGIC = b"\xfd7zXZ\x00"
GZ_MAGIC = b"\x1f\x8b"
BACKUP_NAME = re.compile(r"^finco_runs_(\d{8})_(\d{6})(?:_(\d{6}))?\.db\.xz$")
SIDECAR_SUFFIXES = ("-wal", "-shm", "-journal")
MAX_DECOMPRESSED_BYTES = 64 * 1024 ** 3
EX_TEMPFAIL = 75


class ToolError(Exception):
    """A fail-closed refusal.  The message never contains environment values or database content."""


def log(event: str, **fields) -> None:
    safe = {k: (v if isinstance(v, (int, float, bool)) or v is None else str(v)[:600]) for k, v in fields.items()}
    print(json.dumps({"event": event, "ts": datetime.now(timezone.utc).isoformat(timespec="seconds"), **safe}), file=sys.stderr)


# ── configuration ───────────────────────────────────────────────────────────────────────────────────────────────────
def parse_env_file(path: str, keys=ENV_KEYS) -> dict[str, str]:
    """Plain KEY=VALUE parser for whitelisted keys only.  No expansion, no command substitution, no shell."""
    out: dict[str, str] = {}
    try:
        fd = os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK | os.O_CLOEXEC)
    except OSError as exc:
        if exc.errno == errno.ELOOP:
            raise ToolError("the env file is a symlink; refusing to follow it (pass --db and --backup-dir explicitly)") from exc
        return out
    with os.fdopen(fd, "rb") as fh:
        st = os.fstat(fd)
        if not stat.S_ISREG(st.st_mode):
            return out
        if os.geteuid() == 0 and (st.st_uid != 0 or st.st_mode & (stat.S_IWGRP | stat.S_IWOTH)):
            # root would otherwise take the database/backup paths from a file the service user can rewrite
            raise ToolError("the env file is not root-owned or is writable by group/others; refusing to take configuration from it "
                            "as root - pass --db and --backup-dir explicitly or fix its ownership (root:<group> 0640)")
        try:
            text = fh.read(1 << 20).decode("utf-8")
        except UnicodeDecodeError:
            return out
    for raw in text.splitlines():
        line = raw.strip()
        if not line or line.startswith("#"):
            continue
        if line.startswith("export "):
            line = line[7:].lstrip()
        key, sep, value = line.partition("=")
        key = key.strip()
        if not sep or key not in keys:
            continue
        value = value.strip()
        if len(value) >= 2 and value[0] == value[-1] and value[0] in "'\"":
            value = value[1:-1]
        elif " #" in value:                                   # unquoted trailing comment
            value = value.split(" #", 1)[0].rstrip()
        out[key] = value
    return out


def resolve_config(args) -> dict:
    explicit = bool(getattr(args, "db", None)) and bool(getattr(args, "backup_dir", None))
    env_file = {} if explicit else parse_env_file(getattr(args, "env_file", None) or DEFAULT_ENV_FILE)

    def pick(cli, key):
        if cli:
            return cli
        return os.environ.get(key) or env_file.get(key) or None

    db = pick(getattr(args, "db", None), "FINCO_DB_PATH")
    if not db:
        raise ToolError("FINCO_DB_PATH is not configured; refusing to guess a database")
    backup_dir = pick(getattr(args, "backup_dir", None), "FINCO_BACKUP_DIR") or str(INSTALL_ROOT / "data" / "backups" / "sqlite")
    ret = pick(getattr(args, "retention_days", None) and str(args.retention_days), "FINCO_BACKUP_RETENTION_DAYS") or "30"
    keep = pick(getattr(args, "min_keep", None) and str(args.min_keep), "FINCO_BACKUP_MIN_KEEP") or "3"
    try:
        retention_days, min_keep = int(ret), int(keep)
    except ValueError as exc:
        raise ToolError("retention settings must be integers") from exc
    if retention_days < 1 or min_keep < 1:
        raise ToolError("retention days and min-keep must be >= 1")
    return {"db": os.path.abspath(os.path.expanduser(db)), "backup_dir": os.path.abspath(os.path.expanduser(backup_dir)),
            "retention_days": retention_days, "min_keep": min_keep}


# ── sqlite helpers ──────────────────────────────────────────────────────────────────────────────────────────────────
def _uri(path: str, query: str) -> str:
    return "file:" + urllib.parse.quote(os.path.abspath(path)) + "?" + query


def sha256_file(path: str) -> str:
    h = hashlib.sha256()
    with open(path, "rb") as f:
        for chunk in iter(lambda: f.read(1 << 20), b""):
            h.update(chunk)
    return h.hexdigest()


def integrity_ok(path: str) -> tuple[bool, str]:
    """Real SQLite integrity check on a closed file, opened immutable so no sidecar can be created or replayed."""
    try:
        with open(path, "rb") as f:
            if f.read(16) != SQLITE_MAGIC:
                return False, "not an SQLite database file"
        conn = sqlite3.connect(_uri(path, "mode=ro&immutable=1"), uri=True, timeout=5)
        try:
            rows = conn.execute("PRAGMA integrity_check").fetchall()
            if rows != [("ok",)]:
                return False, "integrity_check reported problems"
            if conn.execute("SELECT count(*) FROM sqlite_master").fetchone()[0] < 1:
                return False, "database has no schema"
        finally:
            conn.close()
        return True, "ok"
    except sqlite3.Error as exc:
        return False, f"sqlite error: {type(exc).__name__}"


def _busy_deadline(limit: float):
    """CPython's Connection.backup() retries a BUSY/LOCKED source forever; abort once it stays busy longer than `limit`."""
    state = {"since": None}

    def progress(status, remaining, total):
        if status in (sqlite3.SQLITE_BUSY, sqlite3.SQLITE_LOCKED):
            state["since"] = state["since"] or time.monotonic()
            if time.monotonic() - state["since"] > limit:
                raise sqlite3.OperationalError("source database stayed busy beyond the busy timeout")
        else:
            state["since"] = None
    return progress


def online_snapshot(src_db: str, dest_path: str, busy_timeout: float = 30.0, attempts: int = 3) -> None:
    """Consistent snapshot through the SQLite backup API.  Never opens a missing source (mode=rw)."""
    last: Exception | None = None
    for attempt in range(1, attempts + 1):
        src = dst = None
        try:
            src = sqlite3.connect(_uri(src_db, "mode=rw"), uri=True, timeout=busy_timeout)
            src.execute(f"PRAGMA busy_timeout={int(busy_timeout * 1000)}")
            if os.path.exists(dest_path):
                os.unlink(dest_path)
            dst = sqlite3.connect(dest_path)
            src.backup(dst, sleep=0.1, progress=_busy_deadline(busy_timeout))
            dst.execute("PRAGMA journal_mode=DELETE")          # self-contained file: no sidecar expectation after restore
            dst.commit()
            return
        except sqlite3.Error as exc:
            last = exc
            log("snapshot_attempt_failed", attempt=attempt, error=type(exc).__name__)
            if attempt < attempts:
                time.sleep(min(1.0 * attempt, 5.0))
        finally:
            for c in (dst, src):
                if c is not None:
                    try:
                        c.close()
                    except sqlite3.Error:
                        pass
    raise ToolError(f"snapshot failed after {attempts} attempts: {type(last).__name__ if last else 'unknown'}")


def fsync_path(path: str) -> None:
    fd = os.open(path, os.O_RDONLY)
    try:
        os.fsync(fd)
    finally:
        os.close(fd)


def fsync_dir(path: str) -> None:
    fd = os.open(path, os.O_RDONLY | getattr(os, "O_DIRECTORY", 0))
    try:
        os.fsync(fd)
    finally:
        os.close(fd)


def ensure_private_dir(path: str) -> None:
    """Private (0700) directory (only ever called as the database owner, never as root)."""
    created = not os.path.isdir(path)
    os.makedirs(path, mode=0o700, exist_ok=True)
    st = os.stat(path)
    if (created or st.st_uid == os.geteuid()) and stat.S_IMODE(st.st_mode) & 0o077:
        os.chmod(path, 0o700)


def open_backup_lock(bdir: str) -> int:
    """Create (if needed) and flock the shared backup/restore lock: O_NOFOLLOW, regular file only."""
    path = os.path.join(bdir, ".backup.lock")
    fd = -1
    try:
        fd = os.open(path, os.O_CREAT | os.O_RDWR | os.O_NOFOLLOW | os.O_CLOEXEC, 0o600)
        if not stat.S_ISREG(os.fstat(fd).st_mode):
            raise ToolError("backup lock is not a regular file; refusing")
        fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
    except BlockingIOError:
        os.close(fd)
        raise BusyError("another backup or restore is running")
    except ToolError:
        if fd >= 0:
            os.close(fd)
        raise
    except OSError as exc:
        if fd >= 0:
            os.close(fd)
        raise ToolError("cannot open the backup lock file safely (ownership problem or symlink in the backup directory)") from exc
    return fd


class BusyError(ToolError):
    pass


def _owner_of(db: str, ddir: str) -> tuple[int, int]:
    """uid/gid that must own every file operation inside the (service-writable) database and backup directories."""
    try:
        st = os.lstat(db)
        if not stat.S_ISREG(st.st_mode):
            raise ToolError("the database is a symlink or not a regular file; refusing")
    except FileNotFoundError:
        st = os.stat(ddir)
        if st.st_uid == 0 and os.geteuid() == 0:
            raise ToolError("the database does not exist and its directory is owned by root; refusing (nothing to take ownership from)")
    return st.st_uid, st.st_gid


def _nearest_existing(path: str) -> str:
    p = os.path.abspath(path)
    while not os.path.lexists(p) and p != os.path.dirname(p):
        p = os.path.dirname(p)
    return p


def _require_root_safe_dirs(dirs) -> None:
    """If the database is owned by root there is no one to drop to, so root would work inside these directories itself:
    that is only acceptable when neither they nor ANY parent can be influenced by an unprivileged user."""
    for d in dirs:
        p = _nearest_existing(d)
        while True:
            st = os.lstat(p)
            if stat.S_ISLNK(st.st_mode) or st.st_uid != 0 or st.st_mode & (stat.S_IWGRP | stat.S_IWOTH):
                raise ToolError("the database is owned by root but its directory, the backup directory or one of their parents is writable "
                                "by (or owned by) another user; refusing to run privileged file operations there - give the database to the service user")
            parent = os.path.dirname(p)
            if parent == p:
                break
            p = parent


def _run_as_owner(fn, uid: int, gid: int, dirs=()) -> int:
    """Run `fn` with the privileges of the database owner.  Root keeps only what truly needs root (systemctl, /proc scan,
    reading the operator-supplied backup, a root-private staging dir); every file operation inside directories that the
    unprivileged service user can write (database dir, backup dir) happens in a forked child that has permanently dropped
    to that owner, so a symlink or rename planted there cannot make root follow it.  Non-root runs call `fn` inline."""
    if os.geteuid() != 0:
        return fn()
    if uid == 0:
        _require_root_safe_dirs(dirs)
        return fn()
    sys.stdout.flush(); sys.stderr.flush()
    pid = os.fork()
    if pid == 0:
        code = 1
        try:
            os.setgroups([])
            os.setresgid(gid, gid, gid)
            os.setresuid(uid, uid, uid)
            if os.getuid() == 0 or os.geteuid() == 0:
                raise ToolError("privilege drop failed")
            code = fn()
        except ToolError as exc:
            log("failed", reason=str(exc))
        except BaseException as exc:
            log("failed", reason=f"unexpected {type(exc).__name__}")
        finally:
            sys.stdout.flush(); sys.stderr.flush()
            os._exit(code)
    _, status = os.waitpid(pid, 0)
    return os.waitstatus_to_exitcode(status)


def uniq_ts() -> str:
    n = datetime.now(timezone.utc)
    return n.strftime("%Y%m%d_%H%M%S") + f"_{n.microsecond:06d}"


def require_free(path: str, need: int) -> None:
    free = shutil.disk_usage(path).free
    if free < need:
        raise ToolError(f"insufficient free disk space (need {need} bytes, have {free})")


def parse_backup_ts(name: str):
    m = BACKUP_NAME.match(name)
    if not m:
        return None
    return datetime.strptime(m.group(1) + m.group(2), "%Y%m%d%H%M%S").replace(tzinfo=timezone.utc)


# ── backup ───────────────────────────────────────────────────────────────────────────────────────────────────────────
def cmd_backup(args) -> int:
    cfg = resolve_config(args)
    db = cfg["db"]
    if not os.path.isfile(db):
        raise ToolError("database file not found")
    uid, gid = _owner_of(db, os.path.dirname(db))
    return _run_as_owner(lambda: _backup_body(args, cfg), uid, gid, dirs=(os.path.dirname(db), cfg["backup_dir"]))      # a root-run backup drops to the database owner


def _backup_body(args, cfg) -> int:
    db, bdir = cfg["db"], cfg["backup_dir"]
    ensure_private_dir(bdir)
    try:
        lock_fd = open_backup_lock(bdir)
    except BusyError:
        log("backup_already_running")
        return EX_TEMPFAIL
    tmp_snapshot = tmp_xz = tmp_manifest = None
    try:
        db_size = os.path.getsize(db) + (os.path.getsize(db + "-wal") if os.path.exists(db + "-wal") else 0)
        require_free(bdir, int(db_size * 2.2) + (64 << 20))
        _sweep_stale_temps(bdir)
        fd, tmp_snapshot = tempfile.mkstemp(prefix=".tmp-snap-", suffix=".db", dir=bdir)
        os.close(fd)
        online_snapshot(db, tmp_snapshot, busy_timeout=args.busy_timeout)
        ok, why = integrity_ok(tmp_snapshot)
        if not ok:
            raise ToolError(f"snapshot failed verification: {why}")
        raw_sha, raw_size = sha256_file(tmp_snapshot), os.path.getsize(tmp_snapshot)
        fd, tmp_xz = tempfile.mkstemp(prefix=".tmp-xz-", suffix=".xz", dir=bdir)
        with os.fdopen(fd, "wb") as out, open(tmp_snapshot, "rb") as src, lzma.LZMAFile(out, "wb", preset=6) as xz:
            shutil.copyfileobj(src, xz, 1 << 20)
        os.chmod(tmp_xz, 0o600)
        fsync_path(tmp_xz)
        h = hashlib.sha256()
        with lzma.open(tmp_xz, "rb") as back:                    # round-trip proof of the compressed artefact
            for chunk in iter(lambda: back.read(1 << 20), b""):
                h.update(chunk)
        if h.hexdigest() != raw_sha:
            raise ToolError("compressed artefact failed round-trip verification")
        now = datetime.now(timezone.utc)
        name = f"finco_runs_{now.strftime('%Y%m%d_%H%M%S')}_{now.microsecond:06d}.db.xz"
        final = os.path.join(bdir, name)
        if os.path.exists(final):
            raise ToolError("backup name collision; refusing to overwrite")
        xz_sha, xz_size = sha256_file(tmp_xz), os.path.getsize(tmp_xz)
        manifest = {"format": 1, "file": name, "created_utc": now.isoformat(timespec="seconds"), "compressed_sha256": xz_sha,
                    "compressed_bytes": xz_size, "database_sha256": raw_sha, "database_bytes": raw_size, "integrity_check": "ok",
                    "method": "sqlite-online-backup-api"}
        fd, tmp_manifest = tempfile.mkstemp(prefix=".tmp-man-", suffix=".json", dir=bdir)
        with os.fdopen(fd, "w", encoding="utf-8") as mf:
            json.dump(manifest, mf, indent=2, sort_keys=True)
            mf.flush()
            os.fsync(mf.fileno())
        os.chmod(tmp_manifest, 0o600)
        # Publication order: manifest first, archive second.  A backup counts as COMPLETE only when both exist; a crash between the two
        # renames leaves an orphan manifest (ignored, swept later), never an archive that looks finished.
        os.replace(tmp_manifest, final + ".manifest.json")
        tmp_manifest = None
        fsync_dir(bdir)
        os.replace(tmp_xz, final)
        tmp_xz = None
        fsync_dir(bdir)
        log("backup_published", file=name, bytes=xz_size, database_bytes=raw_size, sha256=xz_sha)
        verify_backup_file(final, require_manifest=True)           # the scheduled run succeeds only if the PUBLISHED pair verifies
        print(json.dumps({"backup": name, "sha256": xz_sha, "bytes": xz_size, "database_sha256": raw_sha, "created_utc": manifest["created_utc"]}))
        pruned = _prune(bdir, cfg["retention_days"], cfg["min_keep"], newest=name)
        log("retention_done", pruned=pruned, retention_days=cfg["retention_days"], min_keep=cfg["min_keep"])
        return 0
    finally:
        for p in (tmp_snapshot, tmp_xz, tmp_manifest):
            if p and os.path.exists(p):
                try:
                    os.unlink(p)
                except OSError:
                    pass
        os.close(lock_fd)


def complete_backups(bdir: str) -> tuple[list[str], int, int]:
    """(complete names newest-first, incomplete archives without a manifest, future-dated ignored).  Complete = archive AND a regular-file
    manifest.  Legacy archives without a manifest are restorable through the documented legacy path but never count as a scheduled backup."""
    horizon = datetime.now(timezone.utc).timestamp() + 3600
    complete, incomplete, future = [], 0, 0
    if not os.path.isdir(bdir):
        return complete, incomplete, future
    for e in os.scandir(bdir):
        if not e.is_file(follow_symlinks=False) or not BACKUP_NAME.match(e.name):
            continue
        if parse_backup_ts(e.name).timestamp() > horizon:
            future += 1
            continue
        man = os.path.join(bdir, e.name + ".manifest.json")
        if os.path.isfile(man) and not os.path.islink(man):
            complete.append(e.name)
        else:
            incomplete += 1
    return sorted(complete, reverse=True), incomplete, future


def _sweep_stale_temps(bdir: str) -> None:
    """Remove temp files and isolated-validation directories left by a killed run (older than 24 h)."""
    cutoff = time.time() - 86400
    for entry in os.scandir(bdir):
        if entry.is_symlink() or entry.stat().st_mtime >= cutoff:
            continue
        try:
            if entry.name.startswith(".tmp-") and entry.is_file(follow_symlinks=False):
                os.unlink(entry.path)
            elif entry.name.startswith((".verify-", ".restore-iso-")) and entry.is_dir(follow_symlinks=False):
                shutil.rmtree(entry.path, ignore_errors=True)
            elif entry.name.endswith(".db.xz.manifest.json") and entry.is_file(follow_symlinks=False) \
                    and not os.path.exists(os.path.join(bdir, entry.name[: -len(".manifest.json")])):
                os.unlink(entry.path)                                  # orphan manifest from a run that died before publishing the archive
        except OSError:
            pass


def verify_backup_file(path: str, require_manifest: bool = False) -> dict:
    """Full verification of a published backup (manifest + decompress to an isolated temp + integrity_check).
    `require_manifest=True` (status, retention, the end of every scheduled backup) refuses an archive without a complete manifest."""
    info = {"file": os.path.basename(path), "manifest": False}
    manifest = read_manifest(path)
    if require_manifest:
        if manifest is None:
            raise ToolError("backup has no manifest: it is incomplete and does not count as a successful backup")
        for key in ("compressed_sha256", "database_sha256"):
            if not (isinstance(manifest.get(key), str) and re.fullmatch(r"[0-9a-f]{64}", manifest[key])):
                raise ToolError("backup manifest is incomplete (missing checksum): it does not count as a successful backup")
    with _open_regular(path) as f:
        if manifest is not None:
            info["manifest"] = True
            if sha256_fileobj(f) != manifest.get("compressed_sha256"):
                raise ToolError("backup file does not match its manifest checksum")
        # as root, never create temp files inside a service-writable directory: use the (root-private) system temp dir
        with tempfile.TemporaryDirectory(prefix=".verify-", dir=(None if os.geteuid() == 0 else os.path.dirname(os.path.abspath(path)))) as tdir:
            os.chmod(tdir, 0o700)
            raw = _decompress_fileobj(f, os.path.join(tdir, "snap.db"))
            ok, why = integrity_ok(raw)
            if not ok:
                raise ToolError(f"backup failed integrity verification: {why}")
            if manifest and sha256_file(raw) != manifest.get("database_sha256"):
                raise ToolError("decompressed database does not match its manifest checksum")
            info["database_sha256"] = sha256_file(raw)
            info["database_bytes"] = os.path.getsize(raw)
    info["integrity_check"] = "ok"
    return info


def _prune(bdir: str, retention_days: int, min_keep: int, newest: str) -> int:
    """Retention runs only after a verified replacement exists.  Counts and touches only COMPLETE backups (archive + manifest);
    anything else (legacy archives, pre_restore files, quarantine) is never deleted by this tool."""
    verify_backup_file(os.path.join(bdir, newest), require_manifest=True)
    files, _, _ = complete_backups(bdir)
    cutoff = datetime.now(timezone.utc).timestamp() - retention_days * 86400
    pruned = 0
    for idx, name in enumerate(files):
        if idx < min_keep or name == newest:
            continue
        ts = parse_backup_ts(name)
        if ts is None or ts.timestamp() >= cutoff:
            continue
        for victim in (os.path.join(bdir, name), os.path.join(bdir, name + ".manifest.json")):
            try:
                os.unlink(victim)
            except FileNotFoundError:
                pass
        pruned += 1
    return pruned


# ── decompression / restore ─────────────────────────────────────────────────────────────────────────────────────────
MANIFEST_MAX_BYTES = 1 << 20


def _open_regular(path: str):
    """Open ONE regular file without following symlinks and without blocking on FIFOs.  Everything root does with an
    operator/service-supplied file (hash, sniff, decompress) must read from this single descriptor: re-opening the path would
    let the service user swap in a symlink to a root-only file between the steps."""
    try:
        fd = os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK | os.O_CLOEXEC)
    except OSError as exc:
        raise ToolError("cannot open the file safely (missing, unreadable or a symlink)") from exc
    try:
        if not stat.S_ISREG(os.fstat(fd).st_mode):
            raise ToolError("not a regular file; refusing")
    except BaseException:
        os.close(fd)
        raise
    return os.fdopen(fd, "rb")


def read_manifest(path: str):
    """Manifest next to a backup (or None).  Opened once, regular files only, size-capped."""
    man = path + ".manifest.json"
    if not os.path.lexists(man):
        return None
    with _open_regular(man) as f:
        raw = f.read(MANIFEST_MAX_BYTES + 1)
    if len(raw) > MANIFEST_MAX_BYTES:
        raise ToolError("manifest is too large; refusing")
    try:
        data = json.loads(raw.decode("utf-8"))
    except (UnicodeDecodeError, ValueError) as exc:
        raise ToolError("manifest is not valid JSON") from exc
    if not isinstance(data, dict):
        raise ToolError("manifest is malformed")
    return data


def sha256_fileobj(f) -> str:
    f.seek(0)
    h = hashlib.sha256()
    for chunk in iter(lambda: f.read(1 << 20), b""):
        h.update(chunk)
    f.seek(0)
    return h.hexdigest()


def _sniff_fileobj(f) -> str:
    f.seek(0)
    head = f.read(16)
    f.seek(0)
    if head.startswith(XZ_MAGIC):
        return "xz"
    if head.startswith(GZ_MAGIC):
        return "gz"
    if head.startswith(SQLITE_MAGIC):
        return "raw"
    raise ToolError("unrecognised backup format (expected xz, gzip or a raw SQLite file)")


def _decompress_fileobj(f, dest: str, limit: int | None = None) -> str:
    kind = _sniff_fileobj(f)
    written = 0
    limit = min(limit or MAX_DECOMPRESSED_BYTES, MAX_DECOMPRESSED_BYTES, max(shutil.disk_usage(os.path.dirname(dest)).free - (64 << 20), 0))
    reader = {"xz": lambda: lzma.LZMAFile(f, "rb"), "gz": lambda: gzip.GzipFile(fileobj=f, mode="rb"), "raw": lambda: f}[kind]()
    try:
        with open(dest, "xb") as fout:
            for chunk in iter(lambda: reader.read(1 << 20), b""):
                written += len(chunk)
                if written > limit:
                    raise ToolError("decompressed size exceeds the safety limit or the free disk space")
                fout.write(chunk)
            fout.flush()
            os.fsync(fout.fileno())
    except (lzma.LZMAError, EOFError, OSError, gzip.BadGzipFile, zlib.error) as exc:
        raise ToolError(f"backup could not be decompressed: {type(exc).__name__}") from exc
    os.chmod(dest, 0o600)
    return dest


def _refuse_ambiguous_sidecars(path: str) -> None:
    p = Path(path)
    stem = re.sub(r"\.(xz|gz)$", "", p.name)
    for suffix in SIDECAR_SUFFIXES:
        for cand in (stem + suffix, stem + suffix + ".xz", stem + suffix + ".gz", p.name + suffix):
            if (p.parent / cand).exists():
                raise ToolError("ambiguous historical sidecar set next to the backup: a legacy set written by the old cp fallback may be "
                                "INCOMPLETE without its -wal file, so nothing is guessed and no sidecar should be discarded; see the runbook "
                                "section on legacy sets (replay the pair in isolation, then restore from the checkpointed file)")


def _copy_regular_nofollow(src: str, dest: str) -> None:
    """Copy a regular file without ever following a symlink at `src` (O_NOFOLLOW) into a new 0600 file; fsync; verify size."""
    sfd = os.open(src, os.O_RDONLY | os.O_NOFOLLOW | os.O_CLOEXEC)
    try:
        if not stat.S_ISREG(os.fstat(sfd).st_mode):
            raise ToolError("refusing to copy a non-regular file")
        dfd = os.open(dest, os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW | os.O_CLOEXEC, 0o600)
        try:
            total = 0
            while True:
                chunk = os.read(sfd, 1 << 20)
                if not chunk:
                    break
                view = memoryview(chunk)
                while view:
                    view = view[os.write(dfd, view):]
                total += len(chunk)
            os.fsync(dfd)
        finally:
            os.close(dfd)
    finally:
        os.close(sfd)
    if os.path.getsize(dest) != total:
        raise ToolError("quarantine copy size mismatch")


def _systemctl(cmd: str, *a: str, timeout: int = 120) -> subprocess.CompletedProcess:
    return subprocess.run([cmd, *a], capture_output=True, text=True, timeout=timeout, check=False)


def _open_holders(*paths: str, allow_partial: bool = False) -> list[int]:
    """PIDs (other than ours) holding any of the files open, from /proc.  Side-effect free.  FAILS CLOSED: if /proc cannot
    be listed, or any process's fd table cannot be read (needs root), the scan is incomplete and the restore is refused,
    unless the operator explicitly accepts a partial scan (disposable rehearsals only)."""
    wanted = {os.path.realpath(p) for p in paths}
    me, found, unreadable = os.getpid(), [], 0
    try:
        pids = [int(d) for d in os.listdir("/proc") if d.isdigit()]
    except OSError as exc:
        raise ToolError("cannot scan /proc for processes holding the database; refusing to restore") from exc
    for pid in pids:
        if pid == me:
            continue
        fddir = f"/proc/{pid}/fd"
        try:
            fds = os.listdir(fddir)
        except FileNotFoundError:
            continue                                         # process exited meanwhile
        except OSError:
            unreadable += 1
            continue
        for fd in fds:
            try:
                if os.path.realpath(os.readlink(os.path.join(fddir, fd))) in wanted:
                    found.append(pid)
                    break
            except OSError:
                continue
    if unreadable and not found and not allow_partial:
        raise ToolError(f"{unreadable} process(es) could not be inspected (run as root); refusing to restore")
    return found


def _confirm_service_stopped(args) -> None:
    """Stop the service and PROVE it stopped.  If a stop was attempted but not proven, the state is reported as UNKNOWN (never as stopped)."""
    if args.no_service_control:
        if not args.confirm_quiescent:
            raise ToolError("--no-service-control requires --confirm-quiescent (explicit statement that no writer is running)")
        return
    unknown = " - service state is UNKNOWN: check `systemctl status` before doing anything else"
    try:
        stop = _systemctl(args.systemctl, "stop", args.service, timeout=120)
    except KeyboardInterrupt:
        log("interrupted_during_stop", note="service state UNKNOWN: check `systemctl status`")
        raise
    except (OSError, subprocess.TimeoutExpired, UnicodeDecodeError) as exc:
        raise ToolError(f"could not run systemctl stop ({type(exc).__name__}); refusing to continue, no fallback kill is attempted" + unknown) from exc
    if stop.returncode != 0:
        raise ToolError("systemctl stop failed; refusing to continue, no fallback kill is attempted" + unknown)
    try:
        state = _systemctl(args.systemctl, "is-active", args.service, timeout=30).stdout.strip()
    except KeyboardInterrupt:
        log("interrupted_during_stop", note="service state UNKNOWN: check `systemctl status`")
        raise
    except (OSError, subprocess.TimeoutExpired, UnicodeDecodeError) as exc:
        raise ToolError(f"could not confirm the service state ({type(exc).__name__})" + unknown) from exc
    if state not in ("inactive", "failed"):
        raise ToolError(f"service is not confirmed stopped (state: {state or 'unknown'}); it may still be running or half-stopped" + unknown)


def _lock_probe(db: str, known_corrupt: bool) -> None:
    """Final writer check: an exclusive lock must be obtainable.  (Runs after the raw quarantine copy, because opening a
    database can consume stale sidecars.)"""
    if not os.path.exists(db):
        return
    conn = None
    try:
        conn = sqlite3.connect(_uri(db, "mode=rw"), uri=True, timeout=2, isolation_level=None)
        conn.execute("PRAGMA busy_timeout=2000")
        conn.execute("BEGIN EXCLUSIVE")
        conn.execute("ROLLBACK")
    except sqlite3.OperationalError as exc:
        msg = str(exc).lower()
        if "locked" in msg or "busy" in msg:
            raise ToolError("database is still in use by another process; refusing to restore") from exc
        if not known_corrupt:
            raise ToolError("current database is unreadable; if it is known corrupt, rerun with --current-db-known-corrupt") from exc
    except sqlite3.DatabaseError as exc:
        if not known_corrupt:
            raise ToolError("current database is unreadable; if it is known corrupt, rerun with --current-db-known-corrupt") from exc
    finally:
        if conn is not None:
            conn.close()


def cmd_restore(args) -> int:
    cfg = resolve_config(args)
    db, bdir = cfg["db"], cfg["backup_dir"]
    src = os.path.abspath(args.backup)
    if os.path.islink(args.backup) or not os.path.isfile(src):
        raise ToolError("backup must be a regular file (symlinks are refused)")
    if os.path.realpath(src) == os.path.realpath(db):
        raise ToolError("backup and database are the same file")
    _refuse_ambiguous_sidecars(src)
    ddir = os.path.dirname(db)
    if args.staging_dir and os.geteuid() == 0:
        st = os.lstat(args.staging_dir)
        if stat.S_ISLNK(st.st_mode) or st.st_uid != 0 or st.st_mode & (stat.S_IWGRP | stat.S_IWOTH):
            raise ToolError("--staging-dir must be a root-owned directory that is not writable by group/others")
    # ── privileged phase: reads only (ONE open of the backup, no re-opening by path), plus a private mkdtemp staging directory ──
    stage = tempfile.mkdtemp(prefix="finco-restore-", dir=args.staging_dir or None)
    os.chmod(stage, 0o700)
    staged_fd = -1
    try:
        with _open_regular(src) as bf:
            manifest = read_manifest(src)
            db_bytes = None
            if manifest is not None:
                if sha256_fileobj(bf) != manifest.get("compressed_sha256"):
                    raise ToolError("backup file does not match its manifest checksum")
                db_bytes = manifest.get("database_bytes") if isinstance(manifest.get("database_bytes"), int) else None
            else:
                log("restore_input_without_manifest", note="legacy backup accepted only after full isolated validation")
            require_free(stage, int((db_bytes * 2) if db_bytes else os.fstat(bf.fileno()).st_size * 8) + (256 << 20))
            staged = _decompress_fileobj(bf, os.path.join(stage, "candidate.db"), limit=(db_bytes * 2 if db_bytes else None))
        ok, why = integrity_ok(staged)
        if not ok:
            raise ToolError(f"backup rejected: {why}")
        cand_sha = sha256_file(staged)
        if manifest is not None:                                  # same manifest rules as `verify`, enforced BEFORE anything is stopped
            want = manifest.get("database_sha256")
            if not (isinstance(want, str) and re.fullmatch(r"[0-9a-f]{64}", want)):
                raise ToolError("backup manifest has no valid database_sha256; refusing (legacy backups have no manifest at all)")
            if want != cand_sha:
                raise ToolError("decompressed database does not match its manifest checksum; refusing")
            if isinstance(manifest.get("database_bytes"), int) and manifest["database_bytes"] != os.path.getsize(staged):
                raise ToolError("decompressed database size does not match its manifest; refusing")
        log("restore_input_validated", sha256=cand_sha)
        # refuse unusable ownership layouts BEFORE the service is stopped
        uid, gid = _owner_of(db, ddir)
        if os.geteuid() == 0 and uid == 0:
            _require_root_safe_dirs((ddir, bdir))
        # confirm quiescent writers (needs root): service stopped, and no other process holds the files (fail closed)
        _confirm_service_stopped(args)
        try:
            holders = _open_holders(db, db + "-wal", db + "-shm", db + "-journal", allow_partial=args.allow_partial_process_scan)
            if holders:
                raise ToolError(f"database is still in use by {len(holders)} other process(es); refusing to restore")
            staged_fd = os.open(staged, os.O_RDONLY | os.O_NOFOLLOW)      # the validated bytes, reachable only through this descriptor
            # ── everything below touches service-writable directories: run as the database owner ──
            code = _run_as_owner(lambda: _restore_as_owner(args, db, bdir, ddir, staged_fd, cand_sha), uid, gid, dirs=(ddir, bdir))
            if code != 0:                                          # child failed or was killed after the stop: never leave a bare exit status
                log("restore_failed_after_stop", exit_status=code,
                    note=("service state unchanged (service control disabled)" if args.no_service_control else
                          "service left STOPPED; database state: see the pre-restore snapshot and quarantine in the log lines above"))
                return 1
            return 0
        except KeyboardInterrupt:
            if not args.no_service_control:
                log("interrupted_after_stop", note="service left STOPPED; check the database before starting it")
            raise
        except Exception as exc:
            raise _stopped_note(args, exc) from exc
    finally:
        if staged_fd >= 0:
            os.close(staged_fd)
        shutil.rmtree(stage, ignore_errors=True)


def _describe(exc: BaseException) -> str:
    """Class (and errno name) only: never the message, which may carry paths or data."""
    if isinstance(exc, OSError) and exc.errno:
        return f"{type(exc).__name__} {errno.errorcode.get(exc.errno, exc.errno)}"
    return type(exc).__name__


def _stopped_note(args, exc: BaseException) -> ToolError:
    """The service was stopped by THIS command unless service control is disabled: say so on EVERY failure after the stop
    (ToolError, OSError, anything catchable)."""
    msg = str(exc) if isinstance(exc, ToolError) else f"unexpected {_describe(exc)}"
    if args.no_service_control or "STOPPED" in msg or "UNKNOWN" in msg:
        return exc if isinstance(exc, ToolError) else ToolError(msg)
    return ToolError(msg[:400] + " [service left STOPPED - start it only after checking the database; the log lines above name the "
                                 "pre-restore snapshot and quarantine holding the previous state]")


def _stage_replacement(ddir: str, staged_fd: int, mode: int, cand_sha: str) -> str:
    """Write the validated candidate to a temp file in the database directory, fsync it and PROVE it (SHA-256 + SQLite integrity)
    before anything live is touched.  On any failure the temp file is removed and the exception propagates; nothing live changed."""
    fd, tmp = tempfile.mkstemp(prefix=".restore-", suffix=".tmp", dir=ddir)
    try:
        try:
            os.lseek(staged_fd, 0, os.SEEK_SET)
            while True:
                chunk = os.read(staged_fd, 1 << 20)
                if not chunk:
                    break
                view = memoryview(chunk)
                while view:
                    view = view[os.write(fd, view):]
            os.fchmod(fd, mode)
            os.fsync(fd)
        finally:
            os.close(fd)
        if sha256_file(tmp) != cand_sha:
            raise ToolError("the staged replacement does not match the validated backup (SHA-256); live database untouched")
        okt, whyt = integrity_ok(tmp)
        if not okt:
            raise ToolError(f"the staged replacement failed its integrity check ({whyt}); live database untouched")
        return tmp
    except BaseException:
        if os.path.lexists(tmp):
            os.unlink(tmp)
        raise


def _replace_database(db: str, tmp_target: str, ddir: str, ts: str) -> None:
    """The narrow replacement.  This is NOT a two-file atomic operation; it is a rename sequence with a defined recovery:

      A  each stale -wal/-shm/-journal is RENAMED aside (`<name>.restore-aside-<ts>`), never unlinked
      B  the verified temp file is renamed over the database (atomic for that one file)
      C  the directory is fsynced, then the aside copies are removed (best effort)

    Failure in A or B  -> the aside names are renamed back: the live set is exactly what it was before (verified pre-restore snapshot and quarantine
                           also exist); if even that rollback fails the error names the files and where the previous state is.
    Failure after B    -> the database IS replaced but durability is not confirmed: reported as a FAILURE (never a successful restore); the
                           aside copies are kept so nothing is lost.
    """
    aside: list[tuple[str, str]] = []
    replaced = False
    try:
        for sfx in SIDECAR_SUFFIXES:
            p = db + sfx
            if os.path.lexists(p):
                if not stat.S_ISREG(os.lstat(p).st_mode):
                    raise ToolError("a sidecar file is not a regular file; refusing")
                moved = f"{p}.restore-aside-{ts}"
                if os.path.lexists(moved):
                    raise ToolError("aside name already exists; refusing to overwrite")
                os.rename(p, moved)
                aside.append((p, moved))
        if aside:
            fsync_dir(ddir)
        os.replace(tmp_target, db)
        replaced = True                                               # from here on the OLD sidecars must never come back next to the NEW file
    except BaseException as exc:
        if replaced or not os.path.lexists(tmp_target):               # an interruption AFTER the rename: no rollback (it would pair an old WAL with the new database)
            raise ToolError("the database file was replaced but the restore was interrupted before it completed: this is NOT a successful restore - "
                            "do NOT start the service; the previous sidecars are kept as '.restore-aside-' files (do not rename them back), verify the "
                            "database or restore the pre-restore snapshot named in the log lines") from exc
        stuck = []
        for orig, moved in reversed(aside):
            try:
                os.rename(moved, orig)
            except OSError:
                stuck.append(os.path.basename(moved))
        try:
            fsync_dir(ddir)
        except OSError:
            pass
        if stuck:
            raise ToolError("restore FAILED and the rollback of sidecar files could not be completed (" + ", ".join(stuck) + " left under their "
                            "'.restore-aside-' names next to the database): do NOT start the service; rename them back or restore the verified "
                            "pre-restore snapshot; the raw quarantine copy also holds the previous state") from exc
        raise
    try:
        fsync_dir(ddir)
    except OSError as exc:
        raise ToolError("the database file was replaced but the directory fsync FAILED: durability is not confirmed and this is NOT a successful "
                        "restore - verify the database before starting the service (previous sidecars kept as '.restore-aside-')") from exc
    for _, moved in aside:
        try:
            os.unlink(moved)
        except OSError:
            log("aside_cleanup_failed", file=os.path.basename(moved))


def _restore_as_owner(args, db, bdir, ddir, staged_fd, cand_sha) -> int:
    try:
        return _restore_as_owner_inner(args, db, bdir, ddir, staged_fd, cand_sha)
    except Exception as exc:                                  # runs in the dropped child: the parent only sees an exit status
        raise _stopped_note(args, exc) from exc


def _restore_as_owner_inner(args, db, bdir, ddir, staged_fd, cand_sha) -> int:
    ensure_private_dir(bdir)
    try:
        lock_fd = open_backup_lock(bdir)
    except BusyError:
        raise ToolError("a backup is running (or another restore); retry, then start the service if it was stopped")
    try:
        ts = uniq_ts()
        qdir = os.path.join(bdir, "quarantine", ts)
        created_q = False
        pre = None
        try:
            # raw quarantine copy of the current set BEFORE any sqlite open (opening may consume stale sidecars);
            # symlinks / non-regular files in the set are refused, copies use O_NOFOLLOW|O_EXCL
            present = [sfx for sfx in ("",) + SIDECAR_SUFFIXES if os.path.lexists(db + sfx)]
            for sfx in present:
                if not stat.S_ISREG(os.lstat(db + sfx).st_mode):
                    raise ToolError("the database or one of its sidecar files is a symlink or not a regular file; refusing to restore")
            if present:
                if os.path.exists(qdir):
                    raise ToolError("quarantine path already exists; refusing to overwrite")
                qparent = os.path.dirname(qdir)
                if os.path.islink(qparent):
                    raise ToolError("quarantine directory is a symlink; refusing")
                os.makedirs(qparent, mode=0o700, exist_ok=True)
                os.mkdir(qdir, 0o700)
                created_q = True
                for suffix in present:
                    _copy_regular_nofollow(db + suffix, os.path.join(qdir, os.path.basename(db + suffix)))
                fsync_dir(qdir); fsync_dir(qparent)
            _lock_probe(db, args.current_db_known_corrupt)
            # verified pre-restore snapshot (a corrupt current DB must be declared explicitly)
            if os.path.exists(db):
                pre = os.path.join(bdir, f"pre_restore_{ts}.db")
                if os.path.lexists(pre):
                    raise ToolError("pre-restore snapshot path already exists (or is a symlink); refusing to overwrite")
                if args.current_db_known_corrupt:
                    log("pre_restore_snapshot_skipped", reason="operator declared current database corrupt")
                    pre = None
                else:
                    require_free(bdir, os.path.getsize(db) * 3 + (64 << 20))
                    try:
                        online_snapshot(db, pre, busy_timeout=10, attempts=1)
                    except BaseException:
                        if os.path.exists(pre):
                            os.unlink(pre)                       # a partial file must never look like a safety copy
                        raise
                    okp, whyp = integrity_ok(pre)
                    if not okp:
                        os.unlink(pre)
                        raise ToolError(f"pre-restore snapshot failed verification ({whyp}); restore aborted, database untouched")
                    os.chmod(pre, 0o600)
                    fsync_path(pre)
                    log("pre_restore_snapshot_verified", file=os.path.basename(pre), sha256=sha256_file(pre))
            fsync_dir(bdir)                                     # safety copies are durable BEFORE anything is replaced
            size = os.fstat(staged_fd).st_size
            try:
                require_free(ddir, size + (64 << 20))            # the replacement copy must fit BEFORE anything is deleted
            except ToolError:
                if pre and os.path.exists(pre):
                    os.unlink(pre)
                raise
        except BaseException:
            if created_q:
                shutil.rmtree(qdir, ignore_errors=True)         # nothing was replaced; the original is untouched
            raise
        if created_q:
            log("quarantined_current_set", dir=f"quarantine/{ts}")
        # 1) STAGE the replacement completely - write, fsync, SHA-256 + SQLite integrity - while the live database and its sidecars are untouched
        ref = os.lstat(db) if os.path.lexists(db) else os.stat(ddir)
        mode = (stat.S_IMODE(ref.st_mode) & 0o660 or 0o600) if os.path.lexists(db) else 0o600
        tmp_target = _stage_replacement(ddir, staged_fd, mode, cand_sha)
        # 2) only now the narrow replacement: sidecars aside -> atomic rename of the verified file -> durability; rollback on any failure
        try:
            _replace_database(db, tmp_target, ddir, ts)
            tmp_target = None
        finally:
            if tmp_target and os.path.exists(tmp_target):
                os.unlink(tmp_target)
        okf, whyf = integrity_ok(db)
        if not okf or sha256_file(db) != cand_sha:
            raise ToolError("post-restore verification FAILED: do NOT start the service; the verified pre-restore snapshot and the raw quarantine "
                            "copy hold the previous state (see the log lines above)")
        log("restore_complete", sha256=cand_sha, pre_restore=os.path.basename(pre) if pre else None)
        print(json.dumps({"restored_sha256": cand_sha, "pre_restore_snapshot": os.path.basename(pre) if pre else None,
                          "next_step": f"start the service yourself ({args.service}) and verify /public-health and a read of your data"}))
        return 0
    finally:
        os.close(lock_fd)


def cmd_verify(args) -> int:
    print(json.dumps(verify_backup_file(os.path.abspath(args.backup))))
    return 0


def cmd_status(args) -> int:
    cfg = resolve_config(args)
    bdir = cfg["backup_dir"]
    names, incomplete, future = complete_backups(bdir)
    if not names:
        raise ToolError(f"no COMPLETE backup (archive + manifest) found; incomplete archives ignored: {incomplete}")
    newest = names[0]
    info = verify_backup_file(os.path.join(bdir, newest), require_manifest=True)
    info.update({"newest": newest, "age_hours": round((datetime.now(timezone.utc) - parse_backup_ts(newest)).total_seconds() / 3600, 2),
                 "count": len(names), "future_dated_ignored": future, "incomplete_archives_ignored": incomplete})
    print(json.dumps(info))
    return 0


def build_parser() -> argparse.ArgumentParser:
    p = argparse.ArgumentParser(prog="finco_db_tool", description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    sub = p.add_subparsers(dest="cmd", required=True)

    def common(sp):
        sp.add_argument("--db"), sp.add_argument("--backup-dir"), sp.add_argument("--env-file")
        sp.add_argument("--retention-days", type=int), sp.add_argument("--min-keep", type=int)

    b = sub.add_parser("backup"); common(b); b.add_argument("--busy-timeout", type=float, default=30.0); b.set_defaults(fn=cmd_backup)
    v = sub.add_parser("verify"); v.add_argument("backup"); v.set_defaults(fn=cmd_verify)
    s = sub.add_parser("status"); common(s); s.set_defaults(fn=cmd_status)
    r = sub.add_parser("restore"); common(r); r.add_argument("backup")
    r.add_argument("--service", default="finco-web"); r.add_argument("--systemctl", default="systemctl")
    r.add_argument("--no-service-control", action="store_true"); r.add_argument("--confirm-quiescent", action="store_true")
    r.add_argument("--current-db-known-corrupt", action="store_true")
    r.add_argument("--staging-dir", help="root-private directory with room for the decompressed backup (default: system temp)")
    r.add_argument("--allow-partial-process-scan", action="store_true", help="rehearsal only: accept that some processes could not be inspected")
    r.set_defaults(fn=cmd_restore)
    return p


def main(argv=None) -> int:
    args = build_parser().parse_args(argv)
    try:
        return args.fn(args)
    except ToolError as exc:
        log("failed", reason=str(exc))
        return 1
    except Exception as exc:                                    # fail closed; never print tracebacks that could carry data
        log("failed", reason=f"unexpected {type(exc).__name__}")
        return 1


if __name__ == "__main__":
    sys.exit(main())
