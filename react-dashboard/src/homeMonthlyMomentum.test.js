import test from 'node:test';
import assert from 'node:assert/strict';
import {monthlyMomentumHome} from './homeMonthlyMomentum.js';

test('Home uses unhedged profit, loss and zero rather than combined hedge P&L', () => {
  for (const pnl of [1000, -500, 0]) {
    assert.equal(monthlyMomentumHome({unhedged_pnl_inr:pnl, futures_pnl_inr:9999, hedged_pnl_inr:-9999, net_pnl_inr:-9999}).pnl, pnl);
  }
});
test('Home falls back to recorded futures P&L or an actual futures-price calculation', () => {
  assert.equal(monthlyMomentumHome({futures_pnl_inr:1200, hedged_pnl_inr:700}).pnl, 1200);
  const row={futures_entry_price:100, futures_ltp:110, entry_price:90, last_price:80, lot_size:50, lots:2, cash_entry_price:10, cash_last_price:1, hedged_pnl_inr:-100};
  assert.deepEqual(monthlyMomentumHome(row), {entry:100, ltp:110, pnl:1000});
  assert.equal(monthlyMomentumHome({...row, futures_ltp:95}).pnl,-500);
  assert.equal(monthlyMomentumHome({entry_price:100, last_price:110, quantity:50}).pnl,500);
});
test('Missing future prices and quantity do not turn combined P&L or cash prices into an unhedged result', () => {
  assert.equal(monthlyMomentumHome({hedged_pnl_inr:800, net_pnl_inr:800, pnl_inr:800}).pnl,null);
  assert.equal(monthlyMomentumHome({cash_entry_price:100, cash_last_price:110, quantity:50}).pnl,null);
  assert.equal(monthlyMomentumHome({futures_entry_price:100, quantity:50}).pnl,null);
  assert.equal(monthlyMomentumHome({futures_entry_price:100, futures_ltp:110}).pnl,null);
  assert.equal(monthlyMomentumHome({unhedged_pnl_inr:'', futures_pnl_inr:'1200', hedged_pnl_inr:800}).pnl,1200);
});
