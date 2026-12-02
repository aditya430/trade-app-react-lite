import test from 'node:test';
import assert from 'node:assert/strict';
import {executionBarIndex,niftyChartBars,niftyTradeMarkers,niftyTradeRange,updateNiftyViewport} from './niftyEmaChartData.js';

const bars=niftyChartBars(Array.from({length:30},(_,i)=>({time:new Date(Date.parse('2026-11-12T09:15:00+05:30')+i*300000).toISOString(),open:24000+i,high:24002+i,low:23999+i,close:24001+i})));
const trade={id:'t1',side:'CE',status:'closed',signal_bar_time:'2026-11-12T09:55:00+05:30',entry_time:'2026-11-12T10:00:03+05:30',entry_price:100,exit_time:'2026-11-12T10:25:04+05:30',exit_price:125,index_entry:24010};

test('execution markers follow actual fill timestamps, not the earlier signal candle',()=>{
  const result=niftyTradeMarkers(bars,[trade]);
  assert.equal(result.events.length,2);
  assert.equal(result.events[0].index,9);
  assert.equal(result.events[1].index,14);
  assert.equal(result.markers[0].shape,'arrowUp');
  assert.match(result.markers[0].text,/CE entry ₹100/);
  assert.match(result.markers[1].text,/exit ₹125/);
  assert.ok(result.markers.every(marker=>!('price' in marker))); // premium is not an index coordinate
});

test('PE arrows follow the bearish index direction; open and pending exits get no exit arrow',()=>{
  const result=niftyTradeMarkers(bars,[{...trade,side:'PE',status:'open',pending_exit_reason:'session_flat'}]);
  assert.equal(result.markers.length,1);
  assert.equal(result.markers[0].shape,'arrowDown');
  assert.equal(result.markers[0].position,'aboveBar');
});

test('UTC/IST aliases map to the same execution candle and naive ledger dates use IST',()=>{
  assert.equal(executionBarIndex(bars,'2026-11-12T04:30:03Z'),9);
  assert.equal(executionBarIndex(bars,'2026-11-12T10:00:03'),9);
});

test('missing, out-of-range and not-yet-loaded execution candles are not snapped to a different bar',()=>{
  const missing=bars.filter((_,index)=>index!==9);
  assert.equal(executionBarIndex(missing,trade.entry_time),-1);
  const result=niftyTradeMarkers(bars.slice(0,9),[trade]);
  assert.equal(result.markers.length,0);
  assert.equal(result.missing.length,2);
});

test('deduplicated ledger updates cannot duplicate the entry marker',()=>{
  const result=niftyTradeMarkers(bars,[{...trade,status:'open'},trade,trade]);
  assert.equal(result.markers.length,2);
});

test('entry and exit in the same candle remain distinct and stay sorted',()=>{
  const result=niftyTradeMarkers(bars,[{...trade,exit_time:'2026-11-12T10:01:00+05:30'}]);
  assert.equal(result.markers.length,2);
  assert.equal(result.markers[0].time,result.markers[1].time);
  assert.notEqual(result.markers[0].position,result.markers[1].position);
});

test('fit trade includes both entry and exit; live refresh preserves a panned/zoomed range',()=>{
  const wanted=niftyTradeRange(bars,trade);
  assert.ok(wanted.from<9 && wanted.to>14);
  const calls=[];
  const scale={setVisibleLogicalRange:r=>calls.push(['logical',r]),setVisibleRange:r=>calls.push(['time',r]),scrollToRealTime:()=>calls.push(['live'])};
  const chart={timeScale:()=>scale,priceScale:()=>({setAutoScale:v=>calls.push(['autoscale',v])})};
  const previous={key:'5m:t1',first:bars[0].chartTime,following:false,logicalRange:{from:3,to:14}};
  updateNiftyViewport(chart,previous,bars,'5m:t1',trade);
  assert.deepEqual(calls,[['logical',{from:3,to:14}]]);
  calls.length=0;
  updateNiftyViewport(chart,{...previous,following:true},bars,'5m:t1',trade);
  assert.deepEqual(calls,[['live']]);
  calls.length=0;
  updateNiftyViewport(chart,{...previous,first:bars[5].chartTime,timeRange:{from:bars[5].chartTime,to:bars[20].chartTime}},bars,'5m:t1',trade);
  assert.equal(calls[0][0],'time');
});

test('new timeframe/selection resets once, while malformed candles never reach the chart',()=>{
  assert.deepEqual(niftyChartBars([{time:'bad',open:1,high:2,low:0,close:1}]),[]);
  const calls=[];
  const chart={priceScale:()=>({setAutoScale:v=>calls.push(v)}),timeScale:()=>({setVisibleLogicalRange:r=>calls.push(r)})};
  updateNiftyViewport(chart,{key:'5m:t1'},bars,'15m:t1',trade,'15m');
  assert.equal(calls[0],true);
  assert.ok(calls[1].to>calls[1].from);
});
