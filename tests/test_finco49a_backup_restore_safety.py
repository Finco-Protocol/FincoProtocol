"""FINCO49A -- consistent SQLite backup / safe restore (deploy/scripts/finco_db_tool.py, backup.sh, restore.sh, systemd timer).

Every test uses disposable databases under tmp_path; nothing here touches a real database or a real service.
"""
import gzip
import hashlib
import importlib.util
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
import threading
import time
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parent.parent
TOOL = ROOT / "deploy" / "scripts" / "finco_db_tool.py"


def _load_tool():
    spec = importlib.util.spec_from_file_location("finco_db_tool", TOOL)
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


def run(*args, env_extra=None, timeout=120):
    env = {k: v for k, v in os.environ.items() if not k.startswith("FINCO_")}
    env.update(env_extra or {})
    return subprocess.run([sys.executable, str(TOOL), *args], capture_output=True, text=True, env=env, timeout=timeout)


def make_db(path, rows=50, wal=True):
    conn = sqlite3.connect(path)
    if wal:
        conn.execute("PRAGMA journal_mode=WAL")
    conn.execute("CREATE TABLE IF NOT EXISTS t (id INTEGER PRIMARY KEY AUTOINCREMENT, v TEXT)")
    conn.executemany("INSERT INTO t(v) VALUES (?)", [(f"row-{i}-" + "x" * 200,) for i in range(rows)])
    conn.commit()
    conn.close()


def rows(path):
    conn = sqlite3.connect(f"file:{path}?mode=ro&immutable=1", uri=True)
    try:
        return conn.execute("SELECT id, v FROM t ORDER BY id").fetchall()
    finally:
        conn.close()


def sha(path):
    return hashlib.sha256(Path(path).read_bytes()).hexdigest()


@pytest.fixture
def env(tmp_path):
    db = tmp_path / "storage" / "live.db"
    db.parent.mkdir()
    bdir = tmp_path / "backups"
    make_db(str(db))
    return {"db": str(db), "bdir": str(bdir), "tmp": tmp_path}


def backup(env, *extra, **kw):
    return run("backup", "--db", env["db"], "--backup-dir", env["bdir"], *extra, **kw)


def published(env):
    return sorted(Path(env["bdir"]).glob("finco_runs_*.db.xz"))


def decompress(xz_path, dest):
    Path(dest).write_bytes(lzma.open(xz_path, "rb").read())
    return str(dest)


# ── backup: consistency, atomicity, privacy ─────────────────────────────────────────────────────────────────────────
def test_backup_under_concurrent_wal_writes_is_a_consistent_snapshot(env):
    stop = threading.Event()
    counter = {"n": 0}

    def writer():
        conn = sqlite3.connect(env["db"], timeout=30, isolation_level=None)
        conn.execute("PRAGMA journal_mode=WAL")
        while not stop.is_set():
            conn.execute("INSERT INTO t(v) VALUES ('w')")
            counter["n"] += 1
        conn.close()

    t = threading.Thread(target=writer); t.start()
    try:
        while counter["n"] < 300:
            time.sleep(0.01)
        committed_before = 50 + counter["n"]
        r = backup(env)
    finally:
        stop.set(); t.join()
    assert r.returncode == 0, r.stderr
    (xz,) = published(env)
    snap = decompress(xz, env["tmp"] / "snap.db")
    got = rows(snap)
    ids = [i for i, _ in got]
    assert ids == list(range(1, len(ids) + 1)), "snapshot is a contiguous committed prefix (transactionally consistent)"
    assert len(got) >= committed_before - 5 and len(got) <= 50 + counter["n"]   # never fewer than committed before the start
    ok = sqlite3.connect(f"file:{snap}?mode=ro&immutable=1", uri=True).execute("PRAGMA integrity_check").fetchone()
    assert ok == ("ok",)


def test_backup_publishes_one_private_file_with_manifest_and_no_sidecars(env):
    live = Path(env["db"])
    holder = sqlite3.connect(env["db"]); holder.execute("PRAGMA journal_mode=WAL"); holder.execute("INSERT INTO t(v) VALUES ('uncheckpointed')"); holder.commit()
    assert (live.parent / "live.db-wal").exists(), "precondition: live WAL sidecar present"
    r = backup(env)
    holder.close()
    assert r.returncode == 0, r.stderr
    names = sorted(p.name for p in Path(env["bdir"]).iterdir())
    assert not [n for n in names if re.search(r"-(wal|shm|journal)", n)]
    assert not [n for n in names if n.startswith(".tmp-")]
    (xz,) = published(env)
    man = json.loads(Path(str(xz) + ".manifest.json").read_text())
    assert man["compressed_sha256"] == sha(xz) and man["integrity_check"] == "ok" and man["compressed_bytes"] == xz.stat().st_size
    assert man["created_utc"].endswith("+00:00")
    assert stat.S_IMODE(xz.stat().st_mode) == 0o600 and stat.S_IMODE(Path(env["bdir"]).stat().st_mode) == 0o700
    assert len(rows(decompress(xz, env["tmp"] / "s.db"))) == 51, "uncheckpointed WAL data is inside the snapshot"
    out = json.loads(r.stdout.strip().splitlines()[-1])
    assert out["sha256"] == sha(xz)


def test_verify_and_status_report_a_good_backup(env):
    assert backup(env).returncode == 0
    (xz,) = published(env)
    v = run("verify", str(xz)); assert v.returncode == 0 and json.loads(v.stdout)["integrity_check"] == "ok"
    s = run("status", "--db", env["db"], "--backup-dir", env["bdir"]); assert s.returncode == 0
    assert json.loads(s.stdout)["count"] == 1


def test_missing_database_fails_closed_and_publishes_nothing(env):
    os.unlink(env["db"])
    r = backup(env)
    assert r.returncode == 1
    assert published(env) == [] and not list(Path(env["bdir"]).glob(".tmp-*"))


def test_corrupt_database_fails_closed(env):
    Path(env["db"]).write_bytes(b"not a database" * 100)
    r = backup(env)
    assert r.returncode == 1 and published(env) == []
    assert not list(Path(env["bdir"]).glob(".tmp-*"))


def test_locked_source_fails_closed_with_busy_handling_and_cleans_up(tmp_path):
    db = tmp_path / "rj.db"; make_db(str(db), wal=False)
    bdir = tmp_path / "b"
    holder = sqlite3.connect(str(db), isolation_level=None); holder.execute("BEGIN EXCLUSIVE")
    try:
        r = run("backup", "--db", str(db), "--backup-dir", str(bdir), "--busy-timeout", "0.3")
    finally:
        holder.execute("ROLLBACK"); holder.close()
    assert r.returncode == 1
    assert not list(bdir.glob("finco_runs_*")) and not list(bdir.glob(".tmp-*"))


def test_second_backup_cannot_overlap(env):
    import fcntl
    Path(env["bdir"]).mkdir(mode=0o700)
    fd = os.open(os.path.join(env["bdir"], ".backup.lock"), os.O_CREAT | os.O_RDWR, 0o600)
    fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
    try:
        r = backup(env)
    finally:
        os.close(fd)
    assert r.returncode == 75 and published(env) == []


# ── retention only after a verified replacement ─────────────────────────────────────────────────────────────────────
def _age(env, xz, stamp):
    """Make a copy of a published backup look old (name carries the timestamp)."""
    new = Path(env["bdir"]) / f"finco_runs_{stamp}.db.xz"
    new.write_bytes(Path(xz).read_bytes())
    Path(str(new) + ".manifest.json").write_text(Path(str(xz) + ".manifest.json").read_text())
    return new


def test_retention_prunes_old_only_after_new_verified_and_keeps_minimum_and_unrelated(env):
    assert backup(env).returncode == 0
    (seed,) = published(env)
    olds = [_age(env, seed, f"2026010{d}_020000_000000") for d in range(1, 7)]
    bystanders = [Path(env["bdir"]) / n for n in ("pre_restore_20260101_000000.db", "finco_runs_legacy.db", "notes.txt")]
    for b in bystanders:
        b.write_bytes(b"keep me")
    r = backup(env, "--retention-days", "30", "--min-keep", "3")
    assert r.returncode == 0, r.stderr
    remaining = {p.name for p in published(env)}
    assert len(remaining) == 3, remaining                      # newest + 2 older kept as the minimum
    assert all(b.exists() for b in bystanders)
    assert not any(Path(str(o) + ".manifest.json").exists() for o in olds if o.name not in remaining)


def test_failed_backup_prunes_nothing(env):
    assert backup(env).returncode == 0
    (seed,) = published(env)
    olds = [_age(env, seed, f"2026010{d}_020000_000000") for d in range(1, 5)]
    os.unlink(env["db"])
    r = backup(env, "--retention-days", "1", "--min-keep", "1")
    assert r.returncode == 1 and all(o.exists() for o in olds) and seed.exists()


