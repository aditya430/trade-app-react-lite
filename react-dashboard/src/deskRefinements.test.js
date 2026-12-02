import test from 'node:test';
import assert from 'node:assert/strict';
import {tableDate,columnType,columnLabel,cellMatches,COLUMN_OPERATORS} from './tableData.js';
import {duration,correctionDelta,telegramLanding,savedRsView} from './deskPresentation.js';
test('table filters distinguish financial numbers, dates and contract identity',()=>{
 assert.equal(columnType('Net P&L ₹',['₹12,000','—','-5']),'number');
 assert.equal(columnType('Exit date',['25 Nov 2026, 14:20']),'date');
 assert.equal(columnType('Symbol / contract',['1234']),'text');
 assert.equal(columnType('Interpretation',['Possible long buildup']),'text');
 assert.equal(columnType('RVOL',[]),'number');
 assert.equal(COLUMN_OPERATORS.number[0][0],'numberEquals');
 assert.equal(columnLabel('F ENTR PRICE'),'Futures entry');
});
test('date filters use the displayed exchange day, validate dates and retain missing data',()=>{
 assert.equal(tableDate('2026-11-25T19:00:00Z'),'2026-11-26');
 assert.equal(tableDate('25 Nov 2026, 14:20'),'2026-11-25');
 assert.equal(tableDate('2026-02-30'),null);
 assert.equal(cellMatches('2026-11-25T19:00:00Z',{op:'dateEquals',value:'2026-11-26'}),true);
 assert.equal(cellMatches('24 Nov 2026',{op:'dateGte',value:'2026-11-25'}),false);
 assert.equal(cellMatches('—',{op:'dateLte',value:'2026-11-25'}),false);
 assert.equal(cellMatches('—',{op:'empty'}),true);
});
test('human timing labels retain sub-second precision and do not present unknown as zero',()=>{
 assert.equal(duration(null),'—');assert.equal(duration(30200.7),'30.2 s');
 assert.equal(duration(4.3),'4.3 ms');assert.equal(duration(0),'0 ms');
 assert.equal(duration(60000),'1.0 min');assert.equal(duration(3600000),'1.0 h');
});
test('RS starts in Group Performance and remembers only valid per-user views',()=>{
 const tabs=['groups','overview','stocks','rotation'];
 assert.deepEqual(savedRsView({getItem:()=>null},'one',tabs),{tab:'groups',mode:'completed'});
 assert.deepEqual(savedRsView({getItem:key=>key==='one'?'"bad"':'{}'},'one',tabs),{tab:'groups',mode:'completed'});
 assert.deepEqual(savedRsView({getItem:()=>'{"tab":"stocks","mode":"today"}'},'one',tabs),{tab:'stocks',mode:'today'});
 assert.equal(savedRsView({getItem(){throw Error('blocked');}},'one',tabs).tab,'groups');
});
test('Telegram landing never submits orders and prioritizes configured daily work',()=>{
 assert.equal(telegramLanding({channels:[]},true),'Connections');
 assert.equal(telegramLanding({channels:[{}],approvals:[]},true),'Calls');
 assert.equal(telegramLanding({channels:[{}],approvals:[{status:'pending'}]},true),'Approvals');
 assert.equal(telegramLanding({channels:[],approvals:[{}]},false),'Calls');
 assert.equal(telegramLanding({channels:[{}],approvals:[{expires_at:'2026-11-25T10:00:00Z'}]},true,Date.parse('2026-11-27T10:00:00Z')),'Calls');
});
test('correction price preview respects short direction, missing quantity and partial exits',()=>{
 const row={exit_price:100,quantity:50,side:'long'};
 assert.equal(correctionDelta(row,110),500);
 assert.equal(correctionDelta({...row,side:'short'},110),-500);
 assert.equal(correctionDelta({...row,partial_lots:1},110),null);
 assert.equal(correctionDelta({...row,quantity:null},110),null);
 assert.equal(correctionDelta({...row,side:'unknown'},110),null);
});
