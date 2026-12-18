import assert from "node:assert/strict";
import test from "node:test";
import { build } from "esbuild";
import { mkdtemp, rm } from "node:fs/promises";
import { tmpdir } from "node:os";
import { join } from "node:path";
import { pathToFileURL } from "node:url";
const dir=await mkdtemp(join(tmpdir(),"finco-coverage-"));
const modules=await Promise.all(["ModelWorkflowValidation","contractCoverage"].map(async name=>{
  const outfile=join(dir,name+".mjs");
  await build({entryPoints:[new URL("../"+name+".ts",import.meta.url).pathname],outfile,bundle:true,platform:"node",format:"esm"});
  return import(pathToFileURL(outfile));
}));
test.after(()=>rm(dir,{recursive:true,force:true}));
const [V,{contractCoverage:C}]=modules;
const a="2029-03-01", b="2034-03-01", c="2039-03-01", d="2049-03-01";
const horizon={start:a,end:d};
const leg=(id,type,start,end,share,extra={})=>({...V.newRevenueStream([],{start,end},type),id,
    volume_share:share,price_eur_mwh:"62.7",source_ref:"Contract note",...extra});
const model=(...streams)=>({version:2,technology:"solar",streams,preservedKeys:streams.map(()=>[])});
const P=leg("power-a","ppa",a,b,"1"), Q=leg("power-b","ppa",b,c,"1");
const M=leg("spot","merchant",c,d,"1"), H=leg("collar","cfd",c,d,"0.35",{reference_stream_id:M.id});
test("half-open handoffs never double-sell; without an explicit buyer the last decade is unallocated",()=>{
  assert.deepEqual(C([P,Q,M,H],horizon).map(x=>[x.start,x.end,x.open,x.hedge]),[[a,b,0,0],[b,c,0,0],[c,d,0,.35]]);
  assert.equal(C([P,Q],horizon).at(-1).open,1);
  assert.equal(C([P,{...Q,start_date:"2034-05-01"},M],horizon)[1].open,1);
  assert.deepEqual(V.validateContractModel(model(P,Q,M,H)),{});
});
test("concurrent physical sales can share one output; hedge notional never fills a physical gap",()=>{
  const p={...P,end_date:d,volume_share:".55"},m={...M,start_date:a,volume_share:".45"},h={...H,start_date:a};
  assert.equal(C([p,m,h],horizon)[0].open,0);
  assert.equal(C([{...p,volume_share:".3"},m,h],horizon)[0].open,.25);
  for(const [share,error] of [[".55","110%"],["1","155%"]]){
    assert.match(V.validateContractModel(model(p,{...m,volume_share:share})).coverage,new RegExp(error));
  }
  assert.match(V.validateContractModel(model(p,m,{...h,volume_share:".46"})).coverage,/exceeds/);
  assert.match(V.validateContractModel(model(p,{...m,start_date:b},h)).coverage,/active Merchant/);
  assert.match(V.validateContractModel(model({...P,id:"other",end_date:c},Q)).coverage,/200%/);
});
test("residual must be explicitly chosen, calculated physical MWh are not inferred",()=>{
  const share={...M,volume_share:""}; assert.match(V.validateContractModel(model(share))["streams.0.volume_share"],/explicit/);
  assert.equal(C([share],{start:c,end:d})[0].open,null);
  const residual={...share,merchantVolume:"residual"}; assert.deepEqual(V.validateContractModel(model(P,Q,residual)),{});
  assert.equal(C([residual],{start:c,end:d})[0].open,0);
  assert.match(V.validateContractModel(model(residual,{...residual,id:"another"})).coverage,/More than one/);
  let fixed={...Q,volume_share:"",annual_unit:"GWh",annual_amount:"12.75"};
  assert.equal(C([fixed],{start:b,end:c})[0].open,null);
  assert.match(C([fixed],{start:b,end:c})[0].fixed[0],/12.75 GWh/);
});
test("advanced terms and references remain attached to their own stream after removal and rename",()=>{
  const raw={version:2,technology:"wind",indexation_basis:"OPERATING_YEAR",streams:[
    {id:"first",type:"ppa",start_date:a,end_date:b,volume_share:1,price_eur_mwh:32,indexation_rate:0,settlement:"SAME_PERIOD",source_ref:"note1",extra:"one"},
    {id:"second",type:"ppa",start_date:b,end_date:c,volume_share:1,price_eur_mwh:41,indexation_rate:0,settlement:"SAME_PERIOD",source_ref:"note2",other:{untouched:true}},
  ]};
  const text=JSON.stringify(raw), m=V.parseContractModel(text).model;
  m.streams.shift(); m.preservedKeys.shift();m.streams[0].id="renamed";
  const out=JSON.parse(V.buildContractPayload(text,m));
  assert.deepEqual(out.streams,[{...raw.streams[1],id:"renamed"}]);
  const blank=JSON.parse(V.buildContractPayload(JSON.stringify({...raw,streams:[]}),model({...M,volume_share:""}))).streams[0];
  assert.equal(blank.volume_share,"");assert.ok(!("merchantVolume" in blank));
});