# ── configuration: no shell evaluation, no leakage ──────────────────────────────────────────────────────────────────
def test_env_file_is_parsed_not_evaluated_and_secrets_are_not_printed(env):
    marker = env["tmp"] / "pwned"
    envfile = env["tmp"] / "dot.env"
    envfile.write_text("\n".join([
        "# comment", f'FINCO_DB_PATH="{env["db"]}"', f"FINCO_BACKUP_DIR='{env['bdir']}'", "FINCO_SECRET_KEY=hunter2-super-secret",
        f"FINCO_BACKUP_RETENTION_DAYS=30 # trailing comment", f"EVIL=$(touch {marker})", f"FINCO_X=`touch {marker}`", "export FINCO_BACKUP_MIN_KEEP=3",
    ]))
    r = run("backup", "--env-file", str(envfile))
    assert r.returncode == 0, r.stderr
    assert not marker.exists()
    assert "hunter2" not in r.stdout + r.stderr
    tool = _load_tool()
    parsed = tool.parse_env_file(str(envfile))
    assert set(parsed) <= set(tool.ENV_KEYS) and parsed["FINCO_BACKUP_RETENTION_DAYS"] == "30" and parsed["FINCO_DB_PATH"] == env["db"]


def test_missing_db_configuration_is_refused_not_guessed(tmp_path):
    r = run("backup", "--env-file", str(tmp_path / "none.env"), "--backup-dir", str(tmp_path / "b"))
    assert r.returncode == 1 and "FINCO_DB_PATH" in r.stderr


# ── restore ──────────────────────────────────────────────────────────────────────────────────────────────────────────
def restore(env, backup_file, *extra, **kw):
    return run("restore", str(backup_file), "--db", env["db"], "--backup-dir", env["bdir"], "--no-service-control", "--confirm-quiescent", "--allow-partial-process-scan", *extra, **kw)


def test_restore_rehearsal_xz_with_stale_sidecars_quarantine_and_parity(env):
    assert backup(env).returncode == 0
    (xz,) = published(env)
    original = rows(decompress(xz, env["tmp"] / "o.db"))
    conn = sqlite3.connect(env["db"]); conn.executemany("INSERT INTO t(v) VALUES (?)", [("later",)] * 10); conn.commit(); conn.close()
    live = Path(env["db"])
    for sfx in ("-wal", "-shm", "-journal"):
        (live.parent / ("live.db" + sfx)).write_bytes(b"STALE" * 50)
    os.chmod(env["db"], 0o640)
    r = restore(env, xz)
    assert r.returncode == 0, r.stderr
    assert rows(env["db"]) == original, "committed-data parity with the backed-up state"
    assert not [p for p in live.parent.iterdir() if re.search(r"-(wal|shm|journal)$", p.name)], "stale sidecars removed"
    assert not list(live.parent.glob(".restore-*"))
    pre = list(Path(env["bdir"]).glob("pre_restore_*.db"))
    assert len(pre) == 1 and len(rows(str(pre[0]))) == 60, "verified pre-restore snapshot holds the replaced data"
    q = list((Path(env["bdir"]) / "quarantine").iterdir())
    assert len(q) == 1 and {"live.db", "live.db-wal", "live.db-shm", "live.db-journal"} <= {p.name for p in q[0].iterdir()}
    assert stat.S_IMODE(live.stat().st_mode) == 0o640, "mode preserved from the replaced database"
    ok = sqlite3.connect(env["db"]).execute("PRAGMA integrity_check").fetchone()
    assert ok == ("ok",)


@pytest.mark.parametrize("fmt", ["gz", "raw"])
def test_restore_supports_historical_gz_and_raw_formats(env, fmt):
    snap = env["tmp"] / "hist.db"
    src = sqlite3.connect(env["db"]); dst = sqlite3.connect(str(snap)); src.backup(dst); dst.close(); src.close()
    expected = rows(str(snap))
    legacy = env["tmp"] / ("hist.db.gz" if fmt == "gz" else "hist_raw.db")
    legacy.write_bytes(gzip.compress(snap.read_bytes()) if fmt == "gz" else snap.read_bytes())
    conn = sqlite3.connect(env["db"]); conn.execute("DELETE FROM t"); conn.commit(); conn.close()
    r = restore(env, legacy)
    assert r.returncode == 0, r.stderr
    assert rows(env["db"]) == expected


def test_restore_refuses_invalid_inputs_and_leaves_database_byte_identical(env):
    before = sha(env["db"])
    good = env["tmp"] / "good.db"
    src = sqlite3.connect(env["db"]); dst = sqlite3.connect(str(good)); src.backup(dst); dst.close(); src.close()
    corrupt = bytearray(good.read_bytes()); corrupt[8192:8192 + 600] = b"\xff" * 600           # header intact, a data page destroyed
    cases = {
        "garbage": b"hello world" * 100,
        "empty": b"",
        "truncated_xz": lzma.compress(good.read_bytes())[:200],
        "header_ok_pages_corrupt": bytes(corrupt),
        "header_only": good.read_bytes()[:16],
    }
    for name, data in cases.items():
        f = env["tmp"] / f"{name}.bin"; f.write_bytes(data)
        r = restore(env, f)
        assert r.returncode == 1, (name, r.stderr)
        assert sha(env["db"]) == before, name
    link = env["tmp"] / "link.db"; link.symlink_to(good)
    assert restore(env, link).returncode == 1
    assert sha(env["db"]) == before
    assert not list(Path(env["bdir"]).glob("pre_restore_*")) and not (Path(env["bdir"]) / "quarantine").exists()


def test_restore_refuses_manifest_mismatch_and_ambiguous_historical_sidecars(env):
    assert backup(env).returncode == 0
    (xz,) = published(env)
    before = sha(env["db"])
    man = Path(str(xz) + ".manifest.json"); good = man.read_text()
    bad = json.loads(good); bad["compressed_sha256"] = "0" * 64; man.write_text(json.dumps(bad))
    assert restore(env, xz).returncode == 1 and sha(env["db"]) == before
    man.write_text(good)
    legacy = env["tmp"] / "finco_runs_20260101_000000.db.xz"; legacy.write_bytes(xz.read_bytes())
    (env["tmp"] / "finco_runs_20260101_000000.db-wal.xz").write_bytes(b"old wal copy")
    r = restore(env, legacy)
    assert r.returncode == 1 and "sidecar" in r.stderr and "INCOMPLETE" in r.stderr and sha(env["db"]) == before


def _fake_systemctl(tmp_path, stop_rc=0, state="inactive"):
    f = tmp_path / "fake-systemctl"
    f.write_text(f"#!/bin/bash\ncase \"$1\" in stop) exit {stop_rc};; is-active) echo {state}; exit 3;; esac\nexit 0\n")
    f.chmod(0o755)
    return str(f)


def test_restore_aborts_when_service_stop_fails_or_is_unconfirmed(env):
    assert backup(env).returncode == 0
    (xz,) = published(env)
    before = sha(env["db"])
    for rc, state in ((1, "inactive"), (0, "active"), (0, "activating")):
        sysctl = _fake_systemctl(env["tmp"], rc, state)
        r = run("restore", str(xz), "--db", env["db"], "--backup-dir", env["bdir"], "--systemctl", sysctl, "--allow-partial-process-scan")
        assert r.returncode == 1, (rc, state)
        assert sha(env["db"]) == before
    assert not list(Path(env["bdir"]).glob("pre_restore_*"))


def test_restore_with_confirmed_stop_succeeds_and_never_starts_the_service(env):
    assert backup(env).returncode == 0
    (xz,) = published(env)
    log = env["tmp"] / "calls.log"
    f = env["tmp"] / "fake-systemctl"
    f.write_text(f"#!/bin/bash\necho \"$1\" >> {log}\ncase \"$1\" in is-active) echo inactive; exit 3;; esac\nexit 0\n"); f.chmod(0o755)
    r = run("restore", str(xz), "--db", env["db"], "--backup-dir", env["bdir"], "--systemctl", str(f), "--allow-partial-process-scan")
    assert r.returncode == 0, r.stderr
    assert log.read_text().split() == ["stop", "is-active"], "no start / kill call is ever made"


def test_restore_refuses_while_another_connection_holds_the_database(env):
    assert backup(env).returncode == 0
    (xz,) = published(env)
    before = sha(env["db"])
    holder = sqlite3.connect(env["db"], isolation_level=None); holder.execute("BEGIN IMMEDIATE")
    try:
        r = restore(env, xz)
    finally:
        holder.execute("ROLLBACK"); holder.close()
    assert r.returncode == 1 and "in use" in r.stderr
    assert sha(env["db"]) == before


