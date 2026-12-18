"""ARCH-001: the computation import path never creates an app-local data directory."""

import os
import sqlite3
from pathlib import Path
import subprocess
import sys

import pytest

ROOT = Path(__file__).resolve().parents[1]
SCRIPT = """
import os
from pathlib import Path

target = Path(os.environ["FINCO_DB_PATH"]).parent
package_data = Path("app/data").resolve()
original = os.makedirs
def guard(path, *args, **kwargs):
    if Path(os.fsdecode(path)).resolve() == package_data:
        raise PermissionError("test: code package is read-only")
    return original(path, *args, **kwargs)
os.makedirs = guard

from app.services.production_financial_authority import run_clean_production
from app import project_factories
from app.persistence import db
assert not target.exists(), "compute import initialized storage"
if os.environ["FINCO_DB_ARCH_SCENARIO"] == "compute":
    result = run_clean_production(project_factories.create_generic_solar_reference(), project_type="solar")
    assert result.g2c_result.financing_result.final_senior_commitment_keur > 0
    assert not target.exists(), "pure compute initialized storage"
else:
    db.init_db()
    with db.get_connection() as conn:
        assert conn.execute("SELECT COUNT(*) FROM runs").fetchone()[0] == 0
    assert Path(db.DB_PATH).is_file()
"""


@pytest.mark.parametrize("scenario", ["compute", "configured_storage"])
def test_code_import_and_compute_do_not_require_writable_package_data(tmp_path, scenario):
    env = dict(os.environ, PYTHONDONTWRITEBYTECODE="1", FINCO_DB_ARCH_SCENARIO=scenario,
               FINCO_DB_PATH=str(tmp_path / "volume" / "finco.db"))
    api = subprocess.run([sys.executable, "-c", SCRIPT], check=False, cwd=ROOT, env=env,
                         capture_output=True, text=True, timeout=30)
    assert api.returncode == 0, api.stdout + api.stderr


def test_unusable_configured_database_location_does_not_fall_back_to_package_data(tmp_path, monkeypatch):
    from app.persistence import db

    blocker = tmp_path / "not-a-directory"
    blocker.write_text("test sentinel", encoding="utf-8")
    monkeypatch.setattr(db, "DB_PATH", str(blocker / "finco.db"))
    with pytest.raises(sqlite3.OperationalError):
        db.get_connection()
    assert blocker.read_text(encoding="utf-8") == "test sentinel"
