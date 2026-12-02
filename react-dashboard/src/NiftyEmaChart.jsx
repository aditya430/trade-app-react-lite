import OptionChartIdentity from './OptionChartIdentity.jsx';
import {updateChartSeries,updateChartMarkers} from './chartIncremental.js';
import {latestChartRange,updateChartViewport,observeChartInteraction} from './chartViewport.js';
import {pairedNiftyBars,synchronizeNiftyCharts} from './niftyOptionChartData';
import {bindChartAppearance} from './appearance.js';
import ChartIndicatorSelect from './ChartIndicatorSelect';
import React, {useEffect, useMemo, useRef, useState} from 'react';
import {CandlestickSeries, LineSeries, LineStyle, createChart, createSeriesMarkers} from 'lightweight-charts';
import {EmaCloud, emaCrossMarkers} from './niftyEmaCloud.js';
import {observeChartSize} from './chartResize.js';
import {createIndicatorPanes} from './chartIndicatorPanes.js';
import {niftyChartBars, niftyTradeMarkers, niftyTradeRange} from './niftyEmaChartData.js';
import {usePagedChart} from './usePagedChart.js';
import {mergeNiftyChart} from './niftyChartPaging.js';

const fmt=value=>value==null?'—':Number(value).toLocaleString('en-IN',{maximumFractionDigits:2});
const when=value=>value?new Date(value).toLocaleString('en-IN',{timeZone:'Asia/Kolkata',day:'2-digit',month:'short',hour:'2-digit',minute:'2-digit',hour12:false}):'—';
const chartStamp=time=>typeof time==='number'?when(new Date((time-19800)*1000).toISOString()):'';
const validLevel=value=>value!=null&&value!==''&&Number.isFinite(Number(value))&&Number(value)>0;