def test_restore_requires_explicit_quiescence_confirmation_without_service_control(env):
    assert backup(env).returncode == 0
    (xz,) = published(env)
    r = run("restore", str(xz), "--db", env["db"], "--backup-dir", env["bdir"], "--no-service-control")
    assert r.returncode == 1 and "confirm-quiescent" in r.stderr


def test_corrupt_current_database_requires_explicit_declaration(env):
    assert backup(env).returncode == 0
    (xz,) = published(env)
    original = rows(decompress(xz, env["tmp"] / "o.db"))
    Path(env["db"]).write_bytes(b"CORRUPT" * 1000)
    assert restore(env, xz).returncode == 1, "an unverifiable pre-restore snapshot aborts by default"
    assert Path(env["db"]).read_bytes() == b"CORRUPT" * 1000
    r = restore(env, xz, "--current-db-known-corrupt")
    assert r.returncode == 0, r.stderr
    assert rows(env["db"]) == original
    q = list((Path(env["bdir"]) / "quarantine").iterdir())[0]
    assert (q / "live.db").read_bytes() == b"CORRUPT" * 1000, "raw corrupt original preserved for forensics"


def test_end_to_end_backup_mutate_restore_rehearsal(env):
    assert backup(env).returncode == 0
    (xz,) = published(env)
    snapshot_rows = rows(decompress(xz, env["tmp"] / "o.db"))
    conn = sqlite3.connect(env["db"]); conn.execute("UPDATE t SET v='changed'"); conn.commit(); conn.close()
    assert restore(env, xz).returncode == 0
    assert rows(env["db"]) == snapshot_rows
    conn = sqlite3.connect(env["db"]); conn.execute("PRAGMA journal_mode=WAL"); conn.execute("INSERT INTO t(v) VALUES ('after')"); conn.commit()
    assert conn.execute("SELECT count(*) FROM t").fetchone()[0] == len(snapshot_rows) + 1
    conn.close()


# ── scripts / units: structural guarantees ──────────────────────────────────────────────────────────────────────────
def test_scripts_have_no_unsafe_primitives_and_keep_their_names():
    for name in ("backup.sh", "restore.sh"):
        text = (ROOT / "deploy" / "scripts" / name).read_text()
        code = "\n".join(l for l in text.splitlines() if not l.lstrip().startswith("#"))
        assert "pkill" not in code and "kill " not in code
        assert "export $(" not in code and "xargs" not in code
        assert not re.search(r"\bcp\b", code) and "systemctl start" not in code
        assert "finco_db_tool.py" in code
        assert subprocess.run(["bash", "-n", str(ROOT / "deploy" / "scripts" / name)]).returncode == 0
    tool = TOOL.read_text()
    assert not re.search(r"os\.kill|['\"]pkill|['\"]killall|os\.system|shell=True", tool)
    assert "shutil.copy(" not in tool.replace("shutil.copyfile(staged", "")      # only the validated staged file is ever copied


def test_timer_and_service_units_are_a_daily_persistent_oneshot_within_the_existing_sandbox():
    svc = (ROOT / "deploy" / "systemd" / "finco-backup.service").read_text()
    tmr = (ROOT / "deploy" / "systemd" / "finco-backup.timer").read_text()
    web = (ROOT / "deploy" / "systemd" / "finco-web.service").read_text()
    assert "Type=oneshot" in svc and "User=finco" in svc and "EnvironmentFile=/opt/finco_protocol/.env" in svc
    assert "OnCalendar=*-*-* " in tmr and "Persistent=true" in tmr and "Unit=finco-backup.service" in tmr and "WantedBy=timers.target" in tmr
    rw = lambda t: set(re.search(r"^ReadWritePaths=(.*)$", t, re.M).group(1).replace("-", "").split())
    assert rw(svc) <= rw(web), "backup sandbox is never wider than the web service sandbox"
    assert "ProtectSystem=strict" in svc and "NoNewPrivileges=true" in svc and "PrivateNetwork=true" in svc


# ── in-app module (API-compatible helpers) ──────────────────────────────────────────────────────────────────────────
@pytest.fixture
def app_backup(tmp_path, monkeypatch):
    from app.persistence import backup_restore as br
    db = tmp_path / "app.db"
    make_db(str(db), rows=400)
    monkeypatch.setattr(br, "DB_PATH", str(db))
    monkeypatch.setattr(br, "BACKUP_DIR", str(tmp_path / "bk"))
    return br, db, tmp_path


def test_in_app_backup_is_a_single_consistent_file_without_sidecars(app_backup):
    br, db, tmp = app_backup
    holder = sqlite3.connect(str(db)); holder.execute("PRAGMA journal_mode=WAL"); holder.execute("INSERT INTO t(v) VALUES ('in-wal')"); holder.commit()
    meta = br.create_sqlite_backup()
    holder.close()
    names = os.listdir(br.get_backup_dir())
    assert names == [meta.filename], names
    assert len(rows(meta.backup_path)) == 401 and meta.sha256 == sha(meta.backup_path)
    assert stat.S_IMODE(os.stat(meta.backup_path).st_mode) == 0o600
    assert br.validate_sqlite_backup(meta.backup_path)[0]


def test_in_app_validation_is_a_real_integrity_check_not_a_header_check(app_backup):
    br, db, tmp = app_backup
    meta = br.create_sqlite_backup()
    data = bytearray(Path(meta.backup_path).read_bytes()); data[8192:8192 + 600] = b"\xff" * 600
    bad = tmp / "bad.db"; bad.write_bytes(bytes(data))
    assert bytes(data[:16]).startswith(b"SQLite format 3\x00")
    ok, why = br.validate_sqlite_backup(str(bad))
    assert not ok, why


def test_in_app_restore_is_retired_and_fails_closed(app_backup):
    br, db, tmp = app_backup
    meta = br.create_sqlite_backup()
    before = sha(str(db))
    ok, msg = br.restore_sqlite_backup(meta.filename)
    assert not ok and "restore.sh" in msg and sha(str(db)) == before


def test_in_app_default_backup_dir_matches_readiness_and_is_a_service_writable_path():
    from app import observability
    from app.persistence import backup_restore as br
    readiness_default = str(Path(observability.__file__).resolve().parent.parent / "data" / "backups" / "sqlite")
    assert os.path.abspath(br.DEFAULT_BACKUP_DIR) == os.path.abspath(readiness_default)
    web = (ROOT / "deploy" / "systemd" / "finco-web.service").read_text()
    assert "/opt/finco_protocol/data" in web                                           # data/ is inside ReadWritePaths


def test_in_app_prune_never_deletes_when_the_newest_auto_backup_is_invalid(app_backup):
    br, db, tmp = app_backup
    meta = br.create_sqlite_backup()
    d = Path(br.get_backup_dir())
    for i in range(12):
        f = d / f"auto_finco_runs_{i:02d}.db"; f.write_bytes(Path(meta.backup_path).read_bytes()); os.utime(f, (1_000_000 + i, 1_000_000 + i))
    (d / "auto_finco_runs_99.db").write_bytes(b"SQLite format 3\x00" + b"\0" * 100)          # newest, invalid
    os.utime(d / "auto_finco_runs_99.db", (2_000_000, 2_000_000))
    assert br.prune_auto_backups(10) == 0 and len(list(d.glob("auto_finco_runs_*.db"))) == 13


# ── reviewer-driven hardening (FINCO49A review) ─────────────────────────────────────────────────────────────────────
def test_restore_refuses_an_idle_wal_connection_held_by_another_process(env):
    """An idle connection holds no lock, so only the /proc holder scan can see it; replacing the file under it would lose writes."""
    assert backup(env).returncode == 0
    (xz,) = published(env)
    before = sha(env["db"])
    code = ("import sqlite3,sys;c=sqlite3.connect(sys.argv[1]);c.execute('PRAGMA journal_mode=WAL');c.execute(\"INSERT INTO t(v) VALUES('idle')\");"
            "c.commit();print('ready',flush=True);sys.stdin.read()")
    child = subprocess.Popen([sys.executable, "-c", code, env["db"]], stdin=subprocess.PIPE, stdout=subprocess.PIPE, text=True)
    try:
        assert child.stdout.readline().strip() == "ready"
        r = restore(env, xz)
    finally:
        child.stdin.close(); child.wait(timeout=10)
    assert r.returncode == 1 and "in use" in r.stderr
    assert sha(env["db"]) == before or len(rows(env["db"])) == 51      # only the child's own committed row, never replaced
    assert not list(Path(env["bdir"]).glob("pre_restore_*"))


