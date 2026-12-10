import test from 'node:test';
import assert from 'node:assert/strict';
import {bindChartReadout,readoutBar,readoutTime} from './chartReadout.js';
test('readout rejects whitespace and never invents unavailable volume',()=>{
 const candles={},volume={},bar={time:1,open:10,high:12,low:9,close:11};
 assert.equal(readoutBar({seriesData:new Map([[candles,{time:1}]])},candles,volume),null);
 assert.equal(readoutBar({seriesData:new Map([[candles,bar]])},candles,volume).volume,undefined);
 assert.equal(readoutBar({seriesData:new Map([[candles,bar],[volume,{value:500}]])},candles,volume).volume,500);
});
test('crosshair rendering is coalesced and cleanup cancels pending work',()=>{
 let move,removed=false,frame;const renders=[],candles={},volume={};
 const priorRaf=globalThis.requestAnimationFrame,priorCancel=globalThis.cancelAnimationFrame;
 globalThis.requestAnimationFrame=fn=>{assert.equal(frame,undefined);frame=fn;return 1;};globalThis.cancelAnimationFrame=()=>{frame=undefined;};
 try{
  const stop=bindChartReadout({subscribeCrosshairMove:fn=>move=fn,unsubscribeCrosshairMove:fn=>removed=fn===move},candles,volume,bar=>renders.push(bar));
  for(let i=0;i<100;i++)move({seriesData:new Map([[candles,{open:1,high:2,low:1,close:2,time:i}]])});
  assert.equal(renders.length,0);frame();frame=undefined;assert.equal(renders.length,1);assert.equal(renders[0].time,99);
  move({});stop();assert.equal(frame,undefined);assert.ok(removed);
 }finally{globalThis.requestAnimationFrame=priorRaf;globalThis.cancelAnimationFrame=priorCancel;}
});
test('daily and intraday readouts retain the exchange date and IST time',()=>{
 assert.match(readoutTime('2026-12-09'),/09.*Dec.*2026/);
 assert.match(readoutTime(Date.parse('2026-12-09T03:45:00Z')/1000+19800),/09:15/);
 assert.equal(readoutTime({year:2026,month:12,day:9}),'09/12/2026');
});
