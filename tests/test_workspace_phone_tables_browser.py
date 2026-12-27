"""The pages of the new workspace on narrow screens and on both sides of its two layout widths, in real Chromium."""
from __future__ import annotations

import pytest

from tests.test_workflow_c_browser_v1 import browser, live_server  # noqa: F401
from tests.test_workspace_frame_browser import frame, go, opened, status  # noqa: F401

PAGES = ("overview", "project", "revenue", "costs", "funding", "tax", "scenarios", "results", "debt", "history")
#: What leaves the screen, which scrolling table loses its row names, and which row name is cut inside a word.
LOOK = """() => {
  const shown = (e) => { const r = e.getBoundingClientRect(); return r.width > 0 && r.height > 0; };
  const scroller = (e) => { for (let p = e.parentElement; p; p = p.parentElement) if (getComputedStyle(p).overflowX !== 'visible') return p; return null; };
  const problems = [];
  if (document.documentElement.scrollWidth > innerWidth + 1) problems.push('page is wider than the screen');
  for (const table of [...document.querySelectorAll('.wsf-page table')].filter(shown)) {
    const box = scroller(table), name = table.closest('[aria-label]')?.getAttribute('aria-label') ?? table.className;
    const first = [...table.querySelectorAll('tbody tr > :first-child:not([colspan])')].filter(shown);
    if (box && box.scrollWidth > box.clientWidth + 2 && first.some((c) => getComputedStyle(c).position !== 'sticky')) problems.push('row names scroll away: ' + name);
    const pen = document.createElement('canvas').getContext('2d');
    for (const cell of first.filter((c) => !c.querySelector('input, select, button'))) {
      const style = getComputedStyle(cell); pen.font = `${style.fontWeight} ${style.fontSize} ${style.fontFamily}`;
      const room = cell.clientWidth - parseFloat(style.paddingLeft) - parseFloat(style.paddingRight) + 1;
      for (const word of cell.innerText.split(/[\\s\\-\/]+/)) if (pen.measureText(word).width > room) problems.push('cut word in ' + name + ': ' + word);
    }
  }
  for (const button of [...document.querySelectorAll('.wsf-page table .fm-btn')].filter(shown)) {
    const range = document.createRange(); range.selectNodeContents(button);
    if (new Set([...range.getClientRects()].map((r) => Math.round(r.top))).size > 1) problems.push('broken button: ' + button.innerText);
  }
  return problems;
}"""


def settled(page):
    """Reads arrive after the page opens: wait until its text and its number of rows stay the same for half a second."""
    page.wait_for_load_state("networkidle")
    page.evaluate("window.__same = null")
    page.wait_for_function("""() => {
      const body = document.querySelector('.wsf-page'), now = `${body.innerText.length} ${body.querySelectorAll('tr').length}`;
      if (window.__same?.[0] !== now || /Loading/.test(body.innerText)) window.__same = [now, performance.now()];
      return performance.now() - window.__same[1] > 500;
    }""", polling=100)


@pytest.mark.parametrize("kind", ["solar", "data_center"])
def test_every_page_fits_and_keeps_its_row_names(opened, kind):  # noqa: F811
    _context, page, _record = opened(kind)
    page.set_default_timeout(20000)
    page.locator("[data-frame-run]").click()
    status(page, "Results are up to date", 90000)
    found, seen = {}, 0
    for page_id in PAGES:
        page.set_viewport_size({"width": 1440, "height": 900})
        if not page.locator(f"[data-page-link='{page_id}']").count():
            continue
        go(page, page_id)
        settled(page)
        page.evaluate("document.querySelectorAll('.wsf-page details').forEach((d) => { d.open = true })")
        settled(page)
        if page_id == "funding":
            page.wait_for_selector("[data-funding-source='need'] td.num")
        for width in (1101, 1100, 701, 700, 390):
            page.set_viewport_size({"width": width, "height": 900})
            seen += 1
            if problems := page.evaluate(LOOK):
                found[f"{page_id} at {width}"] = sorted(set(problems))
        if page_id == "costs":                                                               # wider letters than on this machine: the table has to scroll
            style = page.add_style_tag(content=".wsf-page .ws2-grid { min-width: 460px !important; }")
            assert page.locator(".wsf-page [data-lines-scroll]").first.evaluate("(e) => e.scrollWidth - e.clientWidth") > 50
            if problems := page.evaluate(LOOK):
                found["costs with wide letters"] = sorted(set(problems))
            style.evaluate("(e) => e.remove()")
        if page_id == "funding":
            box = page.locator("[data-funding-source='need'] td.num").bounding_box()
            assert box["x"] >= 0 and box["x"] + box["width"] <= 390                          # the amounts are on the screen without scrolling
    assert seen >= 30 and found == {}, found
