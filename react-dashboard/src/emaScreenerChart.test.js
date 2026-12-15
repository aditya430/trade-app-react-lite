import test from 'node:test';
import assert from 'node:assert/strict';
import {emaChartRows,emaOverlayPoints,emaChartSummary} from './emaScreenerChart.js';
import {terminalAnnotations} from './terminalChartAnnotations.js';
import {terminalBoardPath} from './terminalData.js';
import {withWatchlistChanges} from './watchlistChanges.js';
import {setupPresentation} from './terminalPresentation.js';
import {terminalSchemas,terminalDisplayValue} from './terminalColumns.js';

const history=Array.from({length:251},(_,i)=>({time:new Date(Date.UTC(2026,0,1+i,4)).toISOString(),open:100,high:101,low:99,close:100}));
const day='2026-12-07',snapshot={price:103,watchlist:{'Signal date':day,'Signal basis':'Intraday snapshot','Observed at':day+'T10:00:00+05:30','Day open':101,'Day high':104,'Day low':100.3,'EMA 10':100.545454,'EMA matches':'10 Bounce · 20 Near'}};
test('intraday chart adds only the real session OHLC snapshot, without altering saved history',()=>{
 const rows=emaChartRows(history,snapshot,'1D');
 assert.equal(rows.length,252);assert.equal(history.length,251);
 assert.deepEqual(rows.at(-1),{time:day+'T09:15:00+05:30',open:101,high:104,low:100.3,close:103,provisional:true,signal_snapshot:true,observed_at:snapshot.watchlist['Observed at']});
 assert.equal(rows.at(-1).volume,undefined);
 assert.equal(emaChartRows(rows,snapshot,'1D'),rows);
 assert.equal(emaChartRows(history,snapshot,'30m'),history);
 assert.equal(emaChartRows(history,{...snapshot,watchlist:{...snapshot.watchlist,'Day low':200}},'1D'),history);
});
test('EMA overlays use bounded conventional daily calculations and the recorded live reading',()=>{
 assert.equal(emaOverlayPoints(history.slice(0,50),10).length,0);
 assert.equal(emaOverlayPoints(history,50).at(-1).value,100);
 assert.equal(emaOverlayPoints(history,30).length,0);
 const points=emaOverlayPoints(emaChartRows(history,snapshot,'1D'),10,snapshot.watchlist,snapshot.price);
 assert.ok(Math.abs(points.at(-1).value-snapshot.watchlist['EMA 10'])<1e-10);
 assert.ok(points.length<=252);
});

test('a newer quote snapshot replaces an older partial session, never a completed or newer candle',()=>{
 const partial={time:day+'T00:00:00+05:30',open:100,high:101,low:98,close:99,provisional:true,observed_at:day+'T09:30:00+05:30'};
 const rows=[...history,partial],current=emaChartRows(rows,snapshot,'1D');
 assert.equal(current.length,rows.length);assert.equal(current.at(-1).close,103);
 assert.equal(rows.at(-1).close,99);assert.equal(current.at(-1).volume,undefined);
 const final=[...history,{...partial,completed:true,provisional:false}];assert.equal(emaChartRows(final,snapshot,'1D'),final);
 const newer=[...history,{...partial,observed_at:day+'T11:00:00+05:30'}];assert.equal(emaChartRows(newer,snapshot,'1D'),newer);
});

test('EMA 50 keeps the completed seed window before adding today and is stable across chart ranges',()=>{
 const prior=history.map((bar,i)=>({...bar,close:70+i*.2}));
 const live={...snapshot,price:125,watchlist:{...snapshot.watchlist,'Day open':121,'Day high':126,'Day low':119,'EMA 50':120+(125-120)*2/51,'EMA 50 state':'EMA 50 Bounce'}};
 const rows=emaChartRows(prior,live,'1D'),points=emaOverlayPoints(rows,50,live.watchlist,live.price);
 assert.ok(Math.abs(points.at(-1).value-live.watchlist['EMA 50'])<1e-10);
 const older=Array.from({length:50},(_,i)=>({...history[0],time:new Date(Date.UTC(2025,10,1+i)).toISOString(),close:20}));
 assert.deepEqual(emaOverlayPoints([...older,...rows],50,live.watchlist,live.price),points);
});

