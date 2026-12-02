import test from 'node:test';
import assert from 'node:assert/strict';
import {PnfSeries,PnfSupertrendSeries,columnTime,columnLabel,pnfData} from './pnfSeries.js';

test('column identities remain stable as the loaded history window advances',()=>{
  const columns=[{index:100,top:101,bottom:100,type:'X'},{index:101,top:102,bottom:101,type:'O'}];
  assert.equal(pnfData(columns)[1].time,pnfData(columns.slice(1))[0].time);
  assert.equal(columnLabel(columnTime(100)),'Col 101');assert.equal(columnLabel('2000-01-01'),'Col 1');
  assert.deepEqual(pnfData([{index:1,top:null,bottom:2}]),[]);
  const view=new PnfSeries();assert.deepEqual(view.priceValueBuilder(columns[1]),[102,101,101]);
});
test('PnF renders only visible columns and uses a bounded silhouette when boxes compress',()=>{
  const view=new PnfSeries(),visited=[];let strokes=0;
  const context={beginPath(){},moveTo(){},lineTo(){},stroke(){strokes++;},arc(){throw Error('Dense views must not draw individual boxes');}};
  view.update({barSpacing:2,bars:Array.from({length:1000},(_,i)=>({x:i*2,originalData:{top:110,bottom:100,type:'O'}})),visibleRange:{from:4,to:8}},view.defaultOptions());
  view.draw({useMediaCoordinateSpace(fn){fn({context,mediaSize:{width:100,height:400}});}},price=>{visited.push(price);return 400-price*3;});
  assert.equal(strokes,4);assert.ok(visited.length<=12);
});
test('Supertrend does not bridge direction changes or missing columns',()=>{
  const view=new PnfSupertrendSeries(),segments=[];let path=[];
  const context={beginPath(){path=[];},moveTo(x,y){path.push([x,y]);},lineTo(x,y){path.push([x,y]);},stroke(){segments.push(path);}};
  const bars=[['green',100,0],['green',102,1],['red',110,2],['red',112,4]].map(([direction,price,time],i)=>({x:10*i,time,originalData:{supertrend:price,supertrend_direction:direction}}));
  view.update({bars,visibleRange:{from:0,to:4}},view.defaultOptions());
  view.draw({useMediaCoordinateSpace(fn){fn({context});}},price=>price);
  assert.deepEqual(segments[1],[[0,100],[10,102]]);
  assert.deepEqual(segments[2],[[19,110],[21,110]]);
  assert.deepEqual(segments[3],[[29,112],[31,112]]);
});