def test_holder_scan_fails_closed_when_proc_is_unreadable_unless_rehearsal_is_explicit(monkeypatch, tmp_path):
    tool = _load_tool()
    real = os.listdir
    monkeypatch.setattr(os, "listdir", lambda p: (_ for _ in ()).throw(PermissionError()) if str(p) == "/proc" else real(p))
    with pytest.raises(tool.ToolError):
        tool._open_holders(str(tmp_path / "x.db"))
    monkeypatch.setattr(os, "listdir", real)

    def deny_other_fds(p):
        if re.fullmatch(r"/proc/\d+/fd", str(p)) and not str(p).startswith(f"/proc/{os.getpid()}/"):
            raise PermissionError()
        return real(p)
    monkeypatch.setattr(os, "listdir", deny_other_fds)
    with pytest.raises(tool.ToolError):
        tool._open_holders(str(tmp_path / "x.db"))
    assert tool._open_holders(str(tmp_path / "x.db"), allow_partial=True) == []


def test_restore_does_not_run_concurrently_with_a_backup(env):
    import fcntl
    assert backup(env).returncode == 0
    (xz,) = published(env)
    before = sha(env["db"])
    fd = os.open(os.path.join(env["bdir"], ".backup.lock"), os.O_RDWR)
    fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
    try:
        r = restore(env, xz)
    finally:
        os.close(fd)
    assert r.returncode == 1 and "backup is running" in r.stderr and sha(env["db"]) == before


def test_future_dated_backup_names_are_ignored_by_status_and_retention(env):
    assert backup(env).returncode == 0
    (real,) = published(env)
    fut = _age(env, real, "29990101_000000_000000")
    s = run("status", "--db", env["db"], "--backup-dir", env["bdir"])
    assert s.returncode == 0
    info = json.loads(s.stdout)
    assert info["newest"] == real.name and info["future_dated_ignored"] == 1 and info["age_hours"] >= 0
    olds = [_age(env, real, f"2026010{d}_020000_000000") for d in range(1, 5)]
    assert backup(env, "--retention-days", "30", "--min-keep", "2").returncode == 0
    assert fut.exists(), "a future-dated file is never pruned (and never counted as a retained backup)"
    assert not any(o.exists() for o in olds), "old, beyond min-keep, pruned after the new verified backup"
    assert real.exists()


def test_stale_isolation_directories_from_a_killed_run_are_swept(env):
    Path(env["bdir"]).mkdir(mode=0o700)
    for name in (".verify-abc", ".restore-iso-xyz"):
        d = Path(env["bdir"]) / name; d.mkdir(); (d / "x.db").write_bytes(b"0" * 100)
        old = time.time() - 3 * 86400; os.utime(d, (old, old))
    fresh = Path(env["bdir"]) / ".restore-iso-fresh"; fresh.mkdir()
    assert backup(env).returncode == 0
    names = {p.name for p in Path(env["bdir"]).iterdir()}
    assert ".verify-abc" not in names and ".restore-iso-xyz" not in names and ".restore-iso-fresh" in names


def test_timestamps_have_microsecond_resolution_and_are_unique():
    tool = _load_tool()
    stamps = [tool.uniq_ts() for _ in range(200)]
    assert all(re.fullmatch(r"\d{8}_\d{6}_\d{6}", s) for s in stamps)
    assert len(set(stamps)) > 100, "successive calls differ (microsecond clock), so quarantine/pre-restore names do not collide"


def test_the_tool_runs_from_a_copy_outside_the_repository(tmp_path, env):
    """Operator step 'download one file to /tmp and run it' must work (no repository layout assumed)."""
    lone = tmp_path / "x" / "finco_db_tool.py"
    lone.parent.mkdir()
    lone.write_bytes(TOOL.read_bytes())
    r = subprocess.run([sys.executable, str(lone), "backup", "--db", env["db"], "--backup-dir", env["bdir"]], capture_output=True, text=True,
                       env={k: v for k, v in os.environ.items() if not k.startswith("FINCO_")})
    assert r.returncode == 0, r.stderr
    assert len(published(env)) == 1


# ── privilege-escalation hardening (third review): root must never follow symlinks planted in the service-writable backup dir ──
def test_restore_refuses_a_symlinked_quarantine_directory_and_a_planted_pre_restore_symlink(env):
    assert backup(env).returncode == 0
    (xz,) = published(env)
    before = sha(env["db"])
    elsewhere = env["tmp"] / "elsewhere"; elsewhere.mkdir()
    (Path(env["bdir"]) / "quarantine").symlink_to(elsewhere)
    r = restore(env, xz)
    assert r.returncode == 1 and "symlink" in r.stderr and sha(env["db"]) == before
    assert list(elsewhere.iterdir()) == [], "nothing was written through the symlink"
    (Path(env["bdir"]) / "quarantine").unlink()
    # a dangling pre_restore_<ts> symlink would make sqlite create the target through it: it must be refused, target never created
    tool = _load_tool()
    monkeypatch_ts = "20261128_000000_000001"
    tool.uniq_ts = lambda: monkeypatch_ts
    victim = env["tmp"] / "would-be-created-by-root"
    (Path(env["bdir"]) / f"pre_restore_{monkeypatch_ts}.db").symlink_to(victim)
    rc = tool.main(["restore", str(xz), "--db", env["db"], "--backup-dir", env["bdir"], "--no-service-control", "--confirm-quiescent",
                    "--allow-partial-process-scan"])
    assert rc == 1 and not victim.exists() and sha(env["db"]) == before


def test_restore_refuses_symlinked_database_or_sidecars_and_copies_nothing_secret(env):
    """Third-review HIGH: a finco-planted `<db>-wal -> /root-only-file` must never be copied into a finco-readable quarantine."""
    assert backup(env).returncode == 0
    (xz,) = published(env)
    secret = env["tmp"] / "root-only-secret"; secret.write_text("TOP-SECRET"); secret.chmod(0o600)
    live = Path(env["db"])
    for sfx in ("-wal", "-shm", "-journal"):
        link = live.parent / ("live.db" + sfx)
        link.symlink_to(secret)
        for extra in ((), ("--current-db-known-corrupt",)):
            before = sha(env["db"])
            r = restore(env, xz, *extra)
            assert r.returncode == 1 and "symlink" in r.stderr, (sfx, extra, r.stderr)
            assert sha(env["db"]) == before
            q = Path(env["bdir"]) / "quarantine"
            assert not q.exists() or not any("SECRET" in p.read_text(errors="ignore") for p in q.rglob("*") if p.is_file())
        link.unlink()
    # a symlinked database file itself is refused too
    real = env["tmp"] / "real.db"; live.rename(real); live.symlink_to(real)
    r = restore(env, xz)
    assert r.returncode == 1 and "symlink" in r.stderr and real.exists()


def test_quarantine_copy_is_byte_exact_and_private(env):
    assert backup(env).returncode == 0
    (xz,) = published(env)
    live = Path(env["db"]); (live.parent / "live.db-wal").write_bytes(b"W" * 5000)
    orig = live.read_bytes()
    assert restore(env, xz).returncode == 0
    (q,) = list((Path(env["bdir"]) / "quarantine").iterdir())
    assert (q / "live.db").read_bytes() == orig and (q / "live.db-wal").read_bytes() == b"W" * 5000
    assert all(stat.S_IMODE(p.stat().st_mode) == 0o600 for p in q.iterdir())


# ── privilege model (fifth review): root never writes inside service-writable directories ──────────────────────────────────
def test_lock_file_symlink_is_refused(env):
    tool = _load_tool()
    victim = env["tmp"] / "other-file"; victim.write_text("x")
    Path(env["bdir"]).mkdir(mode=0o700)
    (Path(env["bdir"]) / ".backup.lock").symlink_to(victim)
    with pytest.raises(tool.ToolError):
        tool.open_backup_lock(env["bdir"])
    assert victim.read_text() == "x"
    with pytest.raises(tool.BusyError):                         # a second holder is busy, not a crash
        (Path(env["bdir"]) / ".backup.lock").unlink()
        fd1 = tool.open_backup_lock(env["bdir"])
        try:
            tool.open_backup_lock(env["bdir"])
        finally:
            os.close(fd1)


def test_the_source_never_changes_ownership_by_path_and_root_work_is_confined_to_a_forked_owner_child():
    """Structural guard: the escalation class (root chown/chmod/open by path inside finco-writable dirs) is removed by design."""
    src = TOOL.read_text()
    assert not re.search(r"os\.(chown|lchown|fchown)\(", src), "no ownership changes at all: files are created by the owner itself"
    assert "def _run_as_owner" in src and "os.setresuid" in src and "os.setresgid" in src and "os.setgroups([])" in src
    assert "_run_as_owner(lambda: _restore_as_owner" in src and "_run_as_owner(lambda: _backup_body" in src


