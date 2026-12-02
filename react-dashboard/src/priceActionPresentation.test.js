import test from 'node:test';
import assert from 'node:assert/strict';
import {readFileSync} from 'node:fs';
import {priceActionRows,PRICE_ACTION_SETUPS} from './priceActionPresentation.js';
test('all four setups can be filtered in either profile without mutating the ledger',()=>{
 const rows=PRICE_ACTION_SETUPS.flatMap((setup,i)=>['intraday','positional'].map(profile=>({symbol:'TEST',setup,profile,side:i===3?'PE':'CE',exit_at:`2026-11-${20+i}`}))),data={closed_trades:rows};
 assert.equal(priceActionRows(data,'closed_trades').length,8);
 for(const setup of PRICE_ACTION_SETUPS)assert.equal(priceActionRows(data,'closed_trades',{setup,profile:'positional'}).length,1);
 assert.equal(priceActionRows(data,'closed_trades',{side:'PE',month:'2026-11'}).length,2);
 assert.equal(priceActionRows(data,'closed_trades',{month:'2026-10'}).length,0);
 assert.equal(rows[0].setup,PRICE_ACTION_SETUPS[0]);
});
test('closed ordering uses exit date and filters compose',()=>{
 const data={closed_trades:[{symbol:'B',exit_at:'2026-11-02',entry_at:'2026-11-01'},{symbol:'A',exit_at:'2026-11-20',entry_at:'2026-10-01'}]};
 assert.equal(priceActionRows(data,'closed_trades')[0].symbol,'A');
 assert.equal(priceActionRows(data,'closed_trades',{query:'b'})[0].symbol,'B');
});
test('new view shares Monthly presentation classes and does not add a font or table skin',()=>{
 const text=readFileSync(new URL('./PriceActionOptions.jsx',import.meta.url),'utf8');
 for(const token of ['current panel','panelHead','stateTabs','pnlChip','watchlistFilters','tableWrap','SmartTable','TradingPanel','TradeDesk'])assert.ok(text.includes(token));
 assert.ok(!/fontSize|fontFamily|\.css'/.test(text));
 assert.ok(text.includes("useState('open_positions')"));
 assert.ok(text.includes('Net P&L ₹'));
});
