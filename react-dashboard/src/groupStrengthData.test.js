import test from 'node:test';
import assert from 'node:assert/strict';
import {groupStrengthRows,groupStrengthCsv} from './groupStrengthData.js';
import {strengthRows} from './strengthRankingData.js';

const rows=[{name:'Defence',rating:99,rank:1,rank_change_1d:2,rank_change_1w:-1,rating_change_1d:49,members:['A','B'],returns:{63:20},reason:null},{name:'Digital',rating:50,rank:2,rank_change_1d:3,rank_change_1w:1},{name:'Railways',rating:null,rank:null,reason:'Incomplete history'}];
test('group searches and sorts retain the full-population rating and unavailable values',()=>{
 assert.deepEqual(groupStrengthRows(rows).map(r=>r.name),['Defence','Digital','Railways']);
 assert.deepEqual(groupStrengthRows(rows,'digital').map(r=>r.rating),[50]);
 assert.deepEqual(groupStrengthRows(rows,'','rank_change_1d').map(r=>r.name),['Digital','Defence','Railways']);
 assert.deepEqual(groupStrengthRows(rows,'','rank').map(r=>r.rank),[1,2,null]);
 assert.equal(rows[0].name,'Defence');
});
test('CSV distinguishes rating points from rank places and exports unavailable data as blank',()=>{
 const csv=groupStrengthCsv(rows,{as_of:'2026-11-13',universe:'fno',model_version:'group-strength-v1'});
 assert.match(csv,/"rank_change_1d"/);assert.match(csv,/"rating_change_1d"/);
 assert.match(csv,/"20"/);assert.match(csv,/"A \| B"/);assert.match(csv,/"Incomplete history"/);
 assert.equal(csv.split('\r\n').length,4);
});
test('overlapping theme stock filters do not duplicate or rerank stocks',()=>{
 const stocks=[{symbol:'A',rating:90,themes:['Defence','Manufacturing']},{symbol:'B',rating:60,themes:['Manufacturing']},{symbol:'C',rating:99}];
 assert.deepEqual(strengthRows(stocks,{theme:'Manufacturing'}).map(r=>r.symbol),['A','B']);
 assert.deepEqual(strengthRows(stocks,{drillFilter:{theme:'Defence'}}).map(r=>r.rating),[90]);
 assert.deepEqual(strengthRows(stocks,{query:'manufacturing'}).map(r=>r.symbol),['A','B']);
});