def test_owner_of_refuses_a_symlinked_database_and_uses_the_directory_when_the_database_is_missing(env):
    tool = _load_tool()
    d = os.path.dirname(env["db"])
    st = os.stat(env["db"])
    assert tool._owner_of(env["db"], d) == (st.st_uid, st.st_gid)
    missing = os.path.join(d, "absent.db")
    if os.geteuid() == 0 and os.stat(d).st_uid == 0:
        with pytest.raises(tool.ToolError):                      # root never takes uid 0 from a directory when there is no database
            tool._owner_of(missing, d)
    else:
        assert tool._owner_of(missing, d) == (os.stat(d).st_uid, os.stat(d).st_gid)
    link = env["tmp"] / "dblink.db"; link.symlink_to(env["db"])
    with pytest.raises(tool.ToolError):
        tool._owner_of(str(link), str(env["tmp"]))


def test_run_as_owner_runs_inline_when_not_root_and_drops_privileges_in_a_child_when_root():
    tool = _load_tool()
    if os.geteuid() != 0:
        assert tool._run_as_owner(lambda: 7, 1000, 1000) == 7          # inline: nothing to drop
        return
    # root host (the rehearsal artefact): the child really is uid/gid 1000 with no supplementary groups and cannot regain root
    probe = lambda: 0 if (os.geteuid(), os.getegid(), os.getuid(), os.getgroups()) == (1000, 1000, 1000, []) else 9
    assert tool._run_as_owner(probe, 1000, 1000) == 0

    def regain():
        try:
            os.setuid(0)
        except PermissionError:
            return 0
        return 5
    assert tool._run_as_owner(regain, 1000, 1000) == 0
    assert tool._run_as_owner(lambda: 3, 1000, 1000) == 3              # the child's exit status is returned


def test_restore_stages_in_a_private_directory_outside_the_backup_dir_and_cleans_up(env):
    assert backup(env).returncode == 0
    (xz,) = published(env)
    before = set(os.listdir(tempfile_dir := os.environ.get("TMPDIR", "/tmp")))
    assert restore(env, xz).returncode == 0
    assert not [n for n in os.listdir(env["bdir"]) if n.startswith((".restore-iso-", ".verify-"))], "no staging inside the service-writable backup dir"
    assert not [n for n in set(os.listdir(tempfile_dir)) - before if n.startswith("finco-restore-")], "root-private staging dir removed"


# ── sixth review: single-open reads of service-supplied files; root-owned database ───────────────────────────────────────────
def test_backup_is_read_through_one_descriptor_so_a_swapped_path_cannot_redirect_root(env):
    """Root must never re-open the backup by path: a symlink swapped in after the first open must not change what is read."""
    tool = _load_tool()
    assert backup(env).returncode == 0
    (xz,) = published(env)
    original = lzma.open(xz, "rb").read()
    other = env["tmp"] / "other-secret.db"
    c = sqlite3.connect(str(other)); c.execute("create table t(i integer primary key, v text)"); c.execute("insert into t(v) values('SECRET')"); c.commit(); c.close()
    f = tool._open_regular(str(xz))
    try:
        xz.rename(str(xz) + ".moved"); xz.symlink_to(other)           # the swap, after the first open
        assert tool.sha256_fileobj(f) == sha(str(xz) + ".moved")
        out = tool._decompress_fileobj(f, str(env["tmp"] / "cand.db"))
    finally:
        f.close()
    assert Path(out).read_bytes() == original and b"SECRET" not in Path(out).read_bytes()
    with pytest.raises(tool.ToolError):                              # and a path that is a symlink is refused outright
        tool._open_regular(str(xz))


def test_open_regular_refuses_fifos_without_blocking_and_manifest_reading_is_capped(env):
    tool = _load_tool()
    fifo = env["tmp"] / "fifo"; os.mkfifo(str(fifo))
    with pytest.raises(tool.ToolError):
        tool._open_regular(str(fifo))
    target = env["tmp"] / "b.db.xz"; target.write_bytes(b"x")
    man = Path(str(target) + ".manifest.json"); man.write_bytes(b"{" + b"0" * (2 << 20))
    with pytest.raises(tool.ToolError):
        tool.read_manifest(str(target))
    man.unlink(); man.symlink_to(env["db"])
    with pytest.raises(tool.ToolError):
        tool.read_manifest(str(target))
    man.unlink(); assert tool.read_manifest(str(target)) is None


def test_restore_refuses_a_symlinked_backup_given_on_the_command_line(env):
    assert backup(env).returncode == 0
    (xz,) = published(env)
    other = env["tmp"] / "rootonly.db"
    c = sqlite3.connect(str(other)); c.execute("create table t(i integer primary key, v text)"); c.execute("insert into t(v) values('SECRET')"); c.commit(); c.close()
    link = env["tmp"] / "swapped.db.xz"; link.symlink_to(other)
    r = restore(env, link)
    assert r.returncode == 1 and "symlink" in r.stderr
    assert b"SECRET" not in Path(env["db"]).read_bytes()


def test_a_root_owned_database_is_refused_when_its_directories_are_writable_by_others(env, monkeypatch):
    tool = _load_tool()
    monkeypatch.setattr(tool.os, "geteuid", lambda: 0)
    shared = env["tmp"] / "shared"; shared.mkdir(); shared.chmod(0o777)
    with pytest.raises(tool.ToolError):
        tool._run_as_owner(lambda: 0, 0, 0, dirs=[str(shared)])
    link = env["tmp"] / "lnk"; link.symlink_to(shared)
    with pytest.raises(tool.ToolError):
        tool._run_as_owner(lambda: 0, 0, 0, dirs=[str(link)])
    assert tool._nearest_existing(str(shared / "does" / "not" / "exist")) == str(shared)


def test_staging_dir_must_be_root_private_when_root(env, monkeypatch):
    tool = _load_tool()
    assert backup(env).returncode == 0
    (xz,) = published(env)
    loose = env["tmp"] / "loose"; loose.mkdir(); loose.chmod(0o777)
    args = tool.build_parser().parse_args(["restore", str(xz), "--db", env["db"], "--backup-dir", env["bdir"], "--staging-dir", str(loose),
                                             "--no-service-control", "--confirm-quiescent", "--allow-partial-process-scan"])
    monkeypatch.setattr(tool.os, "geteuid", lambda: 0)
    with pytest.raises(tool.ToolError, match="staging-dir"):
        tool.cmd_restore(args)


# ── seventh review: configuration trust and parents ────────────────────────────────────────────────────────────────────────
def test_root_refuses_an_env_file_that_the_service_user_could_have_written(env, monkeypatch):
    tool = _load_tool()
    envfile = env["tmp"] / "dot.env"
    envfile.write_text(f"FINCO_DB_PATH={env['db']}\nFINCO_BACKUP_DIR={env['bdir']}\n")
    envfile.chmod(0o666)
    monkeypatch.setattr(tool.os, "geteuid", lambda: 0)
    with pytest.raises(tool.ToolError, match="env file"):
        tool.parse_env_file(str(envfile))
    envfile.chmod(0o640)
    if os.stat(envfile).st_uid != 0:                              # owned by a non-root user: refused as well
        with pytest.raises(tool.ToolError, match="env file"):
            tool.parse_env_file(str(envfile))
    else:
        assert tool.parse_env_file(str(envfile))["FINCO_DB_PATH"] == env["db"]
    # explicit --db/--backup-dir never read the env file at all
    ns = tool.build_parser().parse_args(["backup", "--db", env["db"], "--backup-dir", env["bdir"], "--env-file", str(envfile)])
    envfile.chmod(0o666)
    assert tool.resolve_config(ns)["db"] == env["db"]
    link = env["tmp"] / "dot.env.lnk"; link.symlink_to(envfile)
    monkeypatch.setattr(tool.os, "geteuid", os.geteuid)
    with pytest.raises(tool.ToolError, match="symlink"):         # a symlinked env file is never followed, and says why
        tool.parse_env_file(str(link))


def test_root_safe_dirs_check_walks_every_parent(env, monkeypatch):
    """The leaf looks perfectly root-owned (stat faked); only its PARENT is world-writable: the walk must still refuse."""
    tool = _load_tool()
    loose = env["tmp"] / "loose"; loose.mkdir(); loose.chmod(0o777)
    inner = loose / "inner"; inner.mkdir(); inner.chmod(0o755)
    real = os.lstat

    def fake(p, *a, **k):
        st = real(p, *a, **k)
        if str(p) == str(inner):                                   # root-owned, 0755, not a symlink
            return os.stat_result((0o40755, st.st_ino, st.st_dev, st.st_nlink, 0, 0, st.st_size, st.st_atime, st.st_mtime, st.st_ctime))
        return st
    monkeypatch.setattr(tool.os, "lstat", fake)
    with pytest.raises(tool.ToolError):
        tool._require_root_safe_dirs([str(inner)])


