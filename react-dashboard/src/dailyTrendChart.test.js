import test from 'node:test';import assert from 'node:assert/strict';
import {dailyTrendOverlay} from './dailyTrendChart.js';
const rows=[{time:'2026-11-13'},{time:'2026-11-16'},{time:'2026-11-17'}];
const setup={signal_date:'2026-11-13',breakout_level:100,ema:90,direction:1};
test('cash signal levels and futures execution levels stay separate',()=>{
 const selected={signal_at_entry:setup,entry_at:'2026-11-16T09:16:00+05:30',entry_price:103,stop_price:98};
 const cash=dailyTrendOverlay(rows,selected,'cash'),fut=dailyTrendOverlay(rows,selected,'futures');
 assert.equal(cash.markers.length,1);assert.deepEqual(cash.levels.map(l=>l.label),['Daily breakout','Signal EMA']);
 assert.deepEqual(fut.levels.map(l=>l.value),[103,98]);assert.equal(fut.markers.length,0);
 assert.equal(fut.levels[0].start,'2026-11-16');
});
test('absent signal candle is never relabelled onto a different date',()=>{
 assert.equal(dailyTrendOverlay(rows.slice(1),setup,'cash').markers.length,0);
 assert.equal(dailyTrendOverlay([],setup,'cash').levels.length,0);
});
