import {terminalSourceCounts} from './terminalCounts.js';
import TerminalTierFilter from './TerminalTierFilter.jsx';
import {tierSelectionLabel} from './terminalTiers.js';
import {withWatchlistChanges} from './watchlistChanges.js';
import React,{lazy,Suspense,useEffect,useMemo,useRef,useState,useContext,useCallback,useLayoutEffect} from 'react';
import SetupBadge from './SetupBadge.jsx';
import {scannerAccent} from './terminalPresentation.js';
import SmartTable,{TablePreferencesContext} from './SmartTable.jsx';
import {useDisplayNames} from './displayNames.jsx';
import OperationsBoundary from './OperationsBoundary.jsx';
import TerminalMatches from './TerminalMatches.jsx';
import TerminalChangeControls from './TerminalChangeControls.jsx';
import {terminalActivity,terminalActivityData} from './terminalActivity.js';
import DeskIcon from './DeskIcon.jsx';
import TerminalDisclosure from './TerminalDisclosure.jsx';
import {combinedResearchSelection,terminalBoardSummary} from './terminalMatches.js';
import {createTerminalCache,formatTerminalValue as fmt,terminalBoardPath,terminalMembershipContext,terminalRefreshDue} from './terminalData.js';
import {readAnalysis,peekAnalysis} from './analysisSnapshots.js';
import './screenerTerminal.css';
import {terminalColumns,terminalCell,terminalName,terminalDisplayValue,terminalNumericValue,terminalSchemas} from './terminalColumns.js';
const ResearchDialog=lazy(()=>import('./TerminalResearchDialog.jsx'));
const observed=value=>value?new Date(value).toLocaleString('en-IN',{timeZone:'Asia/Kolkata',day:'2-digit',month:'short',hour:'2-digit',minute:'2-digit'}):'Not saved yet';
const tone=value=>value==null?'muted':value>0?'positive':value<0?'negative':'';
function ColumnValue({column,row,value}){
 return <span className={column.numeric?'terminalNumericValue':'terminalCellText'}>{column.key==='watchlist:EMA matches'&&value?<span className="terminalEmaMatches">{String(value).split(' · ').map(label=><SetupBadge key={label} source="emaScanner" value={label}/>)}</span>:column.badge&&value?<SetupBadge value={value} source={row.source_id}/>:column.key==='tier'&&value?<span className={`terminalSetupTag terminalSetupTag--${({Leadership:'amber',Trend:'teal',Choppy:'violet',Noise:'neutral'})[value]||'neutral'}`}>{value}</span>:column.key==='rs_rating'?<span className={`pnlChip ${value>=70?'positive':''}`} title={row.rs_as_of?`Saved RS rating · ${row.rs_as_of}`:'No saved rating date available'}>{fmt(value,0)}</span>:terminalDisplayValue(value,column)}</span>;
}
function StockRsFilters({scope='Terminal',market,rsAbove,onMarketChange,onRsChange}){
 return <><label className="terminalUniverse terminalStockType terminalFilterControl" data-active={market!=='all'||undefined}>Stocks <select aria-label={`${scope} stock type`} value={market} onChange={e=>onMarketChange(e.target.value)}><option value="all">All stocks</option><option value="cash">Cash only (non-F&amp;O)</option><option value="fno">F&amp;O only</option></select></label><label className="terminalUniverse terminalRsFilter terminalFilterControl" data-active={rsAbove!==''||undefined}>RS <select aria-label={`${scope} RS filter`} value={rsAbove} onChange={e=>onRsChange(e.target.value)}><option value="">All ratings</option>{[70,80,85,90,95].map(value=><option key={value} value={value}>{`RS > ${value}`}</option>)}</select></label></>;
}
function TerminalFilterBar({label,activeCount,children}){
 return <div className="watchlistFilters terminalFilterBar" role="group" aria-label={label}><strong className="terminalFilterHeading"><svg aria-hidden="true" width="16" height="16" viewBox="0 0 16 16" fill="none" stroke="currentColor" strokeWidth="1.6"><path d="M2 3h12L9.5 8v4L6.5 14V8Z"/></svg>Filters{activeCount>0&&<b className="pnlChip">{activeCount} active</b>}</strong>{children}</div>;
}
function WatchlistCard({card:currentCard,name,onFocus,onChoose,onPage,onSize,scrolls,focused,onEmaFilter,stockFilters,onActivity,onClearActivity}){
 const [older,setOlder]=useState(false),past=currentCard.last_complete,card=!currentCard.activity_kind&&older&&currentCard.status==='partial'&&past?{...currentCard,...past,rows:past.rows,total:past.rows.length,status:'historical',coverage_message:`Last complete watchlist · ${past.as_of}. Current progress is available in Current verified matches.`,changes:null,page_size:'all',has_more:false,offset:0}:currentCard;
 const activeFilterCount=(card.source.id==='emaScanner'?Number(!!card.filters?.period)+Number(!!card.filters?.state&&card.filters.state!=='all'):0);
 const source=card.source,unit=!card.activity_kind&&source.id==='ibrScanner'?'setups':'stocks',fixed=card.activity_kind?null:source.fixed_limit,scroll=useRef(null),columns=terminalColumns(card),all=card.page_size==='all',pageSize=all?0:card.page_size||20,visibleCount=card.activity_kind?new Set(card.rows.map(row=>row.symbol)).size:card.rows.length;
 useLayoutEffect(()=>{if(scroll.current)scroll.current.scrollTop=scrolls.current.get(source.id)||0;},[source.id,card.offset,card.page_size]);
 return <article className={`current panel terminalWatchlistCard ${focused?'terminalWatchlistFocused':''}`} data-source={source.id}><div className="panelHead"><div><h3><button className="terminalCardTitle" title={terminalSchemas[source.id]?.description} onClick={()=>onFocus(source.id)}>{name}</button></h3><p className="scannerMetaLine">{card.total} {unit} · {card.activity_kind==='dropped'?'Previous watchlist':'Latest saved'} {observed(card.source_at)}{source.id==='momentumLeaders'?` · ${card.available_sources}/${card.source_count} watchlists`:''}</p></div><span className="pnlChip">Cash</span></div>{!currentCard.activity_kind&&currentCard.status==='partial'&&past&&<div className="stateTabs"><button aria-pressed={!older} onClick={()=>setOlder(false)}>Current verified matches</button><button aria-pressed={older} onClick={()=>setOlder(true)}>Last complete · {past.as_of}</button></div>}
 {source.id==='emaScanner'&&<TerminalFilterBar label={source.id==='emaScanner'?'EMA screener filters':`${source.name} filters`} activeCount={activeFilterCount}>{source.id==='emaScanner'&&<><label className="terminalFilterControl" data-active={!!card.filters?.period||undefined}>EMA<select aria-label="EMA period" value={card.filters?.period||0} onChange={e=>onEmaFilter('period',Number(e.target.value))}><option value={0}>All · 10 / 20 / 50</option>{[10,20,50].map(p=><option key={p} value={p}>EMA {p}</option>)}</select></label><label className="terminalFilterControl" data-active={!!card.filters?.state&&card.filters.state!=='all'||undefined}>Show<select aria-label="EMA match type" value={card.filters?.state||'all'} onChange={e=>onEmaFilter('state',e.target.value)}><option value="all">Near or bounce</option><option value="near">Within ±1%</option><option value="bounce">Bullish bounce</option></select></label></>}</TerminalFilterBar>}
 {terminalSchemas[source.id]?.note&&<p className="scannerMetaLine">{terminalSchemas[source.id].note}</p>}
 {card.coverage&&<p className="scannerMetaLine">Session {card.coverage.as_of} · {card.coverage.evaluated??0}/{card.coverage.universe_total??card.coverage.eligible??0} evaluated · {card.coverage.pending_count??0} awaiting data{card.coverage.last_complete_session?` · Last complete ${card.coverage.last_complete_session}`:''}</p>}
 {card.coverage_message&&<p className="scannerMetaLine" role="status">{card.coverage_message}</p>}
 {!!card.rows.length&&card.inspection_message&&<p className="scannerMetaLine" role="status">{card.inspection_message}</p>}
 <TerminalChangeControls cards={[currentCard]} selected={currentCard.activity_kind} onChange={kind=>{setOlder(false);onActivity(kind,currentCard);}} onClear={()=>{setOlder(false);onClearActivity();}}/>
 <div className="tableWrap terminalCardScroll" ref={scroll} onScroll={e=>scrolls.current.set(source.id,e.currentTarget.scrollTop)}><SmartTable tableId={`TerminalCard:v3:${source.id}`} defaultSort={source.id==='emaScanner'?{column:'Signal time',direction:'desc'}:null} paginate={false} ><thead><tr><th>Stock</th>{columns.map(column=><th key={column.key} className={column.numeric?'terminalNumeric':'terminalText'} data-column={column.key} title={column.help}>{column.label}</th>)}</tr></thead><tbody>{card.rows.map(row=><tr key={row.id} data-record-id={row.id} data-symbol={row.symbol} className={row.activity_kind==='dropped'?'activityMatched--dropped':''} tabIndex={0} onClick={e=>onChoose(card,row,e)} onKeyDown={e=>{if(e.key==='Enter'&&e.target===e.currentTarget){e.preventDefault();onChoose(card,row,e);}}}><td data-sort-value={row.symbol}><button className="terminalStockLink" aria-label={`Research ${row.symbol}`} title={[row.company,row.sector].filter(Boolean).join(' · ')}><strong>{row.stock_type==='F&O'&&<span className="terminalFnoMark" title="F&O stock" aria-label="F&O stock">★ </span>}{row.symbol}</strong></button>{row.activity_kind==='dropped'?<span className="pnlChip activityBadge">Dropped</span>:card.changes?.new_symbols?.includes(row.symbol)&&<span className="pnlChip activityBadge terminalNewBadge">New</span>}{row.archived_setup_missing&&<small className="terminalStockMeta">Previous setup not saved</small>}</td>{columns.map(column=>{const value=terminalCell(row,column.key);return <td key={column.key} data-sort-value={column.sortKey?row[column.sortKey]:value} data-column={column.key} className={`${column.numeric?'terminalNumeric':'terminalText'} ${column.signed?tone(terminalNumericValue(value)):''}`} title={value==null?'Not recorded in this saved watchlist':column.help?`${column.help}${column.key.startsWith('watchlist:')?` · Saved pattern ${observed(card.source_at)}`:['tier','score'].includes(column.key)?(row.score_as_of?` · Weekly ranking ${row.score_as_of}`:''):column.key==='rs_rating'?(row.rs_as_of?` · RS ${row.rs_as_of}`:''):(row.metrics_as_of?` · Cash data through ${row.metrics_as_of}`:'')}`:column.numeric?undefined:String(value)}><ColumnValue column={column} row={row} value={value}/></td>;})}</tr>)}</tbody></SmartTable></div>
 {!!card.missing_sources?.length&&<p className="scannerMetaLine" role="status">Some permitted watchlists are unavailable: {card.missing_sources.join(', ')}.</p>}{source.signal_instrument==='futures'&&<p className="scannerMetaLine">Saved futures setup · underlying Cash chart</p>}
 {!card.rows.length&&<p className="emptyState">{card.reason||'No stocks in this prepared watchlist match the selected index and search.'}</p>}
 <div className="terminalPagination">{fixed?<span>Top {card.rows.length} of {card.matching_total??card.total} matching stocks · RS ranking</span>:<><label className="terminalPageSize">Show <select aria-label={`Stocks per page for ${source.name}`} value={card.page_size||20} onChange={e=>onSize(source.id,e.target.value==='all'?'all':Number(e.target.value))}>{(card.activity_kind?[20,50,100]:[20,50,100,'all']).map(size=><option key={size} value={size}>{size==='all'?`All matching ${unit}`:`${size} ${unit}`}</option>)}</select></label><button disabled={all||!card.offset} onClick={()=>onPage(source.id,Math.max(0,card.offset-pageSize))}>Previous</button><span>{all?`All ${card.total} matching ${unit}`:card.rows.length?`${card.offset+1}–${card.offset+visibleCount} of ${card.total}`:`${card.total} ${unit}`}</span><button disabled={all||!card.has_more} onClick={()=>onPage(source.id,card.offset+pageSize)}>Next</button></>}</div></article>;
}
export default function ScreenerTerminal({apiFetch,isLive}){
 const naming=useDisplayNames(),user=useContext(TablePreferencesContext);
 const initialOptions={combined:true};
 const initialKey=JSON.stringify(['nifty500','','','',{}, {},'all',0,'all',true,0,20,'all']);
 const initial=useMemo(()=>({sources:peekAnalysis(apiFetch,'/screeners/terminal/sources'),board:withWatchlistChanges(apiFetch,peekAnalysis(apiFetch,terminalBoardPath(initialOptions)),['nifty500','',''])}),[apiFetch,user]);
 const [sources,setSources]=useState(()=>initial.sources?.sources||initial.board?.cards?.map(c=>c.source)||[]);
 const [universe,setUniverse]=useState('nifty500'),[market,setMarket]=useState('all'),[rsAbove,setRsAbove]=useState('');
 const [focused,setFocused]=useState(''),[view,setView]=useState('table'),[matchOffset,setMatchOffset]=useState(0),[matchLimit,setMatchLimit]=useState(20);
 const [data,setData]=useState(()=>initial.board?{...initial.board,key:initialKey}:null),[busy,setBusy]=useState(true),[error,setError]=useState('');
 const [query,setQuery]=useState(''),[search,setSearch]=useState(''),[pages,setPages]=useState({}),[sizes,setSizes]=useState({});
 const [activity,setActivity]=useState(null);
 const [selection,setSelection]=useState(null);
 const [emaPeriod,setEmaPeriod]=useState(0),[emaState,setEmaState]=useState('all'),[momentumTier,setMomentumTier]=useState('all');
 const cache=useMemo(()=>createTerminalCache(),[user]),researchCache=useMemo(()=>new Map(),[user]);
 const states=useRef(new Map(initial.board?[[initialKey,initial.board]]:[])),refresh=useRef(null),scrolls=useRef(new Map()),opener=useRef(null),opened=useRef(false),lastCheck=useRef(0);
 opened.current=!!selection;
 useEffect(()=>{
  const controller=new AbortController();let alive=true;
  readAnalysis(apiFetch,'/screeners/terminal/sources',{signal:controller.signal}).then(result=>{if(alive)setSources((result.sources||[]).filter(s=>s.group==='cash'));}).catch(e=>{if(alive&&e.name!=='AbortError')setError('Watchlist sources unavailable. Showing saved sources while the connection recovers.');});
  return()=>{alive=false;controller.abort();cache.clear();researchCache.clear();};
 },[apiFetch,cache,researchCache]);
 useEffect(()=>{const timer=setTimeout(()=>{setSearch(query);setPages({});setMatchOffset(0);setActivity(null);},250);return()=>clearTimeout(timer);},[query]);
 const combined=view==='table'&&!focused;
 const available=sources,ids=available.filter(s=>!focused||s.id===focused).map(s=>s.id);
 const offsets=Object.fromEntries(Object.entries(pages).filter(([id])=>ids.includes(id))),pageSizes=Object.fromEntries(Object.entries(sizes).filter(([id])=>ids.includes(id)));
 const activityOffset=combined?matchOffset:pages[focused]||0,activityLimit=combined?matchLimit:Number(sizes[focused])||20;
 const detailSymbols=activity?activity.symbols.slice(activityOffset,activityOffset+activityLimit):null;
 const key=JSON.stringify([universe,rsAbove,focused,search,offsets,pageSizes,market,emaPeriod,emaState,combined,matchOffset,matchLimit,momentumTier,...(activity?[activity.kind,detailSymbols]:[])]);
 useEffect(()=>{
  const options={universe,market,rsAbove,focused,search,offsets,pageSizes,emaPeriod,emaState,combined,matchOffset,matchLimit,detailSymbols,momentumTier};
  const controller=new AbortController();let alive=true,pending=false,current=states.current.get(key)||peekAnalysis(apiFetch,terminalBoardPath(options));
  setData(current?{...current,key}:null);setError('');
  const load=async(force=false)=>{
   if(pending)return;pending=true;setBusy(true);
   try{
    const path=terminalBoardPath({...options,force,version:!force?current?.version:''});
    const result=await readAnalysis(apiFetch,path,{signal:controller.signal,force});
    if(!alive)return;
    const value=withWatchlistChanges(apiFetch,result,terminalMembershipContext(universe,rsAbove,search,market));
    if(value.status!=='unchanged'){
     current=value;if(!focused)setSources((value.cards||[]).map(card=>card.source));
     states.current.delete(key);states.current.set(key,value);while(states.current.size>3)states.current.delete(states.current.keys().next().value);
     setData({...value,key});
    }
    lastCheck.current=Date.now();setError('');
   }catch(e){lastCheck.current=Date.now();if(alive&&e.name!=='AbortError')setError(current?'Watchlist update unavailable. Showing the last saved results for these filters.':'Prepared watchlists could not be loaded. Use Refresh to retry.');}
   finally{pending=false;if(alive)setBusy(false);}
  };
  refresh.current=load;if(!document.hidden)void load();
  const timer=setInterval(()=>{if(!opened.current&&terminalRefreshDue(current)&&Date.now()-lastCheck.current>=((current?.refresh?.minimum_seconds||900)*1000))void load();},60000);
  const visible=()=>{if(!document.hidden&&!opened.current&&(!lastCheck.current||terminalRefreshDue(current)&&Date.now()-lastCheck.current>=((current?.refresh?.minimum_seconds||900)*1000)))void load();};
  document.addEventListener('visibilitychange',visible);
  return()=>{alive=false;controller.abort();clearInterval(timer);document.removeEventListener('visibilitychange',visible);refresh.current=null;};
 },[key,apiFetch,isLive]);
 const rawShown=data?.key===key?data:null,shown=terminalActivityData(rawShown,activity,activityOffset,activityLimit),cards=shown?.cards||[],summary=terminalBoardSummary(rawShown),counts=terminalSourceCounts(rawShown);
 const activityCards=rawShown?.cards||activity?.baseCards||cards;
 useEffect(()=>{if(!activity||!rawShown||activity.kind==='dropped'&&rawShown.cards.some(card=>card.status==='partial'||card.changes?.dropped_paused))return;const latest=terminalActivity(rawShown.cards,activity.kind);if(JSON.stringify(latest.symbols)!==JSON.stringify(activity.symbols))setActivity({...latest,baseCards:rawShown.cards});},[rawShown,activity]);
 const choose=useCallback((card,row,event,groupRows)=>{
  opener.current=event.target.closest('button')||event.currentTarget;
  const byId=new Map(card.rows.map(r=>[r.id,r]));
  const ordered=groupRows||[...event.currentTarget.closest('tbody').rows].map(r=>byId.get(r.dataset.recordId)).filter(Boolean);
  const index=ordered.findIndex(r=>r.id===row.id);
  setSelection(card.combined?combinedResearchSelection(ordered,index):{source:card.source,rows:ordered,index});
 },[]);
 const close=useCallback(()=>{setSelection(null);requestAnimationFrame(()=>opener.current?.focus({preventScroll:true}));if(Date.now()-lastCheck.current>=((data?.refresh?.minimum_seconds||900)*1000)&&terminalRefreshDue(data))void refresh.current?.();},[data]);
 const resetPage=()=>{setPages({});setMatchOffset(0);scrolls.current.clear();};
 const changeMarket=value=>{setActivity(null);setMarket(value);resetPage();};
 const changeRs=value=>{setActivity(null);setRsAbove(value);resetPage();};
 const focusSource=id=>{setActivity(null);if(id!=='momentumLeaders')setMomentumTier('all');setFocused(id);resetPage();};
 const changeTier=value=>{setActivity(null);setMomentumTier(value);setFocused('momentumLeaders');setView('table');resetPage();};
 const resetFilters=()=>{setActivity(null);setUniverse('nifty500');setMarket('all');setRsAbove('');setQuery('');setFocused('');setEmaPeriod(0);setEmaState('all');setMomentumTier('all');resetPage();};
 const clearActivity=()=>{setActivity(null);resetPage();};
 const chooseActivity=(kind,card)=>{const base=card?[activityCards.find(item=>item.source.id===card.source.id)||card]:activityCards;setActivity({...terminalActivity(base,kind),baseCards:base});if(card){setFocused(card.source.id);setView('table');}resetPage();};
 const activeFilters=Number(universe!=='nifty500')+Number(market!=='all')+Number(rsAbove!=='')+Number(!!query)+Number(!!focused)+Number(!!emaPeriod)+Number(emaState!=='all')+Number(momentumTier!=='all');
 return <section className="screenerTerminal terminalDesk" aria-label="Terminal">
  <header className="terminalDeskHeading screenerViewToolbar"><div className="terminalDeskStatus"><div className="stateTabs terminalLayoutButtons" role="group" aria-label="Terminal results layout"><button className={view==='table'?'selected':''} aria-pressed={view==='table'} onClick={()=>{setActivity(null);setView('table');resetPage();}}>Results table</button><button className={view==='cards'?'selected':''} aria-pressed={view==='cards'} onClick={()=>{setActivity(null);setView('cards');resetPage();}}>Scanner cards</button></div><span className={`pnlChip ${summary.incomplete?'terminalCoverageWarning':''}`}>{summary.incomplete?`${summary.incomplete} ${summary.incomplete===1?'scanner':'scanners'} awaiting data`:'Saved watchlists'}</span><span className="scannerMetaLine">Latest saved {observed(summary.latest)}</span><button disabled={busy} onClick={()=>refresh.current?.(true)}>{busy?'Checking…':'Refresh'}</button></div></header>
  <div className="terminalDeskMetrics" aria-label="Screener summary">
   {[['Stocks',shown?summary.stocks:'—','Unique matching symbols'],['Saved setups',shown?summary.setups:'—','Stocks can match several scanners'],['Scanners',available.length,'Available for your login'],['Coverage',shown?`${summary.scanners-summary.incomplete} / ${summary.scanners}`:'—',summary.incomplete?'Complete scanner snapshots':'All snapshots prepared']].map(([label,value,hint])=><div className="metricCard" key={label}><span>{label}</span><strong>{value}</strong><small>{hint}</small></div>)}
  </div>
  <TerminalDisclosure className="current panel terminalDeskControls" label="Filters" summary={<><span className="pnlChip">{activeFilters} active</span><span className="terminalMobileFilterSummary">{({nifty500:'Nifty 500',nifty100:'Nifty 100',nifty50:'Nifty 50'})[universe]} · {market==='all'?'All stocks':market==='fno'?'F&O only':'Cash only'}{rsAbove!==''?` · RS > ${rsAbove}`:''}{momentumTier!=='all'?` · ${tierSelectionLabel(momentumTier)}`:''}</span></>}>
   <div className="terminalFilterBar terminalDeskFilters" role="group" aria-label="Terminal filters"><strong className="terminalFilterHeading">Filters{activeFilters>0&&<b className="pnlChip">{activeFilters} active</b>}</strong>
    <label className="terminalUniverse terminalFilterControl" data-active={universe!=='nifty500'||undefined}>Index <select aria-label="Terminal index universe" value={universe} onChange={e=>{setActivity(null);setUniverse(e.target.value);resetPage();}}><option value="nifty500">Nifty 500</option><option value="nifty100">Nifty 100</option><option value="nifty50">Nifty 50</option></select></label>
    {available.some(source=>source.id==='momentumLeaders')&&(!focused||focused==='momentumLeaders')&&<TerminalTierFilter value={momentumTier} onChange={changeTier}/>}
    <StockRsFilters market={market} rsAbove={rsAbove} onMarketChange={changeMarket} onRsChange={changeRs}/><label className="terminalUniverse terminalMobilePattern terminalFilterControl">Pattern<select aria-label="Terminal pattern" value={focused} onChange={e=>focusSource(e.target.value)}><option value="">All scanners</option>{available.map(source=><option key={source.id} value={source.id}>{terminalName(source,naming)}{counts[source.id]!=null?` (${counts[source.id]})`:''}</option>)}</select></label><label className="terminalUniverse terminalMobilePattern terminalFilterControl">View<select aria-label="Terminal results view" value={view} onChange={e=>{setActivity(null);setView(e.target.value);resetPage();}}><option value="table">Results table</option><option value="cards">Scanner cards</option></select></label>
    <label className="terminalSearch"><span>Search</span><input type="search" aria-label="Search Terminal watchlists" placeholder="Stock symbol…" value={query} onChange={e=>setQuery(e.target.value)}/></label>
    {activeFilters>0&&<button onClick={resetFilters}>Reset filters</button>}
   </div>
   {!!available.length&&<div className="stateTabs terminalStrategyChips terminalPatternFilters" aria-label="Scanner pattern filters"><button className={!focused?'selected':''} aria-pressed={!focused} onClick={()=>focusSource('')}><span>All scanners</span><b>{!focused&&shown?summary.stocks:'All'}</b></button>{available.map(source=><button key={source.id} className={`${focused===source.id?'selected ':''}scannerAccent scannerAccent--${scannerAccent(source.id)}`} aria-pressed={focused===source.id} title={terminalSchemas[source.id]?.description} onClick={()=>focusSource(source.id)}><span>{terminalName(source,naming)}</span><b>{counts[source.id]??'—'}</b></button>)}</div>}

  </TerminalDisclosure>
  {error&&<p className="priceNote" role="status">{error}</p>}
  {!available.length&&!busy&&!error&&<p className="emptyState">No Cash scanners are enabled for this login.</p>}
  {busy&&!shown&&<div className="current panel terminalLoading" role="status">Loading prepared watchlists…</div>}
  {combined&&shown?.matches?<TerminalMatches data={shown} busy={busy} onChoose={choose} activityCards={activityCards} activityKind={activity?.kind} onActivity={chooseActivity} onClearActivity={clearActivity} scrolls={scrolls} onPage={offset=>{scrolls.current.set('combined',0);setMatchOffset(offset);}} onSize={size=>{setMatchLimit(size);setMatchOffset(0);scrolls.current.set('combined',0);}}/>:
   <div className={`terminalWatchlistGrid ${focused?'terminalWatchlistGridFocused':''}`} aria-busy={busy}>{cards.map(card=><WatchlistCard key={card.source.id} card={card} name={terminalName(card.source,naming)} focused={!!focused} onActivity={chooseActivity} onClearActivity={clearActivity} stockFilters={{market,rsAbove,onMarketChange:changeMarket,onRsChange:changeRs}} onEmaFilter={(field,value)=>{if(field==='period')setEmaPeriod(value);else setEmaState(value);setActivity(null);resetPage();}} onFocus={focusSource} onChoose={choose} onPage={(id,offset)=>{scrolls.current.set(id,0);setPages(old=>({...old,[id]:offset}));}} onSize={(id,size)=>{if(size==='all')setFocused(id);scrolls.current.set(id,0);setSizes(old=>({...old,[id]:size}));setPages(old=>({...old,[id]:0}));}} scrolls={scrolls}/>)}</div>}
  {shown&&<details className="current panel terminalCoverage"><summary><span className="terminalCoverageDisclosure"><DeskIcon name="next"/></span>Scanner coverage <span className="pnlChip">{summary.incomplete?`${summary.incomplete} need data`:'Prepared results'}</span><span className="scannerMetaLine">{shown.refresh?.message||'Stored watchlists; no strategy evaluation is launched here.'}</span></summary><div className="terminalCoverageGrid">{activityCards.map(card=><div key={card.source.id}><button className="terminalCardTitle" onClick={()=>focusSource(card.source.id)}>{terminalName(card.source,naming)}</button><strong>{card.total} matches</strong>{card.changes&&<div className="terminalCoverageActions"><button onClick={()=>chooseActivity('new',card)}>New {card.changes.new_symbols?.length||0}</button><button disabled={card.status==='partial'||card.changes.dropped_paused} onClick={()=>chooseActivity('dropped',card)}>{card.changes.dropped_paused?'Dropped comparison paused':`Dropped ${card.changes.dropped_symbols?.length||0}`}</button></div>}<p className="scannerMetaLine">{card.coverage?`${card.coverage.evaluated??0} / ${card.coverage.universe_total??card.coverage.eligible??0} evaluated · ${card.coverage.pending_count??0} awaiting data`:observed(card.source_at)}</p>{(card.coverage_message||card.reason)&&<p className="scannerMetaLine">{card.coverage_message||card.reason}</p>}</div>)}</div></details>}
  {selection&&<OperationsBoundary source="terminal:research" label="Stock research"><Suspense fallback={<p role="status">Loading stock research…</p>}><ResearchDialog apiFetch={apiFetch} selection={selection} onSelect={index=>setSelection(old=>({...old,index}))} onMatch={match=>setSelection(old=>{const entries=[...old.entries];entries[old.index]={...match,matches:entries[old.index].matches};return {...old,entries};})} onClose={close} isLive={isLive} cache={cache} researchCache={researchCache}/></Suspense></OperationsBoundary>}
 </section>;
}