def test_a_failure_after_the_service_stop_always_says_the_service_was_left_stopped(env):
    assert backup(env).returncode == 0
    (xz,) = published(env)
    import fcntl
    sysctl = _fake_systemctl(env["tmp"], 0, "inactive")
    fd = os.open(os.path.join(env["bdir"], ".backup.lock"), os.O_RDWR)
    fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)                 # lock held => the owner phase fails AFTER the (fake) stop
    try:
        r = run("restore", str(xz), "--db", env["db"], "--backup-dir", env["bdir"], "--systemctl", sysctl, "--allow-partial-process-scan")
    finally:
        os.close(fd)
    assert r.returncode == 1 and "STOPPED" in r.stderr
    r2 = restore(env, xz, "--current-db-known-corrupt")            # service control disabled: never claims it stopped anything
    assert "STOPPED" not in r2.stderr


def test_a_corrupt_gzip_is_reported_as_a_refusal_not_an_unexpected_error(env):
    import zlib
    good = gzip.compress(b"x" * 5000)
    bad = env["tmp"] / "bad.db.gz"; bad.write_bytes(good[:10] + b"\xff" * 64)      # valid gzip header, invalid deflate data
    with pytest.raises(zlib.error):
        gzip.decompress(bad.read_bytes())                            # precondition: this really raises zlib.error
    r = restore(env, bad)
    assert r.returncode == 1 and "unexpected" not in r.stderr and "could not be decompressed" in r.stderr


# ══ eighth-pass bounded corrections (PR #491 final restore-safety correction) ════════════════════════════════════════════════
# F1 stage+verify the replacement BEFORE touching sidecars, with rollback; F2 service-state reporting on every post-stop failure;
# F3 manifest database digest checked before the stop, publish order, status/retention count complete backups only.
import errno as _errno


def _crash_image_db(dir_path):
    """A live set whose last committed row exists ONLY in the -wal file (crash image taken while a second connection pinned the WAL)."""
    live = os.path.join(str(dir_path), "live.db")
    c = sqlite3.connect(live); c.execute("PRAGMA journal_mode=WAL")
    c.execute("CREATE TABLE t (id INTEGER PRIMARY KEY AUTOINCREMENT, v TEXT)")
    c.executemany("INSERT INTO t(v) VALUES (?)", [("live",)] * 10); c.commit()
    c.execute("PRAGMA wal_checkpoint(TRUNCATE)")
    c2 = sqlite3.connect(live); c2.execute("SELECT 1 FROM t LIMIT 1").fetchall()
    c.execute("INSERT INTO t(v) VALUES ('WAL-RESIDENT-COMMITTED')"); c.commit()
    img = os.path.join(str(dir_path), "_img"); os.makedirs(img)
    for sfx in ("", "-wal", "-shm"):
        if os.path.exists(live + sfx):
            shutil.copy2(live + sfx, os.path.join(img, "live.db" + sfx))
    c2.close(); c.close()
    for sfx in ("", "-wal", "-shm"):
        if os.path.exists(live + sfx):
            os.unlink(live + sfx)
    for sfx in ("", "-wal", "-shm"):
        if os.path.exists(os.path.join(img, "live.db" + sfx)):
            shutil.copy2(os.path.join(img, "live.db" + sfx), live + sfx)
    return live


def _logical_rows(live):
    """Committed rows as an ordinary open would see them (WAL replayed), read from a COPY so the live set is never touched."""
    tmp = tempfile.mkdtemp(dir=os.path.dirname(live))
    try:
        for sfx in ("", "-wal", "-shm"):
            if os.path.exists(live + sfx):
                shutil.copy2(live + sfx, os.path.join(tmp, "x.db" + sfx))
        c = sqlite3.connect(os.path.join(tmp, "x.db"))
        try:
            return c.execute("SELECT id, v FROM t ORDER BY id").fetchall()
        finally:
            c.close()
    finally:
        shutil.rmtree(tmp, ignore_errors=True)


def _fd_name(fd):
    try:
        return os.readlink(f"/proc/self/fd/{fd}")
    except OSError:
        return ""


@pytest.fixture
def wal_case(env):
    """A real backup (of the fixture DB) plus a live DB whose newest committed row lives only in its WAL."""
    assert backup(env).returncode == 0
    (xz,) = published(env)
    live_dir = env["tmp"] / "wal_live"; live_dir.mkdir()
    live = _crash_image_db(live_dir)
    rows_before = _logical_rows(live)
    assert any(v == "WAL-RESIDENT-COMMITTED" for _, v in rows_before) and os.path.getsize(live + "-wal") > 0
    return {"xz": xz, "live": live, "rows_before": rows_before, "bdir": env["bdir"], "tmp": env["tmp"], "env": env}


def _inproc_restore(tool, wc, *extra):
    return tool.main(["restore", str(wc["xz"]), "--db", wc["live"], "--backup-dir", wc["bdir"], "--no-service-control", "--confirm-quiescent",
                      "--allow-partial-process-scan", *extra])


def _assert_old_state_recoverable(wc):
    assert _logical_rows(wc["live"]) == wc["rows_before"], "committed pre-restore state (incl. the WAL-resident row) must be intact"
    pre = list(Path(wc["bdir"]).glob("pre_restore_*.db"))
    assert len(pre) == 1 and _logical_rows_of_file(str(pre[0])) == wc["rows_before"], "verified pre-restore snapshot holds the committed state"
    assert not [p for p in Path(wc["live"]).parent.iterdir() if p.name.startswith(".restore-") and p.name.endswith(".tmp")], "no staged temp left"


def _logical_rows_of_file(path):
    c = sqlite3.connect(f"file:{path}?mode=ro&immutable=1", uri=True)
    try:
        return c.execute("SELECT id, v FROM t ORDER BY id").fetchall()
    finally:
        c.close()


@pytest.mark.parametrize("fault", ["enospc_on_staged_write", "eio_on_staged_fsync", "replace_fails", "staged_integrity_fails"])
def test_f1_every_injected_failure_keeps_the_committed_pre_restore_state_recoverable(wal_case, monkeypatch, capsys, fault):
    tool = _load_tool()
    real_write, real_fsync, real_replace, real_integrity = tool.os.write, tool.os.fsync, tool.os.replace, tool.integrity_ok
    if fault == "enospc_on_staged_write":
        monkeypatch.setattr(tool.os, "write", lambda fd, d: (_ for _ in ()).throw(OSError(_errno.ENOSPC, "x")) if ".restore-" in _fd_name(fd) else real_write(fd, d))
    elif fault == "eio_on_staged_fsync":
        monkeypatch.setattr(tool.os, "fsync", lambda fd: (_ for _ in ()).throw(OSError(_errno.EIO, "x")) if ".restore-" in _fd_name(fd) else real_fsync(fd))
    elif fault == "replace_fails":
        monkeypatch.setattr(tool.os, "replace", lambda a, b, *k: (_ for _ in ()).throw(OSError(_errno.EIO, "x")) if str(b) == wal_case["live"] else real_replace(a, b, *k))
    else:
        monkeypatch.setattr(tool, "integrity_ok", lambda p: (False, "injected") if ".restore-" in str(p) else real_integrity(p))
    rc = _inproc_restore(tool, wal_case)
    assert rc == 1, "an injected failure must never look like a successful restore"
    _assert_old_state_recoverable(wal_case)


def test_f1_after_a_failed_attempt_a_clean_retry_restores_exactly_the_backup(wal_case, monkeypatch):
    tool = _load_tool()
    real_write = tool.os.write
    monkeypatch.setattr(tool.os, "write", lambda fd, d: (_ for _ in ()).throw(OSError(_errno.ENOSPC, "x")) if ".restore-" in _fd_name(fd) else real_write(fd, d))
    assert _inproc_restore(tool, wal_case) == 1
    monkeypatch.undo()
    expected = _logical_rows_of_file(decompress(wal_case["xz"], wal_case["tmp"] / "expected.db"))
    assert _inproc_restore(_load_tool(), wal_case) == 0
    assert _logical_rows(wal_case["live"]) == expected


