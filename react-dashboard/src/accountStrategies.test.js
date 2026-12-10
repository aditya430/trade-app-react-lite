import test from 'node:test';
import assert from 'node:assert/strict';
import {accountStrategies, sizingEnabled, editableAccountConfig} from './accountStrategies.js';
test('Demo includes the four Cash and three Futures strategies, with no options', () => {
  const rows = [
    ...['cash', 'cashv2', 'vcp', 'momentum15'].map(id => ({id, segment: 'cash', demo: true})),
    ...['futuresMomentum', 'weeklyMomentum12m', 'leaderPullback21'].map(id => ({id, segment: 'futures', demo: true})),
    ...['monthlyOptionBuying', 'weeklyOptionBuying', 'niftyEmaOtm', 'priceActionOptions', 'niftySupertrend'].map(id => ({id, segment: 'options', demo: false})),
  ];
  assert.equal(accountStrategies(rows, 'demo').length, 7);
  assert.equal(accountStrategies(rows, 'upstox').length, 12);
  assert.equal(accountStrategies(rows, 'demo').some(r => r.segment === 'options'), false);
});
test('Cash sizing uses amount, derivative sizing uses lots, and each strategy has its own position cap', () => {
  for (const segment of ['cash', 'futures', 'options']) {
    assert.equal(sizingEnabled({segment}, 'amount'), segment === 'cash');
    assert.equal(sizingEnabled({segment}, 'lots'), segment !== 'cash');
    assert.equal(sizingEnabled({segment}, 'max_positions'), true);
  }
});

test('Account edits omit server-owned activation timestamps while preserving editable controls',()=>{
 const config={new_trades_only:true,strategies:{futuresMomentum:{enabled:true,enabled_at:'server-time',sizing_mode:'lot_fraction',lot_fraction:.25,lots:1}}};
 const result=editableAccountConfig(config);
 assert.equal(result.strategies.futuresMomentum.enabled_at,undefined);
 assert.equal(result.strategies.futuresMomentum.lot_fraction,.25);
 assert.equal(result.new_trades_only,true);
 assert.equal(config.strategies.futuresMomentum.enabled_at,'server-time');
});
