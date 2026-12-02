import test from 'node:test';
import assert from 'node:assert/strict';
import {positionActivity,positionIdentity,exchangeDay,activityRows,scopedPositionBook,defaultActivityDay} from './positionActivity.js';
const now=Date.parse('2026-12-02T12:00:00+05:30'),day='2026-12-02';
test('weekly and monthly activity defaults use recorded rebalance dates rather than ranking or quote dates',()=>{
 const snapshot={activity_rebalance_at:'2026-11-30T10:00:00+05:30',report_date:'2026-11-27',updated_at:'2026-12-02T11:30:00+05:30',holdings:[]};
 assert.deepEqual(defaultActivityDay(snapshot,'cash',now),{day:'2026-11-30',basis:'rebalance'});
 assert.deepEqual(defaultActivityDay(snapshot,'momentum15',now),{day:'2026-11-30',basis:'rebalance'});
 assert.deepEqual(defaultActivityDay(snapshot,'vcp',now),{day,basis:'today'});
 assert.deepEqual(defaultActivityDay({execution_date:'2026-12-07'},'weeklyMomentum12m',now),{day,basis:'today'});
});
test('legacy periodic books use actual entries when no rebalance was recorded, never an unrelated daily stop',()=>{
 const snapshot={holdings:[{entry_at:'2026-11-30'}],closed_trades:[{entry_at:'2026-11-02',exit_at:day}],source_at:day};
 assert.deepEqual(defaultActivityDay(snapshot,'cashv2',now),{day:'2026-11-30',basis:'entries'});
});
test('counts actual entries/exits, including round trips, without confusing re-entries in the same stock',()=>{
 const opened=[{trade_id:'new',symbol:'BHEL',entry_at:'2026-12-02T09:30:00+05:30'},
  {trade_id:'old',symbol:'BHEL',entry_at:'2026-12-01T09:30:00+05:30',pending_exit_reason:'stop'}];
 const closed=[{trade_id:'old-exit',symbol:'BHEL',entry_at:'2026-12-01T09:30:00+05:30',exit_at:'2026-12-02T09:40:00+05:30'},
  {trade_id:'round-trip',symbol:'TCS',entry_at:'2026-12-02T10:00:00+05:30',exit_at:'2026-12-02T11:00:00+05:30'},
  {trade_id:'older-exit',symbol:'BHEL',entry_at:'2026-11-25',exit_at:'2026-12-01'}];
 const result=positionActivity({open_positions:opened,closed_trades:closed},day,now);
 assert.equal(result.new,2);assert.equal(result.dropped,2);assert.deepEqual(result.newOpen.map(r=>r.trade_id),['new']);
 assert.deepEqual(activityRows(result,'newClosed').map(r=>r.trade_id),['round-trip']);
 assert.notEqual(positionIdentity(opened[0]),positionIdentity(opened[1]));
 assert.deepEqual(result.droppedRows.map(r=>r.trade_id),['old-exit','round-trip']);
});
test('IST session boundaries, aliases, date-only records, invalid dates and future fills are explicit',()=>{
 assert.equal(exchangeDay('2026-12-01T20:00:00Z'),day);assert.equal(exchangeDay('2026-02-30'),null);
 const result=positionActivity({holdings:[{id:'utc',entry_time:'2026-12-01T20:00:00Z'},
  {id:'date',entry_date:day},{id:'scheduled',signal_time:'2026-12-02T09:20:00+05:30',scheduled_entry_date:day},
  {id:'future',entry_at:'2026-12-02T13:00:00+05:30'}],closed_positions:[{id:'exit',entry_date:'2026-11-30',exit_date:day},
   {id:'undated',exit_reason:'stop'}]},day,now);
 assert.equal(result.new,2);assert.equal(result.dropped,1);assert.equal(result.missingExitDates,1);assert.equal(result.missingEntryDates,2);
 assert.equal(positionActivity(null,day,now).available,false);
});
test('duplicate aliases, contract re-entries and separate option books do not inflate or merge activity',()=>{
 const ce={symbol:'ABC',entry_at:day,instrument_key:'NSE_FO|CE',book:'intraday'},pe={...ce,instrument_key:'NSE_FO|PE'};
 const result=positionActivity({open_positions:[ce,{...ce},pe,{...ce,book:'positional'}],holdings:[ce],closed_trades:[]},day,now);
 assert.equal(result.new,3);assert.equal(result.newOpen.length,3);
 assert.notEqual(positionIdentity(ce),positionIdentity({...ce,entry_at:'2026-12-01'}));
 assert.notEqual(positionIdentity({id:'1',book_variant:'unhedged'}),positionIdentity({id:'1',book_variant:'original'}));
});
test('selected strategy profiles count only their own records without changing the saved book',()=>{
 const snapshot={open_positions:[{id:'i',profile:'intraday',entry_at:day},{id:'s',profile:'positional',entry_at:day}],closed_trades:[]};
 const scoped=scopedPositionBook(snapshot,row=>row.profile==='intraday');
 assert.equal(positionActivity(scoped,day,now).new,1);assert.equal(positionActivity(snapshot,day,now).new,2);
 assert.equal(snapshot.open_positions.length,2);
});
test('closed records without entry evidence remain distinct when their actual exit times differ',()=>{
 const result=positionActivity({closed_trades:[{symbol:'BHEL',exit_at:'2026-12-02T10:00:00+05:30'},
  {symbol:'BHEL',exit_at:'2026-12-02T11:00:00+05:30'}]},day,now);
 assert.equal(result.new,0);assert.equal(result.dropped,2);assert.equal(result.missingEntryDates,2);
});
