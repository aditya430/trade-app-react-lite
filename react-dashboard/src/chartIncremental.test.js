import test from 'node:test';
import assert from 'node:assert/strict';
import {updateChartSeries,updateChartMarkers,mergeChartPages} from './chartIncremental.js';
import {createSeriesReconciler} from './persistentCharts.js';

const bar=(time,value=1)=>({time,value});
function series(){return {sets:[],updates:[],setData(rows){this.sets.push(rows);},update(row,historical){this.updates.push([row,historical]);},applyOptions(){},createPriceLine(){return {applyOptions(){}};},removePriceLine(){}};}

test('unchanged refresh skips drawing; newest bar and append use incremental updates',()=>{
 const s=series(),rows=[bar(1),bar(2)];
 assert.equal(updateChartSeries(s,rows),'reset');
 assert.equal(updateChartSeries(s,rows.map(r=>({...r}))),'unchanged');
 assert.equal(updateChartSeries(s,[bar(1),bar(2,2),bar(3)]),'updated');
 assert.equal(s.sets.length,1);assert.deepEqual(s.updates,[[bar(2,2),false],[bar(3),false]]);
});
test('corrected old bars use historical updates, while prepend or timeframe change resets',()=>{
 const s=series();updateChartSeries(s,[bar(1),bar(2),bar(3)],'5m');
 updateChartSeries(s,[bar(1,9),bar(2),bar(3)],'5m');
 assert.deepEqual(s.updates,[[bar(1,9),true]]);
 updateChartSeries(s,[bar(0),bar(1,9),bar(2),bar(3)],'5m');assert.equal(s.sets.length,2);
 updateChartSeries(s,[bar(0),bar(1,9),bar(2),bar(3)],'1h');assert.equal(s.sets.length,3);
});
test('marker refresh and merged page overlaps do not duplicate data',()=>{
 let calls=0;const plugin={setMarkers(){calls++;}};
 updateChartMarkers(plugin,[bar(1)]);updateChartMarkers(plugin,[bar(1)]);assert.equal(calls,1);
 assert.deepEqual(mergeChartPages([bar(9),bar(10)],[bar(8),bar(9,3)]),[bar(8),bar(9,3),bar(10)]);
});
test('overlay reconciliation reuses series and price lines instead of rebuilding charts',()=>{
 const added=[],removed=[];const chart={addSeries(type,options){const s=series();s.type=type;added.push(s);return s;},removeSeries(s){removed.push(s);}};
 const pool=createSeriesReconciler(chart),type={};
 const first=pool.begin('TEST:5m').addSeries(type,{title:'EMA'});first.setData([bar(1)]);first.createPriceLine({price:10});pool.end();
 const second=pool.begin('TEST:5m').addSeries(type,{title:'EMA'});second.setData([bar(1),bar(2)]);second.createPriceLine({price:11});pool.end();
 assert.equal(first,second);assert.equal(added.length,1);assert.equal(added[0].sets.length,1);assert.equal(added[0].updates.length,1);
 pool.begin('TEST:5m');pool.end();assert.deepEqual(removed,added);
});
