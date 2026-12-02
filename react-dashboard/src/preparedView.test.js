import test from 'node:test';
import assert from 'node:assert/strict';
import {displayedStrategyResponse,saveStrategySnapshot} from './dashboardLoading.js';

test('background preparation retains saved trades and their original freshness',()=>{
 const saved={status:'ok',holdings:[{id:'kept',net_pnl_inr:100}],snapshot_updated_at:'2026-11-25T10:00:00+05:30',client_received_at:'old'};
 const shown=displayedStrategyResponse(saved,{status:'preparing'},'now');
 assert.deepEqual(shown.holdings,saved.holdings);
 assert.equal(shown.client_received_at,'old');assert.equal(shown.preparation_pending,true);
 const ready=displayedStrategyResponse(shown,{status:'ok',holdings:[]},'new');
 assert.deepEqual(ready.holdings,[]);assert.equal(ready.preparation_pending,undefined);
});

test('preparation placeholders cannot overwrite the saved ledger in browser storage',()=>{
 const writes=[],storage={setItem:(...args)=>writes.push(args)};
 saveStrategySnapshot(storage,'admin','scanners/index-pnf-v2',{status:'preparing'});
 saveStrategySnapshot(storage,'admin','scanners/index-pnf-v2',{holdings:[{id:'kept'}],preparation_pending:true});
 assert.equal(writes.length,0);
 saveStrategySnapshot(storage,'admin','scanners/index-pnf-v2',{status:'ok',holdings:[{id:'kept'}]});
 assert.equal(writes.length,1);
});
