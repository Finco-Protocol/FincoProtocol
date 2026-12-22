"""B1a: the pure parts of the new workspace (``frontend/src/app/frame/__tests__/frame.test.mjs``): order of saving, one count,
one page per address, reading typed and pasted cells, the contract table, search, undo, and a cost note that stays a note."""
from __future__ import annotations

import json
import re
import subprocess
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]


def test_the_frame_parts_behave():
    proc = subprocess.run(["node", "--test", str(ROOT / "frontend/src/app/frame/__tests__/frame.test.mjs")], cwd=ROOT / "frontend",
                          capture_output=True, text=True, timeout=180)
    assert proc.returncode == 0, proc.stdout[-4000:] + proc.stderr[-2000:]


CODE = re.compile(r"\b[A-Z][A-Z0-9]*(?:_[A-Z0-9]+)+\b")
SHOWN = re.compile(r"\b(digest|committed|canonical|authority|evidence|envelope|working copy|snapshot|composite hash)\b", re.I)


def server_codes() -> list[str]:
    """Every upper-case code written in the server, the engine and the battery domain."""
    codes = set()
    for folder in ("app", "domain/bess", "financial_engine"):
        for path in (ROOT / folder).rglob("*.py"):
            codes |= set(re.findall(r"""["'(]([A-Z][A-Z0-9]*(?:_[A-Z0-9]+){1,})(?=[:"' ])""", path.read_text(encoding="utf-8")))
    return sorted(codes)


def refusal_sentences() -> list[str]:
    """Every sentence the server starts with a code."""
    out = set()
    for folder in ("app", "domain/bess", "financial_engine"):
        for path in (ROOT / folder).rglob("*.py"):
            out |= set(re.findall(r"""["']([A-Z][A-Z0-9]*(?:_[A-Z0-9]+)+: [^"'\n]{5,})["']""", path.read_text(encoding="utf-8")))
    return sorted(s for s in out if len(s.split()) > 3)                      # a label like "KEY: Name" is not a sentence


def test_no_server_code_or_internal_word_is_shown_outside_details_for_support(tmp_path):
    codes, sentences = server_codes(), refusal_sentences()
    assert len(codes) > 500 and len(sentences) > 60
    (tmp_path / "in.json").write_text(json.dumps([[None, c] for c in codes] + [[s, None] for s in sentences] + [[s, s.split(":")[0]] for s in sentences]))
    script = """
import { build } from 'esbuild'; import { readFileSync, writeFileSync } from 'node:fs'; import { pathToFileURL } from 'node:url';
const [src, dir] = process.argv.slice(2);
await build({ entryPoints: [src], bundle: true, format: 'esm', platform: 'node', outfile: dir + '/plain.mjs', banner: { js: "import { createRequire } from 'module'; const require = createRequire(import.meta.url);" }, logLevel: 'error' });
const { plainMessage } = await import(pathToFileURL(dir + '/plain.mjs').href);
writeFileSync(dir + '/out.json', JSON.stringify(JSON.parse(readFileSync(dir + '/in.json', 'utf8')).map(([m, c]) => plainMessage(m, c))));
"""
    runner = ROOT / "frontend" / f".plain-{tmp_path.name}.mjs"
    runner.write_text(script)
    try:
        proc = subprocess.run(["node", str(runner), str(ROOT / "frontend/src/app/frame/plainMessage.ts"), str(tmp_path)], cwd=ROOT / "frontend",
                              capture_output=True, text=True, timeout=180)
    finally:
        runner.unlink()
    assert proc.returncode == 0, proc.stderr[-3000:]
    shown = json.loads((tmp_path / "out.json").read_text())
    bad = [r["text"] for r in shown if CODE.search(r["text"]) or SHOWN.search(r["text"]) or len(r["text"]) < 10]
    assert not bad, bad[:20]
    assert all(r["details"] for r in shown)                                  # the code is always there for support
