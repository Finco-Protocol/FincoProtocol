import assert from "node:assert/strict";
import test from "node:test";
import { build } from "esbuild";
import { mkdtemp, rm } from "node:fs/promises";
import { tmpdir } from "node:os";
import { join } from "node:path";
import { pathToFileURL } from "node:url";

const dir=await mkdtemp(join(tmpdir(),"finco-test-sales-"));
const outfile=join(dir,"test-sale.mjs");
await build({entryPoints:[new URL("../commissioningPreview.ts",import.meta.url).pathname],outfile,bundle:true,platform:"node",format:"esm"});
const {commissioningMargin:calculate}=await import(pathToFileURL(outfile));
test.after(()=>rm(dir,{recursive:true,force:true}));

const dates={start:"2031-02-01",end:"2031-09-01"};
const sale={date:"2031-08-31",mwh:"12.5",price:"61.2",relatedCost:"141"};
test("unbooked test sale shows gross proceeds and incremental cost, not a fictional cash receipt",()=>{
  assert.deepEqual(calculate(sale,dates),{gross:765,relatedCost:141,margin:624});
  assert.equal(calculate({...sale,price:"-2"},dates).margin,-166);
  assert.equal(calculate({...sale,relatedCost:"0"},dates).relatedCost,0);
  assert.equal(calculate({...sale,relatedCost:""},dates),null);
});
test("date at or after COD, before construction or invalid cannot produce a test sale result",()=>{
  for (const date of ["2031-01-31","2031-09-01","2032-01-01","2031-02-29"])
    assert.match(calculate({...sale,date},dates).error,/strictly before COD/);
  assert.equal(calculate({...sale,date:dates.start},dates).gross,765);
});
test("missing and invalid quantities and costs never create made-up economics",()=>{
  assert.equal(calculate({...sale,mwh:""},dates),null);
  for (const patch of [{mwh:"0"},{mwh:"-2"},{relatedCost:"-2"},{price:"NaN"},{mwh:"13,5"}])
    assert.match(calculate({...sale,...patch},dates).error,/Use a positive MWh/);
  assert.match(calculate({...sale,mwh:"99999999999999"},dates).error,/outside/);
});
