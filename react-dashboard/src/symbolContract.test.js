import test from 'node:test';
import assert from 'node:assert/strict';
import {contractLabel,mergedSymbolColumns,symbolContractText} from './symbolContract.js';
test('combined identity retains recorded exact contracts without inventing one',()=>{
 assert.equal(contractLabel({symbol:'TEST',futures_contract:'TEST NOV FUT'}),'TEST NOV FUT');
 assert.equal(contractLabel({contract:{contract:'TEST DEC FUT'}}),'TEST DEC FUT');
 assert.equal(contractLabel({buy_contract:'TEST NOV 100 CE'},'buy_contract'),'TEST NOV 100 CE');
 assert.equal(contractLabel({symbol:'TEST'}),'');
 assert.equal(contractLabel({contract:{instrument_key:'NSE_FO|1'}}),'');
 assert.equal(symbolContractText({symbol:'TEST',futures_contract:'TEST NOV FUT'}),'TEST · TEST NOV FUT');
});
test('contract merges only alongside the symbol and preserves other columns',()=>{
 assert.deepEqual(mergedSymbolColumns(['symbol','futures_contract','entry_price','net_pnl_inr'],true),['symbol','entry_price','net_pnl_inr']);
 assert.deepEqual(mergedSymbolColumns(['futures_contract','net_pnl_inr'],true),['futures_contract','net_pnl_inr']);
 assert.deepEqual(mergedSymbolColumns(['symbol','futures_contract'],false),['symbol','futures_contract']);
 assert.deepEqual(mergedSymbolColumns(['symbol','lots','buy_contract','buy_ltp'],true,'buy_contract'),['symbol','lots','buy_ltp']);
});
