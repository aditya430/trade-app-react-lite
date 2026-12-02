import test from 'node:test';
import assert from 'node:assert/strict';
import {cloudPolygons,emaCrossMarkers,EmaCloud} from './niftyEmaCloud.js';

test('cloud splits exactly at a crossover, is neutral at equality and handles null warmup',()=>{
  assert.deepEqual(cloudPolygons({x:0,fast:5,slow:5},{x:10,fast:5,slow:5}),[]);
  const polygons=cloudPolygons({x:0,fast:4,slow:6},{x:10,fast:6,slow:4});
  assert.equal(polygons.length,2);assert.equal(polygons[0].bullish,true);assert.equal(polygons[1].bullish,false);
  assert.deepEqual(polygons[0].points[1],[5,5]);
});
test('only completed EMA crosses get circles, separate from trade arrows',()=>{
  const bars=[{chartTime:1,ema9:null,ema21:null},{chartTime:2,ema9:9,ema21:10},{chartTime:3,ema9:11,ema21:10,complete:false}];
  assert.deepEqual(emaCrossMarkers(bars),[]);
  bars[2].complete=true;
  assert.equal(emaCrossMarkers(bars)[0].text,'EMA bullish cross');
  bars.push({chartTime:4,ema9:9,ema21:10,complete:true});
  assert.equal(emaCrossMarkers(bars)[1].text,'EMA bearish cross');
  assert.equal(emaCrossMarkers(bars)[0].shape,'circle');
});
test('native cloud uses current chart coordinates on pan, zoom, resize and toggles',()=>{
  let offset=0,ratio=1,updates=0;const drawn=[];
  const ctx={beginPath(){},moveTo(x,y){drawn.push([x,y]);},lineTo(){},closePath(){},fill(){}};
  const cloud=new EmaCloud();cloud.attached({chart:{timeScale:()=>({getVisibleLogicalRange:()=>({from:0,to:2}),timeToCoordinate:t=>t*ratio+offset})},series:{priceToCoordinate:p=>100-p*ratio},requestUpdate:()=>updates++});
  cloud.update([{chartTime:1,ema9:12,ema21:10},{chartTime:2,ema9:13,ema21:11}]);
  const target={useMediaCoordinateSpace:f=>f({context:ctx,mediaSize:{width:1000,height:500}})};
  cloud.draw(target);offset=30;ratio=2;cloud.draw(target);
  assert.deepEqual(drawn,[[1,88],[32,76]]);
  cloud.update([],false);cloud.draw(target);assert.equal(drawn.length,2);assert.equal(updates,2);
  cloud.detached();cloud.draw(target);
});
