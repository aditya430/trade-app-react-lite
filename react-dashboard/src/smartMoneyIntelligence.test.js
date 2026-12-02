import test from 'node:test';
import assert from 'node:assert/strict';
import {reportCsv,REPORT_FIELDS,FUTURES_POSITIONING,futuresPositioningView,optionQuantityStatus,participationReadiness,smartMoneyOverviewEvidence,activityReadiness,optionActivityState} from './smartMoneyIntelligence.js';
test('empty confirmed views explain detected and unavailable rows without promoting them',()=>{
 const rows=[{status:'detected',checks:[{label:'20 exact-contract sessions',passed:false}]},{status:'unavailable',reason:'No timestamped option quote'},{status:'detected',checks:[{label:'20 exact-contract sessions',passed:null}]}];
 assert.deepEqual(activityReadiness(rows),{total:3,confirmed:0,detected:2,unavailable:1,blockers:[{reason:'20 exact-contract sessions',count:2},{reason:'No timestamped option quote',count:1}]});
 assert.equal(smartMoneyOverviewEvidence({intelligence:{options:rows}}).options.length,0);
 assert.equal(activityReadiness([{status:'confirmed',checks:[]}]).confirmed,1);
});
test('evidence exports preserve negative numeric changes and block spreadsheet formulas',()=>{
 const csv=reportCsv([{holder:' =HYPERLINK("bad")',change_pp:-1.25,reason:'line 1\nline 2'}],['holder','change_pp','reason']);
 assert.ok(csv.startsWith('\ufeff'));assert.ok(csv.includes('"\' =HYPERLINK(""bad"")"'));assert.ok(csv.includes('"-1.25"'));assert.ok(csv.includes('line 1\nline 2'));
});
test('ownership exports retain comparison periods and availability rather than claiming a score',()=>{
 for(const dataset of ['holding','shareholding']){assert.ok(REPORT_FIELDS[dataset].includes('change_pp'));assert.ok(REPORT_FIELDS[dataset].includes('available_at'));assert.ok(REPORT_FIELDS[dataset].includes('prior_period'));assert.ok(!REPORT_FIELDS[dataset].includes('probability'));}
});
test('positioning cards count all four recorded interpretations and filter without losing neutral or unavailable rows in All',()=>{
 const futures={};
 for(const category of FUTURES_POSITIONING){
  futures[category.id]={label:category.inference,status:'detected'};
  futures[category.id+'2']={label:category.inference,status:'confirmed'};
 }
 futures.NEUTRAL={label:'Neutral / unchanged',status:'detected'};
 futures.MISSING={status:'unavailable',reason:'No current contract',price_change_pct:2,oi_change_pct:3};
 const all=futuresPositioningView(futures);
 assert.equal(all.total,10);assert.equal(all.rows.length,10);assert.equal(all.unclassified,2);
 for(const category of FUTURES_POSITIONING){
  const selected=futuresPositioningView(futures,category.id);
  assert.equal(selected.counts[category.id],2);assert.equal(selected.rows.length,2);
  assert.ok(selected.rows.every(row=>row.label===category.inference));
  assert.deepEqual(selected.counts,all.counts);
 }
 assert.equal(futures.MISSING.interpretation,undefined);
 assert.deepEqual(futuresPositioningView({},'long_buildup'),{counts:{long_buildup:0,short_buildup:0,short_covering:0,long_unwinding:0},total:0,unclassified:0,rows:[]});
});
test('option unit diagnostics use each observed record rather than assuming a global setting fixes old quantities',()=>{
 assert.deepEqual(optionQuantityStatus([{volume:100,oi:500,volume_unit:'contracts',oi_unit:'units'},{volume:0,oi:0},{status:'unavailable'},{volume:10,volume_unit:'units'}]),{observed:3,unverified:1});
 assert.deepEqual(optionQuantityStatus([{volume:10,volume_unit:'units',oi:100}]),{observed:1,unverified:1});
 assert.deepEqual(optionQuantityStatus([]),{observed:0,unverified:0});
});
test('directional interpretations remain separate from confirmation and a blocked publication gate',()=>{
 const diagnostics={status:'blocked',reason:'Coverage below 99%',futures:{BULL:{label:'Possible long buildup',direction:'bullish',status:'detected',checks:[{key:'rvol',label:'Comparable volume',passed:null}]},BEAR:{label:'Possible short buildup',direction:'bearish',status:'confirmed',checks:[{key:'rvol',label:'Comparable volume',passed:true}]}},diagnostics:[{symbol:'BULL',diagnostics:[{direction:'bullish',candidate:false,checks:[{key:'liquidity',label:'Turnover',passed:null}]}]}]};
 const result=participationReadiness(diagnostics);
 assert.equal(result.interpreted,2);assert.equal(result.confirmedFutures,1);assert.equal(result.dailyCandidates,0);
 assert.equal(result.evaluations.find(row=>row.symbol==='BEAR').state,'blocked_by_coverage');
 assert.match(result.evaluations.find(row=>row.symbol==='BEAR').reason,/99%/);
 assert.equal(result.evaluations[0].state,'not_qualified');assert.ok(result.blockers.some(item=>item.reason==='Unavailable: Comparable volume'));
 assert.equal(participationReadiness({...diagnostics,status:'ready'}).evaluations.find(row=>row.symbol==='BEAR').state,'qualified');
});
test('overview exposes actual confirmed evidence and qualified/coverage-blocked rows only',()=>{
 const diagnostics={status:'blocked',reason:'Coverage below 99%',futures:{
  CONFIRMED:{label:'Possible long buildup',direction:'bullish',status:'confirmed',checks:[]},
  DETECTED:{label:'Possible short buildup',direction:'bearish',status:'detected',checks:[]},
  MISSING:{status:'unavailable',checks:[]}},
  intelligence:{options:[{instrument_key:'ok',status:'confirmed'},{instrument_key:'warming',status:'detected'},{instrument_key:'missing',status:'unavailable'}]},
  diagnostics:[{symbol:'DAILY',diagnostics:[{direction:'bullish',candidate:true,confirmed:false,checks:[]},{direction:'bearish',candidate:false,checks:[]}]},
   {symbol:'CONFIRMED',diagnostics:[{direction:'bullish',candidate:true,confirmed:true,checks:[]}]}]};
 const original=JSON.stringify(diagnostics),blocked=smartMoneyOverviewEvidence(diagnostics);
 assert.deepEqual(Object.keys(blocked.futures),['CONFIRMED']);
 assert.deepEqual(blocked.options.map(row=>row.instrument_key),['ok']);
 assert.equal(blocked.participation.length,2);assert.equal(blocked.blocked,2);assert.equal(blocked.qualified,0);
 assert.ok(blocked.participation.every(row=>row.state==='blocked_by_coverage'));
 assert.ok(blocked.participation.every(row=>row.id.startsWith('daily:')&&row.type!=='Futures positioning'));
 const ready=smartMoneyOverviewEvidence({...diagnostics,status:'ready'});
 assert.equal(ready.qualified,1);assert.equal(ready.blocked,0);
 assert.deepEqual(ready.participation.map(row=>row.id),['daily:CONFIRMED:bullish']); // Preserve a distinct daily study for the same stock; don't repeat its futures study.
 assert.equal(JSON.stringify(diagnostics),original);
 assert.deepEqual(smartMoneyOverviewEvidence({}),{futures:{},options:[],participation:[],qualified:0,blocked:0});
});

