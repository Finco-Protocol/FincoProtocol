"""B-16: no page of the new workspace shows a code, a hash or an internal word, before or after a run. Codes may stand only inside a
closed detail for support."""
from __future__ import annotations

import os
import re

import pytest

from tests.test_workspace_frame_browser import frame, go, opened, status  # noqa: F401
from tests.test_workflow_c_browser_v1 import browser, live_server  # noqa: F401

INTERNAL = re.compile(
    r"\b(composite|canonical(ly)?|authority|authorities|projection|provenance|digest|payload|snapshot|adapter|CAS|CSRF|fail[- ]closed|persisted|committed|"
    r"materiali[sz]ed|override[sd]?|endpoint|working copy|immutable|run identity|identities|orchestrat\w+|residual|G2[A-Z]|clean run|binding|lineage|"
    r"pilot|vertical|cadence|deterministic|reconcile[sd]?|evidence|governed|governance|receipt|schema)\b", re.I)
CODE = re.compile(r"\b[A-Z][A-Z0-9]*_[A-Z0-9_]+\b|\b[a-z]+_[a-z_]+\b|\b[0-9a-f]{12,}\b")
NAME = "MVP data_center"                                       # what the fixture calls its project
VISIBLE = """() => { const out = []; const w = document.createTreeWalker(document.body, NodeFilter.SHOW_TEXT);
  while (w.nextNode()) { const n = w.currentNode, e = n.parentElement, t = n.textContent.trim();
    if (!t || !e || e.closest('script,style,[data-user-text],input,textarea') || !e.checkVisibility({visibilityProperty: true})) continue;
    const small = parseFloat(getComputedStyle(e).fontSize) < 12 && !e.closest('svg'); out.push([t, small && (e.className || e.parentElement.className || e.tagName) + ' in ' + (e.closest('section,div[class]')?.className ?? '')]); } return out; }"""


def parts(page):
    """Every page and every part of it, by the links the workspace itself offers."""
    for page_id in page.eval_on_selector_all("[data-page-link]", "a => a.map(e => e.dataset.pageLink)"):
        go(page, page_id)
        yield page_id
        for href in page.eval_on_selector_all(".wsf-parts a", "a => a.map(e => e.getAttribute('href'))"):
            page.locator(f".wsf-parts a[href='{href}']").click()
            yield href


OPEN = """() => document.querySelectorAll('details:not([open])').forEach(d => {
  if (!/for support/i.test(d.querySelector('summary')?.textContent ?? '')) d.open = true; })"""


def problems(page, where):
    """Reads the page with every fold open, and every tab of it; only the folds named for support may hold codes."""
    found = []
    tabs = page.locator("[role='tab']:visible")
    for i in range(max(1, tabs.count())):
        if i < tabs.count() and tabs.nth(i).is_enabled():
            tabs.nth(i).click()
        found += read(page, f"{where}/{i}")
    return found


def read(page, where):
    page.wait_for_load_state("networkidle")
    page.evaluate(OPEN)
    page.wait_for_timeout(250)
    found = []
    for text, small in page.evaluate(VISIBLE):
        text = text.replace(NAME, "the project")
        hits = [m.group(0) for m in CODE.finditer(text)] + [m.group(0) for m in INTERNAL.finditer(text)]
        if hits or small:
            found.append(f"{where}: {hits or f'smaller than 12 px ({small})'}: {text[:140]}")
    return found


@pytest.mark.parametrize("kind", ["solar", "wind", "data_center"])
def test_no_page_shows_a_code_or_an_internal_word(opened, live_server, kind):  # noqa: F811
    _, page, record = opened(kind)
    page.set_default_timeout(20000)
    found = [p for where in parts(page) for p in problems(page, f"before {where}")]
    page.locator("[data-frame-run]").click()
    status(page, "Results are up to date", 90000)
    found += [p for where in parts(page) for p in problems(page, f"after {where}")]
    if os.environ.get("FINCO_SHOTS"):
        open(f"{os.environ['FINCO_SHOTS']}/words-{kind}.txt", "w").write("\n".join(dict.fromkeys(found)))
    assert not found, "\n".join(dict.fromkeys(found))[:6000]
