import test from 'node:test';
import assert from 'node:assert/strict';
import {bookTime,optionBookChartData,optionBookEma,optionBookLatestRange,optionBookChartSelection,rebaseOptionBookRange} from './optionBookChart.js';
test('fill and candle slots stay aligned on every chart timeframe',()=>{
 const at='2026-11-16T10:05:30+05:30';
 assert.equal(bookTime(at,'1h'),bookTime('2026-11-16T09:15:00+05:30','1h'));
 assert.equal(bookTime(at,'15m'),bookTime('2026-11-16T10:00:00+05:30','15m'));
 assert.equal(bookTime(at,'1D'),bookTime('2026-11-16','1D'));
});
test('missing option candles stay whitespace and actual fills do not invent OHLC',()=>{
 const data=optionBookChartData({underlying:[{time:'2026-11-16T09:30:00+05:30',open:100,high:101,low:99,close:100}],option:[],trades:[{entry_at:'2026-11-16T09:35:15+05:30',entry_price:20,cash_entry:100,side:'PE'}]},'5m');
 assert.equal(data.times.length,2);assert.equal(data.option.filter(b=>b.open!=null).length,0);assert.equal(data.fills[0].premium,20);
 assert.deepEqual(data.underlying.map(b=>b.time),data.option.map(b=>b.time));
});
test('EMA seed ignores missing premium slots without shifting the plotted timestamps',()=>{
 const result=optionBookEma([{time:1,close:10},{time:2},{time:3,close:12},{time:4,close:14}],2);
 assert.deepEqual(result,[{time:1},{time:2},{time:3,value:11},{time:4,value:13}]);
});

test('intraday opens on today even early in the session, with previous days retained for indicators',()=>{
 for(const [tf,step,count] of [['5m',300,75],['15m',900,25],['1h',3600,7]]){
  const prior=bookTime('2026-11-18T09:15:00+05:30',tf),today=bookTime('2026-11-19T09:15:00+05:30',tf);
  const times=[...Array.from({length:count},(_,i)=>prior+i*step),...Array.from({length:3},(_,i)=>today+i*step)];
  const range=optionBookLatestRange(times,tf,'2026-11-19');
  assert.ok(range.from>=count-.5);assert.ok(range.to>times.length-1);
  assert.equal(Math.floor(times[Math.ceil(range.from)]/86400),Math.floor(today/86400));
  const growing=[...times,today+3*step];
  assert.equal(optionBookLatestRange(growing,tf,'2026-11-19').from,range.from);
 }
});

test('unavailable today uses the actual latest session and historical trades can select their recorded session',()=>{
 const times=['2026-11-12T09:15:00+05:30','2026-11-18T09:15:00+05:30'].map(t=>bookTime(t,'5m'));
 assert.equal(optionBookLatestRange(times,'5m','2026-11-19').from,.5);
 assert.equal(optionBookLatestRange(times,'5m','2026-11-12').from,0);
 assert.deepEqual(optionBookLatestRange(Array(400),'1D'),{from:220,to:404});
});

test('manual pan stays on the same times when warmup prepends history or repairs insert slots',()=>{
 assert.deepEqual(rebaseOptionBookRange({from:.25,to:1.75},[100,200,300],[0,50,100,200,300]),{from:2.25,to:3.75});
 assert.deepEqual(rebaseOptionBookRange({from:1,to:2},[100,300,400],[100,200,300,400]),{from:2,to:3});
 assert.equal(rebaseOptionBookRange({from:0,to:2},[100,200],[300,400]),null);
});

test('selection and preview scope reset for PE, another trade and a new IST date',()=>{
 const row={symbol:'TEST',book:'stock_intraday',side:'PE'};
 const first=optionBookChartSelection(row,new Date('2026-11-18T18:00:00Z'));
 const next=optionBookChartSelection(row,new Date('2026-11-18T19:00:00Z'));
 assert.notEqual(first.key,next.key);assert.ok(next.key.includes('2026-11-19'));assert.ok(next.key.includes('PE'));
 assert.notEqual(optionBookChartSelection({...row,side:'CE'}).key,optionBookChartSelection(row).key);
 const closed={...row,status:'closed',trade_id:'saved',exit_at:'2026-11-12T10:00:00+05:30'};
 assert.equal(optionBookChartSelection(closed,new Date('2026-11-19')).key,optionBookChartSelection(closed,new Date('2026-11-20')).key);
 assert.notEqual(optionBookChartSelection(closed).key,optionBookChartSelection({...closed,trade_id:'another'}).key);
});
