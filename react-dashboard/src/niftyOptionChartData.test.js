import test from 'node:test';import assert from 'node:assert/strict';
import {pairedNiftyBars,synchronizeNiftyCharts} from './niftyOptionChartData.js';
import {niftyChartBars} from './niftyEmaChartData.js';
const bar=(time,value)=>({time,open:value,high:value+2,low:value-2,close:value+1});
test('paired axes contain real candles and whitespace, never invented option OHLC',()=>{
 const index=niftyChartBars([bar('2026-11-13T09:15:00+05:30',25000),bar('2026-11-13T09:20:00+05:30',25010)]);
 const trade={entry_time:'2026-11-13T09:20:02+05:30',entry_price:180,exit_time:'2026-11-13T09:25:02+05:30',exit_price:210};
 const pair=pairedNiftyBars(index,[bar('2026-11-13T09:20:00+05:30',190)],trade);
 assert.equal(pair.times.length,3);assert.equal(pair.option[0].open,undefined);assert.equal(pair.option[1].open,190);assert.equal(pair.option[2].open,undefined);
 assert.equal(pair.fills[0].price,180);assert.equal(pair.fills[1].price,210);assert.equal(pair.fills[0].time,index[1].chartTime);
});
test('panning either chart updates the other once without feedback loops',()=>{
 const charts=[0,1].map(()=>{const listeners=new Set();return {ranges:[],listeners,timeScale(){return {subscribeVisibleLogicalRangeChange:fn=>listeners.add(fn),unsubscribeVisibleLogicalRangeChange:fn=>listeners.delete(fn),setVisibleLogicalRange:range=>{this.ranges.push(range);for(const fn of listeners)fn(range);}};}};});
 const dispose=synchronizeNiftyCharts(charts);const range={from:10,to:40};for(const fn of charts[0].listeners)fn(range);
 assert.deepEqual(charts[1].ranges,[range]);assert.equal(charts[0].ranges.length,0);
 dispose();assert.equal(charts[0].listeners.size,0);
});
