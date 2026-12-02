import test from 'node:test';
import assert from 'node:assert/strict';
import {chartCursorReady,mergeChartHistory,chartRetryAt,mergePairedChart} from './chartHistoryPaging.js';
import {mergeNiftyChart} from './niftyChartPaging.js';

const cursor='2026-11-19T09:15:00+05:30';
test('temporary archive failures retry after the stated delay without exhausting history',()=>{
 assert.equal(chartRetryAt({pending:true,retry_after_seconds:60},1000),61000);
 assert.equal(chartRetryAt({},1000),1000);
 assert.equal(chartCursorReady(cursor,{pending:true,retry_after_seconds:60}),false);
});
test('a warming empty older page stays retryable and keeps its frontier',()=>{
 const current={has_older:true,next_before:cursor,available_through:'2026-11-25'};
 const incoming={has_older:false,next_before:null,pending:true};
 assert.equal(chartCursorReady(cursor,incoming),false);
 const result=mergeChartHistory(current,incoming,true,cursor);
 assert.equal(result.has_older,true);assert.equal(result.next_before,cursor);
 assert.equal(result.available_through,current.available_through);
});
test('a prepared end page exhausts the frontier; a warming page can advance with older data',()=>{
 assert.equal(chartCursorReady(cursor,{pending:false}),true);
 const result=mergeChartHistory({has_older:true},{has_older:false,next_before:null,pending:false},true,cursor);
 assert.equal(result.has_older,false);
 assert.equal(chartCursorReady(cursor,{pending:true,next_before:'2026-10-01T09:15:00+05:30'}),true);
});
test('live refresh preserves the loaded prefix frontier while advancing freshness',()=>{
 const result=mergeChartHistory({older_loaded:true,has_older:false,next_before:null,available_from:'2025-12-01'},
  {has_older:true,next_before:cursor,pending:false,available_through:'2026-11-26'});
 assert.equal(result.has_older,false);assert.equal(result.available_from,'2025-12-01');
 assert.equal(result.available_through,'2026-11-26');
});

const response=(dates,optionKey='EXACT',underlyingKey='FUT')=>({underlying_instrument_key:underlyingKey,
 candles:dates.map((time,i)=>({time,close:i+1})),option:{instrument_key:optionKey,candles:dates.map((time,i)=>({time,close:i+10}))},
 history:{has_older:true,next_before:dates[0]},warning:dates.at(-1)});
test('NIFTY prepends both exact series and preserves latest overlays across refreshes',()=>{
 const current=response(['2026-11-19','2026-11-20']);
 const result=mergeNiftyChart(current,response(['2026-10-20','2026-11-19']),true,cursor);
 assert.deepEqual(result.candles.map(c=>c.time),['2026-10-20','2026-11-19','2026-11-20']);
 assert.deepEqual(result.option.candles.map(c=>c.time),result.candles.map(c=>c.time));
 assert.equal(result.candles[1].close,current.candles[0].close);assert.equal(result.warning,current.warning);
 const refreshed=mergeNiftyChart(result,response(['2026-11-20','2026-11-21']));
 assert.equal(refreshed.candles[0].time,'2026-10-20');assert.equal(refreshed.candles.at(-1).time,'2026-11-21');
});
test('NIFTY contract changes never splice different underlying or premium contracts',()=>{
 const current=response(['2026-11-19']),next=response(['2026-11-20'],'NEW_OPTION','NEW_FUT');
 const result=mergeNiftyChart(current,next);
 assert.equal(result.candles.length,1);assert.equal(result.option.candles.length,1);
 assert.equal(result.option.instrument_key,'NEW_OPTION');assert.equal(mergeNiftyChart(current,next,true,cursor),current);
});

test('paired chart indicators retain the loaded prefix and latest settings across older pages and live refreshes',()=>{
 const current={underlying:[{time:'2026-11-20'}],studies:{parameters:{bb_length:20},rows:[{time:'2026-11-20',supertrend:25000}]},history:{}};
 const old={underlying:[{time:'2026-10-20'}],studies:{parameters:{bb_length:99},rows:[{time:'2026-10-20',supertrend:24000}]},history:{}};
 const merged=mergePairedChart(current,old,true,'2026-11-20');
 assert.equal(merged.studies.rows.length,2);assert.equal(merged.studies.parameters.bb_length,20);
 const fresh={underlying:[{time:'2026-11-21'}],studies:{parameters:{bb_length:20},rows:[{time:'2026-11-21',supertrend:25100}]},history:{}};
 const result=mergePairedChart(merged,fresh,false);
 assert.deepEqual(result.studies.rows.map(r=>r.time),['2026-10-20','2026-11-20','2026-11-21']);
});
