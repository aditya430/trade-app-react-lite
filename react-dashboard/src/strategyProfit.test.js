import test from 'node:test';
import assert from 'node:assert/strict';
import {strategyOpenProfit,strategyOpenProfitSummary,profitTotal,sortByProfit} from './strategyProfit.js';
test('profit uses recorded open ledger values and does not substitute closed P&L',()=>{
 assert.equal(strategyOpenProfit('cash',{holdings:[{net_pnl_inr:100}],closed_pnl_inr:10000}),100);
 assert.equal(strategyOpenProfit('cash',{holdings:[]}),0);
 assert.equal(strategyOpenProfit('cash',{closed_pnl_inr:10000}),null);
 assert.deepEqual(strategyOpenProfitSummary('cash',{holdings:[{pnl_inr:100},{}]}),{amount:100,asOf:null,complete:false,status:'partial',pnl:100,priced:1,total:2,stale:false,unhedged:false});
 assert.deepEqual(strategyOpenProfitSummary('cash',{holdings:[{pnl_inr:100,price_stale:true}]}),{amount:100,asOf:null,complete:true,status:'saved',pnl:100,priced:1,total:1,stale:true,unhedged:false});
 assert.equal(strategyOpenProfit('futuresMomentum',{holdings:[{unhedged_pnl_inr:100,hedged_pnl_inr:-100}]}),100);
});
test('option buying cards use only the unhedged ledger regardless of the selected table',()=>{
 const data={holdings:[{pnl_inr:9999}],books:{original:{holdings:[{pnl_inr:8000}]},unhedged:{holdings:[{pnl_inr:250},{net_pnl:'-50'}]}}};
 for(const id of ['monthlyOptionBuying','weeklyOptionBuying']){
  assert.equal(strategyOpenProfit(id,data),200);
  assert.equal(strategyOpenProfit(id,{holdings:[{pnl_inr:9999}]}),null);
  assert.equal(strategyOpenProfit(id,{books:{unhedged:{holdings:[]}}}),0);
 }
});
test('a hedged total survives one unpriced leg and reports its coverage without inventing a mark',()=>{
 assert.deepEqual(profitTotal([{pnl_inr:0},{pnl_inr:-200},{pnl_inr:null}],['pnl_inr']),{amount:-200,asOf:null,complete:false,status:'partial',pnl:-200,priced:2,total:3,stale:false});
 assert.equal(profitTotal([{pnl_inr:null}],['pnl_inr']).pnl,null);
 assert.equal(profitTotal([{pnl_inr:true},{pnl_inr:'NaN'}],['pnl_inr']).priced,0);
});
test('unknown profit follows losses and sorting preserves the original input',()=>{
 const values=[{openPnl:null},{openPnl:-20},{openPnl:0},{openPnl:100}];
 assert.deepEqual(sortByProfit(values).map(v=>v.openPnl),[100,0,-20,null]);
 assert.equal(values[0].openPnl,null);
});
