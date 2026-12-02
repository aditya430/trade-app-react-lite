import {updateChartSeries,updateChartMarkers} from './chartIncremental.js';
import SmartTable from './SmartTable.jsx';
import RsDataContext from './RsDataContext.jsx';
import {readAnalysis,peekAnalysis} from './analysisSnapshots';
import {bindChartAppearance, chartInk} from './appearance.js';
import React,{useEffect,useMemo,useRef,useState} from 'react';
import {createChart,LineSeries,LineStyle} from 'lightweight-charts';
import {observeChartSize} from './chartResize.js';
import {strengthRows,rankingCsv,combineStrengthStocks,strengthComparisonPath} from './strengthRankingData.js';
import {RS_BENCHMARKS,INDEX_COMPARISON_KEYS} from './rsBenchmarks.js';
const number=(v,d=2)=>v==null?'—':Number(v).toLocaleString('en-IN',{minimumFractionDigits:d,maximumFractionDigits:d});
const percent=v=>v==null?'—':`${v>0?'+':''}${number(v)}%`;
const tone=v=>v==null?'muted':v>0?'positive':v<0?'negative':'muted';
const mapped=rows=>[...new Set(rows.filter(v=>v&&v!=='Unclassified'))].sort();

function StrengthChart({rows,baselines}){
 const host=useRef(null),chartRef=useRef(null),series=useRef(null),[benchmark,setBenchmark]=useState('nifty500');
 useEffect(()=>{
  const chart=createChart(host.current,{layout:{background:{color:'#0b1821'},textColor:'#9eb1bd',fontFamily:'Inter, system-ui, sans-serif'},grid:{vertLines:{color:'#1b303b'},horzLines:{color:'#1b303b'}},rightPriceScale:{borderColor:'#304653',minimumWidth:74},timeScale:{borderColor:'#304653'},handleScroll:{pressedMouseMove:true,mouseWheel:true,horzTouchDrag:true,vertTouchDrag:false},handleScale:{mouseWheel:true,pinch:true,axisPressedMouseMove:true}});const stopAppearance=bindChartAppearance(chart);
  const add=(title,color,pane=0,options={})=>chart.addSeries(LineSeries,{title,color,lineWidth:2,priceLineVisible:false,...options},pane);
  chart.addPane();const price=add('Close',chartInk('#dceaf4','#243c4b')),fast=add('SMA 50','#6cb9f0'),slow=add('SMA 150','#bda3ff',0,{lineStyle:LineStyle.Dashed}),rs=add('RS vs Nifty 500','#55d8ae',1);
  rs.createPriceLine({price:100,color:'#6c8591',lineWidth:1,lineStyle:LineStyle.Dashed,axisLabelVisible:true,title:'Baseline'});
  chart.panes()[0].setHeight(330);chart.panes()[1].setHeight(160);
  chartRef.current=chart;series.current={price,fast,slow,rs};const paintPrice=()=>price.applyOptions({color:chartInk('#dceaf4','#243c4b')});const themeObserver=new MutationObserver(paintPrice);themeObserver.observe(document.documentElement,{attributes:true,attributeFilter:['data-theme']});const stop=observeChartSize(host.current,chart);
  return()=>{stop();themeObserver.disconnect();stopAppearance();chart.remove();chartRef.current=null;series.current=null;};
 },[]);
 const first=useRef(null);
 useEffect(()=>{
  if(!series.current)return;
  const entries=key=>rows.map(r=>r[key]==null?{time:r.time}:{time:r.time,value:r[key]});
  updateChartSeries(series.current.price, entries('close'));updateChartSeries(series.current.fast, entries('sma50'));updateChartSeries(series.current.slow, entries('sma150'));
  updateChartSeries(series.current.rs, entries('rs_'+benchmark));series.current.rs.applyOptions({title:`RS vs ${RS_BENCHMARKS.find(b=>b.key===benchmark)?.short||benchmark}`});
  if(first.current!==rows[0]?.time){chartRef.current.timeScale().fitContent();first.current=rows[0]?.time;}
 },[rows,benchmark]);
 return <div className="strengthChart"><div className="watchlistFilters"><span>Price · SMA 50 · SMA 150</span><label>RS line<select aria-label="Stock RS chart benchmark" value={benchmark} onChange={e=>setBenchmark(e.target.value)}>{RS_BENCHMARKS.map(b=><option key={b.key} value={b.key}>{b.name}</option>)}</select></label><button onClick={()=>chartRef.current?.timeScale().fitContent()}>Fit chart</button></div>{!rows.some(r=>r['rs_'+benchmark]!=null)&&<p className="priceNote warn" role="status">Completed history is unavailable for {RS_BENCHMARKS.find(b=>b.key===benchmark)?.name}. Missing values are not substituted.</p>}<div ref={host} style={{height:500}}/><p className="muted rsHelp">Drag to pan · Wheel/pinch to zoom · Drag the price scale to adjust. RS line starts at 100{baselines?.[benchmark]?` on ${baselines[benchmark]}`:''}; it is not the 1–99 rating. Missing index dates remain gaps.</p></div>;
}

