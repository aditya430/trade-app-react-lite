import test from 'node:test';import assert from 'node:assert/strict';
import {strengthRows,rankingCsv,combineStrengthStocks,strengthComparisonPath} from './strengthRankingData.js';
const rows=[{symbol:'A',sector:'Finance',industry:'Markets',rating:99,weighted_score_pct:45,rating_change_1w:5,stage:'Advancing',returns:{'63':10}}, {symbol:'B',sector:'Health',industry:'Pharma',rating:75,rating_change_1w:15,stage:'Advancing'}, {symbol:'C',sector:'Finance',industry:'Markets',rating:null,reason:'Missing prices'}];
test('filters do not recalculate percentile ratings and keep unrated stocks unless filtered',()=>{
 assert.deepEqual(strengthRows(rows,{sector:'Finance'}).map(r=>r.rating),[99,null]);
 assert.deepEqual(strengthRows(rows,{minimum:'80'}).map(r=>r.symbol),['A']);
 assert.deepEqual(strengthRows(rows,{query:'PHARMA'}).map(r=>r.symbol),['B']);
 assert.deepEqual(strengthRows(rows,{sort:'rating_change_1w'}).map(r=>r.symbol),['B','A','C']);
 assert.deepEqual(rows.map(r=>r.symbol),['A','B','C']);
});
test('export includes score, rating dates and history basis without substituting false zeros',()=>{
 const csv=rankingCsv([rows[0],rows[2]],{as_of:'2026-11-13',model_version:'v1',reference_eligible:750});
 assert.ok(csv.includes('"rating_change_1w"'));assert.ok(csv.includes('"2026-11-13"'));
 assert.ok(csv.includes('"99"'));assert.ok(csv.includes('"Missing prices"'));
 assert.equal(csv.split('\r\n').length,3);
 assert.equal(rows[2].rating,null);
});

test('combined stocks keep fixed ratings and join comparisons only for the same universe and end date',()=>{
 const comparison={universe:'fno',start_date:'2026-11-06',end_date:'2026-11-13',rows:[{symbol:'A',rs_ratio:1.12,rs_nifty500_pct:0,status:'Available',rs_vs_industry:1.04}]};
 const merged=combineStrengthStocks(rows,comparison,'2026-11-13','fno');
 assert.equal(merged[0].rating,99);assert.equal(merged[0].rs_ratio,1.12);assert.equal(merged[0].rs_nifty500_ratio,1);
 assert.equal(merged[2].rating,null);assert.equal(merged[2].rs_nifty500_ratio,null);
 assert.deepEqual(strengthRows(merged,{drillFilter:'above1'}).map(r=>r.symbol),['A']);
 assert.deepEqual(strengthRows(merged,{drillFilter:'available'}).map(r=>r.symbol),['A']);
 for(const [asOf,universe] of [['2026-11-12','fno'],['2026-11-13','nifty50']])assert.equal(combineStrengthStocks(rows,comparison,asOf,universe)[0].rs_ratio,undefined);
 assert.equal(rows[0].rs_ratio,undefined);
});

test('all four index comparisons retain neutral/missing values and export their status',()=>{
 const comparison={universe:'fno',start_date:'2026-11-06',end_date:'2026-11-13',rows:[{symbol:'A',status:'Available',rs_ratio:1.1,rs_nifty500_pct:5,rs_banknifty_pct:0,rs_midcap100_pct:-10,rs_smallcap100_pct:null,benchmark_status:{banknifty:'Available',smallcap100:'Missing index close'}}]};
 const merged=combineStrengthStocks(rows,comparison,'2026-11-13','fno');
 assert.equal(merged[0].rs_banknifty_ratio,1);assert.equal(merged[0].rs_midcap100_ratio,.9);assert.equal(merged[0].rs_smallcap100_ratio,null);
 assert.equal(merged[0].rating,99);
 const mismatched=combineStrengthStocks(rows,comparison,'2026-11-12','fno');assert.equal(mismatched[0].rs_banknifty_ratio,null);
 const csv=rankingCsv(merged,{as_of:'2026-11-13'});assert.ok(csv.includes('"rs_banknifty_ratio"'));assert.ok(csv.includes('"rs_midcap100_pct"'));assert.ok(csv.includes('"Missing index close"'));
 assert.deepEqual(strengthRows(merged,{sort:'rs_banknifty_ratio'}).map(r=>r.symbol),['A','B','C']);
});

test('stock comparison requests use the rating session rather than the unfinished requested day',()=>{
 const path=strengthComparisonPath('2026-09-01','2026-11-30','nifty500');
 const url=new URL(path,'http://local');
 assert.equal(url.pathname,'/scanners/relative-strength');
 assert.deepEqual(Object.fromEntries(url.searchParams),{start:'2026-09-01',end:'2026-11-30',universe:'nifty500'});
 for(const [start,end] of [['2026-09-01',null],['2026-12-01','2026-11-30'],['2026-11-30','2026-11-30'],['','2026-11-30']])assert.equal(strengthComparisonPath(start,end,'fno'),null);
});

test('loading and request errors do not label stored stock prices missing or fabricate zeros',()=>{
 const pending=combineStrengthStocks(rows,null,'2026-11-30','fno',{pending:true});
 assert.equal(pending[0].comparison_status,'Loading comparison…');
 assert.equal(pending[0].rs_ratio,undefined);assert.equal(pending[0].end_price,undefined);
 const failed=combineStrengthStocks(rows,null,'2026-11-30','fno',{error:'Price source unavailable'});
 assert.equal(failed[0].comparison_status,'Comparison unavailable');
 const comparison={universe:'fno',end_date:'2026-11-30',rows:[{symbol:'A',status:'Available',stock_return_pct:0,rs_ratio:1,rs_nifty500_pct:0,start_price:100,end_price:100,rs_vs_industry:1,industry_peer_count:1},
  {symbol:'B',status:'Missing stock close on comparison dates',industry_peer_count:0}]};
 const available=combineStrengthStocks(rows,comparison,'2026-11-30','fno',{pending:true,error:'Retrying'});
 assert.equal(available[0].comparison_status,'Available');assert.equal(available[0].stock_return_pct,0);
 assert.equal(available[0].end_price,100);assert.equal(available[0].industry_peer_count,1);
 assert.equal(available[1].comparison_status,'Missing stock close on comparison dates');
 assert.equal(available[2].comparison_status,'Loading comparison…');
});
