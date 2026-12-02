import {test} from 'node:test';
import assert from 'node:assert/strict';
import {THEME_KEY,readTheme,applyTheme,chartAppearance,bindChartAppearance,chartSeriesColor,THEMES,THEME_PALETTES,weeklyTheme,nextThemeBoundary} from './appearance.js';

test('appearance persists across visits and unavailable storage is harmless',()=>{
  const saved=new Map(),storage={getItem:key=>saved.get(key),setItem:(key,value)=>saved.set(key,value)},root={dataset:{},style:{}};
  assert.equal(readTheme(storage),'auto');
  applyTheme('cream',root,storage);assert.equal(root.style.colorScheme,'light');assert.equal(readTheme(storage),'cream');
  applyTheme('white',root,storage);assert.equal(readTheme(storage),'white');
  applyTheme('dark',root,storage);assert.equal(root.style.colorScheme,'dark');
  saved.set(THEME_KEY,'corrupt');assert.equal(readTheme(storage),'auto');
  const blocked={getItem(){throw Error('blocked');},setItem(){throw Error('blocked');}};
  assert.equal(readTheme(blocked),'auto');assert.equal(applyTheme('cream',root,blocked),'cream');
});

test('chart theme updates paint without changing the logical range, series or dragged pane sizes',()=>{
  let callback,disconnected=false;globalThis.MutationObserver=class{constructor(fn){callback=fn;}observe(){}disconnect(){disconnected=true;}};
  const options={color:'#f0c040'},series={options:()=>options,applyOptions:value=>Object.assign(options,value)};
  const patches=[],chart={applyOptions:patch=>patches.push(patch),panes:()=>[{getSeries:()=>[series]}]},root={dataset:{theme:'dark'}};
  const stop=bindChartAppearance(chart,root);root.dataset.theme='cream';callback();
  assert.equal(options.color,'#966400');assert.equal(patches.at(-1).layout.background.color,'#fffcf5');
  assert.deepEqual(Object.keys(patches.at(-1).timeScale),['borderColor']);
  assert.deepEqual(Object.keys(patches.at(-1).layout.panes),['separatorColor','separatorHoverColor']);
  root.dataset.theme='dark';callback();assert.equal(options.color,'#f0c040');
  stop();assert.ok(disconnected);delete globalThis.MutationObserver;
});

const luminance=hex=>hex.slice(1).match(/../g).map(x=>parseInt(x,16)/255).map(v=>v<=.04045?v/12.92:((v+.055)/1.055)**2.4).reduce((sum,v,i)=>sum+v*[.2126,.7152,.0722][i],0);
const contrast=(a,b)=>(Math.max(luminance(a),luminance(b))+.05)/(Math.min(luminance(a),luminance(b))+.05);
test('light chart axes and main indicator colors have readable contrast',()=>{
  for(const theme of Object.keys(THEME_PALETTES).filter(key=>!THEME_PALETTES[key].dark)){
    const paint=chartAppearance(theme);assert.ok(contrast(paint.layout.textColor,paint.layout.background.color)>4.5);
    for(const color of ['#f0c040','#dceaf4','#55d8ae','#c9a6ff'])assert.ok(contrast(chartSeriesColor(color,theme),paint.layout.background.color)>4.5);
  }
});

test('daily defaults follow all seven weekdays and the India midnight boundary',()=>{
 const expected=['sun','white','rose','sage','gold','white','charcoal'];
 for(let day=0;day<7;day++)assert.equal(weeklyTheme(new Date(Date.UTC(2026,10,29+day,6))),expected[day]);
 const root={dataset:{},style:{}},saved=new Map(),storage={getItem:key=>saved.get(key),setItem:(key,value)=>saved.set(key,value)};
 const before=new Date('2026-11-30T18:29:59.000Z'),after=new Date('2026-11-30T18:30:00.000Z');
 assert.equal(applyTheme('auto',root,storage,before),'white');assert.equal(root.dataset.themePreference,'auto');assert.equal(nextThemeBoundary(before),1025);
 assert.equal(applyTheme('auto',root,storage,after),'rose');assert.equal(readTheme(storage),'auto');
 assert.equal(applyTheme('ocean',root,storage,after),'ocean');assert.equal(readTheme(storage),'ocean');
 assert.equal(Object.keys(THEMES).length,11);
 applyTheme('charcoal',root,storage);assert.equal(root.style.colorScheme,'dark');
});
