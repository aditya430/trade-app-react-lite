import test from 'node:test';
import assert from 'node:assert/strict';
import {API_PATHS, scannerRequests, backtestRequest, createRequestLoader} from './dashboardLoading.js';

const allowedIds = Object.keys(API_PATHS);
test('Dashboard uses one permission-scoped stored summary without strategy snapshots', () => {
  const plan=scannerRequests({workspace:'home',active:'momentum15',allowedIds});
  assert.deepEqual(plan,['dashboard/summary']);
  assert.deepEqual(scannerRequests({workspace:'home',allowedIds:[]}),[]);
  assert.equal(backtestRequest({workspace:'home',active:'momentum15',mode:'compounded',allowedIds}),null);
});
test('Admin health loads attention from one stored summary, without full scans or backtests',()=>{
  const context={workspace:'admin',adminView:'health',allowedIds,active:'momentum15',mode:'compounded'};
  assert.deepEqual(scannerRequests(context),['dashboard/summary']);
  assert.equal(backtestRequest(context),null);
  assert.deepEqual(scannerRequests({...context,allowedIds:[]}),[]);
  assert.deepEqual(scannerRequests({...context,adminView:'archive'}),[]);
});
test('Only the selected permitted scanner and mode request a backtest', () => {
  const context = {workspace: 'cash', active: 'momentum15', mode: 'fixed', allowedIds: ['momentum15']};
  assert.deepEqual(scannerRequests(context), ['scanners/growth-momentum-15']);
  assert.equal(backtestRequest(context), 'backtests/growth-momentum-15?mode=fixed');
  assert.equal(backtestRequest({...context, active: 'cash'}), null);
  assert.deepEqual(scannerRequests({...context, workspace: 'admin', adminView: 'access'}), []);
});
test('Concurrent callers share one request and failures remain retryable', async () => {
  let resolve, attempts = 0;
  const seen = [], errors = [];
  const load = createRequestLoader(() => { attempts++; return new Promise(r => { resolve = r; }); }, (key, data) => seen.push([key, data]), (...error) => errors.push(error));
  const one = load('scanners/cash'), two = load('scanners/cash');
  assert.equal(one, two);
  await Promise.resolve();
  assert.equal(attempts, 1);
  resolve({holdings: []});
  await one;
  assert.equal(seen.length, 1);
  assert.equal(errors.length, 0);
  let fail = true;
  const retry = createRequestLoader(async () => { if (fail) throw new Error('offline'); return 'ok'; }, () => {}, (...error) => errors.push(error));
  assert.equal(await retry('scanner'), null);
  fail = false;
  assert.equal(await retry('scanner'), 'ok');
  assert.equal(errors.length, 1);
});

test('Monthly option paper books have independent routes and no invented backtest', () => {
  for (const active of ['monthlyOptionBuying']) {
    const context = {workspace:'options', active, allowedIds, mode:'fixed'};
    assert.deepEqual(scannerRequests(context), [`scanners/${API_PATHS[active]}`]);
    assert.equal(backtestRequest(context), null);
  }
});

test('analysis tools do not request nonexistent scanner or Home position endpoints', () => {
  const allowedIds = ['momentum15', 'divergenceScanner', 'relativeStrength', 'gannResearch'];
  assert.deepEqual(scannerRequests({workspace:'home', allowedIds}), ['dashboard/summary']);
  assert.deepEqual(scannerRequests({workspace:'otherAnalysis', active:'relativeStrength', allowedIds}), []);
  assert.deepEqual(scannerRequests({workspace:'otherAnalysis', active:'gannResearch', allowedIds}), []);
  assert.deepEqual(scannerRequests({workspace:'otherAnalysis', active:'divergenceScanner', allowedIds}), ['scanners/divergence']);
});

test('Home shows fresh positions immediately without waiting for the slowest strategy', async () => {
  const {saveHomeSnapshot, loadHomeSnapshot, homeDisplayResponses} = await import('./dashboardLoading.js');
  const store = new Map();
  const storage = {getItem: k => store.get(k) ?? null, setItem: (k, v) => store.set(k, v)};
  const keys = ['scanners/cash', 'scanners/vcp'];
  saveHomeSnapshot(storage, 7, {'scanners/cash': {holdings: [{symbol: 'OLD'}], watchlist: [{symbol: 'W'}]}}, keys);
  const cached = loadHomeSnapshot(storage, 7);
  assert.deepEqual(cached.data, {'scanners/cash': {holdings: [{symbol: 'OLD'}]}});
  assert.equal(loadHomeSnapshot(storage, 8), null);
  const partial = homeDisplayResponses({responses: {'scanners/cash': {holdings: [{symbol: 'NEW'}]}}, keys, cached});
  assert.equal(partial.fromCache, true);
  assert.equal(partial.data['scanners/cash'].holdings[0].symbol, 'NEW');
  const done = homeDisplayResponses({responses: {'scanners/vcp': {holdings: []}}, errors: {'scanners/cash': 'x'}, keys, cached});
  assert.equal(done.fromCache, false);
  assert.equal(done.data['scanners/cash'].holdings[0].symbol, 'OLD');
  assert.equal(done.data['scanners/cash'].client_saved_at, cached.saved_at);
  const fresh = homeDisplayResponses({responses: {}, keys, cached: null});
  assert.equal(fresh.fromCache, false);
});

test('fresh navigation hits reuse a response, while forced and expired loads fetch again',async()=>{
  let now=100,calls=0;
  const load=createRequestLoader(async()=>({version:++calls}),()=>{},null,{now:()=>now,ttl:15000});
  assert.equal((await load('scanners/cash')).version,1);
  assert.equal((await load('scanners/cash')).version,1);
  assert.equal((await load('scanners/cash',{force:true})).version,2);
  now+=15001;assert.equal((await load('scanners/cash')).version,3);
});

