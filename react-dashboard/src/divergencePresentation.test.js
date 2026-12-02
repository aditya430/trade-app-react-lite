import test from 'node:test';
import assert from 'node:assert/strict';
import {divergenceStage, matchesDivergenceView, divergenceSelectionKey, divergenceChartSelection, divergenceExportRows} from './divergencePresentation.js';

test('state and timeframe filters distinguish active, confirmed and invalidated weekly signals', () => {
  const row = {symbol:'COFORGE', timeframe:'weekly', side:'short', divergence_stage:'confirmed'};
  for (const filter of ['all', 'active', 'confirmed', 'weekly', 'short']) assert.equal(matchesDivergenceView(row, filter), true);
  for (const filter of ['forming', 'invalidated', 'daily', 'long']) assert.equal(matchesDivergenceView(row, filter), false);
  assert.equal(matchesDivergenceView({...row, divergence_stage:'invalidated'}, 'active'), false);
  assert.equal(divergenceStage({divergence_stage:'provisional'}), 'forming');
});

test('selecting one symbol does not select its other timeframe or setup', () => {
  const row = {symbol:'AXISBANK', timeframe:'4h', signal_time:'2026-11-12T09:15:00+05:30'};
  assert.notEqual(divergenceSelectionKey(row), divergenceSelectionKey({...row, timeframe:'daily'}));
  assert.notEqual(divergenceSelectionKey({...row, setup_id:'first'}), divergenceSelectionKey({...row, setup_id:'second'}));
});

test('refreshing the same setup updates chart state while exports use strength and retain anchors', () => {
  const points=[{time:'2026-11-09',price:100,rsi:80},{time:'2026-11-12',price:102,rsi:74}];
  const row={symbol:'AXISBANK',setup_id:'stable',divergence_stage:'confirmed',divergence_strength:78,conviction:78,divergence_points:points,divergence_chart_candles:[{close:100}]};
  const selected=divergenceChartSelection(row);
  assert.equal(selected.divergenceStage,'swing_confirmed');
  assert.equal(selected.divergenceStrength,78);
  assert.deepEqual(selected.divergencePoints,points);
  const exported=divergenceExportRows([row])[0];
  assert.equal(exported.divergence_strength,78);
  assert.equal('conviction' in exported,false);
  assert.equal('divergence_chart_candles' in exported,false);
  assert.deepEqual(exported.divergence_points,points);
});

import {matchesDivergenceFilters, watchlistDefaults, recentDivergenceRows, divergenceSignalTime} from './divergencePresentation.js';
import {divergenceStateLabel,divergenceLineColor} from './divergencePresentation.js';
test('swing and reversal confirmation have separate labels and filters, with legacy compatibility',()=>{
 const swing={divergence_stage:'swing_confirmed'},reversal={divergence_stage:'reversal_confirmed'};
 assert.equal(divergenceStateLabel(swing.divergence_stage),'Swing confirmed');
 assert.equal(divergenceStateLabel(reversal.divergence_stage),'Reversal confirmed');
 assert.equal(matchesDivergenceView(swing,'confirmed'),true);
 assert.equal(matchesDivergenceView(reversal,'confirmed'),true);
 assert.equal(matchesDivergenceView(reversal,'swing_confirmed'),false);
 assert.equal(matchesDivergenceView(swing,'reversal_confirmed'),false);
 assert.equal(divergenceStage({divergence_stage:'confirmed'}),'swing_confirmed');
 assert.equal(divergenceStage({}),'unverified');
 assert.equal(matchesDivergenceView({},'confirmed'),false);
 assert.equal(divergenceLineColor('short'),'#ef6d70');
 assert.equal(divergenceLineColor('long'),'#35d0b0');
});
test('side, timeframe and state filters combine independently',()=>{
  const row={side:'short',timeframe:'weekly',divergence_stage:'confirmed'};
  assert.equal(matchesDivergenceFilters(row,{side:'short',timeframe:'weekly',status:'confirmed'}),true);
  for(const filters of [{side:'long'},{timeframe:'daily'},{status:'forming'}]) assert.equal(matchesDivergenceFilters(row,filters),false);
  assert.equal(matchesDivergenceFilters(row,{side:'all',timeframe:'all',status:'active'}),true);
  assert.equal(matchesDivergenceFilters({...row,divergence_stage:'invalidated'},{status:'active'}),false);
});

test('Divergence defaults to confirmed and leaves other strategy filters unchanged',()=>{
 assert.equal(watchlistDefaults('divergenceScanner').status,'active');
 assert.equal(watchlistDefaults('divergenceScanner').recentDays,14);
 assert.equal(watchlistDefaults('ibrScanner').status,'all');
});
test('recent divergence uses IST calendar boundaries, newest-first sorting and retains raw history',()=>{
 const now=Date.parse('2026-11-14T12:00:00+05:30');
 const rows=[{symbol:'OLDER',signal_time:'2026-10-24T23:59:59+05:30'}, {symbol:'EDGE',signal_time:'2026-10-25T00:00:00+05:30'}, {symbol:'RECENT',signal_time:'2026-11-13 10:00:00'}, {symbol:'NEWEST',signal_time:'2026-11-14T09:30:00+05:30'}, {symbol:'FUTURE',signal_time:'2026-11-14T15:00:00+05:30'}, {symbol:'MISSING'}];
 assert.deepEqual(recentDivergenceRows(rows,21,now).map(r=>r.symbol),['NEWEST','RECENT','EDGE']);
 assert.deepEqual(recentDivergenceRows(rows,14,now).map(r=>r.symbol),['NEWEST','RECENT']);
 assert.deepEqual(recentDivergenceRows(rows,undefined,now).map(r=>r.symbol),['NEWEST','RECENT']);
 assert.deepEqual(recentDivergenceRows(rows,999,now).map(r=>r.symbol),['NEWEST','RECENT']);
 assert.equal(rows.length,6);assert.equal(rows[0].symbol,'OLDER');
 assert.equal(divergenceSignalTime('2026-11-13 10:00:00'),divergenceSignalTime('2026-11-13T10:00:00+05:30'));
});
