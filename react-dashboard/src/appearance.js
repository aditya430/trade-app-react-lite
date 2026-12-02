export const THEME_KEY='trade-app-appearance';
export const THEMES={auto:'Daily colours · IST',dark:'Dark',cream:'Cream',white:'White',sun:'Sun · warm orange',rose:'Rose · red',sage:'Sage · green',gold:'Gold · yellow',ocean:'Ocean · blue',lavender:'Lavender',charcoal:'Charcoal · black'};
export const THEME_PALETTES={
 dark:{dark:true,background:'#0b121d',text:'#9aa8bd',grid:'#16202e',border:'#273449'},
 cream:{background:'#fffcf5',text:'#405364',grid:'#e9e2d5',border:'#c4cdd4'},
 white:{background:'#ffffff',text:'#405364',grid:'#e8edf2',border:'#c4cdd4'},
 sun:{background:'#fffaf4',text:'#584330',grid:'#efdfcd',border:'#d6bda4'},
 rose:{background:'#fff9f9',text:'#5c4248',grid:'#efdddd',border:'#d8b8bf'},
 sage:{background:'#f9fcf8',text:'#385247',grid:'#deeadf',border:'#b9cdbd'},
 gold:{background:'#fffdf2',text:'#544b2f',grid:'#eee5c9',border:'#d4c68e'},
 ocean:{background:'#f7fbff',text:'#34516b',grid:'#dfe8f0',border:'#b5cbdc'},
 lavender:{background:'#fcfaff',text:'#514767',grid:'#e7e1f0',border:'#cbbddc'},
 charcoal:{dark:true,background:'#141414',text:'#b3b7bd',grid:'#25272b',border:'#3c4046'},
};
export const weeklyTheme=(now=new Date())=>['sun','white','rose','sage','gold','white','charcoal'][new Date(now.getTime()+19800000).getUTCDay()];
export const normalizeTheme=(value,now)=>Object.hasOwn(THEME_PALETTES,value)?value:weeklyTheme(now);
const preference=value=>Object.hasOwn(THEMES,value)?value:'auto';
export function readTheme(storage){try{return preference(storage?.getItem(THEME_KEY));}catch{return 'auto';}}
export function applyTheme(value,root,storage,now){const choice=preference(value),theme=normalizeTheme(choice,now),tone=THEME_PALETTES[theme].dark?'dark':'light';if(root.dataset.theme!==theme)root.dataset.theme=theme;root.dataset.themePreference=choice;root.dataset.themeTone=tone;root.style.colorScheme=tone;try{storage?.setItem(THEME_KEY,choice);}catch{}return theme;}
export const nextThemeBoundary=(now=new Date())=>86400000-((now.getTime()+19800000)%86400000)+25;
export function chartAppearance(theme){
 const paint=THEME_PALETTES[normalizeTheme(theme)],light=!paint.dark;
 return {layout:{background:{color:paint.background},textColor:paint.text,panes:{separatorColor:paint.border,separatorHoverColor:light?'#087d70':'#55a99c'}},grid:{vertLines:{color:paint.grid},horzLines:{color:paint.grid}},rightPriceScale:{borderColor:paint.border},timeScale:{borderColor:paint.border}};
}
// Change chart paint only. Never rebuild the chart, refit data or reset the viewport.
const chartBindings=new WeakMap();
export const refreshChartAppearance=chart=>chartBindings.get(chart)?.();
export function bindChartAppearance(chart,root=document.documentElement){
  let disposed=false;
  const colors=new WeakMap();
  const update=()=>{
    if(disposed)return;
    chart.applyOptions(chartAppearance(root.dataset.theme));
    for(const pane of chart.panes?.() || [])for(const series of pane.getSeries?.() || []){
      const current=series.options().color;
      if(typeof current!=='string')continue;
      const old=colors.get(series),source=old?.mapped===current?old.source:current;
      const mapped=chartSeriesColor(source,root.dataset.theme);
      if(current!==mapped)series.applyOptions({color:mapped});
      colors.set(series,{source,mapped});
    }
  };
  chartBindings.set(chart,update);
  update();
  queueMicrotask(update); // Series are attached after the chart is created.
  const observer=new MutationObserver(update);observer.observe(root,{attributes:true,attributeFilter:['data-theme']});
  return ()=>{disposed=true;observer.disconnect();chartBindings.delete(chart);};
}
export function chartSeriesColor(color,theme){
  if(THEME_PALETTES[normalizeTheme(theme)].dark)return color;
  const palette={'#f0c040':'#966400','#f4c16b':'#966400','#f0ad5e':'#a86200','#35d0b0':'#087c68','#47d5bd':'#087c68','#55d8ae':'#167344','#38c99c':'#087c68','#dceaf4':'#243c4b','#c9a6ff':'#7946a5','#bda3ff':'#7946a5','#6cb9f0':'#2064a4','#58a6ff':'#2064a4','#5ac8fa':'#2064a4','#ff7b80':'#b52d3a','#ff8c88':'#b52d3a'};
  return palette[color.toLowerCase()] || color;
}
export function chartInk(dark,light){return typeof document!=='undefined'&&!THEME_PALETTES[normalizeTheme(document.documentElement.dataset.theme)].dark?light:dark;}
