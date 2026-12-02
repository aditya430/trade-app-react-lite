import {CATALOG_PATHS} from './strategyCatalog.js';
// Keep initial position requests independent of historical replays and admin data.
export const API_PATHS = CATALOG_PATHS;

export function scannerRequests({workspace, active, allowedIds, adminView}) {
  if (workspace === 'telegram') return [];
  allowedIds = allowedIds.filter(id => API_PATHS[id]);
  if (workspace === 'home') return allowedIds.length ? ['dashboard/summary'] : [];
  if (workspace === 'admin') {
    if(adminView==='health')return allowedIds.length?['dashboard/summary']:[];
    return ['analytics', 'assistant'].includes(adminView) ? allowedIds.map(id => `scanners/${API_PATHS[id]}`) : [];
  }
  return allowedIds.includes(active) ? [`scanners/${API_PATHS[active]}`] : [];
}

export function backtestRequest({workspace, active, allowedIds, mode}) {
  return ['cash', 'futures', 'index', 'options'].includes(workspace) && !['tightBaseBreakout','leaderPullback21','panchak','priceActionOptions','niftySupertrend','ema921Refinement','stockOptionIntradayV2','positionalOptionBuying','weeklyMomentum12m','dailyTrendFutures','mtfScanner','srRejection','weeklyOptionBuying','weeklyOptionSelling', 'divergenceScanner', 'monthlyOptionSelling', 'monthlyOptionBuying', 'niftyEmaOtm','stockOptionIntraBuy','gapFiboOptions'].includes(active) && allowedIds.includes(active)
    ? `backtests/${API_PATHS[active]}?mode=${mode}` : null;
}

export function createRequestLoader(fetchData, onData, onError, {ttl=15000,now=Date.now,concurrency=4}={}) {
  const pending = new Map(), cache = new Map(), queue=[];
  let running=0,epoch=0;
  const drain=()=>{
    while(running<concurrency && queue.length){const job=queue.shift();running++;
      Promise.resolve().then(()=>fetchData(job.key)).then(data=>{
        if(job.epoch!==epoch)return null;
        onData(job.key,data);cache.set(job.key,{data,at:now()});return data;
      }).catch(error=>{if(job.epoch===epoch)onError?.(job.key,error);return null;}).then(result=>{if(pending.get(job.key)?.promise===job.promise)pending.delete(job.key);running--;job.resolve(result);drain();});
    }
  };
  const load=(key,{force=false,priority=0}={}) => {
    const saved=cache.get(key);
    if(!force && saved && now()-saved.at<ttl)return Promise.resolve(saved.data);
    if (pending.get(key)?.epoch===epoch) { const queued=queue.find(job=>job.key===key&&job.epoch===epoch);if(queued && priority>queued.priority){queued.priority=priority;queue.sort((a,b)=>b.priority-a.priority);}return pending.get(key).promise; }
    let resolve;const request=new Promise(done=>{resolve=done;});
    pending.set(key, {promise:request,epoch});
    queue.push({key,resolve,priority,epoch,promise:request});queue.sort((a,b)=>b.priority-a.priority);drain();
    return request;
  };
  load.peek=key=>cache.get(key)?.data || null;
  load.prime=entries=>{for(const [key,data] of Object.entries(entries))if(!cache.has(key))cache.set(key,{data,at:-Infinity});};
  load.invalidate=()=>{epoch++;cache.clear();for(const job of queue.splice(0)){if(pending.get(job.key)?.promise===job.promise)pending.delete(job.key);job.resolve(null);}};
  return load;
}