function StockDetail({apiFetch,symbol,end,universe}){
 const [data,setData]=useState(null),[error,setError]=useState('');const key=`${symbol}:${end}:${universe}`;
 useEffect(()=>{let active=true;const controller=new AbortController();setError('');apiFetch(`/scanners/relative-strength/strength-ranking/${encodeURIComponent(symbol)}?${new URLSearchParams({end,universe})}`,{signal:controller.signal}).then(r=>{if(r.detail)throw Error(r.detail);if(active)setData({...r,key});}).catch(e=>{if(active&&e.name!=='AbortError')setError(e.message);});return()=>{active=false;controller.abort();};},[apiFetch,key]);
 const current=data?.key===key?data:null,row=current?.stock;
 return <section className="strengthDetail" aria-label="Stock strength details"><div className="panelHead"><div><p className="eyebrow">Stock details</p><h3>{symbol}</h3></div>{row&&<div className="strengthDetailStats"><span>RS rating <b>{row.rating??'—'}</b></span><span>Trend health <b>{row.trend_health==null?'Incomplete':`${row.trend_health}/5`}</b></span><span>From 252-session closing high <b className={tone(row.from_high_pct)}>{percent(row.from_high_pct)}</b></span></div>}</div>
 {error&&<p role="alert" className="neg">{error}</p>}{!current&&!error&&<p role="status" className="muted">Loading stock details…</p>}
 {row&&<><p className="muted">{row.sector} · {row.industry} · As of {current.as_of} · ₹{number(row.last_close)} · {row.stage||'Stage unavailable'}{row.stage_since?` since ${row.stage_since}`:''}</p>{current.warning&&<p className="rotationWarning">{current.warning}</p>}
 <StrengthChart key={symbol} rows={current.chart||[]} baselines={current.benchmark_baselines}/>
 <details><summary>Compare with indices · 63-session / 3-month RS</summary><p className="scannerMetaLine">Exact dates: {current.benchmark_comparisons_3m?.[0]?.start_date||'—'} to {current.as_of}. Ratio above 1 means the stock outperformed that index. These fixed 63-session comparisons differ from the table’s selected date range.</p><div className="liveLayout stacked"><div className="tableWrap"><SmartTable tableId="StrengthRanking:1"><thead><tr><th>Index</th><th>Stock return %</th><th>Index return %</th><th>RS ratio</th><th>Relative growth %</th><th>Data</th></tr></thead><tbody>{(current.benchmark_comparisons_3m||[]).map(b=><tr key={b.key}><td>{b.name}</td><td className={tone(b.stock_return_pct)}>{percent(b.stock_return_pct)}</td><td className={tone(b.index_return_pct)}>{percent(b.index_return_pct)}</td><td className={b.rs_ratio==null?'muted':tone(b.rs_ratio-1)}>{number(b.rs_ratio,3)}</td><td className={tone(b.rs_pct)}>{percent(b.rs_pct)}</td><td className="wrap"><div className="decisionText">{b.status}</div></td></tr>)}</tbody></SmartTable></div></div></details>
 <div className="strengthDetailGrid"><article><h4>Returns and range</h4><div className="strengthReturns">{[['63','3M'],['126','6M'],['189','9M'],['252','12M']].map(([k,label])=><span key={k}>{label}<b className={tone(row.returns?.[k])}>{percent(row.returns?.[k])}</b></span>)}</div><p>252-session closing range: ₹{number(row.close_252_low)} → ₹{number(row.close_252_high)}</p><p className="muted">This is a closing-price range, not the intraday 52-week high/low.</p><p>Extension above SMA 150: <b className={tone(row.extension_pct)}>{percent(row.extension_pct)}</b></p></article>
 <article><h4>Trend-health checklist · {row.trend_health==null?`${row.checks_available}/5 checks available`:`${row.trend_health}/5 passed`}</h4><ul className="strengthChecks">{(row.trend_checks||[]).map(c=><li key={c.label}><b className={c.passed==null?'muted':c.passed?'pos':'neg'}>{c.passed==null?'—':c.passed?'✓':'✕'}</b>{c.label}</li>)}</ul></article></div>
 <details className="rsClassification"><summary>Score calculation and stage history</summary><p>Weighted score: {percent(row.weighted_score_pct)} · {row.history_status}{row.reason?` · ${row.reason}`:''}</p><p>Score = 40% × 3M + 20% × 6M + 20% × 9M + 20% × 12M. Windows are cumulative; the score is then ranked against {current.reference_eligible} eligible reference stocks.</p><p>1-week rating change: {row.rating_change_1w==null?'—':row.rating_change_1w} points · {row.change_1w_date||'Unavailable'} · {row.change_1w_source}.<br/>1-month rating change: {row.rating_change_1m==null?'—':row.rating_change_1m} points · {row.change_1m_date||'Unavailable'} · {row.change_1m_source}.</p><p>{current.method?.averages}</p><p>{current.method?.stage}</p><p>{current.method?.price_basis}</p><div className="tableWrap"><SmartTable tableId="StrengthRanking:2"><thead><tr><th>Since</th><th>Stage</th></tr></thead><tbody>{current.stage_history?.map(r=><tr key={r.date}><td>{r.date}</td><td>{r.stage}</td></tr>)}</tbody></SmartTable></div></details>
 </>}
 </section>;
}

