import SmartTable,{TablePreferencesContext} from './SmartTable.jsx';
import {savedRsView} from './deskPresentation.js';
import RsDataContext,{RsDataContextTarget} from './RsDataContext.jsx';
import RsToday from './RsToday.jsx';
import RsTradingShortlist from './RsTradingShortlist.jsx';
import {readAnalysis} from './analysisSnapshots';
import {useDisplayNames} from './displayNames';
import React, {useContext,useEffect, useRef, useState, lazy, Suspense} from 'react';
import './gannResearch.css';
import RotationMonitor from './RotationMonitor';
import GroupPerformance from './GroupPerformance';
import StrengthRanking from './StrengthRanking';
import RsOverview from './RsOverview';
import {RS_VIEW_TABS} from './relativeStrengthViews.js';
import {RS_BENCHMARKS} from './rsBenchmarks.js';

const RelativeStrengthGuide=lazy(()=>import('./RelativeStrengthGuide'));

const day = d => new Intl.DateTimeFormat('en-CA', {timeZone: 'Asia/Kolkata', year: 'numeric', month: '2-digit', day: '2-digit'}).format(d);
const num = (n, d=2) => n == null ? '—' : Number(n).toFixed(d);
const pctClass = v => v == null ? '' : v > 0 ? 'pos' : v < 0 ? 'neg' : '';
const ratioClass = v => v == null ? '' : v > 1 ? 'pos' : v < 1 ? 'neg' : '';
const title = s => s[0].toUpperCase() + s.slice(1);
const isMapped = s => s && s !== 'Unclassified';
const options = (rows, key) => [...new Set(rows.map(r => r[key]).filter(isMapped))].sort();
const order = (rows, key, name='symbol') => [...rows].sort((a, b) => (b[key] ?? -Infinity) - (a[key] ?? -Infinity) || String(a[name]).localeCompare(String(b[name])));
const textKeys = new Set(['symbol', 'sector', 'industry', 'status', 'classification_status', 'sector_peer_status', 'industry_peer_status']);
const countKeys = new Set(['count', 'above_rs1', 'sector_peer_count', 'industry_peer_count']);

function cell(row, key) {
  const value = row[key];
  if (textKeys.has(key)) return value || '—';
  return num(value, countKeys.has(key) ? 0 : key.startsWith('rs_') && !key.endsWith('_pct') ? 3 : 2);
}

function DataTable({rows, columns, rowKey='symbol',scannerChanges}) {
  return <div className="tableWrap"><SmartTable tableId="RelativeStrength:1" scannerChanges={scannerChanges}>
    <thead><tr>{columns.map(([key, label]) => <th key={key}>{label}</th>)}</tr></thead>
    <tbody>{rows.map(row => <tr key={row[rowKey]} className={row.rs_ratio > 1 ? 'rsAbove1' : ''}>
      {columns.map(([key, , color]) => <td key={key} className={color ? color(row[key]) : ''}
        title={key === 'rs_vs_industry' ? row.industry_peer_status : key === 'rs_vs_sector' ? row.sector_peer_status : key === 'industry' ? row.basic_industry : undefined}>
        {cell(row, key)}
      </td>)}
    </tr>)}</tbody>
  </SmartTable>{!rows.length && <p className="muted">No stocks match these filters.</p>}</div>;
}

function GroupSelect({label, value, onChange, values}) {
  return <label>{label}<select aria-label={label} value={value} onChange={e => onChange(e.target.value)}>
    <option value="">All {label.toLowerCase() === 'industry' ? 'industries' : 'sectors'}</option>
    {values.map(s => <option key={s} value={s}>{s}</option>)}
  </select></label>;
}

function Overview({result, onDrilldown}) {
  const chips = [
    ['stocks with data', `${result.available} / ${result.total}`, 'stocks', 'available'],
    ['stocks above RS 1', result.above_rs1, 'stocks', 'above1'],
    ['leading sectors', result.leading_sectors, 'sector', 'leading'],
    ['lagging sectors', result.lagging_sectors, 'sector', 'lagging'],
    ['leading industries', result.leading_industries ?? 0, 'industry', 'leading'],
    ['lagging industries', result.lagging_industries ?? 0, 'industry', 'lagging'],
  ];
  return <div className="rsOverview">{chips.map(([label, value, tab, filter]) => <button key={label}
    className={`rsStatChip${tab ? ' rsStatClickable' : ''}${filter === 'leading' || filter === 'above1' ? ' rsStatHighlight' : ''}`}
    disabled={!tab} onClick={() => onDrilldown(tab, filter)}>
    <span className="rsStatValue">{value}</span><span className="rsStatLabel">{label}</span>
  </button>)}</div>;
}

