import test from 'node:test';
import assert from 'node:assert/strict';
import {marketProbeNeeded} from './liteMarketClock.js';
const at = text => Date.parse(text + '+05:30');
test('market status probes on opening and during an open session, without overnight polling', () => {
  assert.equal(marketProbeNeeded(null, at('2026-12-02T18:00:00')), true);
  const prior = {at: at('2026-12-02T15:30:00'), open: true};
  assert.equal(marketProbeNeeded(prior, at('2026-12-02T18:00:00')), true);
  const closed = {at: at('2026-12-02T18:00:00'), open: false};
  assert.equal(marketProbeNeeded(closed, at('2026-12-02T18:01:00')), false);
  assert.equal(marketProbeNeeded(closed, at('2026-12-03T09:14:00')), false);
  assert.equal(marketProbeNeeded(prior, at('2026-12-03T09:15:00')), true);
  assert.equal(marketProbeNeeded(closed, at('2026-12-05T10:00:00')), false);
  assert.equal(marketProbeNeeded({at: at('2026-12-03T09:14:00'), open: false}, at('2026-12-03T09:15:00')), true);
  const holiday = {at: at('2026-12-02T10:00:00'), open: false};
  assert.equal(marketProbeNeeded(holiday, at('2026-12-02T11:00:00')), false);
  assert.equal(marketProbeNeeded(holiday, at('2026-12-03T10:00:00')), true);
});