const stockColumns=[['symbol','Symbol'],['sector','Sector'],['industry','Industry'],['themes','Themes'],['rating','RS rating'],['rating_change_1w','Δ 1W'],['rating_change_1m','Δ 1M'],['trend_health','Trend health'],['stage','Stage'],['stock_return_pct','Return %'],['rs_ratio','RS / Nifty 50'],['rs_nifty50_pct','Nifty 50 excess %'],['rs_nifty500_ratio','RS / Nifty 500'],['rs_nifty500_pct','Nifty 500 excess %'],['rs_vs_sector','RS / Sector'],['rs_vs_industry','RS / Industry'],['industry_peer_count','Industry peers'],['start_price','Start close'],['end_price','End close'],['extension_pct','Extension / SMA150'],['from_high_pct','From closing high'],['classification_status','Classification'],['comparison_status','Price data'],['history_status','History']];
const benchmarkStockColumns=[['symbol','Symbol'],['sector','Sector'],['industry','Industry'],['rating','RS rating'],['stock_return_pct','Stock return %'],...RS_BENCHMARKS.filter(b=>INDEX_COMPARISON_KEYS.includes(b.key)).map(b=>['rs_'+b.key+'_ratio','RS / '+b.short]),['end_price','End close']];
const compactStockColumns=new Set(['symbol','sector','industry','rating','rating_change_1w','rating_change_1m','trend_health','stage','stock_return_pct','rs_ratio','rs_nifty500_ratio','rs_vs_industry','end_price']);
const ratioColumns=new Set(['rs_ratio','rs_vs_sector','rs_vs_industry',...RS_BENCHMARKS.map(b=>'rs_'+b.key+'_ratio')]);
function stockValue(row,key){
 if(key==='rating')return <b className={`strengthRating ${row.rating>=80?'leader':row.rating!=null&&row.rating<30?'laggard':''}`}>{row.rating??'—'}</b>;
 if(key==='trend_health')return row.trend_health==null?'—':`${row.trend_health}/5`;
 if(key==='stage')return <span className={`strengthStage ${row.stage||''}`}>{row.stage||'Unavailable'}</span>;
 if(key.startsWith('rating_change_'))return row[key]==null?'—':`${row[key]>0?'+':''}${row[key]}`;
 if(key==='themes')return (row.themes||[]).join(', ')||'—';
 if(key==='industry_peer_count')return row[key]??'—';
 return typeof row[key]==='number'?number(row[key],ratioColumns.has(key)?3:2):row[key]||'—';
}
function stockTone(row,key){
 if(ratioColumns.has(key))return row[key]==null?'muted':tone(row[key]-1);
 return /pct$|^rating_change_/.test(key)?tone(row[key]):'';
}

