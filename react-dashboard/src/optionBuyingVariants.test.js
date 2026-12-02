import test from 'node:test';
import assert from 'node:assert/strict';
import {DEFAULT_BUYING_VARIANT,optionBuyingVariant} from './optionBuyingVariants.js';
test('both option-buying views default to the independent unhedged ledger',()=>{
 const data={holdings:[{trade_id:'old'},{trade_id:'new'}],books:{original:{holdings:[{trade_id:'old'}]},unhedged:{holdings:[{trade_id:'new'}]}}};
 assert.equal(DEFAULT_BUYING_VARIANT,'unhedged');assert.equal(optionBuyingVariant(data).holdings[0].trade_id,'new');
 assert.equal(optionBuyingVariant(data,'original').holdings[0].trade_id,'old');
});
test('older backend data is available as original and never mislabeled as unhedged',()=>{
 const old={holdings:[{trade_id:'spread'}]};
 assert.equal(optionBuyingVariant(old,'original'),old);assert.equal(optionBuyingVariant(old).holdings.length,0);
 assert.match(optionBuyingVariant(old).message,/updated backend/);
});
