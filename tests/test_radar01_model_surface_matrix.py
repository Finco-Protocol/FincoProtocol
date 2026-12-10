"""RADAR01 — Model-only product surface matrix for both FINCO_MOUNT_RADAR modes.

Owner-approved boundary (docs/review/RADAR01_MODEL_ROUTES.md):
* Model navigation and discovery carry no Radar / Crypto / Yield link in either flag mode.
* Flag 1 keeps the legacy market-local routes for rollback only; flag 0 closes every one of them
  (pages, JSON/API aliases, preview page and Radar-only static assets) and imports no market runtime.

Every probe runs in a *fresh interpreter*: route mounting is read from the environment at import time, so an
in-process monkeypatch would not prove the real process-start behaviour. HTML is parsed (anchors / link / script
attributes), never substring-matched, so inert script text cannot satisfy or break an assertion.
"""
from __future__ import annotations

import json
import os
import re
import subprocess
import sys
import tempfile
from html.parser import HTMLParser
from pathlib import Path
from urllib.parse import urlsplit

import pytest

REPO = Path(__file__).resolve().parents[1]

MARKET_PREFIXES = ("/radar", "/crypto", "/yield")
MARKET_ROUTE_PREFIXES = MARKET_PREFIXES + (
    "/api/v1/radar", "/api/v1/crypto", "/api/v1.1/radar", "/api/v1.1/crypto", "/v2/non-model",
)
# Model-side pages whose rendered discovery must stay market-free in both modes.
MODEL_PAGES = ("/", "/docs", "/api", "/roadmap", "/protocol/finco", "/verify", "/api/docs", "/v2/model-react")
NONMODEL_PREVIEW = "/v2/non-model"
RADAR_ONLY_STATIC = (
    "/static/radar/r_live_table.js",
    "/static/css/yield.css",
    "/static/react/finco-nonmodel.js",
    "/static/react/finco-nonmodel.css",
)
MODEL_MUST_STAY_UP = (
    "/", "/docs", "/api", "/roadmap", "/verify", "/api/docs", "/api/openapi.json", "/api/v1/meta",
    "/.well-known/finco/keys.json", "/static/react/finco-react.js", "/v2/model-react",
)

_PROBE = r'''
import json, re, sys
from fastapi.testclient import TestClient
from fastapi.routing import APIRoute
import main_web

routes = []
for r in main_web.app.routes:
    path = getattr(r, "path", None)
    if path:
        routes.append([path, sorted(getattr(r, "methods", None) or [])])
pages = {}
from app.auth import COOKIE_NAME, create_session_token
with TestClient(main_web.app) as c:
    c.cookies.set(COOKIE_NAME, create_session_token(user_id="matrix-u", username="matrix-u"))
    for p in json.loads(sys.argv[1]):
        resp = c.get(p, follow_redirects=False)
        pages[p] = {"status": resp.status_code, "location": resp.headers.get("location"),
                    "ctype": resp.headers.get("content-type", ""), "text": resp.text}
    market = []
    for path, methods in routes:
        if path.startswith(tuple(json.loads(sys.argv[2]))):
            url = re.sub(r"\{[^}]+\}", "probe-id", path)
            for m in methods:
                if m in ("HEAD", "OPTIONS"):
                    continue
                resp = c.request(m, url, follow_redirects=False)
                market.append([m, path, url, resp.status_code])
leaked = sorted(m for m in sys.modules if m.split(".")[0] in ("finco_radar", "finco_yield")
                or m.startswith(("app.radar_ui", "app.radar_runtime", "app.radar_rwa")))
print(json.dumps({"routes": routes, "pages": pages, "market": market, "leaked": leaked}))
'''


def _probe(mount_radar: str) -> dict:
    env = os.environ.copy()
    env.update({
        "FINCO_MOUNT_RADAR": mount_radar,
        "FINCO_RLIVE_WARMING_ENABLED": "0",
        "FINCO_NONMODEL_PREVIEW": "1",      # preview flag ON: flag 0 must still close /v2/non-model
        "PYTHONPATH": str(REPO),
    })
    pages = list(dict.fromkeys(MODEL_PAGES + MODEL_MUST_STAY_UP + RADAR_ONLY_STATIC + (NONMODEL_PREVIEW,)))
    with tempfile.TemporaryDirectory() as tmp:
        env["FINCO_DB_PATH"] = str(Path(tmp) / "probe.db")
        out = subprocess.check_output(
            [sys.executable, "-c", _PROBE, json.dumps(pages), json.dumps(list(MARKET_ROUTE_PREFIXES))],
            cwd=str(REPO), env=env, text=True,
        )
    return json.loads(out.strip().splitlines()[-1])


@pytest.fixture(scope="module")
def mode0() -> dict:
    return _probe("0")


@pytest.fixture(scope="module")
def mode1() -> dict:
    return _probe("1")


