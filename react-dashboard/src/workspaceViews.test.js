import test from 'node:test';
import assert from 'node:assert/strict';
import {WORKSPACE_VIEWS,workspaceView,readViews,writeViews,rowIdentity,firstField,numericTone,selectedRow,tradeViewRecord,contractLabel} from './workspaceViews.js';
import {createViewPreferences} from './viewPreferences.js';
import {homeTradeSelection} from './homeTradeSelection.js';
const memory=()=>{const data=new Map();return {getItem:k=>data.get(k)||null,setItem:(k,v)=>data.set(k,v)};};
const deferred=()=>{let resolve,reject;const promise=new Promise((a,b)=>{resolve=a;reject=b;});return {promise,resolve,reject};};
const settle=()=>new Promise(resolve=>setImmediate(resolve));

test('S/R contract descriptors display as text without losing the exact held contract',()=>{
  const setup={symbol:'INDHOTEL',contract:{contract:'INDHOTEL NOV FUT',instrument_key:'NSE_FO|123',lot_size:1000}};
  assert.equal(contractLabel(setup),'INDHOTEL NOV FUT');
  assert.equal(contractLabel({...setup,futures_contract:'INDHOTEL DEC FUT'}),'INDHOTEL DEC FUT');
  assert.equal(contractLabel({contract:'NIFTY NOV FUT'}),'NIFTY NOV FUT');
  assert.equal(contractLabel({contract:{instrument_key:'NSE_FO|123'}}),'NSE_FO|123');
  assert.equal(contractLabel({contract:{unknown:{nested:true}}}),'');
  assert.equal(contractLabel(null),'');
  assert.notEqual(rowIdentity(setup),rowIdentity({...setup,contract:{contract:'INDHOTEL DEC FUT'}}));
});

