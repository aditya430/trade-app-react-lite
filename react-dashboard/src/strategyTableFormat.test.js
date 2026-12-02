import test from 'node:test';
import assert from 'node:assert/strict';
import {STRATEGY_COLUMN_LABELS,strategyTableDate,strategyTableNumber} from './strategyTableFormat.js';

test('shared strategy values preserve precision, whole quantities and missing prices',()=>{
 assert.equal(strategyTableNumber(1234.5),'1234.50');
 assert.equal(strategyTableNumber(-42.3),'-42.30');
 assert.equal(strategyTableNumber(1,'lots'),'1');
 assert.equal(strategyTableNumber(500,'quantity'),'500');
 assert.equal(strategyTableNumber(null),'—');
 assert.equal(strategyTableNumber(NaN),'—');
});
test('Monthly Momentum and leader tables use the same futures labels and IST date format',()=>{
 assert.equal(STRATEGY_COLUMN_LABELS.futures_entry_price,'F Entr price');
 assert.equal(STRATEGY_COLUMN_LABELS.futures_ltp,'Futures LTP');
 assert.equal(STRATEGY_COLUMN_LABELS.net_pnl_inr,'Net P&L (₹)');
 const result=strategyTableDate('2026-11-20T09:44:00Z');
 assert.ok(result.includes('20 Nov 2026')&&result.includes('15:14'));
});
