"""Keep operator-visible source limits in step with the Storage gate and launcher."""
import re
from pathlib import Path

from app.workbook import bess_config


def test_the_storage_runbook_matches_the_source_not_a_historical_proposal():
    root = Path(__file__).resolve().parents[1]
    guide = (root / "docs/operations/STORAGE_D7_ROLLOUT_GATE.md").read_text(encoding="utf-8")
    launcher = (root / "deploy/scripts/run_web.sh").read_text(encoding="utf-8")
    default = re.search(r'^WORKERS="\$\{FINCO_WEB_WORKERS:-(\d+)\}"$', launcher, re.MULTILINE)
    assert default, "Review the runbook against the new web-worker launcher"
    assert f"| Storage horizon | {bess_config.STORAGE_MAX_HORIZON_YEARS} years maximum |" in guide
    assert f"| Simultaneous Storage Runs | {bess_config.STORAGE_MAX_CONCURRENT_RUNS_PER_PROCESS} per **web worker process** |" in guide
    assert f"| Reserved Storage headroom | {bess_config.STORAGE_REQUIRED_HEADROOM_GB_PER_PROCESS} GB per eligible web worker |" in guide
    assert f"| Default web workers | {default[1]} unless explicitly overridden |" in guide
