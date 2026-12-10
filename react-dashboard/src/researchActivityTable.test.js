import test from 'node:test';
import assert from 'node:assert/strict';
import {createServer} from 'vite';
const server=await createServer({configFile:false,logLevel:'silent',server:{middlewareMode:true,watch:null},optimizeDeps:{noDiscovery:true}});
let render,controls;
try{({render,controls}=await server.ssrLoadModule('/src/researchActivityFixture.jsx'));}finally{await server.close();}
const entered={trade_id:'entry',symbol:'NYKAA',entry_at:'2026-12-10T15:14:00+05:30'};
const older={trade_id:'older',symbol:'NYKAA',entry_at:'2026-12-09T15:14:00+05:30'};
const exited={trade_id:'exit',symbol:'ETERNAL',entry_at:'2026-12-09',exit_at:'2026-12-10T10:00:00+05:30'};
const roundTrip={trade_id:'round',symbol:'ROUND',entry_at:'2026-12-10T10:00:00+05:30',exit_at:'2026-12-10T11:00:00+05:30'};
const book={open_positions:[entered,older],closed_trades:[exited,roundTrip]};
test('Research badges attach to symbols in the original table, preserving row number and exact identity',()=>{
 const html=render(book.open_positions,book);
 assert.match(html,/<td data-sort-value="NYKAA"[^>]*>NYKAA<span class="activityBadgeWrap activityMatched--new"/);
 assert.match(html,/<td[^>]*>1<\/td>/);assert.equal((html.match(/data-position-change="new"/g)||[]).length,1);
 assert.equal((html.match(/<table/g)||[]).length,1);
});
test('New filters before pagination and suppresses full-book totals',()=>{
 const rows=Array.from({length:110},(_,i)=>({...older,trade_id:'old'+i,symbol:'OLD'+i})).concat(entered);
 const html=render(rows,{...book,open_positions:rows},{focus:'new',pageSize:50});
 assert.match(html,/NYKAA/);assert.doesNotMatch(html,/OLD0|Full book total|Table pages/);
 assert.equal((html.match(/<table/g)||[]).length,1);assert.match(html,/data-activity-filter="new"/);
});
test('Dropped filters exact exits; same-day round trips display both badges',()=>{
 const history={...older,trade_id:'history',symbol:'HISTORY',exit_at:'2026-12-09'};
 const html=render([history,...book.closed_trades],{...book,closed_trades:[history,...book.closed_trades]},{focus:'dropped',closed:true});
 assert.doesNotMatch(html,/HISTORY/);assert.match(html,/data-position-change="new dropped"/);
 assert.equal((html.match(/>Dropped<\/span>/g)||[]).length,2);assert.equal((html.match(/>New<\/span>/g)||[]).length,1);
});
test('New closed entries remain discoverable; watchlists have no position activity badges',()=>{
 const html=render(book.closed_trades,book,{focus:'newClosed',closed:true});
 assert.match(html,/ROUND/);assert.doesNotMatch(html,/>ETERNAL</);
 assert.doesNotMatch(render([entered],book,{active:false}),/data-position-change/);
});
test('empty activity is explained inside the original table',()=>{
 const html=render([older],book,{focus:'new'});
 assert.match(html,/No positions match this activity date/);assert.equal((html.match(/<table/g)||[]).length,1);
});
test('controls reuse gold New/red Dropped classes and All positions',()=>{
 const html=controls();assert.match(html,/All positions/);assert.match(html,/activityCount activityMatched--dropped/);
 assert.match(html,/>New<\/span><b>2/);assert.match(html,/>Dropped<\/span><b>1/);
});
