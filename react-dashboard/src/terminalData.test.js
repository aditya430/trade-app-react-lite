import test from 'node:test';import assert from 'node:assert/strict';
import {createTerminalCache,mergeTerminalBars,mergeTerminalWindow,terminalSignalIndex,terminalSelection,visibleMarket} from './terminalData.js';
import {allowedTradingWorkspace,clearTradingCaches,canReadResearch,appSection} from './terminalAccess.js';
test('Terminal retains at most three bounded candle sets and corrects duplicate timestamps',()=>{
 const cache=createTerminalCache(3,10);for(let i=0;i<20;i++)cache.set(String(i),{candles:Array.from({length:100},(_,i)=>({time:String(i)}))});assert.equal(cache.size,3);assert.equal(cache.get('19').candles.length,10);assert.equal(cache.get('0'),undefined);cache.clear();assert.equal(cache.size,0);
 assert.deepEqual(mergeTerminalBars([{time:'a',close:1}],[{time:'a',close:2},{time:'b',close:3}]),[{time:'a',close:2},{time:'b',close:3}]);
});
test('selection stays on the active record and hidden/closed views cannot poll',()=>{
 const rows=[{id:'a'},{id:'b'}];assert.equal(terminalSelection(rows,'b').id,'b');assert.equal(terminalSelection([],null),null);
 assert.equal(visibleMarket(()=>true,{hidden:true}),false);assert.equal(visibleMarket(()=>false,{hidden:false}),false);assert.equal(visibleMarket(()=>true,{hidden:false}),true);
});
test('research workspaces require a separate grant and stored paper snapshots are cleared',()=>{
 assert.equal(allowedTradingWorkspace({is_admin:false},'cash'),false);assert.equal(allowedTradingWorkspace({is_admin:false},'otherAnalysis'),true);assert.equal(allowedTradingWorkspace({is_admin:true},'cash'),true);
 const granted={is_admin:false,scanner_permissions:['cash','researchAccess']};
 assert.equal(canReadResearch(granted),true);
 for(const workspace of ['home','cash','futures','index','options']){assert.equal(appSection(workspace),'research');assert.equal(allowedTradingWorkspace(granted,workspace),true);}
 assert.equal(appSection('telegram'),'admin');assert.equal(allowedTradingWorkspace(granted,'telegram'),false);assert.equal(allowedTradingWorkspace(granted,'admin'),false);assert.equal(canReadResearch({...granted,scanner_permissions:['cash']}),false);
 assert.equal(appSection('otherAnalysis'),'screeners');assert.equal(appSection('admin'),'admin');
 const removed=[];clearTradingCaches({'strategySnapshot:v1:1:cash':'x','homeSnapshot:v1:1':'x','trade-app-appearance':'dark',removeItem:key=>removed.push(key)});assert.deepEqual(removed,['strategySnapshot:v1:1:cash','homeSnapshot:v1:1']);
});

test('returning to latest from distant history drops a disconnected window and preserves its paging cursor',()=>{
 const bar=time=>({time,close:10});
 const old={candles:[bar('2020-01-01'),bar('2020-01-02')],history:{has_older:true,next_before:'2019-12-31'}};
 const latest={candles:[bar('2026-11-29'),bar('2026-11-30')],history:{has_older:true,next_before:'2026-11-28'}};
 assert.deepEqual(mergeTerminalWindow(old,latest).candles,latest.candles);
 assert.equal(mergeTerminalWindow(old,latest).history.next_before,'2026-11-28');
 const earlier={candles:[bar('2019-12-30'),bar('2019-12-31')],history:{has_older:true,next_before:'2019-12-29'}};
 assert.equal(mergeTerminalWindow(old,earlier,true,3).candles.at(-1).time,'2020-01-01');
});

test('signal focus uses the containing bar, including date-only and weekly signals',()=>{
 const rows=[{time:'2026-11-23T09:15:00+05:30'},{time:'2026-11-30T09:15:00+05:30'}];
 assert.equal(terminalSignalIndex(rows,'2026-11-30','1D'),1);
 assert.equal(terminalSignalIndex(rows,'2026-12-03T14:00:00+05:30','1W'),1);
 assert.equal(terminalSignalIndex(rows,'2026-12-10','1W'),-1);
 const intraday=[{time:'2026-11-30T09:15:00+05:30'},{time:'2026-11-30T09:20:00+05:30'}];
 assert.equal(terminalSignalIndex(intraday,'2026-11-30T09:18:00+05:30','5m'),0);
});


test('Terminal automatic reads wait for the scheduled update and stop while hidden',async()=>{
 const {terminalRefreshDue}=await import('./terminalData.js');
 const data={refresh:{next_update_at:'2026-12-03T18:00:00+05:30'}};
 assert.equal(terminalRefreshDue(data,{hidden:false},Date.parse('2026-12-03T17:59:00+05:30')),false);
 assert.equal(terminalRefreshDue(data,{hidden:false},Date.parse('2026-12-03T18:00:00+05:30')),true);
 assert.equal(terminalRefreshDue(data,{hidden:true},Date.parse('2026-12-03T18:01:00+05:30')),false);
 assert.equal(terminalRefreshDue({}, {hidden:false},Date.now()),false);
});

test('stock-type filters isolate requests and comparisons while preserving the default baseline',async()=>{
 const {terminalBoardPath,terminalMembershipContext}=await import('./terminalData.js');
 const read=market=>new URLSearchParams(terminalBoardPath({market}).split('?')[1]);
 assert.equal(read(undefined).get('market'),'all');assert.equal(read('fno').get('market'),'fno');
 assert.deepEqual(terminalMembershipContext('nifty500','','','all'),['nifty500','','']);
 assert.notDeepEqual(terminalMembershipContext('nifty500','','','fno'),terminalMembershipContext('nifty500','','','all'));
});
