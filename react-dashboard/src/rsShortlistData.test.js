import test from 'node:test';
import assert from 'node:assert/strict';
import {currentShortlistRows,filterShortlist,shortlistCsv} from './rsShortlistData.js';
import {RS_GUIDE_TOPICS} from './relativeStrengthGuideData.js';
const at=Date.parse('2026-11-20T09:46:00+05:30');
const row={id:'long',symbol:'TEST',side:'LONG',state:'Eligible',entry:104,stop:100,sector:'Auto',industry:'Components',eligibility_reason:'All passed',reasons:[],checks:{},valid_until:new Date(at+60000).toISOString(),source_valid_until:new Date(at+10000).toISOString()};
const data={model_version:'v1',session_date:'2026-11-20',benchmark:{label:'Nifty 500',quote_at:new Date(at).toISOString()},rows:[row]};
test('fresh source supports indicative entry; aged source, expiry and refresh errors suppress it',()=>{
 assert.equal(currentShortlistRows(data,at)[0].entry,104);
 assert.equal(currentShortlistRows(data,at+11000)[0].state,'Blocked');
 assert.equal(currentShortlistRows(data,at+11000)[0].entry,null);
 assert.equal(currentShortlistRows(data,at+60000)[0].state,'Expired');
 assert.equal(currentShortlistRows(data,at,true)[0].entry,null);
 assert.equal(data.rows[0].entry,104);
});
test('direction, eligibility and full reason search work together',()=>{
 const rows=[row,{...row,id:'short',side:'SHORT',state:'Blocked',eligibility_reason:'Missing session minutes'}];
 assert.equal(filterShortlist(rows,{side:'SHORT',state:'Blocked',query:'missing'}).length,1);
 assert.equal(filterShortlist(rows,{side:'LONG',state:'Blocked'}).length,0);
 assert.equal(filterShortlist(rows,{query:'components'}).length,2);
});
test('export retains checks context, benchmark and missing values',()=>{
 const csv=shortlistCsv(data,[{...row,entry:null}]);
 assert.ok(csv.includes('"entry"')&&csv.includes('"Nifty 500"')&&csv.includes('"2026-11-20"'));
 assert.ok(!csv.includes('undefined')&&!csv.includes('null'));
});
test('RS help documents the shortlist and both directional rules',()=>{
 const topic=RS_GUIDE_TOPICS.find(t=>t.id==='shortlist');
 const text=JSON.stringify(topic);
 assert.ok(text.includes('≥85')&&text.includes('≤15')&&text.includes('09:45')&&text.includes('90 seconds'));
});