export default function StrengthRanking({apiFetch,universe,start,end,refreshKey,isLive,drillFilter,onClearDrill}){
 const [data,setData]=useState(null),[error,setError]=useState(''),[busy,setBusy]=useState(false),[selected,setSelected]=useState('');
 const [comparisonState,setComparisonState]=useState(null);
 const comparisonRequest=useRef(null);
 const [columnView,setColumnView]=useState('compact');
 const [filters,setFilters]=useState({query:'',sector:'',industry:'',theme:'',minimum:'',stage:'',sort:'rating'});const manual=useRef(0);const key=`${universe}:${end}`;
 useEffect(()=>{let active=true,timer;const controller=new AbortController();const force=refreshKey>manual.current;manual.current=refreshKey;
  const cached=peekAnalysis(apiFetch,`/scanners/relative-strength/strength-ranking?${new URLSearchParams({universe,end})}`);if(cached)setData({...cached,key});
  async function load(refresh=false){setBusy(true);setError('');let pending=false;try{const r=await readAnalysis(apiFetch,`/scanners/relative-strength/strength-ranking?${new URLSearchParams({universe,end,...(refresh?{refresh:'true'}:{})})}`,{signal:controller.signal});if(r.detail)throw Error(r.detail);pending=['refreshing','waiting'].includes(r.history_refresh?.status);if(active)setData({...r,key});}catch(e){if(active&&e.name!=='AbortError')setError(e.message);}finally{if(active){setBusy(false);if(isLive||pending)timer=setTimeout(()=>load(),pending?15000:60000);}}}load(force);return()=>{active=false;controller.abort();clearTimeout(timer);};
 },[apiFetch,key,refreshKey,isLive]);
 useEffect(()=>{if(drillFilter?.selectedSymbol)setSelected(drillFilter.selectedSymbol);},[drillFilter?.selectedSymbol]);
 const current=data?.key===key?data:null;
 const comparisonPath=strengthComparisonPath(start,current?.as_of,universe);
 useEffect(()=>{
  if(!comparisonPath)return;
  let active=true;const controller=new AbortController();
  const previous=comparisonRequest.current,force=previous?.api===apiFetch&&(refreshKey>previous.refreshKey||previous.key===comparisonPath&&previous.history!==current?.history_updated_at);
  comparisonRequest.current={api:apiFetch,key:comparisonPath,refreshKey,history:current?.history_updated_at};
  // Restored stock views also need comparisons for the actual completed session.
  setComparisonState(previous=>({api:apiFetch,key:comparisonPath,data:previous?.api===apiFetch&&previous.key===comparisonPath?previous.data:peekAnalysis(apiFetch,comparisonPath),busy:true,error:''}));
  readAnalysis(apiFetch,comparisonPath,{signal:controller.signal,force}).then(result=>{
   if(active)setComparisonState({api:apiFetch,key:comparisonPath,data:result,busy:false,error:''});
  }).catch(error=>{
   if(active&&error.name!=='AbortError')setComparisonState(previous=>({...previous,busy:false,error:error.message}));
  });
  return()=>{active=false;controller.abort();};
 },[apiFetch,comparisonPath,refreshKey,current?.history_updated_at]);
 const comparisonCurrent=comparisonState?.api===apiFetch&&comparisonState.key===comparisonPath?comparisonState:null;
 const comparison=comparisonCurrent?.data;
 const comparisonBusy=!!comparisonPath&&(comparisonCurrent?.busy??true);
 const comparisonError=current&&!comparisonPath?'Choose a From date before the displayed completed session.':comparisonCurrent?.error||'';
 const all=useMemo(()=>combineStrengthStocks(current?.rows||[],comparison,current?.as_of,universe,{pending:comparisonBusy,error:comparisonError}),[current,comparison,universe,comparisonBusy,comparisonError]);
 const comparisonReady=!!comparison&&comparison.end_date===current?.as_of&&comparison.universe===universe;
 const visible=useMemo(()=>strengthRows(all,{...filters,drillFilter}),[all,filters,drillFilter]);
 const choose=selected&&visible.some(r=>r.symbol===selected)?selected:null;
 const columns=columnView==='benchmarks'?benchmarkStockColumns:columnView==='all'?[...stockColumns,...benchmarkStockColumns.filter(([key])=>key.startsWith('rs_')&&!stockColumns.some(([existing])=>existing===key))]:stockColumns.filter(([key])=>compactStockColumns.has(key));
 const change=(field,value)=>setFilters(f=>({...f,[field]:value,...(field==='sector'?{industry:''}:{})}));
 function download(){const url=URL.createObjectURL(new Blob([rankingCsv(visible,{...current,comparison_start:comparisonReady?comparison.start_date:null,comparison_end:comparisonReady?comparison.end_date:null})],{type:'text/csv;charset=utf-8'}));const a=document.createElement('a');a.href=url;a.download=`strength-ranking-${universe}-${current.as_of}.csv`;a.click();URL.revokeObjectURL(url);}
 return <div className="strengthRanking"><RsDataContext data={current}/><div className="panelHead"><div/><button disabled={!current} onClick={download}>Download visible list</button></div>
 <div className="watchlistFilters"><label>Search<input type="search" placeholder="Symbol, sector or industry" value={filters.query} onChange={e=>change('query',e.target.value)}/></label><label>Sector<select value={filters.sector} onChange={e=>change('sector',e.target.value)}><option value="">All sectors</option>{mapped(all.map(r=>r.sector)).map(v=><option key={v}>{v}</option>)}</select></label><label>Industry<select value={filters.industry} onChange={e=>change('industry',e.target.value)}><option value="">All industries</option>{mapped(all.filter(r=>!filters.sector||r.sector===filters.sector).map(r=>r.industry)).map(v=><option key={v}>{v}</option>)}</select></label><label>Theme<select aria-label="Stock theme" value={filters.theme} onChange={e=>change('theme',e.target.value)}><option value="">All themes</option>{mapped(all.flatMap(r=>r.themes||[])).map(v=><option key={v}>{v}</option>)}</select></label><label>Minimum rating<input type="number" min="1" max="99" value={filters.minimum} onChange={e=>change('minimum',e.target.value)}/></label><label>Stage<select value={filters.stage} onChange={e=>change('stage',e.target.value)}><option value="">All stages</option>{['Advancing','Basing','Topping','Declining'].map(v=><option key={v}>{v}</option>)}</select></label><label>Columns<select value={columnView} onChange={e=>setColumnView(e.target.value)}><option value="compact">Compact</option><option value="benchmarks">Index comparisons</option><option value="all">All details</option></select></label><button onClick={()=>{setFilters({query:'',sector:'',industry:'',theme:'',minimum:'',stage:'',sort:'rating'});onClearDrill?.();}}>Clear</button>{drillFilter&&<span>{drillFilter?.symbols?`Overview selection: ${drillFilter.symbols.length} stocks`:drillFilter?.theme?`Theme: ${drillFilter.theme}`:drillFilter==='above1'?'RS > 1 only':'Stocks with data only'}</span>}</div>
 {current&&<p className="scannerMetaLine" role="status">{comparisonBusy?'Loading price and RS comparisons…':comparisonError?`Price comparison unavailable: ${comparisonError}${comparisonReady?' Showing saved comparisons for the same dates.':' Use Calculate to retry.'}`:comparisonReady?`Price comparison: ${comparison.start_date} to ${comparison.end_date}. RS = stock growth ÷ index growth; above 1 is outperformance. Missing closes remain —.`:'No matching completed-session price comparison is available.'}</p>}
 {error&&<p role="alert" className="rotationWarning">{error}{current?' Showing last available snapshot.':''}</p>}
 {!current&&!error&&<p className="muted" role="status">Loading strength rankings…</p>}
 {current&&<>

 <div className="liveLayout stacked"><div className="tableWrap"><SmartTable tableId="StrengthRanking:3" scannerChanges={{source:'rs:strength-ranking',context:[universe,filters,drillFilter||null],rows:visible,at:current?.as_of}}><thead><tr>{columns.map(([key,label])=><th key={key}>{label}</th>)}</tr></thead><tbody>{visible.map(r=><tr key={r.symbol} className={choose===r.symbol?'selectedRow':''} tabIndex="0" onClick={()=>setSelected(r.symbol)} onKeyDown={e=>{if(e.key==='Enter'||e.key===' '){e.preventDefault();setSelected(r.symbol);}}} aria-label={`Details for ${r.symbol}`}>
 {columns.map(([key])=><td key={key} className={stockTone(r,key)} title={key==='rs_ratio'?r.benchmark_status?.nifty50:key.startsWith('rs_')&&key.endsWith('_ratio')?r.benchmark_status?.[key.slice(3,-6)]:key==='history_status'?r.reason:key==='rs_vs_industry'?r.industry_peer_status:key==='rs_vs_sector'?r.sector_peer_status:undefined}>{stockValue(r,key)}</td>)}
 </tr>)}</tbody></SmartTable>{!visible.length&&<p className="emptyState">No stocks match these filters.</p>}</div></div>
 <details className="rsClassification"><summary>How ratings, trend health and changes work</summary>{current?.archive_warning&&<p className="rotationWarning">{current.archive_warning}</p>}{current?.warning&&<p className="rotationWarning">{current.warning}</p>}<p>Weighted returns: 40% of 63-session return plus 20% each of 126-, 189- and 252-session returns. Ratings range from 1 to 99, using equal midranks for ties. They describe past relative performance, not RSI, return percentage or success probability.</p><p>Rating is anchored to {current.reference_universe}; selecting F&O, sectors or industries only filters the table. Fewer than two eligible reference stocks means no reliable percentile and ratings remain unavailable.</p><p>{current.method?.short_history}</p><p>{current.method?.averages}</p><p>{current.method?.price_basis}</p><p>{current.method?.history}</p></details>
 {choose?<StockDetail key={choose} apiFetch={apiFetch} symbol={choose} end={current.as_of} universe={universe}/>:<p className="emptyState">Select a stock row to see its returns, chart, trend-health checks and stage history.</p>}
 </>}
 </div>;
}
