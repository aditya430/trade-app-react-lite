import ChartReadout from './ChartReadout.jsx';
import {bindChartReadout} from './chartReadout.js';
import React,{useEffect,useLayoutEffect,useMemo,useRef,useState} from 'react';
import {createChart,CandlestickSeries,HistogramSeries,LineSeries,LineStyle,createSeriesMarkers} from 'lightweight-charts';
import {emaOverlayPoints,emaChartRows,emaChartSummary,EMA_PERIODS,EMA_COLORS} from './emaScreenerChart.js';
import {terminalAnnotations} from './terminalChartAnnotations.js';
import ChartIndicatorSelect from './ChartIndicatorSelect.jsx';
import {bindChartAppearance} from './appearance.js';
import {observeChartSize} from './chartResize.js';
import {chartTime} from './chartStudies.js';
import {updateChartSeries,updateChartMarkers} from './chartIncremental.js';
import {latestChartRange} from './chartViewport.js';
import {mergeTerminalWindow,terminalSignalIndex,terminalCandleCacheKey,formatTerminalValue as fmt,visibleMarket} from './terminalData.js';
const EMPTY=[];
export default function TerminalChart({apiFetch,row,source,isLive,cache,expanded,onExpand,researchRange,onHistoryReady}){
 const [settings,setSettings]=useState({source:source.id,tf:source.chart_timeframe,instrument:source.chart_instrument}),[data,setData]=useState(null),[error,setError]=useState(''),[loading,setLoading]=useState(false),[rangeOn,setRangeOn]=useState(true),[volume,setVolume]=useState(true),[repair,setRepair]=useState(null);
 const [emaOn,setEmaOn]=useState({10:true,20:true,50:true}),emaSeries=useRef(new Map()),markers=useRef(null);
 const host=useRef(null),chartRef=useRef(null),series=useRef(null),volumeRef=useRef(null),following=useRef(true),inView=useRef(true),older=useRef(null),refresh=useRef(null),viewport=useRef(null),recover=useRef(null),viewMode=useRef('all');
 const tf=settings.source===source.id?settings.tf:source.chart_timeframe,instrument=settings.source===source.id?settings.instrument:source.chart_instrument,years=settings.source===source.id?(settings.years||1):1;
 const cashRange=instrument==='cash'&&['1D','1W','1M'].includes(tf);
 const configure=change=>setSettings({source:source.id,tf,instrument,years,...change});
 const exactKey=instrument===source.chart_instrument?row?.instrument_key:null;
 const identity=`${source.id}:${row?.symbol||''}:${exactKey||''}:${tf}:${instrument}:${cashRange?years:''}`;
 const datasetKey=terminalCandleCacheKey({symbol:row?.symbol,instrument,exactKey,tf,years,identity});
 const readoutSink=useRef(null);
 const path=row?`/screeners/terminal/chart/${encodeURIComponent(row.symbol)}?${new URLSearchParams({source:source.id,tf,instrument,...(cashRange?{years}:{}),...(exactKey?{instrument_key:exactKey}:{})})}`:'';
 const shown=data?.identity===identity?data:null,baseRows=shown?.candles||EMPTY;
 const rows=useMemo(()=>source.id==='emaScanner'?emaChartRows(baseRows,row,tf):baseRows,[baseRows,row,tf,source.id]);
 const emaOverlays=useMemo(()=>source.id==='emaScanner'&&tf==='1D'&&instrument==='cash'?Object.fromEntries(EMA_PERIODS.filter(p=>emaOn[p]).map(p=>[p,emaOverlayPoints(rows,p,row?.watchlist,row?.price)])):{},[rows,source.id,tf,instrument,emaOn,row?.watchlist,row?.price]);
 const emaSummary=useMemo(()=>emaChartSummary(rows,row,emaOverlays),[rows,row,emaOverlays]);
 const signalAt=row?.watchlist?.['Observed at']||row?.watchlist?.['Signal time']||row?.signal_at;
 const signalLabel=signalAt?new Date(signalAt).toLocaleString('en-IN',{timeZone:'Asia/Kolkata',dateStyle:'medium',...(/^\d{4}-\d{2}-\d{2}$/.test(signalAt)?{}:{timeStyle:'short'})}):'—';

 const studyTarget=useMemo(()=>({chartRef,rows,identity,profile:'terminal'}),[rows,identity]);
 useEffect(()=>{
  if(!row)return;const controller=new AbortController();let active=true,busy=false,current=cache.get(datasetKey)||null,cursors=new Set(),repairTimer=null,asked=false;
  following.current=true;viewMode.current='all';setData(current?{...current,identity}:null);setError('');setRepair(null);
  const historyPath=`/screeners/terminal/history/${encodeURIComponent(row.symbol)}?${new URLSearchParams({source:source.id,...(exactKey?{instrument_key:exactKey}:{})})}`;
  const monitor=value=>{
   if(!active)return;setRepair(value);clearTimeout(repairTimer);
   if(value?.pending)repairTimer=setTimeout(async()=>{
    if(!active)return;
    if(document.hidden||!inView.current){monitor(value);return;}
    try{const next=await apiFetch(historyPath,{signal:controller.signal});if(!active)return;monitor(next);if(!next.pending){void load();onHistoryReady?.();}}
    catch(e){if(active&&e.name!=='AbortError')setRepair({state:'failed',message:'History progress could not be checked. Saved candles remain visible; retry history.'});}
   },5000);
  };
  const requestHistory=async(retry=false)=>{
   if(!cashRange||!active||asked&&!retry)return;asked=true;setRepair({state:'queued',pending:true,message:'Checking saved history before loading missing daily candles…'});
   try{const value=await apiFetch(`/screeners/terminal/history/${encodeURIComponent(row.symbol)}`,{method:'POST',headers:{'Content-Type':'application/json'},body:JSON.stringify({source:source.id,years,retry,...(exactKey?{instrument_key:exactKey}:{})}),signal:controller.signal,invalidateSnapshots:false});if(!active)return;monitor(value);if(!value.pending&&['ready','partial','no_history'].includes(value.state))void load();}
   catch(e){if(active&&e.name!=='AbortError')setRepair({state:'failed',message:'Cash history could not be requested. Saved candles remain visible; retry history.'});}
  };
  const load=async(before)=>{if(busy||controller.signal.aborted)return;busy=true;if(!current)setLoading(true);try{
    const result=await apiFetch(path+(before?'&before='+encodeURIComponent(before):''),{signal:controller.signal});if(!active)return;
    const info=result.history||{};
    if(result.status==='unavailable'&&!result.candles?.length&&!cashRange){setError(result.reason||'Saved chart unavailable');return false;}
    const retain=result.status==='unavailable'&&current?.candles?.length?{...result,candles:current.candles}:result;
    current={...mergeTerminalWindow(current,retain,Boolean(before)),identity};cache.set(datasetKey,current);setData(current);
    setError(!current.candles.length&&!info.state?(result.reason||'Saved candles unavailable'):'');
    if(cashRange&&!before){if((info.needs_history||info.pending)&&!asked)void requestHistory();else if(info.state){monitor(info);}}
    return true;
   }catch(e){if(active&&e.name!=='AbortError')setError('Chart data could not be loaded. Saved candles remain visible; retry the chart.');}
   finally{busy=false;if(active)setLoading(false);}};
  refresh.current=()=>load();recover.current=()=>requestHistory(true);
  older.current=async()=>{const cursor=current?.history?.next_before;if(!busy&&current?.history?.has_older&&cursor&&!cursors.has(cursor)){if(await load(cursor))cursors.add(cursor);}};
  void load();const timer=setInterval(()=>{if(visibleMarket(isLive)&&following.current&&inView.current)void load();},30000);
  return()=>{active=false;controller.abort();clearInterval(timer);clearTimeout(repairTimer);older.current=null;refresh.current=null;recover.current=null;};
 },[path,identity,apiFetch,cache,isLive]);

 useEffect(()=>{
  if(!host.current)return;const chart=createChart(host.current,{width:host.current.clientWidth,height:500,layout:{background:{color:'#0b121d'},textColor:'#9aa8bd',fontFamily:'Inter, system-ui, sans-serif',panes:{enableResize:true}},timeScale:{timeVisible:true,secondsVisible:false,rightOffset:4,lockVisibleTimeRangeOnResize:true},handleScroll:{mouseWheel:false,pressedMouseMove:true,horzTouchDrag:true,vertTouchDrag:false},handleScale:{mouseWheel:false,pinch:true,axisPressedMouseMove:true},rightPriceScale:{minimumWidth:72},localization:{timeFormatter:t=>new Date((t-19800)*1000).toLocaleString('en-IN',{timeZone:'Asia/Kolkata',day:'2-digit',month:'short',year:'numeric',hour:'2-digit',minute:'2-digit'})}});
  chartRef.current=chart;series.current=chart.addSeries(CandlestickSeries,{upColor:'#26b89e',downColor:'#ef6572',wickUpColor:'#26b89e',wickDownColor:'#ef6572',borderVisible:false});
  markers.current=createSeriesMarkers(series.current,[]);
  volumeRef.current=chart.addSeries(HistogramSeries,{priceScaleId:'volume',priceFormat:{type:'volume'},priceLineVisible:false,lastValueVisible:false});chart.priceScale('volume').applyOptions({scaleMargins:{top:.85,bottom:0}});
  const range=()=>{const visible=chart.timeScale().getVisibleLogicalRange();if(visible?.from<35&&!following.current)older.current?.();};chart.timeScale().subscribeVisibleLogicalRangeChange(range);
  const manual=()=>{following.current=false;};host.current.addEventListener('wheel',manual,{passive:true});host.current.addEventListener('pointerdown',manual);
  const observer=typeof IntersectionObserver==='function'?new IntersectionObserver(entries=>{inView.current=entries[0]?.isIntersecting!==false;}):null;observer?.observe(host.current);
  const unbindReadout=bindChartReadout(chart,series.current,volumeRef.current,bar=>readoutSink.current?.(bar));
  const theme=bindChartAppearance(chart),resize=observeChartSize(host.current,chart),element=host.current;
  return()=>{unbindReadout();observer?.disconnect();element.removeEventListener('wheel',manual);element.removeEventListener('pointerdown',manual);chart.timeScale().unsubscribeVisibleLogicalRangeChange(range);resize();theme();emaSeries.current.clear();chart.remove();chartRef.current=null;series.current=null;markers.current=null;};
 },[]);
 useLayoutEffect(()=>{
  const chart=chartRef.current;if(!chart)return;updateChartSeries(series.current,rows.map(r=>({...r,time:chartTime(r.time)})),identity);updateChartSeries(volumeRef.current,volume?rows.map(r=>typeof r.volume==='number'&&Number.isFinite(r.volume)&&r.volume>=0?{time:chartTime(r.time),value:r.volume,color:r.close>=r.open?'rgba(38,184,158,.45)':'rgba(239,101,114,.45)'}:{time:chartTime(r.time)}):[],identity);
  if(!rows.length)return;
  if(following.current)chart.timeScale().setVisibleLogicalRange(cashRange&&viewMode.current==='all'?{from:0,to:rows.length+3}:latestChartRange(rows.map(r=>chartTime(r.time)),tf));
 },[rows,volume,identity,tf]);
 useEffect(()=>{
  const chart=chartRef.current;if(!chart)return;
  for(const period of EMA_PERIODS){
   if(source.id!=='emaScanner'||tf!=='1D'||instrument!=='cash'||!emaOn[period]){if(emaSeries.current.has(period)){chart.removeSeries(emaSeries.current.get(period));emaSeries.current.delete(period);}continue;}
   if(!emaSeries.current.has(period))emaSeries.current.set(period,chart.addSeries(LineSeries,{title:`EMA ${period}`,color:EMA_COLORS[period],lineWidth:2,lastValueVisible:true,priceLineVisible:false,crosshairMarkerVisible:false,autoscaleInfoProvider:()=>null}));
   updateChartSeries(emaSeries.current.get(period),emaOverlays[period]||[],identity);
  }
 },[emaOverlays,source.id,tf,instrument,emaOn,identity]);
 useEffect(()=>{if(markers.current)updateChartMarkers(markers.current,source.id==='emaScanner'?terminalAnnotations(rows,row,source,tf,instrument).markers:[]);},[rows,row,source,tf,instrument]);
 useEffect(()=>{if(!series.current)return;const lines=[];if(rangeOn&&instrument==='cash')for(const [title,value,color] of [['52-week high',researchRange?.high,'#58a6ff'],['52-week low',researchRange?.low,'#c9a6ff']])if(typeof value==='number'&&Number.isFinite(value))lines.push(series.current.createPriceLine({price:value,color,lineWidth:1,lineStyle:LineStyle.Dashed,title}));return()=>{for(const line of lines)try{series.current?.removePriceLine(line);}catch{}};},[rangeOn,instrument,researchRange?.high,researchRange?.low]);

 useEffect(()=>{
  if(!series.current||source.id!=='ibrScanner'||instrument!=='cash')return;
  const target=series.current,lines=[];
  for(const [key,title,color] of [['mother_high','Mother high','#d9ac52'],['mother_low','Mother low','#d9ac52'],['child_high','Child high','#58a6ff'],['child_low','Child low','#58a6ff']]){
   const value=row?.watchlist?.[key];if(typeof value==='number'&&Number.isFinite(value)&&value>0)lines.push(target.createPriceLine({price:value,color,lineWidth:1,lineStyle:LineStyle.Dashed,title}));
  }
  return()=>{if(series.current!==target)return;for(const line of lines)try{target.removePriceLine(line);}catch{}};
 },[source.id,row?.id,instrument,row?.watchlist]);
 const latest=()=>{following.current=true;viewMode.current='latest';void refresh.current?.();if(rows.length)chartRef.current?.timeScale().setVisibleLogicalRange(latestChartRange(rows.map(r=>chartTime(r.time)),tf));};
 const chooseYears=value=>{following.current=true;viewMode.current='all';if(value===years){if(rows.length)chartRef.current?.timeScale().setVisibleLogicalRange({from:0,to:rows.length+3});}else configure({years:value});};
 const focus=()=>{const index=terminalSignalIndex(rows,row?.signal_at,tf);if(index<0){setError('Signal time is outside loaded history. Pan to that session before focusing.');return;}following.current=false;chartRef.current?.timeScale().setVisibleLogicalRange({from:Math.max(0,index-35),to:index+15});};
 return <section className="terminalChart current panel"><div className="panelHead"><div><h3>{row?.symbol||'Select a symbol'}</h3><span className="muted">{shown?.contract||instrument} · {shown?.source_at?new Date(shown.source_at).toLocaleString('en-IN',{timeZone:'Asia/Kolkata'}):'Saved history'} · IST</span></div><button onClick={onExpand}>{expanded?'Restore':'Expand'}</button></div><div className="watchlistFilters terminalChartTools"><label>Timeframe<select aria-label="Terminal chart timeframe" value={tf} onChange={e=>configure({tf:e.target.value})}>{['5m','15m','30m','1h','4h','1D','1W','1M'].map(v=><option key={v}>{v}</option>)}</select></label>{!source.cash_only&&<label>Instrument<select aria-label="Terminal chart instrument" value={instrument} onChange={e=>configure({instrument:e.target.value})}><option value="cash">Cash</option><option value="futures">Futures</option></select></label>}{cashRange&&<div className="stateTabs" role="group" aria-label="Cash chart history range">{[1,3,5,10].map(value=><button type="button" key={value} aria-pressed={years===value} className={years===value?'selected':''} onClick={()=>chooseYears(value)}>{value}Y</button>)}</div>}<ChartIndicatorSelect studyTarget={studyTarget} options={[...(source.id==='emaScanner'&&tf==='1D'?EMA_PERIODS.map(period=>({key:`ema${period}`,label:`EMA ${period}`,checked:emaOn[period],onChange:value=>setEmaOn(old=>({...old,[period]:value}))})):[]),...(instrument==='cash'?[{key:'range',label:'52-week range',checked:rangeOn,onChange:setRangeOn}]:[]),{key:'volume',label:'Volume',checked:volume,onChange:setVolume}]}/><button aria-label="Zoom chart in" onClick={()=>{const scale=chartRef.current?.timeScale(),range=scale?.getVisibleLogicalRange();if(range){following.current=false;const width=(range.to-range.from)*.8;scale.setVisibleLogicalRange({from:range.to-width,to:range.to});}}}>Zoom in</button><button aria-label="Zoom chart out" onClick={()=>{const scale=chartRef.current?.timeScale(),range=scale?.getVisibleLogicalRange();if(range){following.current=false;const width=(range.to-range.from)*1.25;scale.setVisibleLogicalRange({from:range.to-width,to:range.to});}}}>Zoom out</button><button onClick={latest}>Latest candles</button><button disabled={!row?.signal_at} onClick={focus}>Focus signal</button><button disabled={loading} onClick={()=>refresh.current?.()}>Refresh chart</button></div>{source.id==='emaScanner'&&<p className="scannerMetaLine">Daily EMA 10 / 20 / 50 · ±1% proximity or bullish support bounce{row?.watchlist?.['Signal basis']==='Intraday snapshot'?` · Provisional session snapshot · observed ${row.watchlist['Observed at']?new Date(row.watchlist['Observed at']).toLocaleString('en-IN',{timeZone:'Asia/Kolkata'}):'unavailable'}`:''}{tf!=='1D'?' · switch to 1D for the scanner EMA overlays':''}</p>}{source.id==='emaScanner'&&tf==='1D'&&<><div className="watchlistFilters" role="group" aria-label="Daily cash EMA readings"><span>{emaSummary.snapshot?'Saved signal snapshot':emaSummary.provisional?'Latest loaded intraday candle':'Latest loaded daily candle'} · {emaSummary.day||'—'} · Cash <b>{fmt(emaSummary.price)}</b></span>{emaSummary.values.map(({period,value,state})=><span key={period} className={`pnlChip ${state==='Below'?'negative':state==='Above'?'positive':''}`} title={`Daily cash EMA ${period}; ${state.toLowerCase()} at the latest loaded candle`}><b>EMA {period} {fmt(value)}</b> · {state}</span>)}</div><p className="scannerMetaLine">Saved signal {signalLabel} · Cash {fmt(row?.price)}{EMA_PERIODS.map(p=>` · EMA ${p} ${fmt(row?.watchlist?.[`EMA ${p}`])}`).join('')} · Intraday results are checked every 30 minutes; the chart can show a later candle.</p>{emaSummary.failed.length>0&&<p className="priceNote warn" role="status">The saved EMA {emaSummary.failed.join(' / ')} bounce is from the signal time above. The latest loaded cash candle is below that EMA; the saved bounce is not a current confirmation.</p>}{emaSummary.values.some(v=>v.state==='Unavailable')&&<p className="priceNote" role="status">Some daily EMA lines need more saved warm-up candles. Unavailable values are not drawn.</p>}</>}
{loading&&<p role="status" className="muted">Loading saved candles…</p>}{error&&<p className="priceNote" role="status">{error}</p>}{cashRange&&repair?.message&&<p className={`priceNote ${['failed','waiting_login','mapping_missing','migration_required'].includes(repair.state)?'warn':''}`} role="status">{repair.message}{shown?.history?.saved_candles!=null&&` · ${shown.history.saved_candles} saved daily candles`}{repair.state==='ready'&&shown?.history?.available_from&&` · from ${shown.history.available_from}`}{!repair.pending&&['failed','partial','no_history','waiting_login','busy'].includes(repair.state)&&<button type="button" onClick={()=>recover.current?.()}>Retry history</button>}</p>}{volume&&rows.length>0&&!rows.some(r=>r.volume>0)&&<p className="priceNote" role="status">Comparable traded volume is unavailable for this instrument.</p>}{source.id==='ibrScanner'&&<p className="scannerMetaLine terminalIbSummary">Mother {row?.watchlist?.mother_date||'—'} · H {fmt(row?.watchlist?.mother_high)} / L {fmt(row?.watchlist?.mother_low)} · Child {row?.watchlist?.child_date||'—'} · H {fmt(row?.watchlist?.child_high)} / L {fmt(row?.watchlist?.child_low)}</p>}<ChartReadout bar={rows.at(-1)} identity={identity} liveRef={readoutSink}/><div ref={host} className="chartCanvas terminalCanvas" aria-label="Terminal stock chart"/><p className="chartNavigationHint">{cashRange?`Selected ${years}Y history · choose a longer range for older candles · drag to pan · pinch or use Zoom to scale · scroll to details`:'Drag to pan · pinch or use Zoom to scale · scroll to details · older candles load on demand'}</p></section>;
}
