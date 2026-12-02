import test from 'node:test';
import assert from 'node:assert/strict';
import {chooseDivergenceChartRows, intradayEventBar, nearestCandleIndex, remapDivergencePoints, resolveInsideBarOverlay} from './chartOverlays.js';

const dailyRows = [
  {time: '2026-10-19T00:00:00.000Z', open: 100, high: 110, low: 90, close: 104},
  {time: '2026-10-20T00:00:00.000Z', open: 103, high: 108, low: 92, close: 105},
  {time: '2026-10-21T00:00:00.000Z', open: 105, high: 106, low: 94, close: 100},
  {time: '2026-10-22T00:00:00.000Z', open: 100, high: 112, low: 98, close: 111},
];

test('daily IB overlay verifies the saved mother range, then marks nested bars until a break', () => {
  const selected = {
    motherDate: '2026-10-20', // A date-only mismatch must not make this candle the mother.
    setupDate: '2026-10-21',
    insideDates: ['2026-10-20', '2026-10-21'],
    motherHigh: 110,
    motherLow: 90,
  };
  const overlay = resolveInsideBarOverlay(dailyRows, selected, '1D');
  assert.ok(overlay);
  assert.equal(overlay.motherIndex, 0);
  assert.deepEqual(overlay.insideIndexes, [1, 2]);
  assert.equal(overlay.high, dailyRows[0].high);
  assert.equal(overlay.low, dailyRows[0].low);
  assert.equal(overlay.endTime, dailyRows.at(-1).time);
});

test('daily IB overlay does not annotate a candle whose high/low differ from the scanner mother range', () => {
  const overlay = resolveInsideBarOverlay(dailyRows, {
    motherDate: '2026-10-21',
    setupDate: '2026-10-22',
    motherHigh: 120,
    motherLow: 80,
  }, '1D');
  assert.equal(overlay, null);
});

test('nested IB overlay can be resolved from the actual mother range without saved setup dates', () => {
  const overlay = resolveInsideBarOverlay(dailyRows, {motherHigh: 110, motherLow: 90}, '1D');
  assert.ok(overlay);
  assert.equal(overlay.motherIndex, 0);
  assert.deepEqual(overlay.insideIndexes, [1, 2]);
});

test('divergence pivots remap to the nearest displayed candle and use high/low, never close, when price is absent', () => {
  const points = [
    {time: '2026-10-20T00:00:00.500Z', rsi: 28},
    {time: '2026-10-21T00:00:00.500Z', rsi: 34},
  ];
  const lows = remapDivergencePoints(dailyRows, points, 'low');
  const highs = remapDivergencePoints(dailyRows, points, 'high');
  assert.equal(nearestCandleIndex(dailyRows, points[0].time), 1);
  assert.deepEqual(lows.map(point => point.time), [dailyRows[1].time, dailyRows[2].time]);
  assert.deepEqual(lows.map(point => point.price), [92, 94]);
  assert.deepEqual(highs.map(point => point.price), [108, 106]);
  // RSI overlay and price overlay share these exact aligned timestamps.
  assert.deepEqual(lows.map(point => point.time), highs.map(point => point.time));
});

test('divergence keeps recorded pivot prices when they are present', () => {
  const mapped = remapDivergencePoints(dailyRows, [
    {time: dailyRows[0].time, price: 89.5, rsi: 25},
    {time: dailyRows[1].time, price: 91.5, rsi: 31},
  ], 'low');
  assert.deepEqual(mapped.map(point => point.price), [89.5, 91.5]);
});

test('replay never clamps future divergence points onto the final visible candle', () => {
  const replay = dailyRows.slice(0, 2);
  const mapped = remapDivergencePoints(replay, [
    {time: dailyRows[0].time, price: 110, rsi: 80},
    {time: dailyRows[3].time, price: 112, rsi: 74},
  ], 'high');
  assert.equal(mapped.length, 1);
  assert.equal(mapped[0].time, dailyRows[0].time);
});

test('fresh Forming anchors use a newer fetched chart when the saved candle cache lags',()=>{
  const fresh=Array.from({length:40},(_,i)=>({time:new Date(Date.UTC(2026,9,i+1)).toISOString(),high:110+i,low:90+i,close:100+i}));
  const cached=fresh.slice(0,-1),points=[20,39].map(index=>({time:fresh[index].time,price:fresh[index].high,rsi:80-index/10}));
  assert.equal(remapDivergencePoints(cached,points,'high').length,1); // Reproduces the missing connectors.
  const displayed=chooseDivergenceChartRows(cached,fresh,points);
  assert.equal(displayed,fresh);
  assert.equal(remapDivergencePoints(displayed,points,'high').length,2);
});

test('detector-seeded chart remains preferred when it covers both Forming or confirmed anchors',()=>{
  const snapshot=Array.from({length:40},(_,i)=>({time:new Date(Date.UTC(2026,9,i+1)).toISOString(),high:110+i,low:90+i,close:100+i,divergence_rsi_11:40+i/10}));
  const points=[20,39].map(index=>({time:snapshot[index].time,price:snapshot[index].low,rsi:snapshot[index].divergence_rsi_11}));
  assert.deepEqual(chooseDivergenceChartRows(snapshot,snapshot.map(row=>({...row,close:150})),points),snapshot);
  assert.equal(chooseDivergenceChartRows(undefined,undefined),chooseDivergenceChartRows(undefined,undefined));
});


test('intraday entry/exit arrows use the actual event candle and do not clamp off-screen events',()=>{
  const rows=['09:15','09:20','09:25','09:30','09:35'].map(t=>({time:`2026-11-12T${t}:00+05:30`}));
  assert.equal(intradayEventBar(rows,'2026-11-12T09:30:00+05:30','5m'),rows[3]);
  assert.equal(intradayEventBar(rows,'2026-11-12T04:02:30Z','5m'),rows[3]);
  assert.equal(intradayEventBar(rows,'2026-11-12T09:35:00+05:30','5m'),rows[4]);
  assert.equal(intradayEventBar(rows.slice(3),'2026-11-12T09:20:00+05:30','5m'),null);
  assert.equal(intradayEventBar(rows,'2026-11-13T09:30:00+05:30','5m'),null);
});
