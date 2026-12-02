import test from 'node:test';
import assert from 'node:assert/strict';
import {observeChartSize} from './chartResize.js';
test('chart resizing is coalesced outside the observer callback and cancelled on unmount',()=>{
  const originals={ResizeObserver:globalThis.ResizeObserver,requestAnimationFrame:globalThis.requestAnimationFrame,cancelAnimationFrame:globalThis.cancelAnimationFrame};
  let callback,disconnected=false,id=0;const frames=new Map(),sizes=[];
  globalThis.ResizeObserver=class {constructor(fn){callback=fn;}observe(){}disconnect(){disconnected=true;}};
  globalThis.requestAnimationFrame=fn=>{frames.set(++id,fn);return id;};globalThis.cancelAnimationFrame=id=>frames.delete(id);
  try {
    const container={clientWidth:1000,clientHeight:600},stop=observeChartSize(container,{resize:(...size)=>sizes.push(size)});
    assert.deepEqual(sizes,[[1000,600]]);
    container.clientWidth=800;callback();callback();assert.equal(frames.size,1);assert.equal(sizes.length,1);
    const fn=[...frames.values()][0];frames.clear();fn();assert.deepEqual(sizes.at(-1),[800,600]);
    callback();stop();assert.equal(disconnected,true);assert.equal(frames.size,0);
  } finally {Object.assign(globalThis,originals);}
});
