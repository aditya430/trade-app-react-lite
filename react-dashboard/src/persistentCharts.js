import {useEffect,useRef} from 'react';
import {createChart,createSeriesMarkers} from 'lightweight-charts';
import {updateChartSeries,updateChartMarkers} from './chartIncremental.js';

export function createSeriesReconciler(realChart){
 const entries=[],wrapped=new WeakMap(),pricePools=new Map(),plugins=new Map();
 let used=0,identity='',usedPlugins=new Set();
 const wrap=real=>{
  if(wrapped.has(real))return wrapped.get(real);
  const proxy=new Proxy(real,{get(target,key){
   if(key==='_realSeries')return target;
   if(key==='_dataIdentity')return identity;
   if(key==='setData')return rows=>updateChartSeries(target,rows,identity);
   if(key==='createPriceLine')return options=>{
    let pool=pricePools.get(target);if(!pool){pool={lines:[],used:0};pricePools.set(target,pool);}
    const index=pool.used++,signature=JSON.stringify(options);let item=pool.lines[index];
    if(!item){item={line:target.createPriceLine(options),signature};pool.lines.push(item);}
    else if(item.signature!==signature){item.line.applyOptions(options);item.signature=signature;}
    return item.line;
   };
   const value=target[key];return typeof value==='function'?value.bind(target):value;
  }});wrapped.set(real,proxy);return proxy;
 };
 const remove=item=>{const plugin=plugins.get(item.series);try{plugin?.detach?.();}catch{}plugins.delete(item.series);pricePools.delete(item.series);wrapped.delete(item.series);realChart.removeSeries(item.series);};
 const proxy=new Proxy(realChart,{get(target,key){
  if(key==='remove')return ()=>{}; // React cleanup releases listeners; the hook owns final destruction.
  if(key==='addSeries')return (type,options,pane)=>{
   const index=used++,signature=JSON.stringify(options);let item=entries[index];
   if(item&&item.type!==type){remove(item);entries[index]=item=null;}
   if(!item){item={series:target.addSeries(type,options,pane),type,signature};entries[index]=item;}
   else if(item.signature!==signature){item.series.applyOptions(options);item.signature=signature;}
   return wrap(item.series);
  };
  if(key==='removeSeries')return series=>target.removeSeries(series._realSeries||series);
  const value=target[key];return typeof value==='function'?value.bind(target):value;
 }});
 return {
  begin(nextIdentity=''){identity=nextIdentity;used=0;usedPlugins=new Set();for(const pool of pricePools.values())pool.used=0;return proxy;},
  wrapSeries:wrap,
  markers(series,values){const raw=series._realSeries||series;let plugin=plugins.get(raw);if(!plugin){plugin=createSeriesMarkers(raw,[]);plugins.set(raw,plugin);}usedPlugins.add(raw);updateChartMarkers(plugin,values);return plugin;},
  end(){
   for(const item of entries.splice(used)){if(item)remove(item);}
   for(const [series,pool] of pricePools){for(const item of pool.lines.splice(pool.used))try{series.removePriceLine(item.line);}catch{}}
   for(const [series,plugin] of plugins)if(!usedPlugins.has(series)){try{updateChartMarkers(plugin,[]);}catch{}}
  },
 };
}

export function usePersistentCharts(){
 const store=useRef(null);
 if(!store.current){
  const records=new Map();let identity='',generation=0;
  store.current={
   beginFrame(value){identity=value;for(const record of records.values())record.touched=false;},
   begin(host,options){let record=records.get(host);if(!record){const chart=createChart(host,options);record={chart,pool:createSeriesReconciler(chart),meta:{}};records.set(host,record);}else record.chart.applyOptions(options);record.touched=true;return record.pool.begin(identity);},
   meta:host=>records.get(host)?.meta,
   real:host=>records.get(host)?.chart,
   markersFor(host,series,values){return records.get(host).pool.markers(series,values);},
   finishFrame(){for(const record of records.values())if(record.touched)record.pool.end();},
   activate(){generation++;},
   release(){const version=++generation;queueMicrotask(()=>{if(generation!==version)return;for(const record of records.values()){record.meta.panes?.clear();record.chart.remove();}records.clear();});},
  };
 }
 useEffect(()=>{store.current.activate();return()=>store.current.release();},[]);
 return store.current;
}