export default function NiftyEmaChart({apiFetch,snapshot,isLive,selectedTrade,onSelectTrade,chartOnly=false}) {
  const [instrument,setInstrument]=useState('futures');
  const [tf,setTf]=useState('5m'),[reload,setReload]=useState(0),[fullscreen,setFullscreen]=useState(false),[hover,setHover]=useState(null);
  const [ema9On,setEma9On]=useState(true),[ema21On,setEma21On]=useState(true),[markersOn,setMarkersOn]=useState(true),[stopOn,setStopOn]=useState(true);
  const [cloudOn,setCloudOn]=useState(true),[crossesOn,setCrossesOn]=useState(true);
  const [rsiOn,setRsiOn]=useState(false),[macdOn,setMacdOn]=useState(false);
  const optionBox=useRef(null),optionChartRef=useRef(null),optionSeriesRef=useRef({});
  const box=useRef(null),chartRef=useRef(null),seriesRef=useRef({}),panesRef=useRef(null),viewRef=useRef(null),eventRef=useRef([]),selectRef=useRef(onSelectTrade);
  selectRef.current=onSelectTrade;
  const tradeId=selectedTrade?.id ? String(selectedTrade.id) : '';
  const sourceKey=`${tf}:${tradeId}:${instrument}`;
  const chartPath=useMemo(()=>{const query=new URLSearchParams({tf,instrument});if(tradeId)query.set('trade_id',tradeId);return `/scanners/nifty-ema-otm/chart?${query}`;},[tf,tradeId,instrument]);
  const {data,error,loading:busy,loadOlder}=usePagedChart({apiFetch,path:chartPath,key:sourceKey,isLive,closed:selectedTrade?.status==='closed',intervalMs:60000,mergeResponse:mergeNiftyChart,refreshKey:`${reload}:${selectedTrade?.exit_time||''}`});
  const olderRef=useRef(loadOlder);olderRef.current=loadOlder;
  const trades=useMemo(()=>[...(snapshot?.open_positions || []),...(snapshot?.closed_trades || [])],[snapshot]);
  const bars=useMemo(()=>niftyChartBars(data?.key===sourceKey?data.candles:tf==='5m'&&!tradeId&&instrument==='cash'?snapshot?.chart:[]),[data,sourceKey,tf,tradeId,snapshot?.chart]);
  const annotations=useMemo(()=>niftyTradeMarkers(bars,selectedTrade?[selectedTrade]:trades,tf),[bars,trades,selectedTrade,tf]);
  const optionData=data?.key===sourceKey?data.option:null;
  const optionTrade=optionData?.trade;
  const paired=useMemo(()=>pairedNiftyBars(bars,data?.key===sourceKey?data.option?.candles:[],optionTrade,tf),[bars,data,sourceKey,optionTrade,tf]);
  eventRef.current=annotations.events;

  useEffect(()=>setHover(null),[sourceKey]);

  useEffect(()=>{
    if(!box.current)return;
    const chart=createChart(box.current,{
      autoSize:false,layout:{background:{color:'#0b121d'},textColor:'#9aa8bd',fontFamily:'Inter, system-ui, sans-serif',fontSize:11,panes:{enableResize:true,separatorColor:'#34465c',separatorHoverColor:'#55a99c'}},
      grid:{vertLines:{color:'#16202e'},horzLines:{color:'#16202e'}},
      rightPriceScale:{borderColor:'#273449',minimumWidth:82,scaleMargins:{top:.17,bottom:.14}},
      timeScale:{borderColor:'#273449',timeVisible:true,secondsVisible:false,rightOffset:4,barSpacing:8,minBarSpacing:2,lockVisibleTimeRangeOnResize:true},
      localization:{timeFormatter:chartStamp,priceFormatter:value=>fmt(value)},crosshair:{mode:0},
      handleScroll:{mouseWheel:true,pressedMouseMove:true,horzTouchDrag:true,vertTouchDrag:false},handleScale:{mouseWheel:true,pinch:true,axisPressedMouseMove:true},
    });const stopAppearance=bindChartAppearance(chart);
    const candles=chart.addSeries(CandlestickSeries,{upColor:'#26b89e',downColor:'#ef6572',wickUpColor:'#26b89e',wickDownColor:'#ef6572',borderVisible:false});
    const add=(color,title)=>chart.addSeries(LineSeries,{color,title,lineWidth:2,priceLineVisible:false});
    const ema9=add('#47d5bd','EMA 9'),ema21=add('#ff8c88','EMA 21');
    const entry=chart.addSeries(LineSeries,{color:'#69b9ff',title:'Index entry',lineWidth:1,lineStyle:LineStyle.Dashed,priceLineVisible:false,lastValueVisible:false,autoscaleInfoProvider:()=>null});
    const markers=createSeriesMarkers(candles,[]);
    const cloud=new EmaCloud();candles.attachPrimitive(cloud);
    seriesRef.current={candles,ema9,ema21,entry,markers,cloud,stop:null};chartRef.current=chart;panesRef.current=createIndicatorPanes(chart);
    chart.subscribeCrosshairMove(param=>{const row=param.seriesData?.get(candles);setHover(row?{...row,ema9:param.seriesData.get(ema9)?.value,ema21:param.seriesData.get(ema21)?.value}:null);panesRef.current?.hover(param);});
    chart.subscribeClick(param=>{const event=eventRef.current.find(item=>item.id===param.hoveredObjectId)||eventRef.current.find(item=>item.time===param.time);if(event)selectRef.current?.(event.tradeId);});
    const stopInteraction=observeChartInteraction(box.current,()=>{if(viewRef.current)viewRef.current.following=false;});
    const loadPrefix=range=>{if(range&&range.from<60&&viewRef.current?.following===false)olderRef.current?.();};
    chart.timeScale().subscribeVisibleLogicalRangeChange(loadPrefix);
    const stopResize=observeChartSize(box.current,chart);
    return()=>{chart.timeScale().unsubscribeVisibleLogicalRangeChange(loadPrefix);stopInteraction();stopResize();panesRef.current?.clear();candles.detachPrimitive(cloud);stopAppearance();chart.remove();chartRef.current=null;seriesRef.current={};viewRef.current=null;};
  },[]);

  useEffect(()=>{
    if(!optionBox.current||!chartRef.current)return;
    const chart=createChart(optionBox.current,{layout:{background:{color:'#0b121d'},textColor:'#9aa8bd',fontFamily:'Inter, system-ui, sans-serif',fontSize:11},grid:{vertLines:{color:'#16202e'},horzLines:{color:'#16202e'}},rightPriceScale:{minimumWidth:82,borderColor:'#273449'},timeScale:{timeVisible:true,secondsVisible:false,rightOffset:4,barSpacing:8,minBarSpacing:2,lockVisibleTimeRangeOnResize:true},localization:{timeFormatter:chartStamp,priceFormatter:fmt},handleScroll:{mouseWheel:true,pressedMouseMove:true,horzTouchDrag:true,vertTouchDrag:false},handleScale:{mouseWheel:true,pinch:true,axisPressedMouseMove:true}});
    const appearance=bindChartAppearance(chart),resize=observeChartSize(optionBox.current,chart);
    const stopInteraction=observeChartInteraction(optionBox.current,()=>{if(viewRef.current)viewRef.current.following=false;});
    const loadPrefix=range=>{if(range&&range.from<60&&viewRef.current?.following===false)olderRef.current?.();};
    chart.timeScale().subscribeVisibleLogicalRangeChange(loadPrefix);
    const candles=chart.addSeries(CandlestickSeries,{upColor:'#26b89e',downColor:'#ef6572',wickUpColor:'#26b89e',wickDownColor:'#ef6572',borderVisible:false});
    const anchors=Object.fromEntries(['entry','exit'].map(kind=>{const series=chart.addSeries(LineSeries,{lineVisible:false,priceLineVisible:false,lastValueVisible:false,color:'rgba(0,0,0,0)'});return [kind,{series,markers:createSeriesMarkers(series,[])}];}));
    optionChartRef.current=chart;optionSeriesRef.current={candles,anchors,entry:null};
    const unsync=synchronizeNiftyCharts([chartRef.current,chart]);
    return()=>{chart.timeScale().unsubscribeVisibleLogicalRangeChange(loadPrefix);stopInteraction();unsync();appearance();resize();chart.remove();optionChartRef.current=null;optionSeriesRef.current={};};
  },[]);

  useEffect(()=>{
    const chart=chartRef.current,s=seriesRef.current;if(!chart||!s.candles)return;
    const scale=chart.timeScale();
    const previous=viewRef.current?{...viewRef.current,range:scale.getVisibleLogicalRange()}:null;
    updateChartSeries(s.candles, paired.index);
    const optionSeries=optionSeriesRef.current;
    if(optionSeries.candles){
      updateChartSeries(optionSeries.candles, paired.option);
      for(const [kind,anchor] of Object.entries(optionSeries.anchors)){
        const fills=paired.fills.filter(f=>f.kind===kind),prices=new Map(fills.map(f=>[f.time,f.price]));
        updateChartSeries(anchor.series, paired.times.map(time=>prices.has(time)?{time,value:prices.get(time)}:{time}));
        updateChartMarkers(anchor.markers, markersOn?fills.map(f=>({time:f.time,position:kind==='entry'?'belowBar':'aboveBar',shape:kind==='entry'?'arrowUp':'arrowDown',color:kind==='entry'?'#61d69b':'#f4c16b',text:`${kind==='entry'?'Buy':'Exit'} ₹${fmt(f.price)}`})):[]);
      }
      if(optionSeries.entry){optionSeries.candles.removePriceLine(optionSeries.entry);optionSeries.entry=null;}
      if(validLevel(optionTrade?.entry_price))optionSeries.entry=optionSeries.candles.createPriceLine({price:Number(optionTrade.entry_price),color:'#69b9ff',lineWidth:1,lineStyle:LineStyle.Dashed,axisLabelVisible:true,title:'Premium entry'});
    }
    const line=key=>bars.map(bar=>bar[key]==null?{time:bar.chartTime}:{time:bar.chartTime,value:Number(bar[key])});
    updateChartSeries(s.ema9, line('ema9'));updateChartSeries(s.ema21, line('ema21'));
    updateChartMarkers(s.markers, [...(markersOn?annotations.markers:[]),...(crossesOn?emaCrossMarkers(bars):[])].sort((a,b)=>a.time-b.time||a.id.localeCompare(b.id)));
    s.cloud.update(bars,cloudOn);
    if(s.stop){s.candles.removePriceLine(s.stop);s.stop=null;}
    if(instrument==='cash'&&stopOn&&selectedTrade?.status==='open'&&validLevel(selectedTrade.index_stop))s.stop=s.candles.createPriceLine({price:Number(selectedTrade.index_stop),color:'#f4c16b',lineWidth:1,lineStyle:LineStyle.Dashed,axisLabelVisible:true,title:'Current index stop'});
    const entryIndex=annotations.events.find(event=>event.kind==='entry')?.index;
    if(instrument==='cash'&&selectedTrade&&entryIndex!=null&&validLevel(selectedTrade.index_entry)&&bars.length>entryIndex+1){
      const exitIndex=annotations.events.find(event=>event.kind==='exit')?.index??bars.length-1;
      updateChartSeries(s.entry, exitIndex>entryIndex?[{time:bars[entryIndex].chartTime,value:Number(selectedTrade.index_entry)},{time:bars[exitIndex].chartTime,value:Number(selectedTrade.index_entry)}]:[]);
    }else updateChartSeries(s.entry, []);
    viewRef.current=updateChartViewport(chart,previous,paired.times,sourceKey,tf,bars.at(-1)?.time);
    const range=scale.getVisibleLogicalRange();if(range&&optionChartRef.current)optionChartRef.current.timeScale().setVisibleLogicalRange(range);
    // Native chart layout can emit its initial full-range resize after data was
    // assigned. Fit the chosen trade once after that layout, never on refresh.
    let firstFrame,secondFrame;
    if(paired.axis.length&&(!previous||previous.key!==sourceKey))firstFrame=requestAnimationFrame(()=>{secondFrame=requestAnimationFrame(()=>{
      if(chartRef.current===chart&&viewRef.current?.key===sourceKey&&viewRef.current.following)scale.setVisibleLogicalRange(latestChartRange(paired.times,tf,bars.at(-1)?.time));
    });});
    return()=>{cancelAnimationFrame(firstFrame);cancelAnimationFrame(secondFrame);};
  },[bars,annotations,markersOn,cloudOn,crossesOn,stopOn,selectedTrade,sourceKey,tf,paired,optionTrade]);

  useEffect(()=>{seriesRef.current.ema9?.applyOptions({visible:ema9On});seriesRef.current.ema21?.applyOptions({visible:ema21On});},[ema9On,ema21On]);
  useEffect(()=>{panesRef.current?.update({rows:bars,enabled:{rsi:rsiOn,macd:macdOn}});},[bars,rsiOn,macdOn]);
  const reset=()=>{const chart=chartRef.current;if(!chart)return;chart.priceScale('right').setAutoScale(true);viewRef.current={...viewRef.current,following:true};chart.timeScale().setVisibleLogicalRange(latestChartRange(paired.times,tf,bars.at(-1)?.time));};
  const zoom=factor=>{const scale=chartRef.current?.timeScale();if(scale)scale.applyOptions({barSpacing:Math.max(2,Math.min(60,scale.options().barSpacing*factor))});};
  const openTab=()=>{const url=new URL(window.location.href);url.searchParams.set('chart','NIFTY');url.searchParams.set('scanner','niftyEmaOtm');if(tradeId)url.searchParams.set('trade_id',tradeId);else url.searchParams.delete('trade_id');window.open(url.toString(),'_blank','noopener,noreferrer');};
  const current=hover||bars.at(-1),visibleData=data?.key===sourceKey?data:null;
  const eventsAtHover=hover?annotations.events.filter(event=>event.time===hover.time):[];
  return <div className="optionPairCharts"><div className="optionPairGrid"><section className={`optionPairPanel chartPanel stockChart niftyEmaInteractive ${fullscreen?'chartFullscreen':''}`} aria-label="Interactive NIFTY EMA chart">
    <div className="chartTitle"><div><p className="eyebrow">Chart · {visibleData?.underlying_contract||'NIFTY futures'} · {tf} · signals on spot 5m</p><h3>NIFTY 50</h3></div><div className="quote">
      {!chartOnly&&<button className="miniAction" onClick={openTab}>Open tab ↗</button>}<button className="miniAction" onClick={()=>setFullscreen(value=>!value)}>{fullscreen?'Exit full screen':'Full screen'}</button><b>{fmt(bars.at(-1)?.close)}</b>
    </div></div>
    <div className="chartToolbar"><div className="toolRow chartPrimaryControls"><label>Underlying<select aria-label="NIFTY chart instrument" value={instrument} onChange={event=>setInstrument(event.target.value)}><option value="futures">Futures</option><option value="cash">Cash / spot</option></select></label><span className="toolLabel">Timeframe</span><div className="stateTabs chartModeRow">{['5m','15m','30m','1h','1D'].map(value=><button key={value} className={tf===value?'selected':''} onClick={()=>{setHover(null);setTf(value);}}>{value}</button>)}</div>
      <button className="miniAction" onClick={()=>zoom(1.3)}>Zoom +</button><button className="miniAction" onClick={()=>zoom(1/1.3)}>Zoom −</button><button className="miniAction" onClick={reset}>Latest candles</button>{selectedTrade&&<button className="miniAction" onClick={()=>{viewRef.current={...viewRef.current,following:false};chartRef.current?.timeScale().setVisibleLogicalRange(niftyTradeRange(paired.axis,selectedTrade,tf));}}>Focus trade</button>}
      {selectedTrade&&<button className="miniAction" onClick={()=>onSelectTrade?.(null)}>Latest / all trades</button>}<button className="miniAction" disabled={busy} onClick={()=>setReload(value=>value+1)}>{busy?'Updating…':'Refresh chart'}</button><span className="muted">{bars.length} candles · IST{data?.history?.pending?' · Loading older history…':''}</span>
    </div><div className="toolRow indicatorControlRow"><ChartIndicatorSelect studyTarget={{chartRef,rows:bars,identity:sourceKey,profile:'nifty'}} options={[["EMA cloud",cloudOn,setCloudOn],["EMA crosses",crossesOn,setCrossesOn],["EMA 9",ema9On,setEma9On],["EMA 21",ema21On,setEma21On],["Trade markers",markersOn,setMarkersOn],["Current stop",stopOn,setStopOn],["RSI",rsiOn,setRsiOn],["MACD",macdOn,setMacdOn]].map(([label,on,set])=>({key:label,label,checked:on,onChange:set}))}/></div></div>
    {error&&<p className="researchError" role="alert">{error}</p>}
    {selectedTrade&&<p className="muted">Signal audit: {selectedTrade.signal_at_entry?.ema9!=null&&selectedTrade.signal_at_entry?.ema21!=null ? `EMA 9 ${fmt(selectedTrade.signal_at_entry.ema9)} · EMA 21 ${fmt(selectedTrade.signal_at_entry.ema21)} · Close ${fmt(selectedTrade.signal_at_entry.index_close)} · ${selectedTrade.signal_at_entry.alignment || (selectedTrade.signal_at_entry.ema9>selectedTrade.signal_at_entry.ema21?'bullish':selectedTrade.signal_at_entry.ema9<selectedTrade.signal_at_entry.ema21?'bearish':'neutral')} · Signal candle ${when(selectedTrade.signal_bar_time)} · ${selectedTrade.rule_version||selectedTrade.version||'Legacy rules'}` : 'Signal-time EMA values were not recorded for this trade; chart history is not proof of the original evaluation.'}</p>}
    {selectedTrade&&<p className="muted niftyTradeSummary">{selectedTrade.side} {fmt(selectedTrade.strike)} · Option entry ₹{fmt(selectedTrade.entry_price)} at {when(selectedTrade.entry_time)}{selectedTrade.status==='closed'?` · Exit ₹${fmt(selectedTrade.exit_price)} at ${when(selectedTrade.exit_time)} · ${String(selectedTrade.exit_reason||'').replaceAll('_',' ')}`:''} · <span className={Number(selectedTrade.net_pnl??selectedTrade.unrealized_pnl)>=0?'pos':'neg'}>Option net P&amp;L ₹{fmt(selectedTrade.net_pnl??selectedTrade.unrealized_pnl)}</span></p>}
    <div className="chartCanvas integratedChart" ref={box} style={{height:fullscreen?'calc(100vh - 280px)':`${340+(Number(rsiOn)+Number(macdOn))*155}px`}}>
      {!bars.length&&<div className="chartOverlay">{busy?'Loading market candles…':visibleData?.warning||error||'Waiting for index candles.'}</div>}
      {current&&<div className="ohlcLegend"><span>{chartStamp(hover?.time??current.chartTime)}</span>{['open','high','low','close'].map(key=><span key={key}>{key[0].toUpperCase()} <b>{fmt(current[key])}</b></span>)}<span style={{color:'#47d5bd'}}>EMA 9 <b>{fmt(current.ema9)}</b></span><span style={{color:'#ff8c88'}}>EMA 21 <b>{fmt(current.ema21)}</b></span>{!hover&&current.complete===false&&<span>Forming candle</span>}</div>}
    </div>
    <p className="chartNavigationHint">Drag to pan · Wheel / pinch to zoom · Drag the price scale to adjust · Double-click the scale to reset · Click a marked candle or position row to inspect that trade</p>
    {eventsAtHover.length>0&&<p className="muted" role="status">{eventsAtHover.map(event=>`${event.trade.side} ${event.kind} · ${when(event.timestamp)} · option premium ₹${fmt(event.premium)}`).join(' | ')}</p>}
    <div className="chartLegend"><span><i style={{background:'#47d5bd'}}/>EMA 9</span><span><i style={{background:'#ff8c88'}}/>EMA 21</span><span>Cloud: green bullish / red bearish · Circles = confirmed EMA crosses · Arrows = option executions · Gold = exit · {annotations.events.length} execution markers in loaded history</span></div>
    {annotations.missing.length>0&&<p className="muted">{annotations.missing.length} execution marker(s) fall outside the loaded candles. Select the trade row to load its dates; a just-recorded execution appears when its candle is available.</p>}
    {visibleData?.warning&&<p className="muted">{visibleData.warning}</p>}<p className="muted">{visibleData?.note||'Index candles and recorded option execution times. Option premiums are not index prices. The display timeframe does not change strategy rules.'}</p>
  </section>
  <section className="current panel optionPairPanel" aria-label="NIFTY EMA exact option premium chart"><OptionChartIdentity row={optionTrade||{}} data={optionData||{}}/>
    <div className="panelHead"><div><p className="eyebrow">Synchronized option chart · {tf} · IST</p><h3>{optionTrade?`NIFTY ${fmt(optionTrade.strike)} ${optionTrade.side} · ${optionTrade.expiry}`:'Option premium'}</h3></div><span className="muted">{optionData?.instrument_key||'Select a recorded trade'}</span></div>
    <p className="scannerMetaLine">Index above · exact option contract below · pan or zoom either chart to move both · arrows mark actual option entry/exit premiums</p>
    {optionData?.warning&&<p className="priceNote warn" role="status">{optionData.warning}</p>}
    <div className="chartCanvas" ref={optionBox} style={{height:310,minWidth:0,width:'100%'}} aria-label="Interactive option candlestick chart">{!paired.premium.length&&<div className="chartOverlay">{busy?'Loading exact-contract option candles…':optionData?.warning||'Choose an open or closed trade to view its exact option contract.'}</div>}</div>
  </section></div></div>;
}