def test_f1_sidecars_are_untouched_when_staging_fails(env, monkeypatch):
    """The ordering witness: a sidecar present at the replacement phase must still be there if the replacement could not be staged."""
    assert backup(env).returncode == 0
    (xz,) = published(env)
    tool = _load_tool()
    live = Path(env["db"]); bdir = env["bdir"]; planted = []
    real_fsync_dir, real_write = tool.fsync_dir, tool.os.write

    def hook(p):                                   # after the verified snapshot, before the replacement: a sidecar SQLite did not consume
        if os.path.abspath(p) == os.path.abspath(bdir) and not planted:
            (live.parent / "live.db-journal").write_bytes(b"UNCONSUMED" * 10); planted.append(1)
        return real_fsync_dir(p)
    monkeypatch.setattr(tool, "fsync_dir", hook)
    monkeypatch.setattr(tool.os, "write", lambda fd, d: (_ for _ in ()).throw(OSError(_errno.ENOSPC, "x")) if ".restore-" in _fd_name(fd) else real_write(fd, d))
    rc = tool.main(["restore", str(xz), "--db", str(live), "--backup-dir", bdir, "--no-service-control", "--confirm-quiescent", "--allow-partial-process-scan"])
    assert rc == 1 and planted
    assert (live.parent / "live.db-journal").read_bytes() == b"UNCONSUMED" * 10, "sidecar must survive a failed staging (it used to be unlinked first)"


def _plain_set(tmp_path, with_sidecars=("-wal", "-shm", "-journal")):
    d = tmp_path / "plain"; d.mkdir()
    db = d / "x.db"; db.write_bytes(b"OLD-DB")
    for sfx in with_sidecars:
        (d / ("x.db" + sfx)).write_bytes(("OLD" + sfx).encode())
    new = d / ".restore-new.tmp"; new.write_bytes(b"NEW-DB")
    return d, str(db), str(new)


def _snapshot(d):
    return {p.name: p.read_bytes() for p in sorted(Path(d).iterdir()) if p.is_file()}


def test_f1_replace_database_success_removes_sidecars_and_asides(tmp_path):
    tool = _load_tool()
    d, db, new = _plain_set(tmp_path)
    tool._replace_database(db, new, str(d), "TS")
    assert _snapshot(d) == {"x.db": b"NEW-DB"}


@pytest.mark.parametrize("fail_on", ["second_sidecar_rename", "database_replace"])
def test_f1_replace_database_rolls_back_to_the_exact_previous_set(tmp_path, monkeypatch, fail_on):
    tool = _load_tool()
    d, db, new = _plain_set(tmp_path)
    before = _snapshot(d)
    real_rename, real_replace = tool.os.rename, tool.os.replace
    n = {"renames": 0}

    def rename(a, b):
        if ".restore-aside-" in str(b):
            n["renames"] += 1
            if fail_on == "second_sidecar_rename" and n["renames"] == 2:
                raise OSError(_errno.EIO, "x")
        return real_rename(a, b)
    monkeypatch.setattr(tool.os, "rename", rename)
    if fail_on == "database_replace":
        monkeypatch.setattr(tool.os, "replace", lambda a, b, *k: (_ for _ in ()).throw(OSError(_errno.EIO, "x")) if str(b) == db else real_replace(a, b, *k))
    with pytest.raises(OSError):
        tool._replace_database(db, new, str(d), "TS")
    assert _snapshot(d) == before, "live set must be byte-identical to before (staged temp is the caller's to remove)"


def test_f1_rollback_failure_is_reported_loudly_and_never_as_success(tmp_path, monkeypatch):
    tool = _load_tool()
    d, db, new = _plain_set(tmp_path)
    real_rename, real_replace = tool.os.rename, tool.os.replace
    monkeypatch.setattr(tool.os, "replace", lambda a, b, *k: (_ for _ in ()).throw(OSError(_errno.EIO, "x")) if str(b) == db else real_replace(a, b, *k))
    monkeypatch.setattr(tool.os, "rename", lambda a, b: (_ for _ in ()).throw(OSError(_errno.EIO, "x")) if ".restore-aside-" not in str(b) else real_rename(a, b))
    with pytest.raises(tool.ToolError, match="rollback .* could not be completed") as ei:
        tool._replace_database(db, new, str(d), "TS")
    msg = str(ei.value)
    assert ".restore-aside-" in msg and "do NOT start the service" in msg and "pre-restore snapshot" in msg
    assert (d / "x.db").read_bytes() == b"OLD-DB", "the database itself was never replaced"


def test_f1_failure_after_the_rename_is_a_failure_not_a_success_and_keeps_the_asides(tmp_path, monkeypatch):
    tool = _load_tool()
    d, db, new = _plain_set(tmp_path)
    real_fsync_dir = tool.fsync_dir
    calls = {"n": 0}

    def fsync_dir(p):
        calls["n"] += 1
        if calls["n"] == 2:                                           # 1st = after the asides, 2nd = after the replace
            raise OSError(_errno.EIO, "x")
        return real_fsync_dir(p)
    monkeypatch.setattr(tool, "fsync_dir", fsync_dir)
    with pytest.raises(tool.ToolError, match="NOT a successful restore"):
        tool._replace_database(db, new, str(d), "TS")
    snap = _snapshot(d)
    assert snap["x.db"] == b"NEW-DB" and sum(n.endswith(".restore-aside-TS") for n in snap) == 3, "database replaced; old sidecars kept aside, nothing lost"


# ── F2 ────────────────────────────────────────────────────────────────────────────────────────────────────────────────────────────
def _svc_args(env, xz, sysctl, *extra):
    return ["restore", str(xz), "--db", env["db"], "--backup-dir", env["bdir"], "--systemctl", sysctl, "--allow-partial-process-scan", *extra]


def test_f2_oserror_and_unexpected_exceptions_after_the_stop_report_service_left_stopped_without_leaking_messages(env, monkeypatch, capsys):
    assert backup(env).returncode == 0
    (xz,) = published(env)
    sysctl = _fake_systemctl(env["tmp"], 0, "inactive")
    for exc in (OSError(_errno.EIO, "SECRET-PATH-/x/y"), RuntimeError("SECRET-DATA-123")):
        tool = _load_tool()
        real = tool.fsync_dir
        monkeypatch.setattr(tool, "fsync_dir", lambda p, e=exc: (_ for _ in ()).throw(e) if "quarantine" in str(p) else real(p))   # generic failure inside the owner child
        assert tool.main(_svc_args(env, xz, sysctl)) == 1
        err = capsys.readouterr().err
        assert "STOPPED" in err and "SECRET" not in err
        assert ("EIO" in err) if isinstance(exc, OSError) else ("RuntimeError" in err)
        monkeypatch.undo()


def test_f2_no_service_control_never_claims_the_service_was_stopped(env, monkeypatch, capsys):
    assert backup(env).returncode == 0
    (xz,) = published(env)
    tool = _load_tool(); real = tool.fsync_dir
    monkeypatch.setattr(tool, "fsync_dir", lambda p: (_ for _ in ()).throw(OSError(_errno.EIO, "x")) if os.path.abspath(p) == os.path.dirname(env["db"]) else real(p))
    assert tool.main(["restore", str(xz), "--db", env["db"], "--backup-dir", env["bdir"], "--no-service-control", "--confirm-quiescent", "--allow-partial-process-scan"]) == 1
    assert "STOPPED" not in capsys.readouterr().err


@pytest.mark.parametrize("mode", ["stop_rc1", "still_active", "systemctl_missing", "timeout"])
def test_f2_an_unproven_stop_is_reported_as_unknown_state(env, monkeypatch, capsys, mode):
    assert backup(env).returncode == 0
    (xz,) = published(env)
    tool = _load_tool()
    if mode == "stop_rc1":
        sysctl = _fake_systemctl(env["tmp"], 1, "inactive")
    elif mode == "still_active":
        sysctl = _fake_systemctl(env["tmp"], 0, "active")
    elif mode == "systemctl_missing":
        sysctl = str(env["tmp"] / "no-such-systemctl")
    else:
        sysctl = _fake_systemctl(env["tmp"], 0, "inactive")
        monkeypatch.setattr(tool, "_systemctl", lambda *a, **k: (_ for _ in ()).throw(subprocess.TimeoutExpired("systemctl", 1)))
    before = sha(env["db"])
    assert tool.main(_svc_args(env, xz, sysctl)) == 1
    assert "UNKNOWN" in capsys.readouterr().err and sha(env["db"]) == before


@pytest.mark.parametrize("child_code", [9, -9, 75])
def test_f2_a_failed_or_signalled_owner_child_never_leaves_a_bare_exit_status(env, monkeypatch, capsys, child_code):
    assert backup(env).returncode == 0
    (xz,) = published(env)
    tool = _load_tool()
    monkeypatch.setattr(tool, "_run_as_owner", lambda fn, uid, gid, dirs=(): child_code)
    assert tool.main(_svc_args(env, xz, _fake_systemctl(env["tmp"], 0, "inactive"))) == 1
    err = capsys.readouterr().err
    assert "restore_failed_after_stop" in err and "STOPPED" in err and f'"exit_status": {child_code}' in err