function GroupSummary({rows, dimension, drillFilter, onClearDrill, onCompare}) {
  const sort = 'median_rs_ratio';
  const [query, setQuery] = useState('');
  const [sector, setSector] = useState('');
  const visible = order(rows.filter(r => (!drillFilter || r.strength === drillFilter)
    && (!sector || r.sector === sector) && (!query || r[dimension].toLowerCase().includes(query.toLowerCase()))), sort, dimension);
  return <div>
    <div className="watchlistFilters">
      <label>Search<input placeholder={title(dimension)} value={query} onChange={e => setQuery(e.target.value)}/></label>
      {dimension === 'industry' && <GroupSelect label="Sector" value={sector} onChange={setSector} values={options(rows, 'sector')}/>}

      {drillFilter && <button onClick={onClearDrill}>Showing {drillFilter} · Clear</button>}
    </div>

    <div className="tableWrap"><SmartTable tableId="RelativeStrength:2"><thead><tr>
      <th>{title(dimension)}</th>{dimension === 'industry' && <th>Sector</th>}<th>Status</th><th>Stocks</th><th>Above RS 1</th>
      <th>Median return %</th><th>RS vs Nifty 50</th><th>RS vs Nifty 50 %</th><th>RS vs Nifty 500 %</th>
    </tr></thead><tbody>{visible.map(r => <tr key={r[dimension]}>
      <td><button className="rsGroupLink" onClick={() => onCompare(r[dimension])}>{r[dimension]}</button></td>
      {dimension === 'industry' && <td>{r.sector}</td>}
      <td className={r.strength === 'leading' ? 'pos' : r.strength === 'lagging' ? 'neg' : 'muted'}>{title(r.strength)}</td>
      <td>{r.count}</td><td>{r.above_rs1}</td><td className={pctClass(r.median_stock_return_pct)}>{num(r.median_stock_return_pct)}</td>
      <td className={ratioClass(r.median_rs_ratio)}>{num(r.median_rs_ratio, 3)}</td>
      <td className={pctClass(r.rs_vs_nifty50_pct)}>{num(r.rs_vs_nifty50_pct)}</td><td className={pctClass(r.rs_vs_nifty500_pct)}>{num(r.rs_vs_nifty500_pct)}</td>
    </tr>)}</tbody></SmartTable>{!visible.length && <p className="muted">No groups match these filters.</p>}</div>
  </div>;
}

function PeerMatrix({rows, dimension, group, summary, query,at,universe}) {
  const peers = order(rows.filter(r => r[dimension] === group && r.status === 'Available'), 'stock_return_pct');
  const index = dimension === 'sector' && summary?.index_return_pct != null
    ? {symbol: summary.index_name, growth: 1 + summary.index_return_pct / 100} : null;
  const columns = [...(index ? [index] : []), ...peers.map(r => ({symbol: r.symbol, growth: 1 + r.stock_return_pct/100}))];
  const shown = peers.filter(r => !query || r.symbol.toLowerCase().includes(query.toLowerCase()));
  return <div>
    <h3>{group}{dimension === 'industry' && summary?.sector ? ` · ${summary.sector}` : ''}</h3>

    <div className="tableWrap"><SmartTable tableId="RelativeStrength:3" scannerChanges={{source:'rs:peer-matrix',context:[universe,dimension,group,query],rows:shown,at}} className="rsMatrix"><thead><tr><th>Stock</th><th>Return %</th>
      {columns.map(c => <th key={c.symbol} className={c === index ? 'rsMatrixIndex' : ''}>{c.symbol}</th>)}<th>Peers beaten</th>
    </tr></thead><tbody>{shown.map(row => {
      const cells = columns.map(c => c.symbol === row.symbol ? null : (1+row.stock_return_pct/100)/c.growth);
      const beaten = cells.filter(v => v != null && v > 1).length;
      const lost = cells.filter(v => v != null && v < 1).length;
      const shade = v => v == null ? '' : v < 1 && lost <= beaten ? ' rsCellLag' : v > 1 && beaten <= lost ? ' rsCellLead' : '';
      return <tr key={row.symbol}><td><strong>{row.symbol}</strong></td><td className={pctClass(row.stock_return_pct)}>{num(row.stock_return_pct)}</td>
        {cells.map((v, i) => <td key={columns[i].symbol} className={ratioClass(v)+shade(v)}>{num(v, 3)}</td>)}
        <td>{beaten} / {Math.max(0, columns.length-1)}{index ? ' incl. index' : ''}</td></tr>;
    })}</tbody></SmartTable></div>
    {!shown.length && <p className="muted">No stocks match this group and search.</p>}
  </div>;
}

