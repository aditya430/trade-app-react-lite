import test from 'node:test';import assert from 'node:assert/strict';import {numeric,compareCells,cellMatches,nextColumnSort,reconcileOrder,moveColumn} from './tableData.js';
test('financial numeric sorting and missing values remain correct in both directions',()=>{assert.equal(numeric('₹1,20,500.50'),120500.5);assert.equal(numeric('−2.5%'),-2.5);assert.ok(compareCells('₹900','₹1,200')<0);assert.ok(compareCells('—','50','desc')>0);assert.ok(compareCells('2026-11-18','2026-11-19')<0);});
test('column filters combine numeric, text and missing-data operations',()=>{assert.equal(cellMatches('₹1,250',{op:'gte',value:'1200'}),true);assert.equal(cellMatches('—',{op:'lt',value:'1200'}),false);assert.equal(cellMatches('PE · Bearish',{op:'contains',value:'bearish'}),true);assert.equal(cellMatches('CE',{op:'equals',value:'PE'}),false);assert.equal(cellMatches('—',{op:'empty'}),true);assert.equal(cellMatches('0',{op:'notEmpty'}),true);});
test('reorder reconciles changed schemas and does not mutate the data',()=>{const ids=['stock','price','pnl'];assert.deepEqual(reconcileOrder(['pnl','removed','pnl'],ids),['pnl','stock','price']);assert.deepEqual(moveColumn(ids,'pnl','stock'),['pnl','stock','price']);assert.deepEqual(ids,['stock','price','pnl']);});

test('column header sorting cycles without changing stored input or another column',()=>{
 const first=nextColumnSort(null,'rs');assert.deepEqual(first,{id:'rs',direction:'asc'});
 const second=nextColumnSort(first,'rs');assert.deepEqual(second,{id:'rs',direction:'desc'});
 assert.equal(nextColumnSort(second,'rs'),null);assert.deepEqual(nextColumnSort(second,'stock'),{id:'stock',direction:'asc'});
 assert.deepEqual(first,{id:'rs',direction:'asc'});assert.deepEqual(second,{id:'rs',direction:'desc'});
});