@pytest.fixture(scope="module", params=["0", "1"], ids=["flag0", "flag1"])
def mode(request, mode0, mode1) -> dict:
    return mode0 if request.param == "0" else mode1


class _Refs(HTMLParser):
    """href/src/action attribute values of real elements; script/style bodies are never scanned."""

    def __init__(self):
        super().__init__(convert_charrefs=True)
        self.refs: list[tuple[str, str]] = []

    def handle_starttag(self, tag, attrs):
        for name, value in attrs:
            if name in ("href", "src", "action") and value:
                self.refs.append((tag, value))


def _refs(html: str) -> list[tuple[str, str]]:
    parser = _Refs()
    parser.feed(html)
    return parser.refs


def _is_market(ref: str) -> bool:
    parts = urlsplit(ref)
    if parts.scheme in ("http", "https"):
        return "radar" in (parts.hostname or "").lower() or parts.path.startswith(MARKET_PREFIXES)
    return parts.path.rstrip("/").startswith(MARKET_PREFIXES)


# ── Model discovery: identical in both modes ───────────────────────────────────────────────────────

@pytest.mark.parametrize("page", [p for p in MODEL_PAGES if p not in ("/api/docs",)])
def test_model_pages_expose_no_market_links_or_assets(mode, page):
    result = mode["pages"][page]
    assert result["status"] == 200, (page, result["status"], result["location"])
    assert "html" in result["ctype"], page
    refs = _refs(result["text"])
    assert refs, page                                        # real markup was parsed
    market = [(tag, ref) for tag, ref in refs if _is_market(ref)]
    assert not market, (page, market)


def test_swagger_and_openapi_discovery_are_model_only(mode):
    swagger = mode["pages"]["/api/docs"]
    assert swagger["status"] == 200
    assert not [r for _, r in _refs(swagger["text"]) if _is_market(r)]
    spec = json.loads(mode["pages"]["/api/openapi.json"]["text"])
    allowed = ("/api/v1/model/", "/api/v1/meta", "/api/v1/capabilities")
    assert spec["paths"] and all(p.startswith(allowed) for p in spec["paths"]), sorted(spec["paths"])
    serialized = json.dumps(spec).lower()
    for market_word in ("radar", "r-live", "yield", "crypto", "tokenized"):
        assert market_word not in serialized, market_word


def test_model_primary_and_more_navigation_hierarchy_is_identical_in_both_modes(mode0, mode1):
    def nav(mode: dict) -> list[str]:
        html = mode["pages"]["/docs"]["text"]
        primary = html.split('data-testid="proto-nav-primary"', 1)[1].split('data-testid="proto-nav-secondary"', 1)[0]
        more = html.split('data-testid="proto-nav-secondary"', 1)[1].split("</details>", 1)[0]
        return [r for _, r in _refs(primary)] + ["|more|"] + [r for _, r in _refs(more)]

    assert nav(mode0) == nav(mode1)
    items = nav(mode0)
    primary = items[:items.index("|more|")]
    assert [r for r in primary if r in ("/library", "/v2/model-react", "/api", "/docs")][-3:] in (
        ["/library", "/api", "/docs"], ["/v2/model-react", "/api", "/docs"])
    assert items[items.index("|more|") + 1:] == ["/roadmap", "/protocol/finco"]


def test_model_surfaces_and_keys_stay_up_in_both_modes(mode):
    for path in MODEL_MUST_STAY_UP:
        assert mode["pages"][path]["status"] == 200, path
    keys = json.loads(mode["pages"]["/.well-known/finco/keys.json"]["text"])
    assert isinstance(keys, dict) and keys


# ── Flag 0 closes every market route; flag 1 retains them for rollback ──────────────────────────────

def test_flag0_routes_are_a_strict_subset_of_flag1_and_the_difference_is_only_market(mode0, mode1):
    r0 = {path for path, _ in mode0["routes"]}
    r1 = {path for path, _ in mode1["routes"]}
    assert r0 <= r1, sorted(r0 - r1)
    difference = sorted(r1 - r0)
    assert difference, "flag 1 must retain the legacy market routes"
    assert all(p.startswith(MARKET_ROUTE_PREFIXES) for p in difference), [
        p for p in difference if not p.startswith(MARKET_ROUTE_PREFIXES)]
    assert not [p for p in r0 if p.startswith(MARKET_ROUTE_PREFIXES)], "no market route may exist with flag 0"


def test_flag0_every_market_route_alias_method_returns_404(mode0, mode1):
    legacy = [(m, p, u) for m, p, u, _ in mode1["market"]]
    assert len(legacy) >= 60                                   # pages, JSON, API aliases, preview, POST helpers
    assert mode0["market"] == [], "no market route is registered with flag 0, so none can be reached"
    # And the same requests really answer 404 on a flag-0 process (not 401/405/redirect to login).
    status = _status_for(legacy)
    assert {s for s in status.values()} == {404}, {k: v for k, v in status.items() if v != 404}