function PeerComparison({rows, summary, dimension, group, onGroupChange,at,universe}) {
  const [query, setQuery] = useState('');
  const sort = `rs_vs_${dimension}`;
  const visible = order(rows.filter(r => r.status === 'Available' && (!query || r.symbol.toLowerCase().includes(query.toLowerCase()))), sort);
  return <div>
    <div className="watchlistFilters">
      <label>Search<input placeholder="Stock symbol" value={query} onChange={e => setQuery(e.target.value)}/></label>
      <GroupSelect label={title(dimension)} value={group} onChange={onGroupChange} values={options(rows, dimension)}/>

    </div>
    {group ? <PeerMatrix at={at} universe={universe} rows={rows} dimension={dimension} group={group} summary={summary.find(r => r[dimension] === group)} query={query}/> : <>

      <DataTable scannerChanges={{source:'rs:peer-comparison',context:[universe,dimension,query],rows:visible,at}} rows={visible} columns={[
        ['symbol', 'Stock'], ['sector', 'Sector'], ['industry', 'Industry'], ['stock_return_pct', 'Return %', pctClass],
        [`${dimension}_peer_count`, 'Other peers'], [`${dimension}_peer_return_pct`, 'Median peer return %', pctClass],
        [`rs_vs_${dimension}`, `RS vs ${title(dimension)}`, ratioClass], ['rs_ratio', 'RS vs Nifty 50', ratioClass],
        [`${dimension}_peer_status`, 'Peer data'],
      ]}/>
    </>}
  </div>;
}

