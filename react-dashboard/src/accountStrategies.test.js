import test from 'node:test';
import assert from 'node:assert/strict';
import {accountStrategies, sizingEnabled} from './accountStrategies.js';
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
