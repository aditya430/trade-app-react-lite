import {LineSeries,HistogramSeries,LineStyle} from 'lightweight-charts';
import {chartTime} from './chartStudies.js';
import {createStudyCalculator} from './displayStudies.js';
import {updateChartSeries} from './chartIncremental.js';
import {refreshChartAppearance} from './appearance.js';
export function createStudyRenderer(chart){
 const records=new Map(),calculator=createStudyCalculator(),colors=['#58a6ff','#f0c040','#c9a6ff','#35d0b0','#ef8a50'];
 const remove=record=>{for(const s of Object.values(record.series))try{chart.removeSeries(s);}catch{};};
 return {update(rows,studies,identity=''){
  const results=calculator.compute(rows,studies),keep=new Set(results.map(s=>s.id));for(const [id,r] of records)if(!keep.has(id)){remove(r);records.delete(id);}
  for(const [index,result] of results.entries()){
   const signature=JSON.stringify([result.title,result.overlay,Object.keys(result.values)]);let record=records.get(result.id);
   if(record&&record.signature!==signature){remove(record);records.delete(result.id);record=null;}
   if(!record){const pane=result.overlay?0:chart.addPane().paneIndex(),series={};for(const name of Object.keys(result.values)){const histogram=name==='histogram',dots=result.title.startsWith('Parabolic SAR');series[name]=chart.addSeries(histogram?HistogramSeries:LineSeries,{title:`${result.title}${name==='main'?'':' · '+name}`,color:colors[(index+(name==='signal'?1:0))%colors.length],lineWidth:2,...(dots?{lineVisible:false,pointMarkersVisible:true,pointMarkersRadius:2}:{}),priceLineVisible:false,lastValueVisible:true,priceFormat:{type:'price',precision:2,minMove:.01}},pane);}
    const thresholds=result.title.startsWith('RSI')?[30,70]:result.title.startsWith('Stochastic')?[20,80]:result.title.startsWith('Williams')?[-80,-20]:result.title.startsWith('CCI')?[-100,100]:result.title.startsWith('MACD')?[0]:[];if(!result.overlay)for(const price of thresholds)series.main?.createPriceLine({price,color:'#53647c',lineWidth:1,lineStyle:LineStyle.Dashed,axisLabelVisible:false});record={signature,series};records.set(result.id,record);}
   for(const [name,values] of Object.entries(result.values))updateChartSeries(record.series[name],rows.map((r,i)=>values[i]==null||result.reason?{time:chartTime(r.time)}:{time:chartTime(r.time),value:values[i],...(name==='histogram'?{color:(result.title.startsWith('MACD')?values[i]>=0:r.close>=r.open)?'rgba(53,184,106,.6)':'rgba(239,83,80,.6)'}:{})}),identity);
  }
  refreshChartAppearance(chart);return results.map(r=>({id:r.id,title:r.title,reason:r.reason}));
 },clear(){for(const r of records.values())remove(r);records.clear();calculator.clear();},get size(){return records.size;}};
}