def test_f2_ctrl_c_after_the_stop_leaves_a_note_and_propagates(env, monkeypatch, capsys):
    assert backup(env).returncode == 0
    (xz,) = published(env)
    tool = _load_tool()
    monkeypatch.setattr(tool, "_run_as_owner", lambda fn, uid, gid, dirs=(): (_ for _ in ()).throw(KeyboardInterrupt()))
    with pytest.raises(KeyboardInterrupt):
        tool.main(_svc_args(env, xz, _fake_systemctl(env["tmp"], 0, "inactive")))
    assert "interrupted_after_stop" in capsys.readouterr().err


# ── F3 ────────────────────────────────────────────────────────────────────────────────────────────────────────────────────────────
def _rewrite_manifest(xz, **changes):
    man = Path(str(xz) + ".manifest.json"); m = json.loads(man.read_text())
    for k, v in changes.items():
        if v is None:
            m.pop(k, None)
        else:
            m[k] = v
    man.write_text(json.dumps(m))


@pytest.mark.parametrize("change", [{"database_sha256": "0" * 64}, {"database_sha256": None}, {"database_sha256": "xyz"}, {"database_bytes": 1}])
def test_f3_a_manifest_that_disagrees_with_the_decompressed_database_is_rejected_before_the_service_is_stopped(env, change):
    assert backup(env).returncode == 0
    (xz,) = published(env)
    _rewrite_manifest(xz, **change)
    before = sha(env["db"]); calls = env["tmp"] / "calls.log"
    f = env["tmp"] / "recording-systemctl"
    f.write_text("#!/bin/bash\necho \"$1\" >> " + str(calls) + "\ncase \"$1\" in is-active) echo inactive; exit 3;; esac\nexit 0\n")
    f.chmod(0o755)
    r = run("restore", str(xz), "--db", env["db"], "--backup-dir", env["bdir"], "--systemctl", str(f), "--allow-partial-process-scan")
    assert r.returncode == 1 and ("manifest" in r.stderr or "safety limit" in r.stderr)
    assert not calls.exists(), "the service must not be stopped for an input that fails manifest validation"
    assert sha(env["db"]) == before


def test_f3_manifest_is_published_before_the_archive_and_a_crash_between_leaves_no_complete_backup(env, monkeypatch):
    tool = _load_tool()
    real_replace = tool.os.replace
    monkeypatch.setattr(tool.os, "replace", lambda a, b, *k: (_ for _ in ()).throw(OSError(_errno.EIO, "x")) if str(b).endswith(".db.xz") else real_replace(a, b, *k))
    assert tool.main(["backup", "--db", env["db"], "--backup-dir", env["bdir"]]) == 1
    monkeypatch.undo()
    names = os.listdir(env["bdir"])
    assert [n for n in names if n.endswith(".db.xz.manifest.json")] and not [n for n in names if n.endswith(".db.xz")], "orphan manifest, no archive"
    assert run("status", "--db", env["db"], "--backup-dir", env["bdir"]).returncode == 1, "an orphan manifest is not a successful backup"
    man = [Path(env["bdir"]) / n for n in names if n.endswith(".manifest.json")][0]
    old = time.time() - 3 * 86400; os.utime(man, (old, old))
    assert backup(env).returncode == 0
    assert not man.exists(), "orphan manifests older than 24 h are swept"


def test_f3_status_and_retention_ignore_archives_without_a_complete_manifest(env):
    assert backup(env).returncode == 0
    (real,) = published(env)
    future_ok = datetime_name(minutes=5)
    inc = Path(env["bdir"]) / f"finco_runs_{future_ok}.db.xz"; inc.write_bytes(real.read_bytes())            # newest name, NO manifest (crash window / legacy)
    s = run("status", "--db", env["db"], "--backup-dir", env["bdir"])
    info = json.loads(s.stdout)
    assert s.returncode == 0 and info["newest"] == real.name and info["incomplete_archives_ignored"] == 1
    # retention: old COMPLETE backups beyond min-keep are pruned; the incomplete archive is neither counted nor deleted
    olds = [_age(env, real, f"2026010{d}_020000_000000") for d in range(1, 5)]
    assert backup(env, "--retention-days", "30", "--min-keep", "2").returncode == 0
    assert inc.exists() and not any(o.exists() for o in olds)
    # only incomplete archives => no successful backup at all
    for p in list(Path(env["bdir"]).glob("*.manifest.json")):
        p.unlink()
    s2 = run("status", "--db", env["db"], "--backup-dir", env["bdir"])
    assert s2.returncode == 1 and "COMPLETE" in s2.stderr


def datetime_name(minutes):
    from datetime import datetime, timedelta, timezone
    n = datetime.now(timezone.utc) + timedelta(minutes=minutes)
    return n.strftime("%Y%m%d_%H%M%S") + "_000001"


def test_f3_a_scheduled_backup_succeeds_only_if_the_published_pair_verifies(env, monkeypatch):
    tool = _load_tool()
    real = tool.verify_backup_file
    monkeypatch.setattr(tool, "verify_backup_file", lambda p, require_manifest=False: (_ for _ in ()).throw(tool.ToolError("injected")) if require_manifest else real(p))
    assert tool.main(["backup", "--db", env["db"], "--backup-dir", env["bdir"]]) == 1


# ── ninth pass: an interruption AFTER the rename must never pair old sidecars with the new database ───────────────────────────
@pytest.mark.parametrize("exc_type", [KeyboardInterrupt, OSError])
def test_f1_interruption_after_the_rename_never_restores_old_sidecars_next_to_the_new_database(tmp_path, monkeypatch, exc_type):
    tool = _load_tool()
    d, db, new = _plain_set(tmp_path)
    real_replace = tool.os.replace

    def replace_then_interrupt(a, b, *k):
        real_replace(a, b, *k)
        if str(b) == db:
            raise exc_type(_errno.EIO, "x") if exc_type is OSError else KeyboardInterrupt()
    monkeypatch.setattr(tool.os, "replace", replace_then_interrupt)
    with pytest.raises(tool.ToolError, match="NOT a successful restore"):
        tool._replace_database(db, new, str(d), "TS")
    snap = _snapshot(d)
    assert snap["x.db"] == b"NEW-DB"
    assert "x.db-wal" not in snap and "x.db-shm" not in snap and "x.db-journal" not in snap, "old sidecars must NOT be put back next to the new database"
    assert sum(n.endswith(".restore-aside-TS") for n in snap) == 3, "they are kept aside, nothing lost"


def test_f1_end_to_end_interruption_after_the_rename_reports_failure_and_old_state_stays_in_snapshot(wal_case, monkeypatch):
    tool = _load_tool()
    real_replace = tool.os.replace

    def replace_then_interrupt(a, b, *k):
        real_replace(a, b, *k)
        if str(b) == wal_case["live"]:
            raise KeyboardInterrupt()
    monkeypatch.setattr(tool.os, "replace", replace_then_interrupt)
    rc = _inproc_restore(tool, wal_case)
    assert rc == 1
    pre = list(Path(wal_case["bdir"]).glob("pre_restore_*.db"))
    assert len(pre) == 1 and _logical_rows_of_file(str(pre[0])) == wal_case["rows_before"], "the verified pre-restore snapshot holds the committed old state"
    assert not [p for p in Path(wal_case["live"]).parent.iterdir() if p.name in ("live.db-wal", "live.db-shm")], "no old sidecar next to the new database"


def test_f3_the_success_line_is_printed_only_after_the_published_pair_verified(env, monkeypatch, capsys):
    tool = _load_tool()
    real = tool.verify_backup_file
    monkeypatch.setattr(tool, "verify_backup_file", lambda p, require_manifest=False: (_ for _ in ()).throw(tool.ToolError("injected")) if require_manifest else real(p))
    assert tool.main(["backup", "--db", env["db"], "--backup-dir", env["bdir"]]) == 1
    assert '"backup":' not in capsys.readouterr().out, "no success JSON on stdout when the run failed"


def test_f2_ctrl_c_during_the_stop_reports_unknown_state_and_propagates(env, monkeypatch, capsys):
    assert backup(env).returncode == 0
    (xz,) = published(env)
    tool = _load_tool()
    monkeypatch.setattr(tool, "_systemctl", lambda *a, **k: (_ for _ in ()).throw(KeyboardInterrupt()))
    with pytest.raises(KeyboardInterrupt):
        tool.main(_svc_args(env, xz, _fake_systemctl(env["tmp"], 0, "inactive")))
    assert "UNKNOWN" in capsys.readouterr().err
