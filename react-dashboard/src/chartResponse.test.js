import test from 'node:test';
import assert from 'node:assert/strict';
import {fetchChartResponse, normalizeChartResponse} from './chartResponse.js';

const candle = {time: '2026-11-18T09:15:00+05:30', open: 100, high: 102, low: 99, close: 101, volume: 10};
test('API errors are surfaced instead of being treated as empty chart data', async () => {
  await assert.rejects(fetchChartResponse({apiFetch: async () => ({detail: 'Exact contract history is warming'}), path: '/charts/TEST'}), /history is warming/);
  assert.throws(() => normalizeChartResponse({status: 'error', candles: [], reason: 'Request limit reached'}), /Request limit/);
  assert.equal(normalizeChartResponse({status: 'unavailable', candles: [], reason: 'No completed candles'}).reason, 'No completed candles');
});
test('equivalent UTC and IST candles are deduplicated and sorted before chart rendering', () => {
  const result = normalizeChartResponse({candles: [
    {...candle, time: '2026-11-18T09:30:00+05:30'}, candle,
    {...candle, time: '2026-11-18T03:45:00Z', close: '100.5'},
    {...candle, time: 'bad'}, {...candle, high: null},
  ]});
  assert.equal(result.candles.length, 2);
  assert.equal(result.candles[0].close, 100.5);
  assert.ok(Date.parse(result.candles[0].time) < Date.parse(result.candles[1].time));
  assert.throws(() => normalizeChartResponse({candles: [{...candle, time: 'bad'}]}), /no valid candles/);
});
test('partial history retains its warning and exact contract for display', async () => {
  const controller = new AbortController();
  const payload = {status: 'partial', contract: 'TEST NOV FUT', warning: 'One missing minute; recovery queued', candles: [candle]};
  const result = await fetchChartResponse({apiFetch: async (path, options) => {
    assert.equal(path, '/scanners/sr-rejection/charts/TEST?tf=15m');
    assert.equal(options.signal, controller.signal);
    return payload;
  }, path: '/scanners/sr-rejection/charts/TEST?tf=15m', signal: controller.signal});
  assert.deepEqual(result, payload);
});
test('an empty response without a reason never becomes a misleading no-stock-data message',()=>{
 assert.match(normalizeChartResponse({status:'unavailable',candles:[]}).reason,/Retry/);
 assert.match(normalizeChartResponse({candles:[],history:{pending:true}}).reason,/Loading/);
 assert.equal(normalizeChartResponse({candles:[],reason:'Contract history missing'}).reason,'Contract history missing');
});