test('complete stocks publish independently while missing feature coverage stays blocked',()=>{
 const diagnostics={publication_policy:'per_symbol_v2',status:'partial',fresh_symbols:['READY','FEATURES'],requested_symbols:['READY','FEATURES','MISSING'],
  futures:{READY:{status:'confirmed',publication_allowed:true,checks:[]}},
  diagnostics:[{symbol:'READY',publication_allowed:true,diagnostics:[{candidate:true,confirmed:true,coverage:.8,direction:'bullish',checks:[]}]},
   {symbol:'FEATURES',publication_allowed:true,diagnostics:[{candidate:true,confirmed:false,coverage:.6,minimum_coverage_pct:80,missing_features:['delivery','futures'],direction:'bullish',checks:[]}]}]};
 const result=participationReadiness(diagnostics);
 assert.equal(result.evaluations.find(row=>row.id==='future:READY').state,'qualified');
 assert.equal(result.evaluations.find(row=>row.id==='daily:READY:bullish').state,'qualified');
 const blocked=result.evaluations.find(row=>row.symbol==='FEATURES');
 assert.equal(blocked.state,'blocked_by_coverage');assert.match(blocked.reason,/60% \/ 80%/);assert.match(blocked.reason,/delivery, futures/);
});

test('option detail shows real warming observations when none confirm, preserving overview and manual filters',()=>{
 const warming=[{status:'detected'},{status:'unavailable'}];
 assert.equal(optionActivityState(warming),'all');
 assert.equal(optionActivityState([...warming,{status:'confirmed'}]),'confirmed');
 assert.equal(optionActivityState(warming,'confirmed'),'confirmed');
 assert.equal(optionActivityState(warming,'auto',true),'confirmed');
 assert.equal(optionActivityState([{status:'confirmed'}],'all'),'all');
});

 test('recorded overview keeps observed values without promoting unconfirmed states',async()=>{
 const {recordedOverviewEvidence,smartMoneyOverviewEvidence}=await import('./smartMoneyIntelligence.js');
 const diagnostics={futures:{A:{status:'unavailable',price_change_pct:0,oi_change_pct:2},B:{status:'unavailable',price_change_pct:null},C:{status:'unavailable',price_change_pct:'',oi_change_pct:false}},intelligence:{options:[{symbol:'A',status:'detected',price:12},{symbol:'B',status:'unavailable',price:null},{symbol:'C',status:'unavailable',price:' ',spread_pct:false}]}};
 assert.deepEqual(Object.keys(recordedOverviewEvidence(diagnostics).futures),['A']);assert.equal(recordedOverviewEvidence(diagnostics).options.length,1);
 assert.equal(smartMoneyOverviewEvidence(diagnostics).options.length,0);assert.deepEqual(smartMoneyOverviewEvidence(diagnostics).futures,{});
 });
