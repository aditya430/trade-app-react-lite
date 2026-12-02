import test from 'node:test';
import assert from 'node:assert/strict';
import {srRejectionOverlay} from './srRejectionChart.js';
import {intradayEventBar} from './chartOverlays.js';
const rows=[
 {time:'2026-11-16T09:45:00+05:30',high:201,low:199},
 {time:'2026-11-16T10:00:00+05:30',high:202,low:200},
 {time:'2026-11-16T10:15:00+05:30',high:200.5,low:198},
 {time:'2026-11-16T10:30:00+05:30',high:199,low:197},
];
const setup={rejection_at:rows[1].time,confirmation_at:rows[2].time,rejection:rows[1],confirmation:rows[2],direction:-1,zone:{top:202.5,bottom:201.5},entry_trigger:198,stop_price:202.2};
test('exact stored rejection/confirmation anchors and futures levels',()=>{
 const overlay=srRejectionOverlay(rows,setup,'15m','futures');
 assert.deepEqual(overlay.markers.map(x=>x.time),[rows[1].time,rows[2].time]);
 assert.ok(overlay.markers.every(x=>x.short));
 assert.ok(overlay.levels.every(x=>x.start===rows[1].time&&x.end===rows[3].time));
 assert.equal(overlay.levels.find(x=>x.label==='Stop').value,202.2);
});
test('timeframe/instrument changes do not invent source candles',()=>{
 assert.equal(srRejectionOverlay(rows,setup,'5m','futures').markers.length,0);
 assert.equal(srRejectionOverlay(rows,setup,'15m','cash').levels.length,0);
 const changed=rows.map(r=>({...r,high:r.high+2}));
 assert.equal(srRejectionOverlay(changed,setup,'15m','futures').markers.length,0);
});
test('pan/window and zoom preserve timestamps and entry is not moved to session open',()=>{
 const clipped=srRejectionOverlay(rows.slice(2),setup,'15m','futures');
 assert.deepEqual(clipped.markers.map(m=>m.time),[rows[2].time]);
 assert.equal(intradayEventBar(rows,'2026-11-16T10:30:10+05:30','15m').time,rows[3].time);
 const wrapped={signal_at_entry:setup,target_1:189.35,stop_price:202.2};
 assert.equal(srRejectionOverlay(rows,wrapped,'15m','futures').levels.find(l=>l.label==='Target').value,189.35);
});
