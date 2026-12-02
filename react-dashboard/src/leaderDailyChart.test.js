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