def _status_for(requests_: list[tuple[str, str, str]]) -> dict[str, int]:
    code = (
        "import json, sys\nfrom fastapi.testclient import TestClient\nimport main_web\n"
        "out = {}\nwith TestClient(main_web.app) as c:\n"
        "    for m, p, u in json.loads(sys.argv[1]):\n"
        "        out[m + ' ' + u] = c.request(m, u, follow_redirects=False).status_code\n"
        "print(json.dumps(out))\n"
    )
    env = os.environ.copy()
    env.update({"FINCO_MOUNT_RADAR": "0", "FINCO_RLIVE_WARMING_ENABLED": "0", "FINCO_NONMODEL_PREVIEW": "1",
                "PYTHONPATH": str(REPO)})
    with tempfile.TemporaryDirectory() as tmp:
        env["FINCO_DB_PATH"] = str(Path(tmp) / "probe.db")
        out = subprocess.check_output([sys.executable, "-c", code, json.dumps(requests_)],
                                      cwd=str(REPO), env=env, text=True)
    return json.loads(out.strip().splitlines()[-1])


def test_flag0_closes_preview_even_with_preview_flag_and_radar_only_static_assets(mode0):
    assert mode0["pages"][NONMODEL_PREVIEW]["status"] == 404          # FINCO_NONMODEL_PREVIEW=1 in the probe env
    for asset in RADAR_ONLY_STATIC:
        assert mode0["pages"][asset]["status"] == 404, asset
    assert mode0["pages"]["/static/react/finco-react.js"]["status"] == 200


def test_flag1_keeps_rollback_assets_and_legacy_pages_without_global_links(mode1):
    for asset in RADAR_ONLY_STATIC:
        assert mode1["pages"][asset]["status"] == 200, asset
    legacy = {(m, p): code for m, p, _, code in mode1["market"]}
    assert legacy[("GET", "/radar/r-live")] == 200
    assert legacy[("GET", "/radar/market/board")] != 404
    assert legacy[("GET", "/api/v1.1/radar/r-live/assets")] == 200
    assert legacy[("GET", "/v2/non-model")] == 200
    # existing entitlement / auth gates still answer (never silently opened): the page routes exist and are not 404
    assert legacy[("GET", "/crypto")] != 404
    assert legacy[("GET", "/yield")] != 404
    # Yield JSON/sub-pages answer 404 by their own default-OFF FINCO_YIELD_ENABLED gate (unchanged by RADAR01);
    # every Radar / Crypto / v1 / v1.1 / preview rollback route must stay reachable.
    unreachable = sorted(p for (m, p), code in legacy.items()
                         if m == "GET" and "{" not in p and code == 404 and not p.startswith("/yield"))
    assert unreachable == [], unreachable


# /verify keeps the synthetic Radar R3 verification corpus, which reuses these pure deterministic contract/engine modules
# (no I/O, no market runtime). Nothing else from the market packages may be imported by a flag-0 process.
VERIFY_CORPUS_PURE_MODULES = {
    "finco_radar", "finco_radar.assets", "finco_radar.assets.contracts", "finco_radar.gap",
    "finco_radar.gap.contracts", "finco_radar.gap.engine", "finco_radar.liquidity",
    "finco_radar.liquidity.contracts", "finco_radar.liquidity.engine", "finco_radar.quotes",
    "finco_radar.quotes.contracts", "finco_radar.quotes.normalization",
}


def test_flag0_loads_no_market_runtime_beyond_the_pure_verification_corpus(mode0):
    unexpected = sorted(set(mode0["leaked"]) - VERIFY_CORPUS_PURE_MODULES)
    assert unexpected == [], unexpected          # no finco_yield, app.radar_ui/runtime/rwa, warmers or collectors
    assert not [m for m in mode0["leaked"] if m.startswith(("finco_yield", "app.radar"))]


def test_nginx_candidates_gate_radar_only_static_through_the_application_flag():
    for name in ("app.conf", "staging.conf"):
        conf = (REPO / "deploy" / "nginx" / name).read_text(encoding="utf-8")
        gate = conf.index(r"location ~ ^/static/(radar/|css/yield[.]css$|react/finco-nonmodel[.](css|js)$)")
        generic = conf.index("location /static/")
        assert gate < generic, f"{name}: the gated legacy-asset location must precede the generic static alias"
        block = conf[gate:conf.index("}", gate)]
        assert "alias" not in block
        assert 'add_header Cache-Control "no-store" always;' in block
        # The gated assets must be answered by the same upstream as the application root location.
        root = conf[conf.index("location / {"):]
        root_upstream = re.search(r"proxy_pass\s+(http://[^;\s]+);", root).group(1)
        assert re.search(rf"proxy_pass\s+{re.escape(root_upstream)};", block), (name, root_upstream)
