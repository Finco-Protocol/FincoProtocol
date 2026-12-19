import assert from "node:assert/strict";
import test from "node:test";
import {mkdtemp, rm} from "node:fs/promises";
import {tmpdir} from "node:os";
import {join, dirname} from "node:path";
import {fileURLToPath, pathToFileURL} from "node:url";
import {createElement} from "react";
import {renderToStaticMarkup} from "react-dom/server";
import {build} from "esbuild";

const dir = await mkdtemp(join(tmpdir(), "financing-funding-"));
const file = join(dir, "summary.cjs");
await build({
  entryPoints: [join(dirname(fileURLToPath(import.meta.url)), "..", "..", "FinancingFundingSummary.tsx")],
  outfile: file, bundle: true, platform: "node", format: "cjs",
  jsx: "automatic", loader: {".css": "empty"},
});
const {FinancingFundingSummary} = await import(pathToFileURL(file));
test.after(() => rm(dir, {recursive: true, force: true}));

const authority = "RuntimeResult.runtime_summary.financing_evidence.sources_uses.";
const value = (key, value) => ({authority: authority + key, value, label: "", display: "", reason: ""});
const cases = (senior, state, pending = false) => renderToStaticMarkup(createElement(FinancingFundingSummary, {
  workingChanges: pending,
  sourcesUses: {
    available: true, identity_bound: true, run_at: "2026-01-01T10:00:00+00:00",
    view: {run_kind: "LAST_RUN", has_run: true, has_financing_evidence: true, freshness: "CURRENT",
      sources: [value("senior_debt_keur", senior), value("junior_or_other_keur", 10),
        value("share_capital_and_other_equity_keur", 10), value("shareholder_loan_cash_keur", 20)],
      total_uses: value("total_uses_keur", 100), total_sources: value("total_sources_keur", senior + 40),
      residual: value("difference_keur", senior - 60), balance_status: state},
  },
}));

test("committed 60 Senior, 10 junior, 10 equity and 20 SHL remain separately attributable", () => {
  const page = cases(60, "BALANCED");
  assert.match(page, /data-fin-funding-freshness="CURRENT"/);
  assert.match(page, /data-fin-funding-source="senior_debt_keur".*?<dd>60 /);
  assert.match(page, /data-fin-funding-source="junior_or_other_keur".*?<dd>10 /);
  assert.match(page, /data-fin-funding-source="share_capital_and_other_equity_keur".*?<dd>10 /);
  assert.match(page, /data-fin-funding-source="shareholder_loan_cash_keur".*?<dd>20 /);
  assert.match(page, /Unmatched amount<\/dt><dd>0 /);
});

test("five underfunded or overfunded, no fill; local edits only make the Run stale", () => {
  assert.match(cases(55, "UNDERFUNDED", true), /data-fin-funding-freshness="STALE"/);
  const page = cases(55, "UNDERFUNDED", true);
  assert.match(page, /Unfunded<\/dt><dd>5 /);
  assert.match(page, /Unmatched funding and first gap date are not calculated here/);
  assert.match(page, /data-fin-funding-source="share_capital_and_other_equity_keur".*?<dd>10 /);
  assert.match(cases(65, "OVERFUNDED"), /Excess funding<\/dt><dd>5 /);
  assert.match(cases(59.999, "UNDERFUNDED"), /Unfunded<\/dt><dd>0\.0010 /);
});

test("do not show prior case or unbound capital as current actuals or zero", () => {
  const page = renderToStaticMarkup(createElement(FinancingFundingSummary, {
    sourcesUses: {available: true, view: {run_kind: "HISTORICAL", has_run: true, has_financing_evidence: true,
      freshness: "CURRENT", residual: value("difference_keur", 0), balance_status: "BALANCED"}},
  }));
  assert.match(page, /data-fin-funding-freshness="UNAVAILABLE"/);
  assert.doesNotMatch(page, /Unmatched amount<\/dt>/);
  assert.match(page, /No committed Sources &amp; Uses is available/);
});

test("refuse financial rows when a purported F1 run lacks a binding", () => {
  const page = renderToStaticMarkup(createElement(FinancingFundingSummary, {
    sourcesUses: {available: true, identity_bound: false,
      view: {run_kind: "LAST_RUN", has_run: true, has_financing_evidence: true, freshness: "CURRENT",
        residual: value("difference_keur", 0), balance_status: "BALANCED"}},
  }));
  assert.match(page, /no complete, identity-bound Sources &amp; Uses evidence/);
  assert.doesNotMatch(page, /data-fin-funding-source=|data-fin-funding-freshness="CURRENT"/);
});
