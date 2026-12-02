import test from 'node:test';
import assert from 'node:assert/strict';
import {panchakSelection,panchakOverlay} from './panchakPresentation.js';
import {homeTradeSelection} from './homeTradeSelection.js';
import {scannerRequests,backtestRequest} from './dashboardLoading.js';

const trade={trade_id:'p1',cycle_id:'cycle',symbol:'NIFTY',side:'SHORT',direction:-1,entry_price:25120,index_entry:25000,index_stop:25100,index_target:24900,ltp:25110,entry_at:'2026-11-23T09:45:10+05:30',range_at_entry:{high:25100,low:25000,range_complete:true,start_at:'2026-11-17T15:30:38+05:30'}};

test('Panchak spot chart never plots futures entry as a spot level',()=>{
 const r=panchakSelection(trade);assert.equal(r.entryPrice,25000);assert.equal(r._viewEntry,25120);assert.equal(r.side,'SHORT');assert.equal(r._viewStopLabel,'NIFTY stop');assert.equal(r._viewTargetLabel,'NIFTY target');
 assert.equal(homeTradeSelection({...trade,_scannerId:'panchak'}).entryPrice,25000);
});
test('Panchak chart uses frozen range and correctly directed entry arrow',()=>{
 const rows=[{time:'2026-11-23T09:30:00+05:30'},{time:'2026-11-23T09:45:00+05:30'},{time:'2026-11-23T10:00:00+05:30'}];
 const result=panchakOverlay(rows,trade,'15m');assert.equal(result.markers[0].shape,'arrowDown');assert.equal(result.markers[0].color,'#ef5350');assert.equal(result.markers[0].time,rows[1].time);
 assert.deepEqual(result.levels.map(l=>l.value),[25100,25000,25000,25100,24900]);
 assert.equal(panchakOverlay(rows,{...trade,index_target:null,index_stop:undefined},'15m').levels.length,3);
});
