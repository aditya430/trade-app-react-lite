import {updateChartSeries,updateChartMarkers} from './chartIncremental.js';
import {bindChartAppearance} from './appearance.js';
import React, {useEffect, useRef, useState} from 'react';
import {createChart, LineSeries} from 'lightweight-charts';
import {PnfSeries, PnfSupertrendSeries, columnLabel, pnfData} from './pnfSeries.js';
import {createIndicatorPanes} from './chartIndicatorPanes.js';
import ChartIndicatorSelect from './ChartIndicatorSelect';
import {observeChartSize} from './chartResize.js';

const fmt = value => value == null ? '—' : Number(value).toLocaleString('en-IN', {maximumFractionDigits: 2});
const when = value => value ? new Date(value).toLocaleString('en-IN', {timeZone: 'Asia/Kolkata', dateStyle: 'medium', timeStyle: 'short'}) : '—';

export default function IndexPnfChart({apiFetch, selected, scanner, isLive}) {
  const [data, setData] = useState(null), [error, setError] = useState(''), [fullscreen, setFullscreen] = useState(false), [hover,setHover] = useState(null);
  const [emaOn, setEmaOn] = useState(true), [supertrendOn, setSupertrendOn] = useState(true);
  const [rsiOn,setRsiOn] = useState(false), [macdOn,setMacdOn] = useState(false);
  const box = useRef(null), chartRef = useRef(null), seriesRef = useRef({}), studyPanesRef = useRef(null), initialized = useRef(false), dataRef = useRef(null);
  const symbol = selected?.symbol;
  const path = scanner === 'index003' ? 'index-pnf' : 'index-pnf-v2';
  useEffect(() => {
    setData(null); setError(''); setHover(null); initialized.current = false; dataRef.current = null;
    if (!symbol) return;
    let active = true,pending=false,lastLoad=0,busy=false;
    const controller = new AbortController();
    const load = async () => {
      if(busy)return;busy=true;
      try {
        const result = await apiFetch(`/scanners/${path}/chart/${encodeURIComponent(symbol)}`,{signal:controller.signal});
        if (result.detail || result.status === 'error') throw Error(result.detail || result.message);
        if (active) { pending=!!result.history?.pending;lastLoad=Date.now();setData(result); setError(''); }
      } catch (e) { if (active && e.name !== 'AbortError') setError(e.message); }
      finally{busy=false;}
    };
    load();
    const timer = setInterval(() => {if(document.visibilityState==='visible'&&(pending||(Date.now()-lastLoad>=60000&&(typeof isLive!=='function'||isLive()))))load();},2000);
    return () => { active = false; controller.abort(); clearInterval(timer); };
  }, [apiFetch, path, symbol, isLive]);

  useEffect(() => {
    if (!symbol || !box.current) return;
    const chart = createChart(box.current, {
      autoSize:false,layout:{background:{color:'#0b121d'},textColor:'#9aa8bd',fontFamily:'Inter, system-ui, sans-serif',fontSize:11,panes:{enableResize:true,separatorColor:'#34465c',separatorHoverColor:'#55a99c'}},
      grid:{vertLines:{color:'#16202e'},horzLines:{color:'#16202e'}},
      rightPriceScale:{borderColor:'#273449',minimumWidth:80,scaleMargins:{top:.12,bottom:.08}},
      timeScale:{borderColor:'#273449',barSpacing:20,minBarSpacing:2,rightOffset:3,lockVisibleTimeRangeOnResize:true,tickMarkFormatter:columnLabel},
      localization:{timeFormatter:columnLabel},crosshair:{mode:0},
      handleScroll:{mouseWheel:true,pressedMouseMove:true,horzTouchDrag:true,vertTouchDrag:false},
      handleScale:{mouseWheel:true,pinch:true,axisPressedMouseMove:true},
    });const stopAppearance=bindChartAppearance(chart);
    const pnf = chart.addCustomSeries(new PnfSeries());
    const addLine = (color,title) => chart.addSeries(LineSeries,{color,title,lineWidth:2,priceLineVisible:false,crosshairMarkerVisible:true});
    const ema = addLine('#f0c040','EMA'), supertrend = chart.addCustomSeries(new PnfSupertrendSeries());
    studyPanesRef.current=createIndicatorPanes(chart);
    chart.subscribeCrosshairMove(param => {setHover(param.seriesData?.get(pnf) || null);studyPanesRef.current?.hover(param);});
    seriesRef.current={pnf,ema,supertrend}; chartRef.current=chart;
    initialized.current=false;
    const stopResize=observeChartSize(box.current,chart);
    return () => { stopResize();studyPanesRef.current?.clear();studyPanesRef.current=null;stopAppearance();chart.remove();chartRef.current=null;seriesRef.current={}; };
  }, [symbol,path]);

  useEffect(() => {
    const chart=chartRef.current, series=seriesRef.current;
    if (!chart || !data) return;
    const columns=pnfData(data.columns || []), range=chart.timeScale().getVisibleRange(), old=dataRef.current;
    const following=initialized.current && Math.abs(chart.timeScale().scrollPosition()-3) <= 1;
    const compatible=old?.settings_fingerprint===data.settings_fingerprint;
    series.pnf.applyOptions({boxPercent:data.box_pct || .03});updateChartSeries(series.pnf, columns);
    const points=key => columns.map(column => column[key] != null && Number.isFinite(Number(column[key])) ? {time:column.time,value:Number(column[key])} : {time:column.time});
    updateChartSeries(series.ema, points('ema'));updateChartSeries(series.supertrend, columns);
    const direction=columns.at(-1)?.supertrend_direction;
    series.supertrend.applyOptions({color:direction==='green'?'#35d0b0':'#ff7b80'});
    if (columns.length) {
      if (!initialized.current || !compatible) { chart.priceScale('right').setAutoScale(true);chart.timeScale().setVisibleLogicalRange({from:Math.max(0,columns.length-45),to:columns.length+3}); }
      else if (following) chart.timeScale().scrollToRealTime();
      else if (range) chart.timeScale().setVisibleRange(range);
      initialized.current=true;
    }
    dataRef.current=data;
  }, [data]);
  useEffect(() => { seriesRef.current.ema?.applyOptions({visible:emaOn});seriesRef.current.supertrend?.applyOptions({visible:supertrendOn}); }, [emaOn,supertrendOn,symbol]);
  useEffect(() => {
    const columns=pnfData(data?.columns || []);
    studyPanesRef.current?.update({rows:columns.map(column=>({...column,time:new Date((column.time-19800)*1000).toISOString()})),enabled:{rsi:rsiOn,macd:macdOn},titleSuffix:' · PnF plot',studies:{rsi:{main:columns.map(column=>column.rsi ?? null)},macd:{main:columns.map(column=>column.macd ?? null),signal:columns.map(column=>column.macd_signal ?? null),histogram:columns.map(column=>column.macd_histogram ?? null)}}});
  },[data,rsiOn,macdOn,symbol]);

  if (!symbol) return <div className="chartEmpty">Select an index to view its PnF chart.</div>;
  const columns=data?.columns || [], latest=columns.at(-1), shown=hover || latest;
  const resetView = () => { const chart=chartRef.current;if(!chart) return;chart.priceScale('right').setAutoScale(true);chart.timeScale().setVisibleLogicalRange({from:Math.max(0,columns.length-45),to:columns.length+3}); };
  const zoom = factor => { const chart=chartRef.current;if(chart) chart.timeScale().applyOptions({barSpacing:Math.max(2,Math.min(70,chart.timeScale().options().barSpacing*factor))}); };
  const openTab = () => {
    const url = new URL(window.location.href);
    url.searchParams.set('chart', symbol); url.searchParams.set('scanner', scanner); url.searchParams.set('chartMode', 'pnf');
    window.open(url.toString(), '_blank', 'noopener,noreferrer');
  };
  return <section className={`chartPanel stockChart ${fullscreen ? 'chartFullscreen' : ''}`}>
    <div className="chartTitle"><div><p className="eyebrow">Chart · Spot index · PnF {data?.box_pct ?? '—'}% × {data?.reversal_boxes ?? '—'}</p><h3>{symbol}</h3></div><div className="quote"><button className="miniAction" onClick={openTab}>Open tab ↗</button><button className="miniAction" onClick={() => setFullscreen(value => !value)}>{fullscreen ? 'Exit full screen' : 'Full screen'}</button><b>{fmt(data?.last_price)}</b></div></div>
    <div className="toolRow indicatorControlRow"><ChartIndicatorSelect options={[[`EMA ${data?.ema_period??''}`,emaOn,setEmaOn],[`Supertrend ${data?`(${data.supertrend_period}, ${data.supertrend_multiplier})`:''}`,supertrendOn,setSupertrendOn],['RSI (14)',rsiOn,setRsiOn],['MACD (12, 26, 9)',macdOn,setMacdOn]].map(([label,on,set])=>({key:label,label,checked:on,onChange:set}))}/><button className="miniAction" onClick={() => zoom(1.3)} aria-label="Zoom in">Zoom +</button><button className="miniAction" onClick={() => zoom(1/1.3)} aria-label="Zoom out">Zoom −</button><button className="miniAction" onClick={resetView}>Reset view</button><span className="muted">{columns.length} loaded · {data?.total_columns || 0} total columns · Drag pane separators to resize</span></div>
    {error && <p className="researchError" role="alert">{error}</p>}
    <div className="chartCanvas pnfCanvas integratedChart" style={{height:fullscreen?'calc(100vh - 260px)':`${520+(Number(rsiOn)+Number(macdOn))*150}px`}} ref={box}>
      {!columns.length && <div className="chartOverlay">{!data && !error ? 'Loading PnF chart…' : data?.reason || error || 'PnF history unavailable.'}</div>}
      {shown && <div className="ohlcLegend"><span>Column <b>{shown.index+1}</b> · <b className={shown.type==='X'?'positive':'negative'}>{shown.type === 'X' ? 'X · Rising' : 'O · Falling'}</b>{shown.active ? ' · Active' : ''}</span><span>High <b>{fmt(shown.top)}</b></span><span>Low <b>{fmt(shown.bottom)}</b></span>{emaOn && <span style={{color:'#f0c040'}}>EMA <b>{fmt(shown.ema)}</b></span>}{supertrendOn && <span style={{color:shown.supertrend_direction==='green'?'#35d0b0':'#ff7b80'}}>ST <b>{fmt(shown.supertrend)}</b></span>}</div>}
    </div>
    <p className="chartNavigationHint">Drag to pan · Wheel or pinch to zoom · Drag the price scale to resize · Double-click the price scale to reset</p>
    <div className="chartLegend"><span>X = rising · O = falling · Columns represent price reversals, not time</span><span>Data through {when(data?.data_through)}</span></div>
    <p className="muted">{data?.note}</p>
  </section>;
}
