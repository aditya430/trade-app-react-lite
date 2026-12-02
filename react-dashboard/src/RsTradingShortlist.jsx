import React,{useEffect,useRef,useState} from 'react';
import SmartTable from './SmartTable.jsx';
import {startChartPolling} from './chartPolling.js';
import {RS_BENCHMARKS} from './rsBenchmarks.js';
import {currentShortlistRows,filterShortlist,shortlistCsv,shortlistTone} from './rsShortlistData.js';

const n=(v,d=2)=>v==null?'—':Number(v).toLocaleString('en-IN',{minimumFractionDigits:d,maximumFractionDigits:d});
const pct=v=>v==null?'—':`${v>0?'+':''}${n(v)}%`;
const when=v=>v?new Date(v).toLocaleTimeString('en-IN',{timeZone:'Asia/Kolkata',hour:'2-digit',minute:'2-digit',hour12:false}):'—';

export default function RsTradingShortlist({apiFetch,universe}){
 const [data,setData]=useState(null),[error,setError]=useState(''),[busy,setBusy]=useState(false),[benchmark,setBenchmark]=useState('nifty500');
 const [side,setSide]=useState('all'),[state,setState]=useState('Eligible'),[query,setQuery]=useState(''),[selected,setSelected]=useState(''),[clock,setClock]=useState(performance.now());
 const reload=useRef(null),context=`${universe}:${benchmark}`;
 useEffect(()=>{
  let active=true,loading=false,fastTimer;const controller=new AbortController();setData(null);setError('');setSelected('');
  async function load(){
   if(loading||!active)return;loading=true;
   if(active)setBusy(true);
   try{
    const result=await apiFetch(`/scanners/relative-strength/trading-shortlist?${new URLSearchParams({universe,benchmark})}`,{signal:controller.signal});
    if(result.detail)throw Error(result.detail);
    if(active){const received=performance.now();setData({...result,context,received});setError('');setClock(received);
     if(result.history_pending){clearTimeout(fastTimer);fastTimer=setTimeout(load,2000);}}
   }catch(e){if(active&&e.name!=='AbortError')setError(`Live shortlist refresh unavailable: ${e.message}. Indicative entries are suppressed.`);}
   finally{loading=false;if(active)setBusy(false);}
  }
  const stop=startChartPolling(load,{intervalMs:15000,shouldPoll:()=>document.visibilityState==='visible'});reload.current=load;
  return()=>{active=false;controller.abort();clearTimeout(fastTimer);stop();reload.current=null;};
 },[apiFetch,context]);
 const current=data?.context===context?data:null,serverNow=current?Date.parse(current.generated_at)+Math.max(0,clock-current.received):Date.now(),all=currentShortlistRows(current,serverNow,Boolean(error));
 useEffect(()=>{
  if(!current||error)return;
  // No per-second table rebuild. Wake only at the next source/window expiry,
  // using elapsed server time so a user's local clock cannot extend a setup.
  const now=Date.parse(current.generated_at)+Math.max(0,performance.now()-current.received);
  const edges=(current.rows||[]).filter(r=>r.state==='Eligible').flatMap(r=>[Date.parse(r.valid_until),Date.parse(r.source_valid_until),Date.parse(current.benchmark?.quote_at)+90000]).filter(t=>Number.isFinite(t)&&t>now);
  if(!edges.length)return;
  const timer=setTimeout(()=>setClock(performance.now()),Math.max(1,Math.min(...edges)-now+10));return()=>clearTimeout(timer);
 },[current,clock,error]);
 const rows=filterShortlist(all,{side,state,query}),choice=rows.find(r=>r.id===selected);
 const eligible=s=>all.filter(r=>r.state==='Eligible'&&r.side===s).length;
 function download(){const url=URL.createObjectURL(new Blob([shortlistCsv(current,rows)],{type:'text/csv;charset=utf-8'}));const a=document.createElement('a');a.href=url;a.download=`RS_trading_shortlist_${current.session_date}.csv`;a.click();URL.revokeObjectURL(url);}
 return <div aria-label="RS live trading shortlist">
  <div className="panelHead"><h3>Trading shortlist · Live</h3><button disabled={busy} onClick={()=>reload.current?.()}>{busy?'Updating…':'Refresh shortlist'}</button></div>
  <div className="scannerMetaLine" role="status"><span>Analytical setups · cash price levels</span><span>RS as of {current?.rating_as_of||'unavailable'}</span><span>Checked {when(current?.generated_at)} IST</span><span>{current?.phase==='live'?'Live session':current?.phase==='closed'?'Market closed · entries unavailable':'Waiting for the regular session'}</span></div>
  {error&&<p className="priceNote warn" role="alert">{error}</p>}{current?.warning&&<p className="priceNote warn" role="status">{current.warning}</p>}
  {current?.history_pending&&<p className="priceNote" role="status">Preparing completed RS ratings / reading stored session candles. Missing checks stay blocked until the source data is ready.</p>}
  <div className="watchlistFilters"><label>Benchmark<select aria-label="Shortlist benchmark" value={benchmark} onChange={e=>setBenchmark(e.target.value)}>{RS_BENCHMARKS.map(b=><option key={b.key} value={b.key}>{b.name}</option>)}</select></label>{current&&<span className={shortlistTone(current.benchmark?.today_return_pct)}>{current.benchmark?.label} {pct(current.benchmark?.today_return_pct)}</span>}</div>
  {current&&<><div className="metrics">{[['Eligible longs',eligible('LONG'),'positive'],['Eligible shorts',eligible('SHORT'),'negative'],['Watching',all.filter(r=>r.state==='Watching').length,''],['Blocked / expired',all.filter(r=>!['Eligible','Watching'].includes(r.state)).length,'muted']].map(([label,value,color])=><article className="metricCard" key={label}><span>{label}</span><strong className={color}>{value}</strong></article>)}</div>
   <nav className="stateTabs" aria-label="Shortlist direction">{[['all','Both sides'],['LONG','Long'],['SHORT','Short']].map(([id,label])=><button key={id} className={side===id?'selected':''} aria-pressed={side===id} onClick={()=>setSide(id)}>{label} <b>{all.filter(r=>id==='all'||r.side===id).length}</b></button>)}</nav>
   <div className="watchlistFilters"><label>Search<input type="search" aria-label="Search trading shortlist" placeholder="Stock, sector, industry or reason" value={query} onChange={e=>setQuery(e.target.value)}/></label><label>Eligibility<select aria-label="Shortlist eligibility" value={state} onChange={e=>setState(e.target.value)}>{['all','Eligible','Watching','Blocked','Expired','Invalidated'].map(v=><option value={v} key={v}>{v==='all'?'All states':v}</option>)}</select></label><button disabled={!rows.length} onClick={download}>Download shortlist CSV</button><span>{rows.length} shown · {current.excluded_middle_ratings} stocks outside RS extremes</span></div>
   <div className="liveLayout stacked"><div className="tableWrap"><SmartTable tableId="RsTradingShortlist:1" scannerChanges={{source:'rs:trading-shortlist',context:[universe,benchmark,side,state,query],rows,at:current?.generated_at,status:error||current?.history_pending?'unavailable':'ok'}}><thead><tr>{['Stock','Side','Eligibility','RS / 99','Indicative entry ₹','Stop ₹','Risk %','Today %','Excess · pp','Eligibility reason','Sector','Industry','Sector excess · pp','Industry excess · pp','LTP ₹','Opening-range level ₹','VWAP ₹','Confirmed · IST','Valid until · IST'].map(label=><th key={label}>{label}</th>)}</tr></thead><tbody>{rows.map(row=><tr key={row.id} className={choice?.id===row.id?'selectedRow':''} tabIndex={0} aria-label={`Checks for ${row.symbol} ${row.side}`} onClick={()=>setSelected(row.id)} onKeyDown={e=>{if(e.key==='Enter'||e.key===' '){e.preventDefault();setSelected(row.id);}}}>
    <td>{row.symbol}</td><td className={row.side==='LONG'?'positive':row.side==='SHORT'?'negative':'muted'}>{row.side==='LONG'?'▲ Long':row.side==='SHORT'?'▼ Short':'Unavailable'}</td><td className={row.state==='Eligible'?(row.side==='LONG'?'positive':'negative'):'muted'}>{row.state}</td><td>{n(row.rating,0)}</td>
    {['entry','stop','risk_pct'].map(k=><td key={k}>{n(row[k])}</td>)}<td className={shortlistTone(row.today_return_pct)}>{pct(row.today_return_pct)}</td><td className={shortlistTone(row.excess_pp)}>{n(row.excess_pp)}</td>
    <td className="wrap" title={row.eligibility_reason} data-sort-value={row.eligibility_reason}><div className="decisionText">{row.reasons?.length>1?`${row.reasons[0]} · +${row.reasons.length-1} more checks; select row`:row.eligibility_reason}</div></td><td className="wrap">{row.sector||'—'}</td><td className="wrap">{row.industry||'—'}</td>
    {['sector_excess_pp','industry_excess_pp'].map(k=><td key={k} className={shortlistTone(row[k])}>{n(row[k])}</td>)}{['last_price','breakout_level','vwap'].map(k=><td key={k}>{n(row[k])}</td>)}<td>{when(row.signal_time)}</td><td>{when(row.valid_until)}</td>
   </tr>)}</tbody></SmartTable>{!rows.length&&<p className="emptyState">No setups match these filters. Missing ratings or candles are not counted as qualified signals.</p>}</div></div>
   {choice&&<section className="panel"><div className="panelHead"><h3>{choice.symbol} · {choice.side} · Decision checks</h3><button onClick={()=>setSelected('')}>Close details</button></div><div className="scannerMetaLine"><span>Cash quote {when(choice.quote_at)} IST</span><span>RS session {choice.rating_as_of||'unavailable'}</span>{choice.coverage&&<span>Stored minutes {choice.coverage.received}/{choice.coverage.required}</span>}</div><div className="tableWrap"><SmartTable tableId="RsTradingShortlist:checks"><thead><tr><th>Check</th><th>Result</th><th>Requirement / explanation</th></tr></thead><tbody>{Object.entries(choice.checks||{}).map(([key,c])=><tr key={key}><td>{c.label}</td><td className={c.passed?'positive':'negative'}>{c.passed?'✓ Passed':c.passed===false?'× Not passed':'Unavailable'}</td><td className="wrap">{c.reason||'Available completed candles'}</td></tr>)}</tbody></SmartTable></div></section>}
  </>}
  {!current&&!error&&<p className="emptyState">Reading shared live performance and completed RS ratings…</p>}
  <details className="rsClassification"><summary>Shortlist rules and how to trade the information</summary><p>Long: completed-session RS ≥85, positive stock Today return and excess, plus positive sector and industry returns and excess. Short: RS ≤15 and the mirrored negative conditions. Each group needs at least three current members and 70% quote coverage.</p><p>The opening range is 09:15–09:30 IST. A subsequent completed 15-minute candle must close beyond its high for Long or low for Short, and above / below its session VWAP. The earliest confirmation is 09:45. VWAP uses recorded one-minute typical price × volume from 09:15; missing minutes or volume block qualification.</p><p>The first qualifying candle starts a 15-minute validity window. The stop is its low for Long or high for Short. Current price must retain range / VWAP alignment and remain beyond the stop. A lost alignment invalidates the current observation; expiry does not automatically rearm the setup.</p><p>Entry is an indicative current cash LTP, not a fill, limit order or option premium. Risk % is distance to the analytical stop. Quotes older than 90 seconds and expired confirmations suppress entry levels. Futures / options require separate contract, bid–ask, liquidity, sizing and execution checks. These rules have no demonstrated profitability claim.</p><p>Daily RS ratings keep their existing reference universe. Live Today includes opening gaps; a green return alone does not establish an intraday uptrend. This view reads existing shared candles in the background and does not start broker history downloads, open trades. New eligible setups can send analytical alerts to the divergence Telegram channel; control this in Admin → Telegram alerts. Up to 160 matching candidates are evaluated, prioritized by absolute live excess; any overflow is explicitly blocked by coverage rather than reported as missing candles.</p></details>
 </div>;
}
