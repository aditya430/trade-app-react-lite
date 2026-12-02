import test from 'node:test';import assert from 'node:assert/strict';
import {popoverPlacement} from './popoverPlacement.js';
test('a table popup uses measured height, stays on screen and opens above a low header',()=>{
  const p=popoverPlacement({left:900,top:600,bottom:620},{width:280,height:500},{width:1000,height:700});
  assert.equal(p.top,96);assert.equal(p.left,712);assert.ok(p.top+500<=692);
});
test('a small popup stays just below its trigger when space is available',()=>{
  const p=popoverPlacement({left:100,top:50,bottom:70},{width:280,height:200},{width:1000,height:700});
  assert.equal(p.top,74);assert.equal(p.left,100);
});
test('mobile keyboard and zoom viewport offsets bound every popup control',()=>{
  const viewport={width:320,height:300,offsetLeft:10,offsetTop:100};
  const p=popoverPlacement({left:300,top:340,bottom:360},{width:280,height:650},viewport);
  assert.ok(p.left>=18&&p.left+280<=322);
  assert.equal(p.top,108);assert.equal(p.maxHeight,284);
});
