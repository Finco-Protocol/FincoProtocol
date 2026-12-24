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

test("parallel PPAs retain individual layers and model COD anchors their true year and subyear widths",()=>{
  const cod="2028-07-14", y6="2033-07-14", y16="2043-07-14", lifeEnd="2048-07-14";
  const make=(id,start,end,share)=>leg(id,"ppa",start,end,share,{uiKey:id});
  const legs=[make("a",cod,y6,".5"),make("b",cod,y6,".4"),make("c",cod,y6,".1"),make("d",y6,y16,"1")];
  const lines=C(legs,{start:cod,end:lifeEnd});
  assert.deepEqual(lines.map(x=>[x.start,x.end,x.physicalShare,x.open]),[[cod,y6,1,0],[y6,y16,1,0],[y16,lifeEnd,0,1]]);
  assert.deepEqual(lines[0].physicalLayers.map(l=>[l.id,l.share]),[["a",.5],["b",.4],["c",.1]]);
  const gap="2033-07-31";
  const changed=C([...legs.slice(0,3),{...legs[3],start_date:gap}],{start:cod,end:lifeEnd});
  assert.deepEqual(changed.slice(1,2).map(x=>[x.start,x.end,x.open]),[[y6,gap,1]]);
  const over=C([...legs.slice(0,2),{...legs[2],volume_share:".15"},legs[3]],{start:cod,end:lifeEnd});
  assert.ok(Math.abs(over[0].excess-.05)<1e-8);
  assert.match(over[0].issues[0],/105%/);
});

test("incomplete or fixed volume and separate CfD do not create an inferred physical position",()=>{
  const p={...P,uiKey:"a",volume_share:".4"};
  const m={...M,uiKey:"b",start_date:a,end_date:b};
  const h={...H,uiKey:"c",start_date:a,end_date:b};
  const residual={...m,merchantVolume:"residual",volume_share:""};
  let out=C([p,residual,h],horizon)[0];
  assert.deepEqual(out.physicalLayers.map(l=>[l.type,l.share]),[["ppa",.4],["residual",.6]]);
  assert.deepEqual(out.hedgeLayers.map(l=>[l.type,l.share]),[["cfd",.35]]);
  assert.equal(out.open,0); assert.equal(out.physicalShare,1);
  out=C([{...p,volume_share:""},residual,h],horizon)[0];
  assert.equal(out.open,null); assert.ok(out.incompletePhysical);
  assert.equal(out.physicalLayers.length,0);
  out=C([{...p,annual_unit:"GWh",annual_amount:"12.3"},residual,h],horizon)[0];
  assert.equal(out.open,null); assert.equal(out.physicalLayers.length,0);
  assert.equal(out.fixed[0],"power-a: 12.3 GWh/year");
  out=C([p,{...h,reference_stream_id:"absent"}],horizon)[0];
  assert.equal(out.open,.6);
  assert.match(out.issues[0],/needs an active Merchant/);
});

test("an absent or invalid horizon never silently removes entered periods",()=>{
  for (const window of [null,{start:"2029-03-01",end:"2029-02-31"}, {start:"",end:d}]) {
    const out=C([P,Q],window);
    assert.deepEqual(out.map(r=>[r.start,r.end]),[[a,b],[b,c]]);
  }
});

test("P50 rate uses synchronized saved inputs and a UTC date grid, not editable scenario text or fake period MWh",async()=>{
  const files=await import(pathToFileURL(join(dir,"contractCoverage.mjs")));
  const axis={start:"2028-02-29",end:"2028-03-11"};
  assert.equal(files.elapsedFraction("2028-03-01",axis),1/11);
  assert.equal(files.elapsedFraction("2028-03-11",axis),1);
  assert.equal(files.chartWindow("2028-02-29",axis,[]).start,"2028-02-29");
  assert.equal(files.chartWindow("2028-04-04",axis,[]),null);
  const controls=(hours="2500")=>({
    sheet:"project_setup",project:{code:"case"},save:{content_hash:"hash",workbook_version:"version"},
    fields:[
      {field_id:"project_setup.technical.capacity_mw",value:40},
      {field_id:"project_setup.technical.p50_hours",value:hours},
      {field_id:"project_setup.technical.cod_date",value:a},
      {field_id:"project_setup.technical.construction_months",value:18},
    ],
  });
  const read=(inputs, project="case", hash="hash", version="version")=>files.coverageProjectBasis(inputs,project,hash,version);
  assert.deepEqual(read(controls()),{grossAnnualMWh:100000,cod:a,constructionMonths:18});
  assert.equal(read(controls(),"case","different"),null);
  assert.equal(read(controls(),"other"),null);
  assert.equal(read(controls(),"case","hash","changed"),null);
  assert.equal(read(controls("")).grossAnnualMWh,null);
  assert.equal(read(controls("1,000")).grossAnnualMWh,null);
});

