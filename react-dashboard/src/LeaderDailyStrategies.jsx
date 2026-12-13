import {profitTotal} from './strategyProfit.js';
import FuturesPositionTable from './FuturesPositionTable.jsx';
import {StrategyBacktest} from './StrategyReference.jsx';
import {POSITION_DETAIL_COLUMNS} from './strategyPresentation.js';
import {STRATEGY_COLUMN_LABELS as labels,strategyTableDate,strategyTableNumber} from './strategyTableFormat.js';
import React,{useMemo,useState,useEffect} from 'react';
import SmartTable from './SmartTable.jsx';
import StockChart from './StockChart';
import {TradeDesk,useAutoDeskSelection,TradingPanel} from './WorkspaceViews.jsx';
import {useStrategySnapshot} from './useStrategySnapshot';
import {API_PATHS} from './dashboardLoading';
const num=strategyTableNumber;
const when=v=>v?strategyTableDate(v):'—';
const tone=v=>v==null?'':Number(v)>0?'positive':Number(v)<0?'negative':'';
const rupees=v=>v==null?'—':Math.round(Number(v)).toLocaleString('en-IN');
import {leaderDailySelection as selection,leaderDailyStop} from './leaderDailyStop.js';
export default function LeaderDailyStrategies({scanner,apiFetch,isLive,snapshot,loadSnapshot,isAdmin=false}){
 const path=`/scanners/${API_PATHS[scanner]}`,base=scanner==='tightBaseBreakout';
 const {data,error,setError,refresh}=useStrategySnapshot({path,apiFetch,isLive,snapshot,loadSnapshot,pollMs:5000});
 const [tab,setTab]=useState('open_positions'),[selected,setSelected]=useState(null),[inspected,setInspected]=useState(null);
 const rows=data?.[tab]||[],trades=['open_positions','closed_trades'].includes(tab);
 const chosen=useMemo(()=>selected&&selection(rows.find(r=>(r.trade_id||r.setup_id)===(selected.trade_id||selected.setup_id))||selected),[selected,data,tab]);
 useAutoDeskSelection(rows,selected,setSelected);
 const total=profitTotal(rows),pnl=total.pnl,checks=inspected?.signal_at_entry?.checks||inspected?.checks||{};
 async function researchDownload(){try{const r=await apiFetch(`${path}/research/ledger?format=json`);const url=URL.createObjectURL(new Blob([r.csv],{type:'text/csv'}));const a=document.createElement('a');a.href=url;a.download='EMA21_EMA50_6pct_10year_backtest_ledger.csv';a.click();URL.revokeObjectURL(url);}catch(e){setError(e.message);}}
 async function download(){try{const r=await apiFetch(`${path}/export?format=json`);const url=URL.createObjectURL(new Blob([r.csv],{type:'text/csv'}));const a=document.createElement('a');a.href=url;a.download=`${API_PATHS[scanner]}_paper_ledger.csv`;a.click();URL.revokeObjectURL(url);}catch(e){setError(e.message);}}
 const closed=tab==='closed_trades';
 const columns=['Symbol','RS rating','Signal date','Entry date',base?'Close price':'Cash / signal price','SMA 50','SMA 200','52-week high','From high %',...(base?['Base high','Base range %','Volume ×','Day gain %']:['EMA 21','Touch dates']),'State',labels.eligibility_reason];
 return <><TradingPanel activity={{snapshot:data,view:tab,onView:setTab,scope:scanner}} className="current panel">
  <div className="panelHead"><div/><div><button onClick={refresh}>Refresh</button><button onClick={download}>Download trade ledger</button></div></div>
  {(error||data?.health?.error)&&<p className="priceNote warn" role="alert">{error||data.health.error}</p>}
  {data?.settings?.enabled===false&&<p className="priceNote warn">New entries disabled. Existing position monitoring continues.</p>}
  {!base&&data?.settings?.same_day_reclaim&&<p className="scannerMetaLine">Same-day EMA21 reclaim · 15:15–15:30 IST · live cash signal is provisional until the close; red candles and dojis are allowed. New trades: initial candle-low closing SL (cash); after +2R, trail the full position at highest completed cash close − 2.5 × ATR14, never lower. The two-close EMA21 exit remains active. Existing trades retain their recorded stops.</p>}
  <div className="stateTabs">{[['watchlist','Watchlist'],['open_positions','Open positions'],['closed_trades','Closed positions'],['recent_decisions','Recent decisions']].map(([key,label])=><button key={key} className={tab===key?'selected':''} onClick={()=>{setTab(key);setSelected(null);}}>{label} <b>{data?.[key]?.length||0}</b></button>)}{trades&&rows.length>0&&<span className={`pnlChip ${pnl==null?'':pnl>=0?'pos':'neg'}`}>Total P&L ₹{rupees(pnl)}{total.priced<total.total?` · ${total.priced}/${total.total} priced`:''}{total.stale?' · last observed':''}</span>}</div>
  <TradeDesk omitColumns={trades&&tab!=='closed_trades'?POSITION_DETAIL_COLUMNS:[]} rows={rows} row={chosen} stacked chart={<StockChart api="/api" apiFetch={apiFetch} selected={chosen} isLive={isLive} scanner={scanner}/>}>{trades?<FuturesPositionTable stopLabel={base?'Stop':'Stop / closing SL'} stopValue={r=>leaderDailyStop(r).value} stopNote={r=>leaderDailyStop(r).note} stopCaption={r=>{const s=leaderDailyStop(r);return s.closing?`${s.label} · ${s.date||'candle unavailable'}`:s.label;}} showDailyChange loading={!data} rows={rows} closed={closed} selected={selected} onSelect={r=>{setSelected(r);setInspected(r);}} tableId={`leader-daily:${scanner}:${tab}`}/>:<div className="tableWrap"><SmartTable tableId={`leader-daily:${scanner}:signals`}><thead><tr>{columns.map(label=><th key={label}>{label}</th>)}<th>Checks</th></tr></thead><tbody>{rows.map(r=><tr key={r.setup_id} className={selected?.setup_id===r.setup_id?'selectedRow':''} tabIndex={0} onClick={()=>{setSelected(r);setInspected(r);}} onKeyDown={e=>{if(e.key==='Enter'){setSelected(r);setInspected(r);}}}><td>{r.symbol}</td><td>{num(r.rs_rating,'rank')}</td><td>{r.signal_date}{r.signal_provisional&&<small title="Live cash observation; the daily closing candle is not final"> · Provisional</small>}</td><td>{r.scheduled_entry_date}</td><td>{num(r.signal_close)}</td><td>{num(r.sma50)}</td><td>{num(r.sma200)}</td><td>{num(r.high_52w)}</td><td className={tone(r.from_high_pct)}>{num(r.from_high_pct)}</td>{base?<><td>{num(r.base_high)}</td><td>{num(r.base_range_pct)}</td><td>{num(r.volume_ratio)}</td><td>{num(r.signal_gain_pct)}</td></>:<><td>{num(r.ema21)}</td><td>{r.touch_dates?.join(', ')||'—'}</td></>}<td>{r.status}</td><td className="wrap">{r.reason}</td><td><button onClick={e=>{e.stopPropagation();setInspected(r);}}>Details</button></td></tr>)}</tbody></SmartTable>{!rows.length&&<p className="emptyState">{data?'No matching records yet.':'Loading strategy…'}</p>}</div>}</TradeDesk>
  {inspected&&<section className="current panel"><div className="panelHead"><h3>{inspected.symbol} · recorded checks</h3><button onClick={()=>setInspected(null)}>Close</button></div><div className="metrics">{[true,false].map(pass=><article className="metricCard" key={String(pass)}><h4 className={pass?'positive':'negative'}>{pass?'Passed':'Blocked / unavailable'}</h4>{Object.entries(checks).filter(([,v])=>(v.passed===true)===pass).map(([key,v])=><p key={key}>{v.reason}</p>)}</article>)}</div><p>{inspected.reason||inspected.exit_reason}</p><p>{inspected.execution_basis==='live_quote_paper'?'Recorded execution: current live quote; manually entered prices are labelled separately.':inspected.execution_basis?'Recorded execution: completed daily futures candle model.':''}</p></section>}
 </TradingPanel><StrategyBacktest title={base?'Tight Base Breakout':'Leader Pullback to 21 EMA'} research={data?.research} onDownload={researchDownload}/></>;
}
export function LeaderDailyChartOnly({scanner,apiFetch,isLive,symbol,setupId}){
 const [row,setRow]=useState(null),[error,setError]=useState('');
 useEffect(()=>{let live=true;apiFetch(`/scanners/${API_PATHS[scanner]}/signals/${encodeURIComponent(setupId)}`).then(r=>{if(r.symbol!==symbol)throw Error('Chart does not match saved symbol');if(live)setRow(selection(r));}).catch(e=>{if(live)setError(e.message);});return()=>{live=false;};},[scanner,apiFetch,setupId,symbol]);
 return error?<p role="alert">{error}</p>:row?<StockChart api="/api" apiFetch={apiFetch} selected={row} isLive={isLive} scanner={scanner}/>:<p className="emptyState">Loading saved setup…</p>;
}
