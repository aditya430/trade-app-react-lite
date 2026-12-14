import ResearchTradeAlerts from './ResearchTradeAlerts.jsx';
import './researchHeading.css';
import React,{useCallback,useEffect,useMemo,useRef,useState,lazy,Suspense} from 'react';
import {createRoot} from 'react-dom/client';
import './styles.css';
import './appearance.css';
import './deskImprovements.css';
import './lite.css';
import {ThemeControl} from './ThemeControl.jsx';
import {AppTypography} from './AppTypography.jsx';
import {ChartStudyPreferencesProvider} from './ChartStudyPreferences.jsx';
import {TablePreferencesContext} from './SmartTable.jsx';
import {DisplayNamesContext,createNaming} from './displayNames.jsx';
import {WorkspaceViewProvider,WorkspaceViewControl,useWorkspacePreferences} from './WorkspaceViews.jsx';
import {workspaceView} from './workspaceViews.js';
import {STRATEGIES} from './strategyCatalog.js';
import {startVisiblePolling} from './visiblePolling.js';
import {marketProbeNeeded} from './liteMarketClock.js';
import OperationsBoundary from './OperationsBoundary.jsx';
import {invalidateAnalysis} from './analysisSnapshots.js';
import {invalidateStrategyViews} from './strategyViewSnapshots.js';
import {clearTradingCaches,syncAccessScope} from './terminalAccess.js';
const Terminal=lazy(()=>import('./ScreenerTerminal.jsx'));
const Index=lazy(()=>import('./IndexDetails.jsx'));
const RS=lazy(()=>import('./RelativeStrength.jsx'));
const Research=lazy(()=>import('./LiteResearch.jsx'));
const Admin=lazy(()=>import('./LiteAdmin.jsx'));
const TOKEN='trade-app-lite:token';
const SCREENERS=['indexAnalysis','researchTerminal','relativeStrength','divergenceScanner'];
const LABELS={indexAnalysis:'Index',researchTerminal:'Terminal',relativeStrength:'Relative Strength',divergenceScanner:'Divergence'};

function Login({setup,onLogin}){
 const [error,setError]=useState(''),[busy,setBusy]=useState(false);
 async function submit(e){e.preventDefault();setBusy(true);setError('');const fields=new FormData(e.currentTarget);try{
  const r=await fetch('/api/auth/'+(setup?'setup':'login'),{method:'POST',headers:{'Content-Type':'application/json'},body:JSON.stringify(Object.fromEntries(fields))});
  const value=await r.json();if(!r.ok||!value.token)throw Error(value.detail||value.message||'Login failed');onLogin(value.token);
 }catch(e){setError(e.message);}finally{setBusy(false);}}
 return <div className="loginPage"><div className="loginAppearance"><ThemeControl/></div><form className="loginCard panel" onSubmit={submit}><p className="eyebrow">Private trading workspace</p><h1>Trade App <span className="liteBadge">Lite</span></h1><p className="muted">{setup?'Create the first administrator for this fresh deployment.':'Sign in to your screening and research workspace.'}</p><label>Username<input name="username" required autoComplete="username" minLength={3}/></label><label>Password<input name="password" type="password" required minLength={8} autoComplete={setup?'new-password':'current-password'}/></label>{error&&<p role="alert" className="priceNote warn">{error}</p>}<button className="primary" disabled={busy}>{busy?'Connecting…':setup?'Create administrator':'Sign in'}</button></form></div>;
}

