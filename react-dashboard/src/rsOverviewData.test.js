import test from 'node:test';
import assert from 'node:assert/strict';
import {overviewStocks,overviewCsv,overviewPeriods} from './rsOverviewData.js';
import {strengthRows} from './strengthRankingData.js';
const rows=[{symbol:'A',rating:99,state:'leading',sector:'Finance',trend_health:5,changes_1d:{new_leading:true},changes_1w:{lagging_to_leading:true}},{symbol:'B',rating:85,state:'lagging',trend_health:2,changes_1d:{new_leading:false},changes_1w:{lagging_to_leading:false}},{symbol:'C',rating:null,state:'unavailable',trend_health:null,changes_1d:{new_leading:null}}];
test('strict >85 and missing values, shared state and transition filters',()=>{
 assert.deepEqual(overviewStocks(rows).map(r=>r.symbol),['A']);
 assert.deepEqual(overviewStocks(rows,'all').map(r=>r.symbol),['A','B','C']);
 assert.deepEqual(overviewStocks(rows,'new_leading','1d').map(r=>r.symbol),['A']);
 assert.equal(overviewStocks(rows,'lagging_to_leading','1d').length,0);
 assert.equal(overviewStocks(rows,'lagging_to_leading','1w').length,1);
 assert.equal(overviewStocks(rows,'above85','1d','Finance').length,1);
 assert.equal(overviewStocks(rows,'trend5').length,1);
 assert.equal(overviewStocks(rows,'unavailable').length,1);
});
test('twenty completed sessions use a distinct period and matching CSV return',()=>{
 assert.deepEqual(overviewPeriods.map(p=>p.sessions),[1,5,20]);
 const sample=[{symbol:'A',rating:99,previous_state_20s:'lagging',changes_20s:{lagging_to_leading:true},return_20d_pct:12.5}];
 assert.equal(overviewStocks(sample,'lagging_to_leading','20s').length,1);
 assert.equal(overviewStocks(sample,'lagging_to_leading','1w').length,0);
 const csv=overviewCsv(sample,{transitions:{'20s':{comparison_date:'2026-10-16'}}},'20s');
 assert.ok(csv.includes('previous_state_20s')&&csv.includes('return_20d_pct')&&csv.includes('2026-10-16'));
 assert.ok(csv.includes('"20"')&&csv.includes('"12.5"'));
 assert.ok(!csv.includes('return_5d_pct'));
});
test('stock subset drilldown preserves fixed ratings and empty selection',()=>{
 assert.deepEqual(strengthRows(rows,{drillFilter:{symbols:['B']}}).map(r=>r.symbol),['B']);
 assert.equal(strengthRows(rows,{drillFilter:{symbols:[]}}).length,0);
 assert.equal(strengthRows(rows,{drillFilter:{symbols:['A']}})[0].rating,99);
});
test('csv retains date, benchmark and selected prior-state field',()=>{
 const csv=overviewCsv(rows,{as_of:'2026-11-13',universe:'fno',benchmark:'nifty500'},'1w');
 assert.ok(csv.includes('previous_state_1w'));
 assert.ok(csv.includes('2026-11-13')&&csv.includes('nifty500'));
 assert.ok(!csv.includes('undefined'));
});
