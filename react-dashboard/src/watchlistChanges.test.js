import test from 'node:test';import assert from 'node:assert/strict';
import {watchlistChanges,withWatchlistChanges} from './watchlistChanges.js';
const store=()=>{const data=new Map();return {getItem:k=>data.get(k)||null,setItem:(k,v)=>data.set(k,v),removeItem:k=>data.delete(k),data};};
const card=(members,at='2026-12-01T10:00:00+05:30',extra={})=>({source:{id:'vcp'},status:'ok',source_at:at,members,rows:[{symbol:members[0]}],...extra});
test('watchlist changes use complete membership, survive paging and isolate filters/accounts',()=>{
 const s=store();assert.equal(watchlistChanges(s,'a',['nifty500'],card(['A','B','C'])),null);
 const next=card(['B','C','D'],'2026-12-02T10:00:00+05:30'),changed=watchlistChanges(s,'a',['nifty500'],next);
 assert.deepEqual(changed.new_symbols,['D']);assert.deepEqual(changed.dropped_symbols,['A']);
 assert.deepEqual(watchlistChanges(s,'a',['nifty500'],{...next,rows:[{symbol:'C'}]}),changed);
 assert.equal(watchlistChanges(s,'a',['nifty50'],next),null);assert.equal(watchlistChanges(s,'b',['nifty500'],next),null);
});
test('incomplete sources and late responses cannot create dropped stocks',()=>{
 const s=store();watchlistChanges(s,'a',[],card(['A','B']));
 assert.equal(watchlistChanges(s,'a',[],card([],'2026-12-02T10:00:00+05:30',{status:'partial'})),null);
 assert.deepEqual(watchlistChanges(s,'a',[],card(['B'],'2026-12-02T10:00:00+05:30')).dropped_symbols,['A']);
 assert.equal(watchlistChanges(s,'a',[],card(['A'],'2026-11-30T10:00:00+05:30')),null);
 assert.equal(watchlistChanges(s,'a',[],{...card([]),members:undefined}),null);
});
test('same-session revisions retain the comparison and stored contexts stay bounded',()=>{
 const s=store();watchlistChanges(s,'a',[],card(['A']));
 watchlistChanges(s,'a',[],card(['B'],'2026-12-02T10:00:00+05:30'));
 const changed=watchlistChanges(s,'a',[],card(['B','C'],'2026-12-02T11:00:00+05:30'));
 assert.deepEqual(changed.new_symbols,['B','C']);assert.deepEqual(changed.dropped_symbols,['A']);
 for(let i=0;i<40;i++)watchlistChanges(s,'a',[i],card(['A']));
 assert.equal(s.data.size,33);
});
test('watchlist sessions use exchange dates across the UTC midnight boundary',()=>{
 const s=store();watchlistChanges(s,'a',[],card(['A'],'2026-12-01T18:00:00Z'));
 watchlistChanges(s,'a',[],card(['B'],'2026-12-01T19:30:00Z'));
 const result=watchlistChanges(s,'a',[],card(['B','C'],'2026-12-02T04:30:00Z'));
 assert.deepEqual(result.new_symbols,['B','C']);assert.deepEqual(result.dropped_symbols,['A']);
});

test('Momentum tier filters and the new inclusion policy keep separate full-list baselines',()=>{
 const previous=globalThis.localStorage,s=store();globalThis.localStorage=s;
 try{
  const api={analysisScope:'tier-test'},make=(members,day,tier='all',rule='weekly-tiers-or-rs85-v1')=>({cards:[card(members,`2026-12-${day}T18:00:00+05:30`,{source:{id:'momentumLeaders'},filters:{tier,rules_version:rule}})]});
  withWatchlistChanges(api,make(['A','B'],'10'),[]);
  const all=withWatchlistChanges(api,make(['A'],'11'),[]).cards[0];assert.deepEqual(all.changes.dropped_symbols,['B']);
  assert.equal(withWatchlistChanges(api,make(['A'],'11','trend'),[]).cards[0].changes,null);
  assert.equal(withWatchlistChanges(api,make(['A'],'11','all','changed-policy'),[]).cards[0].changes,null);
  assert.deepEqual(withWatchlistChanges(api,make(['A'],'11'),[]).cards[0].changes.dropped_symbols,['B']);
 }finally{globalThis.localStorage=previous;}
});