test('Classic is the safe default and research/admin do not inherit a trading view',()=>{
  assert.equal(Object.keys(WORKSPACE_VIEWS).length,4);
  for(const ws of ['home','cash','futures','index','options'])assert.equal(workspaceView({},ws),'classic');
  assert.equal(workspaceView({futures:'chart'},'futures'),'chart');
  assert.equal(workspaceView({admin:'chart'},'admin'),'classic');
  assert.equal(workspaceView({cash:'bogus'},'cash'),'classic');
});
test('cached views are account scoped and malformed storage is harmless',()=>{
  const storage=memory();writeViews(storage,1,{cash:'chart',admin:'chart',options:'invalid'});writeViews(storage,2,{cash:'compact'});
  assert.deepEqual(readViews(storage,1),{cash:'chart'});assert.deepEqual(readViews(storage,2),{cash:'compact'});assert.deepEqual(readViews(storage,null),{});
  assert.deepEqual(readViews({getItem(){throw Error('blocked');}},1),{});
});
test('signal/contract identities and zero values remain distinct from missing values',()=>{
  assert.equal(firstField({a:0,b:5},['a','b']),0);assert.equal(numericTone(0),'');assert.equal(numericTone(null),'');assert.equal(numericTone(-5),'negative');
  const rows=[{trade_id:'one',symbol:'MCX'},{trade_id:'two',symbol:'MCX'}];
  assert.equal(selectedRow(rows,{trade_id:'two'}),rows[1]);assert.notEqual(rowIdentity(rows[0]),rowIdentity(rows[1]));
  assert.equal(rowIdentity({_viewKey:'one',symbol:'MCX'}),'one');
});
test('record details follow the table P&L view without substituting cash or a hedge result',()=>{
  const row={cash_entry_price:2000,futures_entry_price:2008,futures_ltp:2020,hedged_pnl_inr:80,unhedged_pnl_inr:120,pnl_inr:80};
  const unhedged=tradeViewRecord(row,{pnlFields:['unhedged_pnl_inr'],entryKeys:['futures_entry_price']});
  assert.equal(unhedged._viewPnl,120);assert.equal(unhedged._viewEntry,2008);
  assert.equal(tradeViewRecord(row,{pnlFields:['hedged_pnl_inr']})._viewPnl,80);
  const unavailable=tradeViewRecord({pnl_inr:80,cash_entry_price:2000},{pnlFields:['unhedged_pnl_inr'],entryKeys:['futures_entry_price']});
  assert.ok(Number.isNaN(unavailable._viewPnl));assert.ok(Number.isNaN(unavailable._viewEntry));assert.equal(row.pnl_inr,80);
});
test('late account hydration cannot replace a newly selected workspace view',async()=>{
  const get=deferred(),calls=[],store=createViewPreferences({userId:1,storage:memory(),request:(path,options)=>{calls.push([path,options]);return options?Promise.resolve({status:'ok'}):get.promise;}});
  const loading=store.load();store.choose('futures','chart');get.resolve({workspace_views:{futures:'classic',cash:'compact'}});await loading;await settle();
  assert.deepEqual(store.getSnapshot().views,{futures:'chart',cash:'compact'});
  assert.ok(calls.every(([path])=>path==='/me/ui-preferences'));assert.equal(calls[1][1].invalidateSnapshots,false);
});
test('rapid changes are saved in order, with the newest pending choice winning',async()=>{
  const first=deferred(),calls=[];const store=createViewPreferences({userId:1,storage:memory(),request:(_,options)=>{calls.push(JSON.parse(options.body));return calls.length===1?first.promise:Promise.resolve({status:'ok'});}});
  store.choose('cash','positions');store.choose('cash','compact');store.choose('cash','chart');store.choose('options','positions');
  assert.equal(calls.length,1);first.resolve({status:'ok'});await settle();
  assert.deepEqual(calls,[{workspace:'cash',view:'positions'},{workspace:'cash',view:'chart'},{workspace:'options',view:'positions'}]);
  assert.deepEqual(store.getSnapshot().views,{cash:'chart',options:'positions'});assert.equal(store.getSnapshot().saving,false);
});
test('failed writes keep the local choice and retry only preference writes',async()=>{
  const storage=memory();let fail=true,count=0;const store=createViewPreferences({userId:1,storage,request:async(path,options)=>{count++;assert.equal(path,'/me/ui-preferences');assert.equal(options.invalidateSnapshots,false);if(fail)throw Error('offline');return {status:'ok'};}});
  store.choose('index','chart');await settle();assert.match(store.getSnapshot().error,/device only/);assert.equal(readViews(storage,1).index,'chart');
  fail=false;await store.retry();assert.equal(count,2);assert.equal(store.getSnapshot().error,'');
});
test('failed account loads can be retried without a pending change',async()=>{
  let fail=true;const store=createViewPreferences({userId:1,storage:memory(),request:async()=>{if(fail)throw Error('offline');return {workspace_views:{home:'compact'}};}});
  await store.load();assert.ok(store.getSnapshot().error);fail=false;await store.retry();assert.equal(store.getSnapshot().views.home,'compact');assert.equal(store.getSnapshot().error,'');
});
test('an unsynced choice survives reload and is retried for the same account',async()=>{
  const storage=memory(),offline=createViewPreferences({userId:1,storage,request:async()=>{throw Error('offline');}});
  offline.choose('cash','chart');await settle();offline.dispose();
  const writes=[],reloaded=createViewPreferences({userId:1,storage,request:async(_,options)=>{if(options){writes.push(JSON.parse(options.body));return {status:'ok'};}return {workspace_views:{cash:'classic'}};}});
  await reloaded.load();await settle();assert.equal(reloaded.getSnapshot().views.cash,'chart');assert.deepEqual(writes,[{workspace:'cash',view:'chart'}]);
  assert.deepEqual(readViews(storage,2),{});
});
test('logout discards late hydration and never writes another account cache',async()=>{
  const get=deferred(),storage=memory(),store=createViewPreferences({userId:1,storage,request:()=>get.promise});
  const loading=store.load();store.dispose();get.resolve({workspace_views:{home:'chart'}});await loading;
  assert.deepEqual(readViews(storage,1),{});assert.deepEqual(readViews(storage,2),{});
});
test('option premiums are never drawn as underlying entry/stop levels',()=>{
  const option=homeTradeSelection({_scannerId:'stockOptionIntraBuy',symbol:'MCX',entry_price:120,cash_entry:3300,cash_stop:3250,side:'PE'});
  assert.equal(option.entryPrice,3300);assert.equal(option.stopPrice,3250);assert.equal(option.side,'SHORT');
  const legs=homeTradeSelection({_scannerId:'weeklyOptionSelling',symbol:'MCX',entry_price:120,stop_price:140});
  assert.equal(legs.entryPrice,null);assert.equal(legs.stopPrice,null);
});
