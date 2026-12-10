import test from 'node:test';
import assert from 'node:assert/strict';
import {terminalActivity,terminalActivityData} from './terminalActivity.js';
import {combinedTerminalRows,TERMINAL_MATCH_COLUMNS} from './terminalMatches.js';
import {terminalBoardPath} from './terminalData.js';
const source={id:'vcp',name:'VCP'};
const card={source,status:'ok',source_at:'2026-12-10',members:['NEW','CURRENT'],rows:[{id:'new',symbol:'NEW',price:100,rs_rating:90,watchlist:{Status:'Forming'}}],changes:{baseline_at:'2026-12-09',new_symbols:['NEW','OFFPAGE'],dropped_symbols:['OLD']}};
const metrics={cash_close:102,cash_change_pct:2,rs_rating:89,ema20:98};
test('New/Dropped selection uses full saved comparisons, not visible table rows',()=>{
 assert.deepEqual(terminalActivity([card],'new').symbols,['NEW','OFFPAGE']);
 assert.deepEqual(terminalActivity([card],'dropped').symbols,['OLD']);
 assert.deepEqual(terminalActivity([{...card,status:'partial'}],'dropped').symbols,[]);
});
test('Dropped replaces the same table dataset and never invents an archived setup',()=>{
 const activity=terminalActivity([card],'dropped');
 const data=terminalActivityData({cards:[card],stock_details:{OLD:metrics}},activity,0,20);
 assert.deepEqual(data.cards[0].rows.map(r=>r.symbol),['OLD']);
 const row=data.cards[0].rows[0];assert.equal(row.activity_kind,'dropped');assert.equal(row.price,102);
 assert.equal(row.archived_setup_missing,true);assert.deepEqual(row.watchlist,{});assert.equal(data.cards[0].source_at,'2026-12-09');
 assert.deepEqual(combinedTerminalRows(data.cards,data.matches).map(r=>r.symbol),['OLD']);
 assert.equal(card.rows[0].symbol,'NEW'); // source dataset stays intact
});
test('saved previous setup evidence is kept separate from current price metrics',()=>{
 const previous={id:'old',symbol:'OLD',price:90,watchlist:{Status:'Forming',Pivot:95}};
 const activity=terminalActivity([card],'dropped');
 const data=terminalActivityData({cards:[{...card,comparison_rows:[previous]}],stock_details:{OLD:metrics}},activity,0,20);
 assert.equal(data.cards[0].rows[0].watchlist.Pivot,95);assert.equal(data.cards[0].rows[0].price,102);
 assert.equal(data.cards[0].rows[0].archived_setup_missing,false);
});
test('new filter retains native rows and only requests its visible page',()=>{
 const activity=terminalActivity([card],'new');
 const first=terminalActivityData({cards:[card],stock_details:{NEW:metrics}},activity,0,1);
 assert.equal(first.cards[0].rows[0].watchlist.Status,'Forming');assert.equal(first.cards[0].rows[0].price,100);
 assert.equal(first.matches.total,2);assert.equal(first.matches.has_more,true);
 const q=new URL(terminalBoardPath({detailSymbols:['OFFPAGE']}),'http://test').searchParams;
 assert.deepEqual(JSON.parse(q.get('detail_symbols')),['OFFPAGE']);
});
test('late re-additions and out-of-universe requests cannot stay in dropped table',()=>{
 const activity=terminalActivity([card],'dropped');
 assert.equal(terminalActivityData({cards:[{...card,members:['OLD']}],stock_details:{OLD:metrics}},activity,0,20).cards[0].rows.length,0);
 assert.equal(terminalActivityData({cards:[card],stock_details:{}},activity,0,20).cards[0].rows.length,0);
});
test('combined schema keeps each requested study and removes duplicate stock type column',()=>{
 const keys=TERMINAL_MATCH_COLUMNS.map(c=>c.key);
 for(const key of ['rsi14','average_volume_20d','average_volume_10d','rvol20','ema20','ema50'])assert.ok(keys.includes(key));
 assert.ok(!keys.includes('stock_type'));
 const rows=combinedTerminalRows([card],{symbols:['NEW']});assert.equal(rows[0].setups[0].label,'VCP forming');
});

test('New filter preserves every existing match and each Inside Bar setup for that stock',()=>{
 const bar={source:{id:'ibrScanner',name:'Inside Bar'},status:'ok',members:['NEW'],rows:[{id:'mother1',symbol:'NEW',watchlist:{mother_high:10}},{id:'mother2',symbol:'NEW',watchlist:{mother_high:20}}]};
 const activity=terminalActivity([card,bar],'new');
 const data=terminalActivityData({cards:[card,bar],matches:{},stock_details:{NEW:metrics}},activity,0,20);
 assert.equal(data.cards[1].rows.length,2);
 assert.deepEqual(combinedTerminalRows(data.cards,data.matches)[0].matches.map(m=>m.row.id).sort(),['mother1','mother2','new']);
});

test('an incomplete refresh pauses an already-selected Dropped view immediately',()=>{
 const activity=terminalActivity([card],'dropped');
 const data=terminalActivityData({cards:[{...card,status:'partial',changes:{...card.changes,dropped_paused:true}}],stock_details:{OLD:metrics}},activity,0,20);
 assert.equal(data.activity_paused,true);assert.equal(data.matches.total,0);assert.equal(data.matches.has_more,false);assert.equal(data.cards[0].rows.length,0);
});