export default function RelativeStrength({apiFetch, isLive=false}) {
  const naming = useDisplayNames(),user=useContext(TablePreferencesContext),viewKey=`rs-view:v1:${user}`;
  const readView=()=>{try{return savedRsView(localStorage,viewKey,RS_VIEW_TABS.map(([id])=>id));}catch{return {tab:'groups',mode:'completed'};}};
  const [end, setEnd] = useState(() => day(new Date()));
  const [start, setStart] = useState(() => day(new Date(Date.now()-91*86400000)));
  const [result, setResult] = useState(null);
  const [error, setError] = useState('');
  const [busy, setBusy] = useState(false);
  const [universe, setUniverse] = useState('fno');
  const [dataContextTarget,setDataContextTarget]=useState(null);
  const [rotationBenchmarks,setRotationBenchmarks]=useState({overview:'nifty500',rotation:'nifty500'});
  const [choice,setChoice]=useState(()=>({key:viewKey,...readView()}));
  const currentChoice=choice.key===viewKey?choice:{key:viewKey,...readView()},tab=currentChoice.tab,dataMode=currentChoice.mode;
  const setTab=tab=>setChoice(previous=>({...currentChoice,...(previous.key===viewKey?previous:{}),key:viewKey,tab}));
  const setDataMode=mode=>setChoice(previous=>({...currentChoice,...(previous.key===viewKey?previous:{}),key:viewKey,mode}));
  const [backContext,setBackContext]=useState(null);
  useEffect(()=>setBackContext(null),[viewKey]);
  useEffect(()=>{try{localStorage.setItem(viewKey,JSON.stringify({tab,mode:dataMode}));}catch{}},[viewKey,tab,dataMode]);
  const [showHelp, setShowHelp] = useState(false);
  const [rotationRefresh, setRotationRefresh] = useState(0);
  const [drillFilter, setDrillFilter] = useState(null);
  const [groups, setGroups] = useState({sector:'', industry:''});
  const requestId = useRef(0);
  async function calculate(nextUniverse=universe, range={start,end}) {
    const id = ++requestId.current;
    setBusy(true); setError('');
    try {
      const data = await readAnalysis(apiFetch,`/scanners/relative-strength?start=${range.start}&end=${range.end}&universe=${nextUniverse}`);
      if (data.detail) throw new Error(data.detail);
      if (id === requestId.current) {setResult(data); setDrillFilter(null); setGroups({sector:'', industry:''}); return data;}
    } catch (e) {if (id === requestId.current) setError(e.message);}
    finally {if (id === requestId.current) setBusy(false);}
  }
  useEffect(() => () => {requestId.current++;}, []);
  const drill = (next, filter) => {setTab(next); setDrillFilter(filter);};
  const remember=()=>setBackContext({tab,dataMode,groups,drillFilter,start,end,universe});
  const goBack=()=>{if(!backContext)return;setTab(backContext.tab);setDataMode(backContext.dataMode);setGroups(backContext.groups);setDrillFilter(backContext.drillFilter);setStart(backContext.start);setEnd(backContext.end);setUniverse(backContext.universe);setBackContext(null);};
  const compareGroup = async (dimension, group, range) => {
    if ((range || result?.universe !== universe) && !(await calculate(universe,range))) return false;
    remember();
    if (range) {setStart(range.start);setEnd(range.end);}
    if (dimension === 'theme') {setTab('stocks');setDrillFilter({theme:group});return true;}
    setGroups(g => ({...g, [dimension]:group}));setTab(`vs_${dimension}`);setDrillFilter(null);
    return true;
  };
  function openView(id) {
    setBackContext(null);
    if(id==='today'){setDataMode('today');return;}
    if(id==='shortlist'){setDataMode('shortlist');return;}
    setDataMode('completed');
    setTab(id);setDrillFilter(null);
    if (!['rotation','groups','overview','stocks'].includes(id) && (result?.universe !== universe || result?.requested_start !== start || result?.requested_end !== end)) calculate();
  }
  function download() {
    if (!result) return;
    const dimension = tab === 'sector' || tab === 'industry' ? tab : null;
    const rows = dimension ? result[`${dimension}_summary`] || [] : result.rows || [];
    const keys = dimension ? [dimension, ...(dimension === 'industry' ? ['sector'] : []), 'count', 'above_rs1', 'median_stock_return_pct', 'median_rs_ratio', 'rs_vs_nifty50_pct', 'rs_vs_nifty500_pct', 'strength']
      : ['symbol','sector','industry','basic_industry','start_date','end_date','start_price','end_price','stock_return_pct','rs_ratio','rs_nifty50_pct','rs_nifty500_pct',...RS_BENCHMARKS.filter(b=>['banknifty','midcap100','smallcap100'].includes(b.key)).flatMap(b=>['rs_'+b.key+'_ratio','rs_'+b.key+'_pct','excess_'+b.key+'_pp']),'rs_vs_sector','sector_peer_count','sector_peer_return_pct','sector_peer_status','rs_vs_industry','industry_peer_count','industry_peer_return_pct','industry_peer_status','classification_status','classification_source','classification_as_of','status'];
    const csv = [keys, ...rows.map(r => keys.map(k => r[k] ?? ''))].map(r => r.map(v => '"'+String(v).replaceAll('"','""')+'"').join(',')).join('\r\n');
    const url = URL.createObjectURL(new Blob(['\uFEFF'+csv], {type:'text/csv;charset=utf-8'}));
    const a = document.createElement('a'); a.href=url; a.download=`relative-strength-${dimension || 'stocks'}-${result.universe}-${result.start_date}-${result.end_date}.csv`; a.click(); URL.revokeObjectURL(url);
  }
  return <RsDataContextTarget.Provider value={dataContextTarget}><section className="current panel rsPanel">
    <div className="panelHead"><div><p className="eyebrow">{naming.workspace('otherAnalysis')}</p><h3>{naming.scanner('relativeStrength')}</h3>
      </div><button aria-expanded={showHelp} onClick={()=>setShowHelp(value=>!value)}>{showHelp?'Hide RS help':'How to read RS'}</button></div>
    {showHelp&&<Suspense fallback={<p className="muted" role="status">Loading RS help…</p>}><RelativeStrengthGuide initialTab={dataMode==='today'?'today':dataMode==='shortlist'?'shortlist':tab} onClose={()=>setShowHelp(false)} onNavigate={id=>{setShowHelp(false);openView(id);}}/></Suspense>}
    <div className="rsContextBar"><div className="stateTabs" aria-label="RS data mode"><button className={dataMode==='completed'?'selected':''} aria-pressed={dataMode==='completed'} onClick={()=>setDataMode('completed')}>Completed sessions</button><button className={dataMode==='today'?'selected':''} aria-pressed={dataMode==='today'} onClick={()=>setDataMode('today')}>Today · Live</button><button className={dataMode==='shortlist'?'selected':''} aria-pressed={dataMode==='shortlist'} onClick={()=>setDataMode('shortlist')}>Trading shortlist · Live</button></div>
    <div className="watchlistFilters rsUniverseContext">
      <label>Universe<select value={universe} onChange={e => {setUniverse(e.target.value); if (dataMode==='completed'&&!['rotation','groups','overview','stocks'].includes(tab)) calculate(e.target.value);}}>
        <option value="nifty50">Nifty 50</option><option value="nifty500">Nifty 500</option><option value="nifty750">Nifty Total Market 750</option><option value="fno">F&amp;O stocks</option>
      </select></label>
      {dataMode==='completed'&&['overview','rotation'].includes(tab)&&<label>Rotation benchmark<select aria-label={tab==='overview'?'Overview rotation benchmark':'Rotation benchmark'} value={rotationBenchmarks[tab]} onChange={e=>setRotationBenchmarks(current=>({...current,[tab]:e.target.value}))}><option value="nifty500">Nifty 500</option><option value="nifty50">Nifty 50</option></select></label>}
      {dataMode==='completed'&&<>
      {!['groups','rotation','overview'].includes(tab) && <label>From<input disabled={['rotation','groups','overview'].includes(tab)} type="date" value={start} max={end} onChange={e => setStart(e.target.value)}/></label>}
      <label>{['groups','rotation','overview'].includes(tab) ? 'As of' : 'To'}<input type="date" value={end} max={day(new Date())} onChange={e => setEnd(e.target.value)}/></label>
      <button disabled={!end || (!['rotation','groups','overview'].includes(tab) && (busy || !start || start >= end))} onClick={() => ['rotation','groups','overview','stocks'].includes(tab) ? setRotationRefresh(v => v+1) : calculate().then(()=>setRotationRefresh(v=>v+1))}>{['rotation','groups','overview'].includes(tab) ? 'Refresh view' : busy ? 'Calculating…' : 'Calculate'}</button>
      {['rotation','groups','overview'].includes(tab) && <button onClick={() => {setEnd(day(new Date()));setRotationRefresh(v => v+1);}}>Latest candles</button>}
      {result && !['rotation','groups','overview','stocks'].includes(tab) && <button onClick={download}>Download {tab === 'sector' ? 'sector' : tab === 'industry' ? 'industry' : 'stock'} CSV</button>}
      </>}
      <div className="rsDataContextSlot" ref={setDataContextTarget}/>
      {backContext&&<button onClick={goBack}>← Back to {RS_VIEW_TABS.find(([id])=>id===backContext.tab)?.[1]||'previous view'}</button>}<details className="rsContextLookbacks"><summary>Rating, return and rotation lookbacks</summary><p>RS rating 1–99 measures longer-term leadership. The selected 1/5/20-session return comparison does not change that formula. Rotation uses its own 20-session RS and five-session momentum. Today is a live comparison and remains separate from completed-session analysis.</p></details>
    </div></div>
    {dataMode==='today'&&<RsToday apiFetch={apiFetch} universe={universe} isLive={isLive}/>}
    {dataMode==='shortlist'&&<RsTradingShortlist apiFetch={apiFetch} universe={universe}/>}
    {dataMode==='completed'&&<>
    {error && !['rotation','groups','overview','stocks'].includes(tab) && <p role="alert" className="muted priceNote warn">{error}</p>}
      <nav className="stateTabs" aria-label="RS views">
        {RS_VIEW_TABS.filter(([id])=>['groups','overview','stocks','rotation'].includes(id)).map(([id,label]) => <button key={id} className={tab === id ? 'selected' : ''} onClick={() => openView(id)}>{label}</button>)}
      <label className="watchlistFilters rsComparisonSelect">Comparisons<select aria-label="RS comparison view" value={['groups','overview','stocks','rotation'].includes(tab)?'':tab} onChange={e=>openView(e.target.value)}><option value="" disabled>Choose comparison</option>{RS_VIEW_TABS.filter(([id])=>!['groups','overview','stocks','rotation'].includes(id)).map(([id,label])=><option key={id} value={id}>{label}</option>)}</select></label></nav>
    {tab === 'overview' && <RsOverview apiFetch={apiFetch} universe={universe} end={end} benchmark={rotationBenchmarks.overview} refreshKey={rotationRefresh} isLive={isLive} onCompare={compareGroup} onStocks={filter=>{remember();setTab('stocks');setDrillFilter(filter);}}/>}
    {tab === 'stocks' && <StrengthRanking apiFetch={apiFetch} universe={universe} start={start} end={end} refreshKey={rotationRefresh} isLive={isLive} drillFilter={drillFilter} onClearDrill={()=>setDrillFilter(null)}/> }
    {tab === 'groups' && <GroupPerformance apiFetch={apiFetch} universe={universe} end={end} refreshKey={rotationRefresh} isLive={isLive} onCompare={compareGroup}/> }
    {tab === 'rotation' && <RotationMonitor apiFetch={apiFetch} universe={universe} end={end} benchmark={rotationBenchmarks.rotation} onBenchmarkChange={value=>setRotationBenchmarks(current=>({...current,rotation:value}))} refreshKey={rotationRefresh} isLive={isLive} onCompare={compareGroup} onAlertScope={() => {setUniverse('nifty750');setEnd(day(new Date()));}}/> }
    {result && !['rotation','groups','overview','stocks'].includes(tab) && <>
      <RsDataContext data={result}/><p className="muted priceNote">Comparison: {result.start_date} → {result.end_date}. Leading / Lagging here means outperformance / underperformance over these dates; Rotation Monitor uses its separate 20-session RS and five-session momentum model.</p>

      <Overview result={result} onDrilldown={drill}/>
      {result.classification && <details className="rsClassification"><summary>Industry coverage: {result.classification.industry_mapped} / {result.total} stocks mapped · Sources &amp; definitions</summary>
        <p>Sector is the broad group; industry is the narrower peer group. Example: Financial Services → Capital Markets → Exchange and Data Platform.</p>
        <p>{result.classification.note}</p>
        <p>Sector mapped: {result.classification.sector_mapped} / {result.total}. {result.classification.unmapped_symbols?.length ? `Industry unavailable: ${result.classification.unmapped_symbols.join(', ')}.` : 'All selected stocks have industry mappings.'}</p>
        {Object.entries(result.classification.sources || {}).map(([id, s]) => <p key={id}><a href={s.url} target="_blank" rel="noreferrer">{s.name}</a> · {s.as_of} · {s.note}</p>)}
      </details>}

      {['sector','industry'].includes(tab) && <GroupSummary key={`${tab}-${result.universe}`} rows={result[`${tab}_summary`] || []} dimension={tab} drillFilter={drillFilter} onClearDrill={() => setDrillFilter(null)} onCompare={group => compareGroup(tab, group)}/>}
      {['vs_sector','vs_industry'].includes(tab) && <PeerComparison at={result.end_date} universe={result.universe} key={`${tab}-${result.universe}`} rows={result.rows || []} summary={result[`${tab.slice(3)}_summary`] || []} dimension={tab.slice(3)} group={groups[tab.slice(3)]} onGroupChange={group => setGroups(g => ({...g, [tab.slice(3)]:group}))}/>}
    </>}
    </>}
  </section></RsDataContextTarget.Provider>;
}
