import {updateChartSeries,updateChartMarkers} from './chartIncremental.js';
import {chartInk, refreshChartAppearance} from './appearance.js';
import {LineSeries, HistogramSeries, LineStyle} from 'lightweight-charts';
import {atr, chartTime, dmi, lineData, macd, relativeStrength, rsi, rvol} from './chartStudies.js';
import {nearestCandleIndex} from './chartOverlays.js';
import {divergenceLineColor} from './divergencePresentation.js';

class PaneLabel {
  constructor(title) { this.text = title; this.view = {zOrder: () => 'top', renderer: () => this}; }
  attached({requestUpdate}) { this.requestUpdate = requestUpdate; }
  detached() { this.requestUpdate = null; }
  paneViews() { return [this.view]; }
  setText(text) { if (this.text === text) return; this.text = text; this.requestUpdate?.(); }
  draw(target) { target.useMediaCoordinateSpace(({context: ctx}) => { ctx.font = '600 11px Inter, system-ui, sans-serif'; const width = ctx.measureText(this.text).width + 16; ctx.fillStyle = chartInk('rgba(11,18,29,.88)','rgba(255,252,245,.94)'); ctx.fillRect(4,4,width,22); ctx.fillStyle = chartInk('#d5e3ef','#304958'); ctx.fillText(this.text,12,19); }); }
}
const format = value => value == null ? '—' : Number(value).toLocaleString('en-IN',{maximumFractionDigits:2});

// Reuse each pane and series on quote refresh; rebuilding would reset dragged sizes.
export function createIndicatorPanes(chart) {
  let signature = ''; const records = new Map();
  const clear = () => { for (const record of records.values()) record.pane.detachPrimitive(record.label); for (const record of records.values()) for (const series of Object.values(record.series)) chart.removeSeries(series); records.clear(); signature = ''; };
  const update = ({rows,enabled,rsiPeriod=14,isDivergence=false,divergencePoints=[],divergenceSide='',divergenceStage='',compareRows=[],compareLabel='',studies={},titleSuffix=''}) => {
    const keys = ['rsi','macd','atr','adx','rvol'].filter(key => enabled[key]);
    if (compareLabel) keys.push('compare');
    const next = JSON.stringify([keys,rsiPeriod,isDivergence,compareLabel,titleSuffix]);
    if (signature !== next) {
      clear(); signature = next;
      const titles = {rsi:`RSI (${rsiPeriod})`,macd:'MACD (12, 26, 9)',atr:'ATR (14)',adx:'ADX / DMI (14)',rvol:'RVOL (20)',compare:`RS · ${compareLabel}`};
      for (const key of keys) {
        const pane = chart.addPane(), index = pane.paneIndex();
        const series = {};
        const add = (name,color,type=LineSeries,options={}) => (series[name] = chart.addSeries(type,{color,lineWidth:2,priceLineVisible:false,lastValueVisible:true,title:name==='main'?titles[key]:name,priceFormat:{type:'price',precision:2,minMove:.01},...options},index));
        const fixed = key==='rsi' ? {autoscaleInfoProvider:()=>({priceRange:{minValue:0,maxValue:100}})} : {};
        add('main',key==='rsi'?(isDivergence?'#58a6ff':'#f0c040'):key==='adx'?'#c9a6ff':'#58a6ff',LineSeries,fixed);
        if (key==='macd') { add('signal','#f0ad5e'); add('histogram','#35b86a',HistogramSeries); }
        if (key==='adx') { add('plus','#35b86a'); add('minus','#ef5350'); }
        if (key==='rsi') { add('divergence','#35d0b0',LineSeries,{title:'',lineWidth:3,lastValueVisible:false,crosshairMarkerVisible:false,autoscaleInfoProvider:()=>null}); for (const price of [30,50,70]) series.main.createPriceLine({price,color:'#53647c',lineWidth:1,lineStyle:LineStyle.Dashed,axisLabelVisible:false}); chart.priceScale('right',index).applyOptions({scaleMargins:{top:0,bottom:0}}); }
        if (key==='rvol' || key==='compare') series.main.createPriceLine({price:key==='rvol'?1:100,color:'#53647c',lineWidth:1,lineStyle:LineStyle.Dashed,axisLabelVisible:false});
        titles[key]+=titleSuffix;
        const label = new PaneLabel(titles[key]); pane.attachPrimitive(label);
        pane.setStretchFactor(isDivergence && key==='rsi'?2:1);
        records.set(key,{key,pane,series,label,title:titles[key],latest:{}});
      }
      chart.panes()[0]?.setStretchFactor(isDivergence?4:3);
    }
    for (const record of records.values()) {
      const {key,series} = record; let values;
      if (key==='rsi') values={main:rsi(rows,rsiPeriod)};
      if (key==='rsi' && isDivergence && rsiPeriod===11) values.main=values.main.map((value,index)=>Number.isFinite(rows[index].divergence_rsi_11)?rows[index].divergence_rsi_11:value);
      if (key==='macd') values=macd(rows);
      if (key==='atr') values={main:atr(rows)};
      if (key==='adx') { const result=dmi(rows); values={main:result.adx,plus:result.plus,minus:result.minus}; }
      if (key==='rvol') values={main:rvol(rows)};
      if (key==='compare') values={main:relativeStrength(rows,compareRows)};
      if (studies[key]) values=studies[key];
      for (const [name,array] of Object.entries(values)) {
        let points=lineData(rows,array);
        if (name==='histogram') points=points.map(point=>point.value==null?point:{...point,color:point.value>=0?'rgba(53,184,106,.65)':'rgba(239,83,80,.65)'});
        updateChartSeries(series[name], points);
        record.latest[name]=array.at(-1) ?? null;
      }
      if (key==='rsi') {
        series.divergence.applyOptions({color:divergenceLineColor(divergenceSide),lineStyle:['forming','provisional'].includes(divergenceStage)?LineStyle.Dashed:LineStyle.Solid});
        const pivots=(isDivergence?divergencePoints:[]).map(point=>{const index=nearestCandleIndex(rows,point.time);const value=values.main[index];return index>=0&&value!=null?{time:chartTime(rows[index].time),value}:null;}).filter(Boolean);
        const unique=[...new Map(pivots.map(point=>[point.time,point])).values()].sort((a,b)=>a.time-b.time);
        updateChartSeries(series.divergence, unique.length>=2?unique:[]);
      }
      record.label.setText(record.title+' · '+Object.entries(record.latest).map(([name,value])=>(name==='main'?'':name+' ')+format(value)).join(' / '));
    }
    refreshChartAppearance(chart);
  };
  const hover = param => { for (const record of records.values()) { const values=param.time==null?record.latest:Object.fromEntries(Object.entries(record.series).filter(([name])=>name!=='divergence').map(([name,series])=>[name,param.seriesData?.get(series)?.value ?? null])); record.label.setText(record.title+' · '+Object.entries(values).map(([name,value])=>(name==='main'?'':name+' ')+format(value)).join(' / ')); } };
  return {update,hover,clear,records};
}