test("90 GWh share-based capacity references are 45/36/9 without changing coverage",()=>{
  const solar = [
    leg("a","ppa",a,b,".5",{uiKey:"a"}),leg("b","ppa",a,b,".4",{uiKey:"b"}),leg("c","ppa",a,b,".1",{uiKey:"c"}),
  ];
  const [yr]=C(solar,{start:a,end:b});
  assert.equal(yr.physicalShare,1);
  assert.deepEqual(yr.physicalLayers.map(l=>90*l.share),[45,36,9]);
});

test("fixed 50/40/10 GWh can exceed a matched 90 GWh P50 year; unknown bases stay unresolved",()=>{
  const interval={start:"2031-01-01",end:"2032-01-01"};
  const legs=[50,40,10].map((amount,i)=>leg("annual-"+i,"ppa",interval.start,interval.end,"",
    {uiKey:"annual-"+i,annual_unit:"GWh",annual_amount:String(amount)}));
  const evidence={
    cap_envelope_basis:"P50",horizon_start:interval.start,horizon_end_exclusive:interval.end,exceeded_slices:[],
    years:[{year:2031,available_p50_mwh:90000,committed_mwh:100000,exceeded:true,contracts:legs.map(l=>l.id)}],
  };
  let [o]=C(legs,interval,evidence);
  assert.equal(o.open,null);
  assert.deepEqual(o.reviewedVolume,{availableMWh:90000,committedMWh:100000,excessMWh:10000});
  assert.ok(Math.abs(o.physicalShare*100-111.111111)<1e-6);
  assert.deepEqual(o.physicalLayers.map(r=>r.mwh),[50000,40000,10000]);
  for(const unusable of [null,{...evidence,cap_envelope_basis:"P90"},
    {...evidence,years:[{...evidence.years[0],committed_mwh:90000}]},
    {...evidence,years:[{...evidence.years[0],contracts:["different"]}]},
    {...evidence,horizon_end_exclusive:"2031-12-30"}]) {
    [o]=C(legs,interval,unusable);
    assert.equal(o.reviewedVolume,null); assert.equal(o.open,null);
  }
  assert.equal(C([{...legs[0],start_date:"2031-01-02"},...legs.slice(1)],interval,evidence).at(-1).reviewedVolume,null);
  const residual=leg("merchant","merchant",interval.start,interval.end,"",{uiKey:"market",merchantVolume:"residual"});
  [o]=C([...legs,residual],interval,{...evidence,years:[{...evidence.years[0],available_p50_mwh:125000,exceeded:false}]});
  assert.equal(o.open,0); assert.equal(o.physicalLayers.at(-1).mwh,25000);
});

test("OD-TIME reporting period end is converted once to the contractual exclusive day",async()=>{
  const {operatingContractWindow}=await import(pathToFileURL(join(dir,"contractCoverage.mjs")));
  const window={start:"2031-03-01",end:"2056-02-29"};
  assert.deepEqual(operatingContractWindow(window,true),{start:"2031-03-01",end:"2056-03-01"});
  assert.deepEqual(operatingContractWindow(window,false),window);
  assert.equal(operatingContractWindow({start:"2031-02-28",end:"2031-02-29"},true),null);
});

test("both dated calendars let a contract run through the last day of operation",async()=>{
  const {isDatedCalendar,operatingContractWindow}=await import(pathToFileURL(join(dir,"contractCoverage.mjs")));
  for(const [version,dated] of [["OD-TIME-01/v1",true],["OD-TIME-02/v1",true],["",false],[undefined,false],["LEGACY_CALENDAR/v0",false]]) assert.equal(isDatedCalendar(version),dated);
  assert.equal(operatingContractWindow({start:"2031-06-24",end:"2056-06-23"},isDatedCalendar("OD-TIME-02/v1")).end,"2056-06-24");
});
