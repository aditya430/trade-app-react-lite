import test from 'node:test';import assert from 'node:assert/strict';
import {STUDIES,computeStudy,cleanStudies,sma,wma,extrema,sessionVwap,createStudyCalculator} from './displayStudies.js';
const study=(type,params={})=>({id:type,type,enabled:true,params});
const rows=Array.from({length:120},(_,i)=>({time:new Date(Date.UTC(2026,10,30,4,i*5)).toISOString(),open:100+i,high:102+i,low:99+i,close:101+i+.8*Math.sin(i*1.9),volume:1000+i*10}));
test('averages and windows match fixed reference values and retain warm-up gaps',()=>{
 assert.deepEqual(sma([1,2,3,4,5],3),[null,null,2,3,4]);assert.deepEqual(wma([1,2,3,4,5],3),[null,null,14/6,20/6,26/6]);
 assert.deepEqual(extrema([5,1,4,2,8],3),[null,null,5,4,8]);assert.deepEqual(extrema([5,1,4,2,8],3,false),[null,null,1,1,2]);
 assert.deepEqual(sma([1,null,3,4,5],3),[null,null,null,null,4]);
});
test('all standard studies produce finite values on appropriate history',()=>{
 for(const type of Object.keys(STUDIES)){const r=computeStudy(rows,study(type));assert.ok(r.values,type);for(const values of Object.values(r.values))assert.ok(values.every(v=>v==null||Number.isFinite(v)),type);assert.equal(r.reason,null,type);}
});
test('Bollinger, ROC and Donchian match numerical fixtures',()=>{
 const simple=[1,2,3,4,5].map((close,i)=>({...rows[i],open:close,high:close+1,low:close-1,close}));
 const bb=computeStudy(simple,study('bb',{period:3,multiplier:2}));assert.equal(bb.values.main[2],2);assert.ok(Math.abs(bb.values.upper[2]-(2+2*Math.sqrt(2/3)))<1e-10);
 assert.equal(computeStudy(simple,study('roc',{period:2})).values.main[2],200);
 const dc=computeStudy(simple,study('donchian',{period:3}));assert.equal(dc.values.upper[2],4);assert.equal(dc.values.lower[2],0);
});
test('VWAP resets at the IST session boundary and absent volume is unavailable',()=>{
 const input=[{time:'2026-11-30T09:15:00+05:30',high:10,low:10,close:10,volume:2},{time:'2026-11-30T09:20:00+05:30',high:20,low:20,close:20,volume:1},{time:'2026-12-01T09:15:00+05:30',high:30,low:30,close:30,volume:1}];
 assert.deepEqual(sessionVwap(input),[10,40/3,30]);assert.ok(computeStudy(rows.map(r=>({...r,volume:null})),study('vwap')).reason);
});
test('calculator reuses unchanged candles and invalidates corrected history, with bounded study cache',()=>{
 const calculator=createStudyCalculator(),s=study('ema');const first=calculator.compute(rows,[s]);const second=calculator.compute(rows.map(r=>({...r})),[s]);assert.equal(first[0].values,second[0].values);
 const corrected=rows.map((r,i)=>i===40?{...r,close:r.close+5}:r);assert.notEqual(calculator.compute(corrected,[s])[0].values,first[0].values);
 calculator.compute(rows,[s,study('sma')]);assert.equal(calculator.size,2);calculator.compute(rows,[]);assert.equal(calculator.size,0);
 assert.equal(cleanStudies(Array.from({length:40},(_,i)=>({...s,id:String(i)}))).length,12);
});
test('live append and last-bar corrections match full calculations for every study',()=>{
 const closeEnough=(actual,expected,label)=>{for(const [name,values] of Object.entries(expected.values)){assert.equal(actual.values[name].length,values.length,label);values.forEach((v,i)=>{const a=actual.values[name][i];if(v==null)assert.equal(a,null,`${label} ${name} ${i}`);else assert.ok(Math.abs(a-v)<1e-7*Math.max(1,Math.abs(v)),`${label} ${name} ${i}: ${a} != ${v}`);});}assert.equal(actual.reason,expected.reason,label);};
 for(const type of Object.keys(STUDIES)){
  const s=study(type),calculator=createStudyCalculator();let data=rows.slice(0,60);calculator.compute(data,[s]);
  data=[...data.slice(0,-1),{...data.at(-1),close:data.at(-1).close+.25}];closeEnough(calculator.compute(data,[s])[0],computeStudy(data,s),type+' corrected live');
  data=[...data,...rows.slice(60,63)];closeEnough(calculator.compute(data,[s])[0],computeStudy(data,s),type+' appended');
  data=data.map((r,i)=>i===20?{...r,close:r.close+.5}:r);closeEnough(calculator.compute(data,[s])[0],computeStudy(data,s),type+' historical correction');
 }
});
