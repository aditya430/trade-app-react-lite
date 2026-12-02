import test from 'node:test';
import assert from 'node:assert/strict';
import {optionBookSelection} from './optionBookPresentation.js';
import {optionBookLatestRange} from './optionBookChart.js';

test('watchlist chart follows the fresh evaluation rather than a retained old side and signal date',()=>{
 const old={symbol:'NAM-INDIA',side:'CE',signal_time:'2026-11-12T09:20:00+05:30'};
 const current={symbol:'NAM-INDIA',side:'PE',signal_time:'2026-11-18T10:20:00+05:30'};
 assert.equal(optionBookSelection([current],old,false),current);
 assert.equal(optionBookSelection([],old,false),null);
});
test('positions never switch to another trade in the same symbol when a filter excludes the selected one',()=>{
 const selected={symbol:'NAM-INDIA',trade_id:'first'};
 assert.equal(optionBookSelection([{symbol:'NAM-INDIA',trade_id:'second'}],selected,true),null);
});
test('following the latest candles advances the viewport when live history grows',()=>{
 const initial=optionBookLatestRange(Array(200),'5m'),next=optionBookLatestRange(Array(275),'5m');
 assert.equal(initial.to,204);assert.equal(next.to,279);
 assert.equal(next.to-next.from,initial.to-initial.from);
 assert.equal(optionBookLatestRange(Array(400),'1D').from,220);
});