test('visible strategy requests move ahead of queued background work without duplicate fetches',async()=>{
  const resolvers=new Map(),started=[];
  const load=createRequestLoader(key=>{started.push(key);return new Promise(resolve=>resolvers.set(key,resolve));},()=>{},null,{concurrency:1});
  const first=load('first'),background=load('background'),visible=load('visible');
  assert.equal(load('visible',{priority:10}),visible);
  await Promise.resolve();assert.deepEqual(started,['first']);
  resolvers.get('first')({});await first;await Promise.resolve();assert.deepEqual(started,['first','visible']);
  resolvers.get('visible')({});await visible;await Promise.resolve();resolvers.get('background')({});await background;
});

test('a settings or trade mutation invalidates cached and in-flight data',async()=>{
  const seen=[],resolvers=[];
  const load=createRequestLoader(()=>new Promise(resolve=>resolvers.push(resolve)),(key,data)=>seen.push(data),null,{concurrency:2});
  const before=load('scanners/cash');await Promise.resolve();load.invalidate();
  const after=load('scanners/cash');await Promise.resolve();
  resolvers[0]({version:'old'});assert.equal(await before,null);
  resolvers[1]({version:'new'});await after;
  assert.deepEqual(seen,[{version:'new'}]);assert.equal(load.peek('scanners/cash').version,'new');
});

test('saved strategy snapshots are account-scoped, permission-filtered, labelled and time-limited',async()=>{
  const {saveStrategySnapshot,loadStrategySnapshots}=await import('./dashboardLoading.js');
  const store=new Map(),storage={getItem:key=>store.get(key)||null,setItem:(key,value)=>store.set(key,value)};
  const now=new Date('2026-11-13T09:30:00+05:30');
  saveStrategySnapshot(storage,7,'scanners/cash',{holdings:[{symbol:'ABC'}],watchlist:[{symbol:'XYZ'}]},now);
  const saved=loadStrategySnapshots(storage,7,['scanners/cash'],now.getTime()+1000);
  assert.equal(saved['scanners/cash'].client_saved_at,now.toISOString());
  assert.equal(saved['scanners/cash'].watchlist[0].symbol,'XYZ');
  assert.deepEqual(loadStrategySnapshots(storage,8,['scanners/cash'],now.getTime()),{});
  assert.deepEqual(loadStrategySnapshots(storage,7,['scanners/vcp'],now.getTime()),{});
  assert.deepEqual(loadStrategySnapshots(storage,7,['scanners/cash'],now.getTime()+86400001),{});
  let count=0;const load=createRequestLoader(async()=>({holdings:[],version:++count}),()=>{});load.prime(saved);
  assert.equal((await load('scanners/cash')).version,1); // Saved data never suppresses a fresh API read.
});

test('trading strategies default to open positions and divergence remains watchlist-only',async()=>{
  const {defaultPositionTab}=await import('./dashboardLoading.js');
  for(const id of allowedIds.filter(id=>id!=='divergenceScanner'))assert.equal(defaultPositionTab(id),'Open positions');
  assert.equal(defaultPositionTab('divergenceScanner'),'Watchlist');
});

test('Retired Inside Bar Pro never requests a ledger or backtest',()=>{
 assert.equal(backtestRequest({workspace:'futures',active:'insideBarPro',allowedIds,mode:'compounded'}),null);
 assert.deepEqual(scannerRequests({workspace:'futures',active:'insideBarPro',allowedIds:[...allowedIds,'insideBarPro']}),[]);
});

test('Index Details never requests a position ledger or historical backtest',()=>{
  const args={workspace:'otherAnalysis',active:'indexAnalysis',allowedIds:['indexAnalysis'],mode:'compounded'};
  assert.deepEqual(scannerRequests(args),[]);
  assert.equal(backtestRequest(args),null);
});


test('saved option ledgers remain readable when market-data refresh is unavailable', async()=>{
 const {readableStrategySnapshot,strategyLoadError}=await import('./dashboardLoading.js');
 const data={status:'unavailable',open_positions:[{symbol:'NIFTY',entry_price:180}],last_error:'Provider cooldown: retry in 60s'};
 assert.equal(readableStrategySnapshot(data),true);assert.equal(strategyLoadError(data),data.last_error);
 assert.equal(readableStrategySnapshot({status:'unavailable',reason:'Database unavailable'}),false);
 assert.equal(scannerRequests({workspace:'otherAnalysis',active:'divergenceScanner',allowedIds:['divergenceScanner']})[0],'scanners/divergence');
});


test('Telegram workspace never downloads unrelated strategy snapshots',()=>{
  assert.deepEqual(scannerRequests({workspace:'telegram',active:'momentum15',allowedIds:['telegramTrading','momentum15']}),[]);
});

test('strategy cards use the freshest open-position marks', async () => {
  const {freshestStrategyResponses} = await import('./dashboardLoading.js');
  const full = t => ({open_positions:[{pnl_inr:t}],client_received_at:`2026-11-26T10:00:0${t}Z`});
  const sum = t => ({open_positions:[{pnl_inr:-t}],client_received_at:`2026-11-26T10:00:0${t}Z`});
  assert.equal(freshestStrategyResponses({a:full(5)},{a:sum(3)}).a.open_positions[0].pnl_inr,5);
  assert.equal(freshestStrategyResponses({a:full(3)},{a:sum(5)}).a.open_positions[0].pnl_inr,-5);
  assert.equal(freshestStrategyResponses({a:full(3)},{a:sum(5)},'a').a.open_positions[0].pnl_inr,3);
  assert.equal(freshestStrategyResponses({},{a:sum(5)}).a.open_positions[0].pnl_inr,-5);
});