test('a later price below EMA 50 cannot inherit the old bounce value or confirmation',()=>{
 const price=103,reading=100+3*2/51;
 const live={...snapshot,price,watchlist:{...snapshot.watchlist,'EMA 50':reading,'EMA 50 state':'EMA 50 Bounce'}};
 const rows=[...history,{time:day+'T09:15:00+05:30',open:101,high:104,low:98,close:99,completed:true}];
 const points=emaOverlayPoints(rows,50,live.watchlist,price);
 assert.ok(Math.abs(points.at(-1).value-(100-2/51))<1e-10);
 assert.notEqual(points.at(-1).value,reading);
 const summary=emaChartSummary(rows,live,{50:points});
 assert.deepEqual(summary.failed,[50]);assert.equal(summary.values[0].state,'Below');
 assert.equal(summary.price,99);assert.equal(live.price,103);
 const next=[...rows,{...rows.at(-1),time:'2026-12-08T09:15:00+05:30',close:98}];
 assert.ok(Math.abs(emaOverlayPoints(next,50,live.watchlist,price).at(-1).value-((100-2/51)+(98-(100-2/51))*2/51))<1e-10);
});

test('historical-only series use the same SMA seed and EMA formula as the scanner',()=>{
 const rows=history.map((bar,i)=>({...bar,close:i===249?100.8:i===250?104:100}));
 for(const period of [10,20,50]){
  let value=rows.slice(0,period).reduce((sum,r)=>sum+r.close,0)/period;
  for(const bar of rows.slice(period))value+=(bar.close-value)*2/(period+1);
  assert.ok(Math.abs(emaOverlayPoints(rows,period).at(-1).value-value)<1e-10);
 }
});
test('a provisional EMA bounce marker identifies the daily session, never an invented intraday bar',()=>{
 const rows=emaChartRows(history,snapshot,'1D');
 const marked=terminalAnnotations(rows,snapshot,'emaScanner','1D');
 assert.equal(marked.markers.length,1);assert.match(marked.markers[0].text,/provisional/);
 assert.equal(terminalAnnotations(rows,snapshot,'emaScanner','30m').markers.length,0);
 assert.equal(terminalAnnotations(rows,{...snapshot,watchlist:{...snapshot.watchlist,'EMA matches':'10 Near'}},'emaScanner','1D').markers.length,0);
});
test('EMA period and state filters isolate server pages and membership comparisons',()=>{
 const params=new URLSearchParams(terminalBoardPath({emaPeriod:20,emaState:'bounce'}).split('?')[1]);
 assert.equal(params.get('ema_period'),'20');assert.equal(params.get('ema_state'),'bounce');
 const saved=new Map(),old=globalThis.localStorage;
 globalThis.localStorage={getItem:k=>saved.get(k)||null,setItem:(k,v)=>saved.set(k,v),removeItem:k=>saved.delete(k)};
 try{
  const card={source:{id:'emaScanner'},source_at:'2026-12-04T18:00:00+05:30',status:'ok',members:['A'],rows:[],filters:{period:10,state:'near'}};
  const api=Object.assign(()=>{},{analysisScope:'ema-test'});
  withWatchlistChanges(api,{cards:[card]},['nifty500']);
  const changed={...card,source_at:'2026-12-07T18:00:00+05:30',members:['B'],filters:{period:50,state:'near'}};
  assert.equal(withWatchlistChanges(api,{cards:[changed]},['nifty500']).cards[0].changes,null);
  assert.deepEqual(withWatchlistChanges(api,{cards:[{...changed,filters:card.filters}]},['nifty500']).cards[0].changes.new_symbols,['B']);
 }finally{globalThis.localStorage=old;}
});
test('EMA near labels distinguish below, above and at without becoming bounces',()=>{
 for(const [label,tone] of [['Below EMA 10 (near)','sky'],['Above EMA 10 (near)','teal'],['At EMA 10 (near)','violet'],['EMA 10 Bounce','green']]){
  assert.deepEqual(setupPresentation(label,'emaScanner'),{label,tone});
 }
 const column=terminalSchemas.emaScanner.columns.find(c=>c.key==='watchlist:Signal time');
 assert.ok(column.datetime);
 assert.match(terminalDisplayValue('2026-12-07T04:30:00+00:00',column),/10:00/);
 assert.equal(terminalDisplayValue('2026-12-07',column),'07 Dec 2026');
 assert.equal(terminalDisplayValue('unavailable',column),'—');
 const params=new URLSearchParams(terminalBoardPath({market:'cash',rsAbove:85}).split('?')[1]);
 assert.equal(params.get('market'),'cash');assert.equal(params.get('rs_above'),'85');
});
