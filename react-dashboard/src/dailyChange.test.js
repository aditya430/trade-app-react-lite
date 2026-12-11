import test from 'node:test';
import assert from 'node:assert/strict';
import {dailyChangeNumber,dailyChangeTitle} from './dailyChange.js';
test('daily change preserves zero and signs while missing values stay unavailable',()=>{
 assert.equal(dailyChangeNumber(0),0);assert.equal(dailyChangeNumber('-1.25'),-1.25);
 for(const value of [null,undefined,'',true,false,NaN,Infinity,'unavailable'])assert.equal(dailyChangeNumber(value),null);
});
test('daily percentage labels distinguish contract movement from the trade return and carry IST observation time',()=>{
 const title=dailyChangeTitle({daily_change_pct:-2,daily_change_basis:'futures',daily_change_at:'2026-12-11T05:00:00Z'});
 assert.match(title,/held futures contract/);assert.match(title,/previous session close/);assert.match(title,/separate from the trade return/);assert.match(title,/10:30:00.*IST/);
 assert.match(dailyChangeTitle({daily_change_pct:0,daily_change_basis:'cash'}),/cash price/);
 assert.equal(dailyChangeTitle({daily_change_pct:null,daily_change_reason:'Previous close missing'}),'Previous close missing');
});