function Workspace({token,logout}){
 const [user,setUser]=useState(null),[error,setError]=useState(''),[section,setSection]=useState('screeners'),[active,setActive]=useState('researchTerminal'),[market,setMarket]=useState(false),[names,setNames]=useState(createNaming),[accessVersion,setAccessVersion]=useState(0);
 const flights=useRef(new Map()),accessScope=useRef(null),marketProbe=useRef(null);
 const apiFetch=useCallback((path,options={})=>{
  const method=options.method||'GET',key=method+path;
  if(method==='GET'&&!options.signal&&flights.current.has(key))return flights.current.get(key);
  const task=fetch('/api'+path,{...options,headers:{'Content-Type':'application/json',Authorization:'Bearer '+token,...options.headers}}).then(async r=>{
   const scope=r.headers.get('X-App-Access');if(scope){syncAccessScope(localStorage,scope);const changed=accessScope.current&&accessScope.current!==scope;if(changed)invalidateStrategyViews(apiFetch);accessScope.current=scope;apiFetch.analysisScope='lite:'+scope;if(changed){invalidateAnalysis(apiFetch,{persisted:false});window.dispatchEvent(new Event('lite-access-changed'));}}
   if(r.status===401){logout();throw Error('Session expired. Sign in again.');}
   const result=await r.json();if(!r.ok)throw Error(typeof result.detail==='string'?result.detail:result.message||`Request failed (${r.status})`);
   if(method!=='GET'&&options.invalidateSnapshots!==false&&result?.status!=='error')invalidateStrategyViews(apiFetch);
   return result;
  }).finally(()=>{if(flights.current.get(key)===task)flights.current.delete(key);});
  if(method==='GET'&&!options.signal)flights.current.set(key,task);return task;
 },[token,logout]);
 useEffect(()=>()=>invalidateStrategyViews(apiFetch),[apiFetch]);
 useEffect(()=>{let alive=true;apiFetch('/auth/me').then(data=>{if(alive){const u=data.user||data;setUser(u);const saved=JSON.parse(localStorage.getItem('trade-app-lite:workspace:'+u.id)||'null');if(u.is_admin&&saved){setSection(saved.section);setActive(saved.active);}}}).catch(e=>setError(e.message));apiFetch('/display-names').then(data=>{if(alive)setNames(createNaming(data));}).catch(()=>{});return()=>{alive=false;};},[apiFetch]);
 useEffect(()=>{const refresh=()=>{setAccessVersion(value=>value+1);apiFetch('/auth/me').then(d=>setUser(d.user||d)).catch(e=>setError(e.message));};window.addEventListener('lite-access-changed',refresh);return()=>window.removeEventListener('lite-access-changed',refresh);},[apiFetch]);
 useEffect(()=>{const wake=()=>{marketProbe.current=null;};document.addEventListener('visibilitychange',wake);const stop=startVisiblePolling(async()=>{if(!marketProbeNeeded(marketProbe.current))return;try{const data=await apiFetch('/market-status');marketProbe.current={at:Date.now(),open:!!data.is_market_hours};setMarket(!!data.is_market_hours);}catch{}},{intervalMs:60000});return()=>{stop();document.removeEventListener('visibilitychange',wake);};},[apiFetch]);
 const preferences=useWorkspacePreferences(user?.id||'guest',localStorage,apiFetch);
 const permitted=useCallback(id=>SCREENERS.includes(id)||user?.is_admin||user?.scanner_permissions?.includes(id),[user]);
 const canResearch=!!(user?.is_admin||user?.scanner_permissions?.includes('researchAccess'));
 const research=STRATEGIES.filter(s=>s.positions&&permitted(s.id));
 useEffect(()=>{if(!user)return;if(section==='research'&&(!canResearch||!permitted(active))||section==='admin'&&!user.is_admin||!STRATEGIES.some(s=>s.id===active)&&section!=='admin'){setSection('screeners');setActive('researchTerminal');}},[user,section,active,canResearch,permitted]);
 function navigate(s,id){setSection(s);setActive(id);if(user?.is_admin)localStorage.setItem('trade-app-lite:workspace:'+user.id,JSON.stringify({section:s,active:id}));}
 const isLive=useCallback(()=>market,[market]);
 if(error)return <p className="emptyState" role="alert">{error}<button onClick={logout}>Sign in</button></p>;
 if(!user)return <p className="emptyState">Loading your workspace…</p>;
 const ws=STRATEGIES.find(s=>s.id===active)?.workspace||'cash';
 const title=LABELS[active]||STRATEGIES.find(s=>s.id===active)?.name;
 return <TablePreferencesContext.Provider value={'lite:'+user.id}><DisplayNamesContext.Provider value={names}><ChartStudyPreferencesProvider userId={user.id} apiFetch={apiFetch}><AppTypography apiFetch={apiFetch} account={user.id}/><div className="appShell liteApp" data-workspace={section==='screeners'?'otherAnalysis':section==='admin'?'admin':ws} data-workspace-view={section==='research'?workspaceView(preferences.views,ws):'classic'}><header className="liteHeader panel"><div className="liteBrand"><strong>Trade App</strong><span className="liteBadge">Lite</span><span className="muted">{market?'Market open':'Market closed'}</span></div><nav className="stateTabs" aria-label="Main sections"><button className={section==='screeners'?'selected':''} onClick={()=>navigate('screeners','researchTerminal')}>Screeners</button>{canResearch&&<button className={section==='research'?'selected':''} onClick={()=>navigate('research',research[0]?.id||'cash')}>Research</button>}{user.is_admin&&<button className={section==='admin'?'selected':''} onClick={()=>navigate('admin','users')}>Admin</button>}</nav><div className="liteHeaderActions"><ThemeControl/><ResearchTradeAlerts key={`new-trades:${user.id}:${user.is_admin}:${JSON.stringify(user.scanner_permissions||[])}`} userKey={`lite:${user.id}:${user.is_admin}:${JSON.stringify(user.scanner_permissions||[])}`} apiFetch={apiFetch} onOpenStrategy={id=>navigate('research',id)} enabled={canResearch} isLive={isLive}/><button onClick={logout}>Sign out</button></div></header>
 <nav className="liteSubnav panel" aria-label="Workspace">{section==='screeners'?SCREENERS.map(id=><button key={id} className={active===id?'selected':''} onClick={()=>navigate(section,id)}>{LABELS[id]}</button>):section==='admin'?['users','demo','upstox','marketData','telegram'].map(id=><button key={id} className={active===id?'selected':''} onClick={()=>navigate(section,id)}>{id==='users'?'Users':id==='demo'?'Demo accounts':id==='marketData'?'Market data':id==='telegram'?'Telegram':'Upstox accounts'}</button>):['cash','futures','options'].map(group=><div className="liteStrategyGroup" key={group}><span className="eyebrow">{group}</span>{research.filter(s=>s.workspace===group).map(s=><button key={s.id} className={active===s.id?'selected':''} onClick={()=>navigate(section,s.id)}>{s.name}</button>)}</div>)}</nav>
 <main>{section!=='screeners'&&<div className={`panelHead liteViewHeading ${section==='research'?'researchScannerHeading':''}`} aria-label={section==='research'?'Research scanner':undefined}><h2>{section==='admin'?'Administration':title}</h2>{section==='research'&&<WorkspaceViewControl workspace={ws} preferences={preferences}/>}</div>}<WorkspaceViewProvider value={workspaceView(preferences.views,ws)}><OperationsBoundary key={section+active+accessVersion}><Suspense fallback={<p className="emptyState">Loading {title||'workspace'}…</p>}>{section==='admin'?<Admin apiFetch={apiFetch} tab={active} isLive={isLive}/>:active==='researchTerminal'?<Terminal apiFetch={apiFetch} isLive={isLive}/>:active==='indexAnalysis'?<Index apiFetch={apiFetch} isLive={isLive}/>:active==='relativeStrength'?<RS apiFetch={apiFetch} isLive={isLive}/>:<Research apiFetch={apiFetch} scanner={active} isLive={isLive} isAdmin={user.is_admin}/>}</Suspense></OperationsBoundary></WorkspaceViewProvider></main></div></ChartStudyPreferencesProvider></DisplayNamesContext.Provider></TablePreferencesContext.Provider>;
}
function App(){
 const [token,setToken]=useState(()=>localStorage.getItem(TOKEN)||''),[setup,setSetup]=useState(false);
 const logout=useCallback(()=>{clearTradingCaches(localStorage);localStorage.removeItem(TOKEN);setToken('');},[]);
 useEffect(()=>{if(!token)fetch('/api/auth/setup-status').then(r=>r.json()).then(d=>setSetup(d.needs_setup)).catch(()=>{});},[token]);
 const login=useCallback(value=>{clearTradingCaches(localStorage);localStorage.setItem(TOKEN,value);setToken(value);},[]);
 return token?<Workspace key={token} token={token} logout={logout}/>:<Login setup={setup} onLogin={login}/>;
}
createRoot(document.getElementById('root')).render(<App/>);
