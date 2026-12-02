export function performanceRows(input,query='',expanded=false){
  const all=input.filter(r=>!query||`${r.name} ${r.sector||''}`.toLowerCase().includes(query.toLowerCase())).sort((a,b)=>((b.return_pct??-Infinity)-(a.return_pct??-Infinity))||a.name.localeCompare(b.name));
  const scale=Math.max(.01,...all.map(r=>Math.abs(r.return_pct||0)));
  const hidden=!expanded&&all.length>16?all.length-13:0;
  return {rows:hidden?[...all.slice(0,8),...all.slice(-5)]:all,hidden,split:8,scale};
}
export function performanceBar(value,scale){
  const width=value==null?0:Math.min(50,Math.abs(value)/Math.max(.01,scale)*50);
  return {left:`${value<0?50-width:50}%`,width:`${width}%`};
}
