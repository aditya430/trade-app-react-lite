import test from 'node:test';
import assert from 'node:assert/strict';
import {combinedTerminalRows,combinedResearchSelection,terminalMatchState,terminalBoardSummary} from './terminalMatches.js';
import {terminalBoardPath,terminalCandleCacheKey,createTerminalCache} from './terminalData.js';
const card=(id,rows,source_at='2026-12-09T18:00:00+05:30',extra={})=>({source:{id,name:id},source_at,status:'ok',rows:rows.map(symbol=>({id:`${id}:${symbol}`,symbol,source_id:id,rs_rating:90})),total:rows.length,members:rows,...extra});

test('all patterns for a stock survive merging without mutating saved cards',()=>{
 const cards=[card('vcp',['TEST','OTHER']),card('flagPole',['TEST'])],before=JSON.stringify(cards);
 const rows=combinedTerminalRows(cards,{symbols:['OTHER','TEST'],saved_at:{TEST:'2026-12-09'}});
 assert.deepEqual(rows.map(row=>row.symbol),['OTHER','TEST']);
 assert.equal(rows[1].matches.length,2);assert.equal(rows[1].id,'combined:TEST');
 assert.equal(JSON.stringify(cards),before);
});
test('next and previous research retain exact per-stock scanner context and all pattern choices',()=>{
 const rows=combinedTerminalRows([card('vcp',['TEST']),card('high52Breakout',['OTHER'])],{symbols:['OTHER','TEST']});
 const selection=combinedResearchSelection(rows,0);
 assert.equal(selection.entries[0].source.id,'high52Breakout');assert.equal(selection.rows[0].id,'high52Breakout:OTHER');
 assert.equal(selection.entries[1].source.id,'vcp');assert.equal(selection.rows[1].source_id,'vcp');
 assert.equal(selection.entries[0].matches[0].row.symbol,'OTHER');
});
test('multiple Inside Bar setups for one stock retain their own mother/child evidence',()=>{
 const inside=card('ibrScanner',['TEST','TEST']);inside.rows[0]={...inside.rows[0],id:'mother-one',watchlist:{mother_high:102}};inside.rows[1]={...inside.rows[1],id:'mother-two',watchlist:{mother_high:106}};
 const rows=combinedTerminalRows([inside],{symbols:['TEST']}),selection=combinedResearchSelection(rows,0);
 assert.equal(rows.length,1);assert.equal(selection.entries[0].matches.length,2);
 assert.deepEqual(selection.entries[0].matches.map(match=>match.row.watchlist.mother_high),[102,106]);
});
test('combined counts use complete prepared membership, not the visible page',()=>{
 const cards=[card('vcp',['TEST'],undefined,{total:30,members:['TEST','NOT_ON_PAGE']}),card('flagPole',[],undefined,{status:'partial',total:4}),card('emaScanner',[],undefined,{status:'unavailable'})];
 assert.deepEqual(terminalBoardSummary({cards,matches:{total:31}}),{stocks:31,setups:34,scanners:3,incomplete:2,available:2,latest:'2026-12-09T18:00:00+05:30'});
 assert.equal(terminalBoardSummary({cards}).stocks,2);
});
test('setup state labels use recorded pattern evidence and retain near versus confirmed states',()=>{
 const match=(id,watchlist)=>({source:{id,name:id},row:{watchlist}});
 assert.deepEqual(terminalMatchState(match('athBreakout',{'High status':'Near ATH'})),{label:'Near ATH',tone:'violet'});
 assert.equal(terminalMatchState(match('high52Breakout',{'High status':'Breakout'})).label,'52W breakout');
 assert.equal(terminalMatchState(match('flagPole',{'Flag status':'Forming flag'})).label,'Forming flag');
 assert.equal(terminalMatchState(match('emaScanner',{'EMA matches':'Below EMA 10 near'})).tone,'sky');
 assert.equal(terminalMatchState(match('emaScanner',{'EMA matches':'EMA 20 bounce'})).tone,'green');
 assert.equal(terminalMatchState(match('vcp',{})).label,'VCP candidate');
});
test('combined page, index, stock and RS filters are part of request identity',()=>{
 const path=terminalBoardPath({combined:true,matchOffset:20,matchLimit:50,market:'cash',rsAbove:85,universe:'nifty100'}),q=new URL(path,'http://test').searchParams;
 assert.equal(q.get('combined'),'true');assert.equal(q.get('match_offset'),'20');assert.equal(q.get('match_limit'),'50');
 assert.equal(q.get('market'),'cash');assert.equal(q.get('rs_above'),'85');assert.equal(q.get('universe'),'nifty100');
 assert.equal(new URL(terminalBoardPath(),'http://test').searchParams.has('combined'),false);
});
test('cash candle datasets are shared across pattern tabs while contract identities stay separate',()=>{
 const cache=createTerminalCache(),base={symbol:'TEST',instrument:'cash',exactKey:'NSE_EQ|ISIN',tf:'1D',years:1};
 const flag=terminalCandleCacheKey({...base,identity:'flagPole:TEST'}),ath=terminalCandleCacheKey({...base,identity:'athBreakout:TEST'});
 assert.equal(flag,ath);cache.set(flag,{candles:[{time:'2026-12-09',close:100}]});cache.set(ath,{candles:[{time:'2026-12-09',close:101}]});assert.equal(cache.size,1);
 assert.notEqual(terminalCandleCacheKey({...base,years:3}),flag);
 assert.notEqual(terminalCandleCacheKey({...base,exactKey:'NSE_EQ|CORRECTED'}),flag);
 assert.notEqual(terminalCandleCacheKey({...base,instrument:'futures',identity:'TEST:DEC'}),terminalCandleCacheKey({...base,instrument:'futures',identity:'TEST:JAN'}));
});

test('weekly Tier and Score survive a newer pattern and never fall back to another model',()=>{
 const momentum=card('momentumLeaders',['TEST']);momentum.rows[0]={...momentum.rows[0],tier:'Noise',score:0,score_as_of:'2026-12-11',score_source:'cash'};
 const newer=card('vcp',['TEST','OTHER'],'2026-12-12');newer.rows[0].score=999;
 const rows=combinedTerminalRows([momentum,newer],{symbols:['TEST','OTHER']});
 assert.equal(rows[0].primary.source.id,'vcp');assert.equal(rows[0].tier,'Noise');assert.equal(rows[0].score,0);assert.equal(rows[0].score_as_of,'2026-12-11');
 assert.equal(rows[1].tier,null);assert.equal(rows[1].score,null);
});

test('Momentum Leaders tier requests preserve stock/RS filters and pagination without a membership cap',()=>{
 const params=new URL(terminalBoardPath({focused:'momentumLeaders',momentumTier:'trend',market:'cash',rsAbove:85,offsets:{momentumLeaders:100},pageSizes:{momentumLeaders:50}}),'http://test').searchParams;
 assert.equal(params.get('momentum_tier'),'trend');assert.equal(params.get('rs_above'),'85');assert.equal(params.get('market'),'cash');
 assert.deepEqual(JSON.parse(params.get('offsets')),{momentumLeaders:100});assert.deepEqual(JSON.parse(params.get('sizes')),{momentumLeaders:50});
 assert.equal(new URL(terminalBoardPath(),'http://test').searchParams.has('momentum_tier'),false);
});
