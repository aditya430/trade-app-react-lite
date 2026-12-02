import OptionChartIdentity from './OptionChartIdentity.jsx';
import {usePersistentCharts} from './persistentCharts.js';
import {usePagedChart} from './usePagedChart.js';
import React,{useEffect,useMemo,useRef,useState} from 'react';
import {CandlestickSeries,LineSeries,LineStyle} from 'lightweight-charts';
import {bindChartAppearance} from './appearance';
import {observeChartSize} from './chartResize';
import {createIndicatorPanes} from './chartIndicatorPanes';
import ChartIndicatorSelect from './ChartIndicatorSelect';
import {API_PATHS} from './dashboardLoading';
import {bookTime,optionBookChartData,optionBookEma,optionBookLatestRange,optionBookChartSelection,rebaseOptionBookRange} from './optionBookChart';
import {EmaCloud,emaCrossMarkers} from './niftyEmaCloud';
export default function OptionBookCharts({apiFetch,row,path,isLive,initialTf}){
 const chartPool=usePersistentCharts();
 const supertrend=row.book==='nifty_supertrend',priceAction=row.book==='price_action';
 const [instrument,setInstrument]=useState(supertrend||priceAction?'cash':'futures');
 const defaultTf=priceAction?(row.profile==='positional'?'1D':'15m'):'5m',swing=['index_swing','stock_swing'].includes(row.book),[tf,setTf]=useState(['5m','15m','1h','1D'].includes(initialTf)?initialTf:defaultTf);
 const signalAt=row.signal_time||row.signal_at_entry?.signal_time;
 const selection=optionBookChartSelection(row),[preview,setPreview]=useState({key:selection.key,side:row.side||''});
 const previewSide=preview.key===selection.key?preview.side:row.side||'';
 const [averages,setAverages]=useState(!supertrend&&!priceAction),[levels,setLevels]=useState(true),[markers,setMarkers]=useState(true),[rsi,setRsi]=useState(supertrend),[macd,setMacd]=useState(false),[cloudOn,setCloudOn]=useState(true);
 const [stOn,setStOn]=useState(true),[bbOn,setBbOn]=useState(true),[pivotOn,setPivotOn]=useState(true);
 const under=useRef(null),option=useRef(null),charts=useRef([]),ranges=useRef({}),followLatest=useRef(true);
 const identity=selection.identity,key=`${selection.key}:${tf}:${previewSide}:${instrument}`;
 useEffect(()=>{setTf(['5m','15m','1h','1D'].includes(initialTf)?initialTf:defaultTf);},[selection.key,initialTf,defaultTf]);
 useEffect(()=>{followLatest.current=true;},[key]);
 const params=new URLSearchParams({tf,instrument,book:row.book,...(identity?{identity}:{}),...(previewSide?{preview_side:previewSide}:{})});
 const {data,error,loadOlder}=usePagedChart({apiFetch,path:`${path}/charts/${encodeURIComponent(row.symbol)}?${params}`,key,isLive,closed:row.status==='closed',intervalMs:60000});
 const studyRows=useMemo(()=>optionBookChartData(data||{},tf).underlying.map(b=>({...b,time:new Date((b.time-19800)*1000).toISOString()})),[data,tf]);
 const olderRef=useRef(loadOlder);olderRef.current=loadOlder;
 useEffect(()=>{
  if(!data||data.key!==key||!under.current||!option.current)return;
  chartPool.beginFrame(key);
  const aligned=optionBookChartData(data,tf),instances=[],cleaners=[];let busy=false;
  [under.current,option.current].forEach((host,index)=>{
   const chart=chartPool.begin(host,{layout:{background:{color:'#0b121d'},textColor:'#9aa8bd',fontFamily:'Inter, system-ui, sans-serif',fontSize:11,panes:{enableResize:true}},rightPriceScale:{minimumWidth:84,borderColor:'#273449'},grid:{vertLines:{color:'#16202e'},horzLines:{color:'#16202e'}},timeScale:{timeVisible:tf!=='1D',rightOffset:4,lockVisibleTimeRangeOnResize:true},localization:{timeFormatter:t=>new Date((t-19800)*1000).toLocaleString('en-IN',{timeZone:'Asia/Kolkata',day:'2-digit',month:'short',...(tf==='1D'?{year:'numeric'}:{hour:'2-digit',minute:'2-digit',hour12:false})})},handleScroll:{mouseWheel:true,pressedMouseMove:true,horzTouchDrag:true,vertTouchDrag:false},handleScale:{mouseWheel:true,pinch:true,axisPressedMouseMove:true}});
   chartPool.meta(host).markers=(series,values)=>chartPool.markersFor(host,series,values);
   let down=null;const press=e=>{down=[e.clientX,e.clientY];},move=e=>{if(down&&e.buttons&&Math.hypot(e.clientX-down[0],e.clientY-down[1])>3)followLatest.current=false;},manual=()=>{followLatest.current=false;};host.addEventListener('pointerdown',press);host.addEventListener('pointermove',move);host.addEventListener('wheel',manual,{passive:true});host.addEventListener('touchmove',manual,{passive:true});cleaners.push(()=>{host.removeEventListener('pointerdown',press);host.removeEventListener('pointermove',move);host.removeEventListener('wheel',manual);host.removeEventListener('touchmove',manual);});
   cleaners.push(bindChartAppearance(chart),observeChartSize(host,chart));const rows=index?aligned.option:aligned.underlying;
   const candles=chart.addSeries(CandlestickSeries,{upColor:'#26b89e',downColor:'#ef6572',wickUpColor:'#26b89e',wickDownColor:'#ef6572',borderVisible:false});candles.setData(rows.map(b=>b.open==null?{time:b.time}:b));
   const line=(title,color,points,execution=false)=>{const series=chart.addSeries(LineSeries,{title,color,lineStyle:execution?LineStyle.Dashed:LineStyle.Solid,priceLineVisible:false,lineWidth:supertrend||priceAction?2:1,...(execution?{autoscaleInfoProvider:()=>null}:{})});series.setData(points);};
   if(!index&&supertrend&&instrument==='cash'&&data.studies){
    const study=data.studies.rows||[],points=(field,direction)=>study.map(b=>({time:bookTime(b.time,tf),...(Number.isFinite(b[field])&&(direction==null||b.supertrend_direction===direction)?{value:b[field]}:{})}));
    if(stOn){line('Supertrend · green','#26b89e',points('supertrend',1));line('Supertrend · red','#ef6572',points('supertrend',-1));}
    if(bbOn){line('Upper Bollinger','#69b9ff',points('bb_upper'));line('Lower Bollinger','#69b9ff',points('bb_lower'));}
    if(pivotOn){line('Previous-session R1','#26b89e',points('R1'));line('Previous-session S1','#ef6572',points('S1'));}
   }
   if(!index&&averages)for(const [n,color] of (swing?[[20,'#d9b967'],[50,'#69b9ff'],[200,'#c49ce2']]:[[9,'#26b89e'],[21,'#ef6572']]))line(`EMA ${n}`,color,optionBookEma(rows,n));
   if(!index&&row.book==='ema_refinement'){
    const fast=optionBookEma(rows,9),slow=optionBookEma(rows,21),bars=rows.map((b,i)=>({...b,chartTime:b.time,ema9:fast[i].value,ema21:slow[i].value,complete:b.open!=null}));
    const cloud=new EmaCloud();candles.attachPrimitive(cloud);cloud.update(bars,cloudOn);cleaners.push(()=>candles.detachPrimitive(cloud));
    if(markers)chartPool.meta(host).markers(candles,emaCrossMarkers(bars));
   }
   const active=data.trades?.find(p=>p.trade_id===row.trade_id)||row,start=bookTime(active.entry_at,tf),end=aligned.times.at(-1);
   if(levels&&!index&&priceAction&&instrument==='cash'){const evidence=row.pattern_evidence||row.signal_at_entry?.pattern_evidence,edge=evidence?.line;if(edge&&signalAt)line('Confirmed swing trendline',row.side==='PE'?'#ef6572':'#26b89e',[{time:bookTime(edge.first,tf),value:edge.first_price},{time:bookTime(signalAt,tf),value:edge.projected}],true);}
   if(levels&&!index&&priceAction&&instrument==='cash'&&signalAt&&end!=null){const from=bookTime(signalAt,tf);if(from<=end)for(const [label,value] of [['Setup level',row.level||row.signal_at_entry?.level],['Trigger',row.trigger||row.signal_at_entry?.trigger],['Structural stop',row.cash_stop],['Target',row.cash_target]])if(Number.isFinite(value))line(label,label.includes('stop')?'#ef6572':label==='Target'?'#26b89e':'#69b9ff',[{time:from,value},...(end>from?[{time:end,value}]:[])],true);}
   if(levels&&(index||instrument==='cash')&&start!=null&&end>=start){for(const [label,value] of (index?[['Premium entry',active.entry_price],['Premium stop',active.premium_stop]]:[['Underlying entry',active.cash_entry],['Underlying stop',active.cash_stop],['Underlying target',active.cash_target]]))if(Number.isFinite(value))line(label,label.includes('stop')?'#ef6572':label.includes('target')?'#26b89e':'#69b9ff',[{time:start,value},...(end>start?[{time:end,value}]:[])],true);}
   if(markers&&(index||instrument==='cash')){const fills=aligned.fills.filter(f=>Number.isFinite(index?f.premium:f.cash)),points=new Map(fills.map(f=>[f.time,index?f.premium:f.cash]));
    const anchor=chart.addSeries(LineSeries,{lineVisible:false,pointMarkersVisible:false,priceLineVisible:false,lastValueVisible:false,color:'rgba(0,0,0,0)'});anchor.setData(aligned.times.map(time=>points.has(time)?{time,value:points.get(time)}:{time}));
    chartPool.meta(host).markers(anchor,fills.map(f=>({time:f.time,position:f.kind==='entry'?'belowBar':'aboveBar',shape:f.kind==='entry'?'arrowUp':'arrowDown',color:f.kind==='entry'?'#26b89e':'#efbd67',text:`${f.kind==='entry'?'Buy':'Exit'} ${f.side}`})));
   }
   if(!index){const meta=chartPool.meta(host);const panes=meta.panes||(meta.panes=createIndicatorPanes(chartPool.real(host)));panes.update({rows:(data.underlying||[]).map(b=>({...b,time:new Date((bookTime(b.time,tf)-19800)*1000).toISOString()})),enabled:{rsi,macd},rsiPeriod:data.studies?.parameters?.rsi_period||14});chart.subscribeCrosshairMove(panes.hover);cleaners.push(()=>{chart.unsubscribeCrosshairMove(panes.hover);});}
   const sync=range=>{if(busy||!range)return;if(range.from<60&&!followLatest.current)olderRef.current?.();busy=true;ranges.current[key]={range:{...range},times:aligned.times};instances.forEach(other=>{if(other!==chart)other.timeScale().setVisibleLogicalRange(range);});busy=false;};
   chart.timeScale().subscribeVisibleLogicalRangeChange(sync);cleaners.push(()=>{chart.timeScale().unsubscribeVisibleLogicalRangeChange(sync);chart.remove();});instances.push(chart);
  });
  chartPool.finishFrame();
  charts.current=instances;busy=true;const saved=ranges.current[key],restored=saved&&rebaseOptionBookRange(saved.range,saved.times,aligned.times);
  instances.forEach(chart=>{if(!followLatest.current&&restored)chart.timeScale().setVisibleLogicalRange(restored);else if(aligned.times.length)chart.timeScale().setVisibleLogicalRange(optionBookLatestRange(aligned.times,tf,data.chart_session));});busy=false;
  return()=>{busy=true;cleaners.forEach(fn=>fn());charts.current=[];};
 },[data,key,tf,row,swing,instrument,averages,levels,markers,rsi,macd,cloudOn,stOn,bbOn,pivotOn,supertrend]);
 const shown=data?.key===key?data:null,premiumSide=shown?.option_side||(row.instrument_key||row.selected_contract?.instrument_key?row.side:previewSide)||row.side;
 const openTab=()=>{const scanner=Object.keys(API_PATHS).find(id=>path===`/scanners/${API_PATHS[id]}`);const url=new URL(location.href);url.search=new URLSearchParams({chart:row.symbol,scanner,book:row.book,identity,tf,instrument});window.open(url.toString(),'_blank','noopener,noreferrer');};
 return <section className="current panel"><div className="panelHead"><h3>{row.symbol} · underlying and {premiumSide?`${premiumSide} option`:"option"}</h3><button onClick={openTab}>Open tab ↗</button></div><div className="watchlistFilters"><label>Underlying<select aria-label="Option underlying instrument" value={instrument} onChange={e=>setInstrument(e.target.value)}><option value="futures">Futures</option><option value="cash">Cash / spot</option></select></label><label>Timeframe<select value={tf} onChange={e=>setTf(e.target.value)}>{['5m','15m','1h','1D'].map(t=><option key={t} value={t}>{t}</option>)}</select></label>{!supertrend&&!row.instrument_key&&!row.selected_contract?.instrument_key&&<label>Option preview<select aria-label="Option preview side" value={previewSide} onChange={e=>setPreview({key:selection.key,side:e.target.value})}><option value="">Choose side</option><option value="CE">CE · bullish</option><option value="PE">PE · bearish</option></select></label>}<ChartIndicatorSelect studyTarget={{chart:()=>chartPool.real(under.current),rows:studyRows,identity:key,profile:'options'}} options={[...(supertrend&&instrument==='cash'?[["supertrend","Supertrend",stOn,setStOn],["bollinger","Bollinger Bands",bbOn,setBbOn],["pivots","Daily R1 / S1",pivotOn,setPivotOn]]:[]),...(row.book==='ema_refinement'?[["cloud","EMA 9/21 cloud",cloudOn,setCloudOn]]:[]),["averages","EMAs",averages,setAverages],["levels","Execution levels",levels,setLevels],["markers","Entry / exit arrows",markers,setMarkers],["rsi","RSI",rsi,setRsi],["macd","MACD",macd,setMacd]].map(([key,label,checked,onChange])=>({key,label,checked,onChange}))}/><button onClick={()=>{followLatest.current=true;delete ranges.current[key];const times=optionBookChartData(shown||{},tf).times;if(times.length)charts.current.forEach(c=>c.timeScale().setVisibleLogicalRange(optionBookLatestRange(times,tf,shown?.chart_session)));}}>Latest candles</button><button onClick={()=>{followLatest.current=false;delete ranges.current[key];charts.current.forEach(c=>c.timeScale().fitContent());}}>Fit chart</button></div>{error&&<p className="priceNote warn" role="alert">{error}</p>}{shown?.preview_only&&<p className="priceNote">Chart preview only · {shown.option_contract}. Strike selected from the cash/spot reference candle ({Number(shown.preview_reference_price).toLocaleString('en-IN',{maximumFractionDigits:2})}). This contract is not a qualified signal or a paper position.</p>}{row.direction_reason&&<p className="priceNote">{row.direction_reason}</p>}{shown?.message&&<p className="priceNote warn">{shown.message}</p>}<div className="optionPairCharts optionBookPair"><div className="optionPairGrid"><article className="optionPairPanel"><div className="optionChartCaption"><p className="muted priceNote">Underlying price · {shown?.underlying_contract||'Underlying'} · last candle {shown?.underlying_last_at?new Date(shown.underlying_last_at).toLocaleString('en-IN',{timeZone:'Asia/Kolkata'}):'unavailable'} · pan or zoom either chart to move both · IST</p></div><div ref={under} className="chartCanvas" style={{height:rsi||macd?460:310,width:'100%',minWidth:0}} aria-label="Option book underlying chart"/></article><article className="optionPairPanel"><div className="optionChartCaption"><OptionChartIdentity row={row} data={shown||{}}/><p className="muted priceNote">Option premium · {shown?.option_contract||row.contract||row.selected_contract?.contract||'Select a preview side'} · last candle {shown?.option_last_at?new Date(shown.option_last_at).toLocaleString('en-IN',{timeZone:'Asia/Kolkata'}):'unavailable'} · actual paper fill arrows</p></div><div ref={option} className="chartCanvas" style={{height:310,width:'100%',minWidth:0}} aria-label="Option book premium chart"/></article></div></div></section>;
}
