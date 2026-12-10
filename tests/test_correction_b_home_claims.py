"""Correction B — Home product truthfulness regression.

Verifies that protocol_home.html non-illustrative copy (trust strip and
architecture section) does not claim capabilities not currently exposed
by the browser product.

Rules:
- Trust strip and architecture section (Model-only home since RADAR01) must NOT claim Liquidity
  or cross-market as present surfaces and carry no Radar/market product cell.
- The illustrative composite MUST remain explicitly marked ILLUSTRATIVE
  so its illustrative values are not confused with live product claims.
- Non-browser ASGI test: no Playwright / real browser required.
"""
from __future__ import annotations

import re

import pytest

pytest.importorskip("httpx")

from fastapi.testclient import TestClient  # noqa: E402
import main_web  # noqa: E402


@pytest.fixture(scope="module")
def home_html():
    client = TestClient(main_web.app)
    resp = client.get("/")
    assert resp.status_code == 200
    return resp.text


# ── Helper to extract a section of HTML between two markers ──────────────────

def _between(html: str, start_marker: str, end_marker: str) -> str:
    start = html.find(start_marker)
    if start == -1:
        return ""
    end = html.find(end_marker, start + len(start_marker))
    if end == -1:
        return ""
    return html[start:end + len(end_marker)]


# ── P01-A: trust strip does not claim Liquidity ───────────────────────────────

def test_p01_trust_strip_no_liquidity_claim(home_html):
    """Trust strip must not advertise Liquidity as a current surface."""
    trust_block = _between(home_html, 'class="proto-trust"', '</div>\n    </div>')
    assert trust_block, "proto-trust block not found"
    assert "liquidity" not in trust_block.lower(), (
        "Trust strip must not claim 'liquidity' as a currently exposed surface"
    )


def _pillar_subcopy(home_html: str, label: str) -> str:
    """Subcopy of the trust pillar with this exact label (scoped to the pillar, not the whole page)."""
    idx = home_html.find(f'proto-trust__pillar-label">{label}<')
    if idx == -1:
        return ""
    sub = home_html.find("proto-trust__pillar-sub", idx)
    start = home_html.find(">", sub) + 1
    return home_html[start:home_html.find("</div>", start)]


def test_p01_trust_strip_has_evidence_copy_and_no_execution_aware_market_pillar(home_html):
    """Model-only home. Old node: test_p01_trust_strip_has_execution_aware_copy.

    The market 'Execution-Aware' pillar (market state / directional GAP) is intentionally gone from the Model
    home; the remaining pillars carry truthful Model/evidence copy and no market-execution wording.
    """
    assert "Execution-Aware" not in home_html
    trust_block = _between(home_html, 'class="proto-trust"', '</div>\n    </div>')
    low_block = trust_block.lower()
    for market_term in ("directional gap", "market state", "execution context", "liquidity"):
        assert market_term not in low_block, market_term
    evidence = _pillar_subcopy(home_html, "Evidence-Backed")
    assert evidence, "Evidence-Backed pillar subcopy not found"
    low = evidence.lower()
    assert "source" in low and "snapshot" in low and "run lineage" in low
    assert "where evidence is available" in low          # evidence claim stays conditional, not absolute
    assert _pillar_subcopy(home_html, "Deterministic")
    assert _pillar_subcopy(home_html, "Reproducible")


# ── P01-B: Home architecture section does not claim unsupported surfaces ──────

def _architecture_block(home_html: str) -> str:
    block = _between(home_html, 'class="proto-arch"', '<div class="proto-api-strip">')
    assert block, "proto-arch architecture section not found"
    return block


def test_p01_home_architecture_no_liquidity_claim(home_html):
    """Old node: test_p01_radar_arch_no_liquidity_claim. The architecture section must not claim Liquidity."""
    arch = _architecture_block(home_html)
    assert "proto-arch__product--radar" not in home_html       # no Radar cell, hidden or visible
    assert "liquidity" not in arch.lower(), "architecture section must not claim 'liquidity' as a current surface"


def test_p01_home_architecture_no_cross_market_claim(home_html):
    """Old node: test_p01_radar_arch_no_cross_market_claim."""
    arch = _architecture_block(home_html)
    assert "cross-market" not in arch.lower(), "architecture section must not claim 'cross-market' as a current surface"


def test_p01_home_architecture_describes_model_platform_layer(home_html):
    """Old node: test_p01_radar_arch_describes_current_surfaces.

    The architecture section now describes the real Model platform layer (Verify / API / Docs) with truthful
    scope wording, and carries no Radar, R-LIVE, Yield or Crypto product reference.
    """
    arch = _architecture_block(home_html)
    items = re.findall(r'<a href="([^"]+)" class="proto-arch__protocol-item">\s*<strong>([^<]+)</strong>\s*<span>([^<]+)</span>', arch)
    assert [(href, name) for href, name, _ in items] == [("/verify", "VERIFY"), ("/api", "API"), ("/docs", "DOCS")]
    desc = {name: text.lower() for _, name, text in items}
    assert "run integrity" in desc["VERIFY"] and "signed-run" in desc["VERIFY"]
    assert "model" in desc["API"]
    assert "limitations" in desc["DOCS"]
    for forbidden in ("radar", "r-live", "yield", "crypto", "tokenized", "execution simulation"):
        assert forbidden not in arch.lower(), forbidden
    assert "proto-arch__product--readonly" not in home_html


# ── P01-C: no demo / illustrative composite on the public home ────────────────

def test_p01_no_illustrative_demo_composite_on_public_home(home_html):
    """Product-reality reset: the public home carries no illustrative / demo composite at all.

    Previously the composite was kept but labelled ILLUSTRATIVE; non-live demo content on the front page
    damages credibility, so it is removed rather than labelled."""
    assert 'class="proto-composite"' not in home_html
    assert "ILLUSTRATIVE" not in home_html.upper()
