import test from 'node:test';
import assert from 'node:assert/strict';
import {leaderDailyOverlay} from './leaderDailyChart.js';
import {API_PATHS,scannerRequests,backtestRequest,defaultPositionTab} from './dashboardLoading.js';
const rows=[{time:'2026-11-18'},{time:'2026-11-19'},{time:'2026-11-20'}];
const setup={signal_date:'2026-11-18',base_high:100,base_low:95};
test('cash overlays frozen signal levels without futures price levels',()=>{
 const overlay=leaderDailyOverlay(rows,{entry_price:205,stop_price:190,signal_at_entry:setup},'cash');
 assert.deepEqual(overlay.levels.map(r=>r.value),[100,95]);assert.equal(overlay.markers[0].time,'2026-11-18');
});
test('futures levels start at actual entry close and do not use cash base',()=>{
 const overlay=leaderDailyOverlay(rows,{entry_at:'2026-11-19T15:30:00+05:30',entry_price:205,stop_price:190,signal_at_entry:setup},'futures');
 assert.deepEqual(overlay.levels.map(r=>r.value),[205,190]);assert.equal(overlay.levels[0].start,'2026-11-19');assert.equal(overlay.markers.length,0);
});
test('Home charts use the exact trade segment after a rollover',async()=>{
 const {homeTradeSelection}=await import('./homeTradeSelection.js');
 const row={_scannerId:'tightBaseBreakout',symbol:'TEST',setup_id:'root-setup',trade_id:'successor-segment'};
 assert.equal(homeTradeSelection(row).setup_id,'successor-segment');assert.equal(row.setup_id,'root-setup');
});

test('cash closing SL is labelled in cash charts and never plotted on the futures axis',()=>{
 const trade={entry_at:'2026-11-19T15:20:00+05:30',entry_price:205,stop_price:null,stop_rule:'cash_candle_low_close_v1',cash_stop_price:97,stop_anchor:{date:'2026-11-18'},signal_at_entry:setup};
 const cash=leaderDailyOverlay(rows,trade,'cash'),future=leaderDailyOverlay(rows,trade,'futures');
 assert.equal(cash.levels.find(r=>r.label==='Closing SL — cash').value,97);
 assert.deepEqual(future.levels.map(r=>r.value),[205]);
});
test('inspectors distinguish new cash closing stops from legacy futures stops',async()=>{
 const {leaderDailySelection}=await import('./leaderDailyStop.js');
 const {presentedTrade}=await import('./tradePresentation.js');
 const trade={symbol:'TEST',trade_id:'test',stop_rule:'cash_candle_low_close_v1',cash_stop_price:97,stop_anchor:{date:'2026-11-18'},stop_price:null};
 const selected=leaderDailySelection(trade);
 assert.equal(selected.stopPrice,undefined);assert.equal(selected._viewStop,97);assert.equal(selected._viewStopLabel,'Closing SL — cash');
 assert.equal(presentedTrade(trade,'leaderPullback21')._viewStop,97);
 assert.equal(leaderDailySelection({stop_price:190}).stopPrice,190);
 assert.equal(trade.stop_price,null);
});

test('active cash ATR trail replaces the displayed level without changing the frozen anchor or futures axis',async()=>{
 const {leaderDailyStop,leaderDailySelection}=await import('./leaderDailyStop.js');
 const trade={symbol:'TEST',entry_price:205,stop_price:null,stop_rule:'cash_candle_low_close_v1',cash_stop_price:95,
  trailing_rule:'cash_atr_2r_close_v1',cash_entry_reference:100,initial_risk_cash:5,trail_activation_r:2,
  trail_atr_period:14,trail_atr_multiple:2.5,cash_trailing_stop_price:111,trailing_state:{active:true},
  trailing_stop_session:'2026-11-19',stop_anchor:{date:'2026-11-18'},signal_at_entry:setup};
 assert.equal(leaderDailyStop(trade).value,111);assert.equal(leaderDailyStop(trade).activation,110);
 assert.equal(leaderDailySelection(trade)._viewStopLabel,'Trailing closing SL — cash');
 assert.equal(leaderDailyOverlay(rows,trade,'cash').levels.find(level=>level.label==='Trailing closing SL — cash').value,111);
 assert(!leaderDailyOverlay(rows,trade,'futures').levels.some(level=>level.value===111));
 assert.equal(leaderDailyStop({...trade,cash_trailing_stop_price:null}).value,null);
 assert.equal(trade.cash_stop_price,95);
});
