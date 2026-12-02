import test from 'node:test';
import assert from 'node:assert/strict';
import {createIndicatorPanes} from './chartIndicatorPanes.js';
import {chartTime,rsi} from './chartStudies.js';
import {LineStyle} from 'lightweight-charts';
import {chooseDivergenceChartRows,remapDivergencePoints} from './chartOverlays.js';

function fakeChart(){
  const base={setStretchFactor(value){this.stretch=value;}};
  const chart={panesList:[base],seriesList:[],panes(){return this.panesList;},addPane(){const pane={setStretchFactor:base.setStretchFactor,paneIndex:()=>chart.panesList.indexOf(pane),attachPrimitive(label){this.label=label;},detachPrimitive(){this.label=null;}};chart.panesList.push(pane);return pane;},addSeries(type,options,index){const series={pane:this.panesList[index],options,data:[],applyOptions(next){Object.assign(this.options,next);},setData(data){this.data=data;},createPriceLine(){}};this.seriesList.push(series);return series;},removeSeries(series){this.seriesList=this.seriesList.filter(item=>item!==series);if(!this.seriesList.some(item=>item.pane===series.pane))this.panesList=this.panesList.filter(item=>item!==series.pane);}};
  chart.priceScale=()=>({applyOptions(){}});
  return chart;
}
const rows=Array.from({length:65},(_,i)=>({time:new Date(Date.UTC(2026,0,i+1)).toISOString(),open:100+i,high:103+i,low:99+i,close:102+i,volume:100}));
test('quote refresh reuses native panes and preserves user-dragged height ratios',()=>{
  const chart=fakeChart(),panes=createIndicatorPanes(chart),options={rows,enabled:{rsi:true,macd:true}};
  panes.update(options);const record=panes.records.get('rsi');record.pane.setStretchFactor(7);
  panes.update({...options,rows:[...rows,{...rows.at(-1),time:'2026-03-07T00:00:00Z',close:150}]});
  assert.equal(panes.records.get('rsi'),record);assert.equal(record.pane.stretch,7);assert.equal(chart.panes().length,3);
  assert.deepEqual([...panes.records.get('macd').series.histogram.data].at(-1).time,chartTime('2026-03-07T00:00:00Z'));
  panes.update({rows,enabled:{macd:true}});assert.equal(chart.panes().length,2);assert.equal(panes.records.has('rsi'),false);
  panes.clear();assert.equal(chart.seriesList.length,0);assert.equal(chart.panes().length,1);
});
test('RSI divergence endpoints use the displayed candles and shared price timestamps',()=>{
  const panes=createIndicatorPanes(fakeChart());
  panes.update({rows,enabled:{rsi:true},rsiPeriod:11,isDivergence:true,divergencePoints:[{time:rows[20].time,rsi:1},{time:rows[40].time,rsi:1}]});
  assert.deepEqual(panes.records.get('rsi').series.divergence.data,[{time:chartTime(rows[20].time),value:rsi(rows,11)[20]},{time:chartTime(rows[40].time),value:rsi(rows,11)[40]}]);
});
test('PnF panes consume full-engine values without recomputing RSI on truncated columns',()=>{
  const panes=createIndicatorPanes(fakeChart());
  panes.update({rows:rows.slice(0,2),enabled:{rsi:true},studies:{rsi:{main:[40,60]}},titleSuffix:' · PnF plot'});
  assert.deepEqual(panes.records.get('rsi').series.main.data.map(point=>point.value),[40,60]);
  assert.match(panes.records.get('rsi').label.text,/PnF plot/);
});
test('divergence chart uses the full-history RSI samples that generated the signal',()=>{
  const panes=createIndicatorPanes(fakeChart());
  const snapshotRows=rows.map((row,index)=>({...row,divergence_rsi_11:40+index/10}));
  const points=[20,40].map(index=>({time:rows[index].time,rsi:snapshotRows[index].divergence_rsi_11}));
  panes.update({rows:snapshotRows,enabled:{rsi:true},rsiPeriod:11,isDivergence:true,divergencePoints:points});
  assert.deepEqual(panes.records.get('rsi').series.divergence.data.map(point=>point.value),[42,44]);
  assert.equal(panes.records.get('rsi').series.main.data[20].value,42);
});
test('bearish RSI connectors are red and bullish connectors green without resetting pane sizes',()=>{
  const panes=createIndicatorPanes(fakeChart()),options={rows,enabled:{rsi:true},rsiPeriod:11,isDivergence:true};
  panes.update({...options,divergenceSide:'short'});
  const pane=panes.records.get('rsi');pane.pane.setStretchFactor(7);
  assert.equal(pane.series.divergence.options.color,'#ef6d70');
  panes.update({...options,divergenceSide:'long'});
  assert.equal(panes.records.get('rsi'),pane);
  assert.equal(pane.series.divergence.options.color,'#35d0b0');
  assert.equal(pane.pane.stretch,7);
});

test('Forming connectors draw immediately, become solid on confirmation, and preserve pane sizing',()=>{
  const chart=fakeChart(),panes=createIndicatorPanes(chart);
  const snapshot=rows.map((row,index)=>({...row,divergence_rsi_11:40+index/10}));
  const points=[20,64].map(index=>({time:snapshot[index].time,price:snapshot[index].high,rsi:snapshot[index].divergence_rsi_11}));
  const fresh=chooseDivergenceChartRows(snapshot.slice(0,-1),snapshot,points);
  const mapped=remapDivergencePoints(fresh,points,'high');
  const options={rows:fresh,enabled:{rsi:true},rsiPeriod:11,isDivergence:true,divergencePoints:mapped,divergenceSide:'short'};
  panes.update({...options,divergenceStage:'forming'});
  const record=panes.records.get('rsi');record.pane.setStretchFactor(7);
  assert.deepEqual(record.series.divergence.data,[{time:chartTime(points[0].time),value:42},{time:chartTime(points[1].time),value:46.4}]);
  assert.equal(record.series.divergence.options.lineStyle,LineStyle.Dashed);
  assert.equal(record.series.divergence.options.color,'#ef6d70');
  panes.update({...options,divergenceStage:'swing_confirmed'});
  assert.equal(panes.records.get('rsi'),record);
  assert.equal(record.series.divergence.options.lineStyle,LineStyle.Solid);
  assert.equal(record.pane.stretch,7);
});
