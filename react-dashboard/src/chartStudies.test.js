import test from 'node:test';
import assert from 'node:assert/strict';
import {chartTime,ema,rsi,macd,atr,dmi,rvol,relativeStrength,lineData} from './chartStudies.js';

const rows=Array.from({length:90},(_,i)=>({time:new Date(Date.UTC(2026,0,i+1)).toISOString(),open:100+i,high:103+i,low:99+i,close:102+i,volume:100+i}));
test('Wilder RSI and MACD keep warm-up gaps, with a complete MACD signal and histogram',()=>{
  assert.deepEqual(rsi(rows).slice(0,14),Array(14).fill(null));
  assert.equal(rsi(rows)[14],100);
  assert.equal(rsi(rows.map(row=>({...row,close:100})))[14],50);
  assert.deepEqual(ema([null,null,1,2,3],3),[null,null,null,null,2]);
  const values=macd(rows);
  assert.deepEqual(values.main.slice(0,25),Array(25).fill(null));
  assert.deepEqual(values.signal.slice(0,33),Array(33).fill(null));
  assert.equal(values.main[40],7);assert.equal(values.signal[40],7);assert.equal(values.histogram[40],0);
});
test('display studies do not change historical values when future candles arrive',()=>{
  for(const compute of [rsi,atr,rvol,rows=>macd(rows).main,rows=>macd(rows).signal,rows=>dmi(rows).adx]) {
    assert.deepEqual(compute(rows.slice(0,50)),compute(rows).slice(0,50));
  }
  const result=dmi(rows);assert.equal(result.minus.at(-1),0);assert.equal(result.adx.at(-1),100);
});
test('zero-volume index candles remain unavailable, not fabricated RVOL',()=>{
  assert.ok(rvol(rows.map(row=>({...row,volume:0}))).every(value=>value===null));
  assert.equal(rvol(rows.map(row=>({...row,volume:100})))[20],1);
});
test('relative strength joins timestamps instead of matching unrelated bar indexes',()=>{
  const benchmark=[{time:rows[1].time,close:50},{time:rows[3].time,close:100}];
  const values=relativeStrength(rows.slice(0,5),benchmark);
  assert.equal(values[0],null);assert.equal(values[1],100);assert.equal(values[2],null);
  assert.equal(values[3],(105/100)/(103/50)*100);
});
test('missing values produce whitespace and the same IST timestamp as price',()=>{
  const points=lineData(rows.slice(0,2),[null,15]);
  assert.deepEqual(points,[{time:chartTime(rows[0].time)},{time:chartTime(rows[1].time),value:15}]);
  assert.equal(chartTime('2026-11-12T09:15:00+05:30'),Date.UTC(2026,10,12,9,15)/1000);
});
