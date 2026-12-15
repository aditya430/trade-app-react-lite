import {optionBuyingVariant} from './optionBuyingVariants.js';
import OptionWeeklyRanking from './OptionWeeklyRanking.jsx';
import {optionWeeklyColumns,optionWeeklyHeader,WEEKLY_RANKING_KEYS} from './optionWeeklyRanking.js';
import DailyChange from './DailyChange.jsx';
import React,{lazy,Suspense,useEffect,useMemo,useState} from 'react';
import SmartTable from './SmartTable.jsx';
import {STRATEGY_BY_ID} from './strategyCatalog.js';
import {useStrategySnapshot} from './useStrategySnapshot.js';
import {TradeDesk,TradingPanel,useAutoDeskSelection,ResearchSection} from './WorkspaceViews.jsx';
import {StrategyDeskContext} from './StrategyDesk.jsx';
import {homeTradeSelection} from './homeTradeSelection.js';
import {STRATEGY_COLUMN_LABELS,strategyTableDate,strategyTableNumber} from './strategyTableFormat.js';
import {rowIdentity,tradeViewRecord,numericTone} from './workspaceViews.js';
import {divergenceStage,divergenceChartSelection,matchesDivergenceFilters,recentDivergenceRows,watchlistDefaults,divergenceStateLabel} from './divergencePresentation.js';
import DivergenceStateSelect from './DivergenceStateSelect.js';
const DemoControls=lazy(()=>import('./LiteDemoControls.jsx'));
const Backtest=lazy(()=>import('./BacktestOverview.jsx'));
const StockChart=lazy(()=>import('./StockChart.jsx'));
const Weekly=lazy(()=>import('./WeeklyMomentum.jsx'));
const Leader=lazy(()=>import('./LeaderDailyStrategies.jsx'));
const WeeklyOptions=lazy(()=>import('./WeeklyLeadershipOptions.jsx'));
const Ema=lazy(()=>import('./NiftyEmaOptions.jsx'));
const PriceAction=lazy(()=>import('./PriceActionOptions.jsx'));
const Options=lazy(()=>import('./OptionBuyingBooks.jsx'));
const list=(data,keys)=>keys.map(k=>data?.[k]).find(Array.isArray)||[];
const LABELS={...STRATEGY_COLUMN_LABELS,symbol:'Symbol',weekly_close:'Weekly close',daily_ema50:'Daily EMA 50',score:'Score',vcp_score:'VCP score',entry_price:'Entry ₹',last_price:'Last price ₹',pnl_inr:'P&L ₹',quantity:'Quantity',entry_at:'Entry',exit_at:'Exit',exit_reason:'Exit reason',return_pct:'Return %',futures_contract:'Futures contract',futures_entry_price:'Futures entry ₹',futures_ltp:'Futures LTP ₹',unhedged_pnl_inr:'Unhedged P&L ₹',futures_stop_price:'Futures stop ₹',rank:'Rank'};
const COMMON=['symbol','entry_at','entry_price','last_price','quantity','return_pct','pnl_inr'];
const MONTHLY=['symbol','expiry','entry_number','buy_contract','entry_at','entry_price','buy_ltp','premium_return_pct','quantity','premium_stop','premium_target','profit_lock_active','pnl_inr'];
const WATCH={cash:['symbol','rank','score','weekly_close','daily_ema50','last_price'],cashv2:['symbol','rank','score','weekly_close','daily_ema50','last_price'],momentum15:['symbol','rank','score','price','ema50','last_price'],vcp:['Symbol','vcp_score','Price','dma','RS','DepthPct','Pivot'],futuresMomentum:['symbol','rank','score','cash_last_price','futures_contract','futures_entry_price','futures_ltp','futures_stop_price','unhedged_pnl_inr']};
function value(v,k){if(v==null||v==='')return '—';if(typeof v==='boolean')return v?'Yes':'No';if(typeof v==='number')return v.toLocaleString('en-IN',{maximumFractionDigits:2});if(/_at$|_date$/.test(k)){const d=new Date(v);if(Number.isFinite(d.getTime()))return d.toLocaleString('en-IN',{timeZone:'Asia/Kolkata'});}return String(v);}
function download(rows,name){if(!rows.length)return;const keys=[...new Set(rows.flatMap(Object.keys))].filter(k=>rows.some(r=>typeof r[k]!=='object'));const csv=[keys,...rows.map(r=>keys.map(k=>r[k]??''))].map(row=>row.map(x=>'"'+String(x).replaceAll('"','""')+'"').join(',')).join('\n');const url=URL.createObjectURL(new Blob([csv],{type:'text/csv'}));const a=document.createElement('a');a.href=url;a.download=name+'.csv';a.click();URL.revokeObjectURL(url);}
function CashBook({scanner,apiFetch,isLive}){
 const path='/scanners/'+STRATEGY_BY_ID[scanner].api_path;
 const {data:allData,error,busy,refresh}=useStrategySnapshot({path,apiFetch,isLive});
 const data=scanner==='monthlyOptionBuying'?optionBuyingVariant(allData):allData;
 const [tab,setTab]=useState('holdings'),[selected,setSelected]=useState(null),[showAll,setShowAll]=useState(false);
 const isDivergence=scanner==='divergenceScanner';const [filter,setFilter]=useState(()=>watchlistDefaults(scanner));
 useEffect(()=>{setTab(isDivergence?'watchlist':'holdings');setSelected(null);setFilter(watchlistDefaults(scanner));},[scanner,isDivergence]);
 const watch=list(data,['watchlist','rows']);const opened=list(data,['holdings','open_positions']);const closed=list(data,['closed_trades','closed_positions']);
 const initial=isDivergence?recentDivergenceRows(watch,filter.recentDays||14):tab==='watchlist'?watch:tab==='holdings'?opened:closed;
 const rows=useMemo(()=>isDivergence?initial.filter(r=>matchesDivergenceFilters(r,filter)):initial,[initial,isDivergence,filter]);
 const choose=React.useCallback(row=>setSelected(row),[]);useAutoDeskSelection(rows,selected,choose);
 const scalars=[...new Set(rows.flatMap(Object.keys))].filter(k=>rows.some(r=>r[k]!=null&&typeof r[k]!=='object'));
 const defaults=scanner==='monthlyOptionBuying'?MONTHLY.concat(tab==='closed_trades'?['exit_at','exit_price','exit_reason']:[]):isDivergence?['symbol','timeframe','side','divergence_label','divergence_stage','signal_at','strength_score','current_price','rsi']:tab==='watchlist'?(WATCH[scanner]||COMMON):scanner==='futuresMomentum'?['symbol','futures_contract','entry_at','futures_entry_price','futures_ltp',...(tab==='holdings'?['daily_change_pct']:[]),'quantity','unhedged_pnl_inr',...(tab==='closed_trades'?['exit_at','exit_price','exit_reason']:[])]:[...COMMON,...(tab==='closed_trades'?['exit_at','exit_price','exit_reason']:[])];
 const baseColumns=[...new Set([...defaults.filter(k=>k==='daily_change_pct'||scalars.includes(k)),...(showAll?scalars:[])])];
 const columns=scanner==='monthlyOptionBuying'?optionWeeklyColumns(baseColumns):baseColumns;
 const selection=selected?(isDivergence?divergenceChartSelection(selected):homeTradeSelection({...selected,_scannerId:scanner},scanner)):null;
 const total=rows.reduce((n,r)=>n+(Number(r.unhedged_pnl_inr??r.net_pnl??r.pnl_inr)||0),0);
 return <StrategyDeskContext.Provider value={{scanner,snapshot:data,error}}><TradingPanel className="liteResearch current panel" activity={isDivergence?undefined:{scanner,snapshot:data,view:tab,onView:setTab,openView:'holdings',scope:scanner}}><div className="panelHead"><div><h3>{STRATEGY_BY_ID[scanner].name}</h3><span className="scannerMetaLine">{data?.updated_at||data?.through||data?.report_date||'Awaiting prepared results'}</span></div><div className="liteAccountActions"><button onClick={()=>refresh()} disabled={busy}>{busy?'Refreshing…':'Refresh'}</button><button onClick={()=>download(rows,scanner)}>Download visible list</button><button onClick={()=>setShowAll(x=>!x)}>{showAll?'Compact columns':'All recorded fields'}</button></div></div>{error&&<p role="alert" className="priceNote warn">{error}</p>}{data?.message&&<p role="status" className="muted">{data.message}</p>}{scanner==='monthlyOptionBuying'&&<p className="scannerMetaLine">Weekly tier and score are context only. Entry selection still follows Monthly Momentum.</p>}
 {!isDivergence?<div className="stateTabs">{[['watchlist','Watchlist',watch],['holdings','Open positions',opened],['closed_trades','Closed positions',closed]].map(([key,label,rs])=><button key={key} className={tab===key?'selected':''} onClick={()=>{setTab(key);setSelected(null);}}>{label} <b>{rs.length}</b></button>)}{tab!=='watchlist'&&<span className={'pnlChip '+numericTone(total)}>P&L ₹{value(total)}</span>}</div>:<div className="watchlistFilters"><DivergenceStateSelect value={filter.status} onChange={status=>setFilter(f=>({...f,status}))}/><label>Side<select value={filter.side||'all'} onChange={e=>setFilter(f=>({...f,side:e.target.value}))}><option value="all">All</option><option value="long">Bullish / Long</option><option value="short">Bearish / Short</option></select></label><label>Signals<select value={filter.recentDays||14} onChange={e=>setFilter(f=>({...f,recentDays:e.target.value}))}><option value="14">Past 2 weeks</option><option value="21">Past 3 weeks</option></select></label></div>}
 <TradeDesk rows={rows} row={tradeViewRecord(selected)} chart={selection&&<Suspense fallback={<p>Loading chart…</p>}><StockChart api="/api" apiFetch={apiFetch} selected={selection} scanner={scanner} isLive={isLive}/></Suspense>}><div className="tableWrap"><SmartTable tableId={'lite:'+scanner+':'+tab} scannerChanges={isDivergence?{source:scanner,rows,at:data?.updated_at,status:data?.status}:undefined}><thead><tr>{columns.map(k=><th key={k}>{optionWeeklyHeader(k,tab==='watchlist')||LABELS[k]||k.replaceAll('_',' ')}</th>)}</tr></thead><tbody>{rows.map((row,i)=><tr key={rowIdentity(row)||i} tabIndex={0} className={selected===row?'selectedRow':''} onClick={()=>choose(row)} onKeyDown={e=>{if(e.key==='Enter')choose(row);}}>{columns.map(k=><td key={k} data-sort-value={row[k]} className={typeof row[k]==='number'&&/pnl|return|change/.test(k)?numericTone(row[k]):''}>{WEEKLY_RANKING_KEYS.includes(k)?<OptionWeeklyRanking row={row} field={k} watchlist={tab==='watchlist'}/>:k==='daily_change_pct'?<DailyChange row={row}/>:k.toLowerCase()==='symbol'?<strong>{value(row[k],k)}</strong>:value(row[k],k)}</td>)}</tr>)}</tbody></SmartTable>{!rows.length&&<p className="emptyState">{busy?'Loading saved data…':data?.reason||'No prepared records in this view yet. Connect the shared data account in Admin.'}</p>}</div></TradeDesk>
 {!isDivergence&&<ResearchSection><SavedResearch apiFetch={apiFetch} scanner={scanner}/></ResearchSection>}</TradingPanel></StrategyDeskContext.Provider>;
}
function SavedResearch({apiFetch,scanner}){
 const [data,setData]=useState(null),[error,setError]=useState(''),[mode,setMode]=useState('compounded'),[retry,setRetry]=useState(0);
 useEffect(()=>{let alive=true;setError('');apiFetch('/backtests/'+STRATEGY_BY_ID[scanner].api_path+'?mode='+mode).then(v=>{if(alive)setData(v);}).catch(e=>{if(alive)setError(e.message);});return()=>{alive=false;};},[scanner,apiFetch,mode,retry]);
 return <Suspense fallback={<p>Loading saved research…</p>}><Backtest result={data} title={STRATEGY_BY_ID[scanner].name} mode={mode} onModeChange={setMode} error={error} onRetry={()=>setRetry(n=>n+1)} onDownload={rows=>download(rows,scanner+'-research')}/></Suspense>;
}
function ResearchContent(props){const {scanner}=props;if(scanner==='weeklyMomentum12m')return <Weekly {...props}/>;if(scanner==='leaderPullback21')return <Leader {...props}/>;if(scanner==='weeklyOptionBuying')return <WeeklyOptions {...props}/>;if(scanner==='niftyEmaOtm')return <Ema {...props}/>;if(scanner==='priceActionOptions')return <PriceAction {...props}/>;if(scanner==='niftySupertrend')return <Options {...props}/>;return <CashBook key={scanner} {...props}/>;}

export default function LiteResearch(props){return <><Suspense fallback={null}><DemoControls {...props}/></Suspense><ResearchContent {...props}/></>;}
