import React,{useCallback,useEffect,useRef,useState} from 'react';
import {createPortal} from 'react-dom';
import SmartTable from './SmartTable.jsx';
import {useDisplayNames} from './displayNames.jsx';
import {startVisiblePolling} from './visiblePolling.js';
import {notificationNow,serverClock} from './notificationRetention.js';
import {currentTradeAlerts,readTradeAlertState,saveTradeAlertState,tradeAlertStorageKey,tradeAlertTime,tradeAlertWeekStart,unseenTradeAlerts} from './researchTradeAlerts.js';
import './researchTradeAlerts.css';
const alwaysLive=()=>true;
const money=value=>value==null?'—':Number(value).toLocaleString('en-IN',{maximumFractionDigits:2});
export default function ResearchTradeAlerts({apiFetch,userKey,onOpenStrategy,enabled=true,isLive=alwaysLive}){
 const naming=useDisplayNames(),key=tradeAlertStorageKey(userKey);
 const [data,setData]=useState(null),[popup,setPopup]=useState([]),[open,setOpen]=useState(false),[busy,setBusy]=useState(false),[error,setError]=useState('');
 const saved=useRef(readTradeAlertState(localStorage,key)),current=useRef(null),clock=useRef(null),checked=useRef(false),pending=useRef(null),generation=useRef(0),alive=useRef(true),modal=useRef(false),offset=useRef(0),dialog=useRef(null),button=useRef(null);
 modal.current=open;
 const load=useCallback(async(force=false,page=0)=>{
  if(!enabled||document.hidden)return;
  if(pending.current?.page===page&&!pending.current.controller.signal.aborted&&!force)return;
  pending.current?.controller.abort();const controller=new AbortController(),id=++generation.current;pending.current={controller,page};checked.current=true;setBusy(true);
  const state=saved.current,query=new URLSearchParams({limit:'25',offset:String(page)});
  query.set('after',tradeAlertWeekStart(notificationNow(clock.current)));
  if(!force&&current.current?.offset===page&&current.current?.version)query.set('version',current.current.version);
  try{
   const value=await apiFetch('/research/trade-alerts?'+query,{signal:controller.signal});
   if(!alive.current||controller.signal.aborted||id!==generation.current)return;
   if(value?.detail||!['ok','baseline','unchanged'].includes(value?.status))throw Error(value?.detail||'New trade notices unavailable');
   clock.current=serverClock(value.server_time,clock.current);checked.current=true;
   if(value.status==='baseline'){
    saved.current={after:value.week_start,week_start:value.week_start,reset_at:value.reset_at,seen:[]};saveTradeAlertState(localStorage,key,saved.current);
    current.current={...value,total:0,offset:0};setData(current.current);setPopup([]);
   }else if(value.status!=='unchanged'){
    const changedWeek=Date.parse(state?.week_start)!==Date.parse(value.week_start);
    if(changedWeek||state?.after!==value.week_start||state?.reset_at!==value.reset_at){saved.current={after:value.week_start,week_start:value.week_start,reset_at:value.reset_at,seen:changedWeek?[]:state.seen};saveTradeAlertState(localStorage,key,saved.current);if(changedWeek)setPopup([]);}
    current.current=value;offset.current=page;setData(value);
    if(page===0&&!modal.current)setPopup(unseenTradeAlerts(value,saved.current,notificationNow(clock.current)));
   }
   setError('');
  }catch(e){if(alive.current&&!controller.signal.aborted&&id===generation.current)setError('New trade notices could not be updated. Use Refresh to retry.');}
  finally{if(alive.current&&id===generation.current){pending.current=null;setBusy(false);}}
 },[apiFetch,enabled,key]);
 useEffect(()=>{
  alive.current=true;
  const wake=()=>{if(!document.hidden)checked.current=false;};document.addEventListener('visibilitychange',wake);
  const stop=enabled?startVisiblePolling(()=>{if(!checked.current||isLive())return load(false,modal.current?offset.current:0);},{intervalMs:60000}):()=>{};
  return()=>{alive.current=false;generation.current++;pending.current?.controller.abort();pending.current=null;stop();document.removeEventListener('visibilitychange',wake);};
 },[load,enabled,isLive]);
 useEffect(()=>{
  const reset=Date.parse(data?.reset_at);if(!Number.isFinite(reset))return;
  const timer=setTimeout(()=>{current.current=null;setData(null);setPopup([]);setOpen(false);checked.current=false;if(!document.hidden)void load(true);},Math.max(1,Math.min(2147483647,reset-notificationNow(clock.current)+5)));
  return()=>clearTimeout(timer);
 },[data?.reset_at,load]);
 const dismiss=()=>{
  if(saved.current){saved.current={...saved.current,seen:[...new Set([...saved.current.seen,...popup.map(e=>e.id)])].slice(-2000)};saveTradeAlertState(localStorage,key,saved.current);}
  setPopup([]);
 };
 const close=()=>{setOpen(false);button.current?.focus();};
 useEffect(()=>{if(!open)return;dialog.current?.focus();const keydown=e=>{
  if(e.key==='Escape'){e.preventDefault();close();}
  if(e.key==='Tab'){const nodes=[...dialog.current.querySelectorAll('button:not(:disabled),[tabindex="0"]')].filter(n=>n.getClientRects().length),first=nodes[0],last=nodes.at(-1);if(e.shiftKey&&(document.activeElement===first||document.activeElement===dialog.current)){e.preventDefault();last?.focus();}else if(!e.shiftKey&&document.activeElement===last){e.preventDefault();first?.focus();}}
 };document.addEventListener('keydown',keydown);return()=>document.removeEventListener('keydown',keydown);},[open]);
 const active=enabled?currentTradeAlerts(data,notificationNow(clock.current)):null,events=active?.events||[];
 const fresh=events.filter(event=>popup.some(item=>item.id===event.id));
 const inspect=id=>{dismiss();setOpen(false);onOpenStrategy?.(id);};
 const showAll=()=>{dismiss();setOpen(true);void load(false,0);};
 if(!enabled)return null;
 return <>
  {!open&&fresh.length>0?createPortal(<aside className="current panel researchTradeNotice" role="region" aria-label="New Research trades"><div className="panelHead"><h3>New trades</h3><button aria-label="Dismiss new trade notice" onClick={dismiss}>✕</button></div><p className="scannerMetaLine" role="status">{fresh.length} open {fresh.length===1?'trade':'trades'} entered this week · resets Monday</p><ul className="researchTradeNoticeList" tabIndex={0} aria-label="New trade entries">{fresh.map(event=><li key={event.id}><div><strong>{event.symbol}</strong><span className="pnlChip positive">{event.side||'Entry'}</span></div><span>{naming.scanner(event.scanner_id,event.strategy)}</span><small className="muted">₹{money(event.entry_price)} · {tradeAlertTime(event.entry_at)}</small>{onOpenStrategy&&<button onClick={()=>inspect(event.scanner_id)}>Open strategy</button>}</li>)}</ul>{fresh.length>3&&<p className="scannerMetaLine">Scroll to see more entries</p>}<div className="researchTradeNoticeActions"><button ref={button} onClick={showAll}>View this week’s new trades</button></div></aside>,document.body):!open?createPortal(<button ref={button} className="current panel researchTradeNoticeToggle" title={error||"View still-open Research trades entered this week"} onClick={showAll}>New trades this week <b>{busy&&!active?"…":error?"!":active?.total??0}</b></button>,document.body):null}
  {open&&createPortal(<div className="modalOverlay" onClick={close}><section ref={dialog} tabIndex={-1} className="modal researchTradeModal" role="dialog" aria-modal="true" aria-labelledby="research-new-trades-title" onClick={e=>e.stopPropagation()}><div className="modalHead"><div><p className="eyebrow">Current week · still open</p><h3 id="research-new-trades-title">New Research trades</h3></div><button aria-label="Close new trade history" onClick={close}>✕</button></div><p className="scannerMetaLine">Only trades entered this week and still open. Closed trades, retired option books and Index strategies are excluded. Resets Monday at 00:00 IST.</p><div className="watchlistFilters"><span>{active?.total||0} open trades entered this week</span><button disabled={busy} onClick={()=>load(true,offset.current)}>Refresh</button></div>{error&&<p className="priceNote warn" role="status">{error}</p>}<div className="tableWrap liveLayout stacked researchTradeHistoryList" tabIndex={0} aria-label="This week’s new trade entries"><SmartTable tableId="ResearchNewTrades:1" paginate={false}><thead><tr>{['Entry (IST)','Stock','Strategy','Side','Entry ₹','Contract / book','Action'].map(label=><th key={label}>{label}</th>)}</tr></thead><tbody>{events.map(event=><tr key={event.id}><td>{tradeAlertTime(event.entry_at)}</td><td><strong>{event.symbol}</strong></td><td>{naming.scanner(event.scanner_id,event.strategy)}</td><td>{event.side||'—'}</td><td>{money(event.entry_price)}</td><td>{[event.contract,event.book].filter(Boolean).join(' · ')||'—'}</td><td>{onOpenStrategy&&<button onClick={()=>inspect(event.scanner_id)}>Open strategy</button>}</td></tr>)}</tbody></SmartTable>{!events.length&&<p className="emptyState">{busy?'Checking saved entries…':error?'The trade list could not be loaded. Use Refresh to retry.':'No open trades entered this week.'}</p>}</div><div className="watchlistFilters"><button disabled={busy||!offset.current} onClick={()=>load(false,Math.max(0,offset.current-25))}>Previous</button><span>{events.length?`${offset.current+1}–${offset.current+events.length} of ${active.total}`:'0 entries'}</span><button disabled={busy||active?.next_offset==null} onClick={()=>load(false,active.next_offset)}>Next</button></div></section></div>,document.body)}
 </>;
}
