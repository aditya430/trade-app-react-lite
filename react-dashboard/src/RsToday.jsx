import SmartTable from './SmartTable.jsx';
import React,{useEffect,useState} from 'react';
import useAnalysisView from './useAnalysisView.js';
import {analysisToday} from './analysisSnapshots.js';
import {RS_BENCHMARKS} from './rsBenchmarks.js';
import {todayDimensions,todayRows,todayCsv,todayTone,todayComparison} from './rsTodayData.js';
import {RotationExplanation} from './RsDataContext.jsx';

const n=(value,d=2)=>value==null?'—':Number(value).toLocaleString('en-IN',{minimumFractionDigits:d,maximumFractionDigits:d});
const pct=value=>value==null?'—':`${value>0?'+':''}${n(value)}%`;
const when=value=>value?new Date(value).toLocaleTimeString('en-IN',{timeZone:'Asia/Kolkata',hour:'2-digit',minute:'2-digit',second:'2-digit',hour12:false}):'—';

export default function RsToday({apiFetch,universe,isLive}){
 const [benchmark,setBenchmark]=useState('nifty500');
 const [dimension,setDimension]=useState('stock'),[query,setQuery]=useState(''),[filter,setFilter]=useState('all'),[sort,setSort]=useState('today_return_pct'),[group,setGroup]=useState(null),[showAll,setShowAll]=useState(false),[clock,setClock]=useState(0);
 const session=analysisToday();
 const {data:current,error,busy,reload}=useAnalysisView(apiFetch,`/scanners/relative-strength/today?${new URLSearchParams({universe,benchmark,session})}`,{isLive,pollMs:15000,pendingMs:15000,refreshParam:false,peekOptions:{latest:false,maxAgeMs:86400000,accept:value=>value.session_date===session}});
 useEffect(()=>{const timer=setInterval(()=>{if(!document.hidden)setClock(Date.now());},5000);return()=>clearInterval(timer);},[]);
 const counts=current?.counts||{},age=Math.max(0,((clock||Date.now())-Date.parse(current?.generated_at))/1000);
 const fresh=current?.phase==='live'&&!error&&!current.client_saved_at&&Number.isFinite(age)&&age<current.fresh_for_seconds;
 const label=current?.client_saved_at?'Saved observations · checking live feed':current?.phase==='closed'?'Market closed · last observed today':current?.phase==='premarket'?'Before market open':current?.phase==='non_trading_day'?'No trading session today':fresh?'Live · unconfirmed':'Live quotes pending / refresh due';
 const rows=todayRows(current,dimension,{query,filter,sort,members:group?.members}),visible=showAll?rows:rows.slice(0,50);
 const changeDimension=value=>{setDimension(value);setGroup(null);setShowAll(false);};
 function download(){const url=URL.createObjectURL(new Blob([todayCsv(current,dimension,rows)],{type:'text/csv;charset=utf-8'}));const a=document.createElement('a');a.href=url;a.download=`rs-today-${dimension}-${universe}-${current.session_date}.csv`;a.click();URL.revokeObjectURL(url);}
 return <div className="rsToday" aria-label="Today live relative performance">
  <div className="panelHead"><div><h3>Today · Live performance</h3><p className="muted">Latest observed price versus the previous session’s close. Intraday marks are unconfirmed.</p></div><button disabled={busy} onClick={()=>reload()}>{busy?'Updating…':'Refresh live quotes'}</button></div>
  <div className="scannerMetaLine" role="status"><b>{label}</b>{current&&<><span>{current.session_date} · IST</span><span>Previous close: {current.previous_session}</span><span>{counts.available}/{counts.total} available quotes</span></>}</div>
  <div className="watchlistFilters"><label>Today’s benchmark<select aria-label="Today benchmark" value={benchmark} onChange={e=>setBenchmark(e.target.value)}>{RS_BENCHMARKS.map(b=><option key={b.key} value={b.key}>{b.name}</option>)}</select></label>{current&&<span className={todayTone(current.benchmark.today_return_pct)}>{current.benchmark.label} {pct(current.benchmark.today_return_pct)} · {when(current.benchmark.quote_at)} IST{current.benchmark.status!=='available'?` · ${current.benchmark.reason}`:''}</span>}</div>
  {error&&<p className="priceNote warn" role="alert">RS Today could not update: {error}. Saved observations are not a fresh update.</p>}{current?.warning&&<p className="priceNote warn" role="status">{current.warning}</p>}
  <p className="priceNote">Today’s gain or loss is separate from completed-session rotation. “Weakening” can still describe a group rising today: rotation uses 20-session RS and five-session momentum. Completed ratings and rotation alerts are unchanged by this view.</p>
  <RotationExplanation/>
  {!current&&!error&&<p className="emptyState">Reading shared live quotes…</p>}
  {current&&<><div className="metrics">{[['Available',counts.available,''],['Advancing today',counts.advancing,'positive'],['Declining today',counts.declining,'negative'],['Unavailable / stale',counts.unavailable,'muted']].map(([label,value,color])=><article className="metricCard" key={label}><span>{label}</span><strong className={color}>{n(value,0)}</strong></article>)}</div>
   <nav className="stateTabs" aria-label="Today performance grouping">{todayDimensions.map(([id,title])=><button key={id} className={dimension===id?'selected':''} aria-pressed={dimension===id} onClick={()=>changeDimension(id)}>{title}</button>)}</nav>
   <div className="watchlistFilters"><label>Search<input aria-label="Today search" value={query} onChange={e=>{setQuery(e.target.value);setShowAll(false);}} placeholder="Stock, sector, industry or theme"/></label><label>Performance<select aria-label="Today performance filter" value={filter} onChange={e=>{setFilter(e.target.value);setShowAll(false);}}>{[['all','All'],['up','Gaining today'],['down','Falling today'],['ahead','Outperforming today'],['behind','Underperforming today'],['unavailable','Unavailable / stale']].map(([id,title])=><option value={id} key={id}>{title}</option>)}</select></label><button disabled={!rows.length} onClick={download}>Download Today CSV</button>{group&&<button onClick={()=>setGroup(null)}>{group.name} · Clear group</button>}</div>
   {dimension!=='stock'&&<p className="muted priceNote">Groups show the median stock return in this universe, with at least 70% current coverage. These differ from official sector-index returns. Themes can share stocks.</p>}
   <div className="liveLayout stacked"><div className="tableWrap"><SmartTable tableId="RsToday:1" scannerChanges={dimension==='stock'?{source:'rs:today',context:[universe,benchmark,query,filter,group?.name||''],rows,at:current?.generated_at,status:error?'unavailable':'ok'}:undefined}><thead><tr>{(dimension==='stock'?['Stock','Sector','Industry','Last price','Previous close','Today %','Excess vs benchmark · pp','Quote time · IST','Today comparison / data']:['Group','Stocks available / total','Today median %','Excess vs benchmark · pp','Advancing / declining','Oldest quote · IST','Today comparison / data']).map(title=><th key={title}>{title}</th>)}</tr></thead><tbody>{visible.map(row=><tr key={row.symbol||row.name}>
    {dimension==='stock'?<><td>{row.symbol}</td><td>{row.sector||'—'}</td><td>{row.industry||'—'}</td><td>{n(row.last_price)}</td><td>{n(row.previous_close)}</td></>:<><td><button className="rsGroupLink" onClick={()=>{setDimension('stock');setGroup(row);setQuery('');setFilter('all');setShowAll(false);}}>{row.name}</button></td><td>{row.count}/{row.total_stocks} · {n(row.coverage_pct,0)}%</td></>}
    <td className={todayTone(row.today_return_pct)}>{pct(row.today_return_pct)}</td><td className={todayTone(row.excess_pp)}>{row.excess_pp==null?'—':`${row.excess_pp>0?'+':''}${n(row.excess_pp)}`}</td>
    {dimension!=='stock'&&<td><span className="positive">{row.advancing}</span> / <span className="negative">{row.declining}</span></td>}
    <td>{when(row.quote_at||row.oldest_quote_at)}</td><td className="wrap">{row.reason||todayComparison(row.excess_pp)}</td>
   </tr>)}</tbody></SmartTable>{!rows.length&&<p className="emptyState">No observations match these filters. Missing data is not shown as zero.</p>}</div></div>
   {rows.length>50&&<button onClick={()=>setShowAll(value=>!value)}>{showAll?'Show first 50':`Show all ${rows.length}`}</button>}
   <details className="rsClassification"><summary>Today calculation and data freshness</summary><p>{current.method}</p><p>During trading, quotes older than {current.max_quote_age_seconds} seconds are excluded. Closed-market values are labelled last observed, not confirmed closing data. A missing current benchmark suppresses only the excess comparison. Excess of +1 percentage point means +2% for the stock/group versus +1% for the benchmark. It is not a 1–99 RS rating.</p><p>Source quotes retain their provider times. This view reuses the shared stream with at most one fallback quote batch every 30 seconds per broker connection, across users. It does not download stock histories or create trades.</p></details>
  </>}
 </div>;
}