export const defaultPositionTab=id=>id==='divergenceScanner'?'Watchlist':'Open positions';
const STRATEGY_CACHE_PREFIX='strategySnapshot:v1:';
export function loadStrategySnapshots(storage,userId,keys,now=Date.now()){
  if(!storage || !userId)return {};
  const result={};
  for(const key of keys)try{
    const saved=JSON.parse(storage.getItem(`${STRATEGY_CACHE_PREFIX}${userId}:${key}`)||'null');
    if(saved?.data && typeof saved.data==='object' && !Array.isArray(saved.data) && now-Date.parse(saved.saved_at)<86400000 && Date.parse(saved.saved_at)<=now)result[key]={...saved.data,client_saved_at:saved.saved_at};
  }catch{/* An unavailable or malformed browser cache never blocks the API. */}
  return result;
}
export function saveStrategySnapshot(storage,userId,key,data,now=new Date()){
  if(!storage || !userId || !/^scanners\/[^/?]+$/.test(key) || !data || data.client_saved_at || data.status==='preparing' || data.preparation_pending)return;
  try{
    const value=JSON.stringify({saved_at:now.toISOString(),data});
    // Large chart/audit payloads stay in memory. Never truncate a trade ledger.
    if(value.length<=900000)storage.setItem(`${STRATEGY_CACHE_PREFIX}${userId}:${key}`,value);
  }catch{/* Full/private browser storage is optional. */}
}

// Home keeps a small last-known copy of open positions so it renders at once
// on the next visit; only holdings are stored, never watchlists or audits.
const HOME_SNAPSHOT_VERSION = 1;
const homeSnapshotKey = userId => `homeSnapshot:v${HOME_SNAPSHOT_VERSION}:${userId}`;

export function loadHomeSnapshot(storage, userId) {
  if (!userId) return null;
  try {
    const parsed = JSON.parse(storage.getItem(homeSnapshotKey(userId)) || 'null');
    return parsed && typeof parsed.data === 'object' ? parsed : null;
  } catch { return null; }
}

export function saveHomeSnapshot(storage, userId, responses, keys, now = new Date()) {
  if (!userId) return null;
  const data = {};
  for (const key of keys) {
    const response = responses?.[key];
    if (!response) continue;
    const rows = Array.isArray(response.holdings) ? response.holdings : Array.isArray(response.open_positions) ? response.open_positions : [];
    data[key] = {holdings: rows};
  }
  if (!Object.keys(data).length) return null;
  const snapshot = {saved_at: now.toISOString(), data};
  try { storage.setItem(homeSnapshotKey(userId), JSON.stringify(snapshot)); } catch { return null; }
  return snapshot;
}

// Replace each saved strategy as soon as it answers. One slow endpoint must
// not hide fresh positions from every other strategy.
export function homeDisplayResponses({responses, errors = {}, keys, cached}) {
  const settled = keys.every(key => (responses?.[key] && !responses[key].client_saved_at) || errors[key]);
  if (!cached) return {data: responses, fromCache: false, settled};
  const data = {...responses};
  for (const key of keys) if (!data[key] && cached.data[key]) data[key] = {...cached.data[key], client_saved_at: cached.saved_at};
  return {data, fromCache: !settled, settled};
}


// Strategy cards and the open page must show one mark. A full strategy
// response wins for the open strategy, and otherwise whenever it arrived
// no earlier than the lightweight summary.
export function freshestStrategyResponses(responses={},summaries={},activeKey=null){
  const data={...responses};
  for(const [key,summary] of Object.entries(summaries)){
    const full=responses[key];
    const usable=full&&!full.client_saved_at&&readableStrategySnapshot(full);
    if(usable&&(key===activeKey||!(Date.parse(summary?.client_received_at)>Date.parse(full.client_received_at))))continue;
    data[key]=summary;
  }
  return data;
}

export const readableStrategySnapshot=data=>!!data&&typeof data==='object'&&['holdings','open_positions','watchlist','closed_trades','rows'].some(key=>Array.isArray(data[key]));
export function displayedStrategyResponse(previous,data,receivedAt=new Date().toISOString()){
  if(data?.status==='preparing'&&readableStrategySnapshot(previous))return {...previous,preparation_pending:true};
  return {...data,client_received_at:receivedAt};
}
export const strategyLoadError=data=>data?.last_error||data?.health?.error||data?.message||data?.reason||'Strategy data could not be loaded';
