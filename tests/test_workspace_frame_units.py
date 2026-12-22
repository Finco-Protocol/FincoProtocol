"""B1a: the pure parts of the new workspace (``frontend/src/app/frame/__tests__/frame.test.mjs``): order of saving, one count,
one page per address, reading typed and pasted cells, the contract table, search, undo, and a cost note that stays a note."""
from __future__ import annotations

import subprocess
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]


def test_the_frame_parts_behave():
    proc = subprocess.run(["node", "--test", str(ROOT / "frontend/src/app/frame/__tests__/frame.test.mjs")], cwd=ROOT / "frontend",
                          capture_output=True, text=True, timeout=180)
    assert proc.returncode == 0, proc.stdout[-4000:] + proc.stderr[-2000:]
