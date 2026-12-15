import {chartTime} from './chartStudies.js';
const day=value=>{const time=chartTime(value);return Number.isFinite(time)?new Date(time*1000).toISOString().slice(0,10):'';};
const bucket=(value,tf)=>{const date=day(value);if(!date)return '';if(tf==='1M')return date.slice(0,7);if(tf==='1W'){const at=new Date(date+'T12:00:00Z'),weekday=(at.getUTCDay()+6)%7;at.setUTCDate(at.getUTCDate()-weekday);return at.toISOString().slice(0,10);}return date;};
export function annotationIndex(rows,at,tf){
 if(!at||!rows.length)return -1;
 if(['1D','1W','1M'].includes(tf)){const key=bucket(/^\d{4}-\d\d-\d\d$/.test(at)?at+'T09:15:00+05:30':at,tf);return key?rows.findIndex(r=>bucket(r.time,tf)===key):-1;}
 if(/^\d{4}-\d\d-\d\d$/.test(at))return -1; // A daily close does not identify an intraday breakout candle.
 const time=Date.parse(at),span=({'5m':5,'15m':15,'30m':30,'1h':60,'4h':240}[tf]||0)*60000;
 return Number.isFinite(time)?rows.findIndex(r=>Date.parse(r.time)<=time&&time<Date.parse(r.time)+span):-1;
}
export function terminalAnnotations(rows,row,source,tf,instrument='cash'){
 const result={markers:[],guides:[],signalIndex:-1,patternRange:null},id=source?.id||source,w=row?.watchlist||{};
 if(instrument!=='cash'||!rows.length)return result;
 const highState=w['High status'],flagState=w['Flag status'];
 let date=w['Breakout date']||w.breakout_date||w.breakout_at;
 if(['high52Breakout','athBreakout'].includes(id)&&highState!=='Breakout')date=null;
 if(id==='flagPole'&&flagState!=='Flag breakout')date=null;
 if(!date&&id==='tightBaseBreakout')date=w.signal_date;
 if(id==='emaScanner')date=/Bounce/.test(w['EMA matches']||'')?w['Signal date']:null;
 if(!date&&id==='breakoutScanner'&&w.pnf_breakout_type&&!/watch|unavailable/i.test(w.pnf_breakout_type))date=row.signal_at;
 const index=annotationIndex(rows,date,tf);
 if(index>=0){const label=id==='athBreakout'?'ATH':id==='high52Breakout'?'52W':id==='flagPole'?'Flag':id==='emaScanner'?(w['Signal basis']==='Intraday snapshot'?'EMA bounce · provisional':'EMA bounce'):'Breakout',short=/short|sell|bear/i.test(String(w.side||row.side||''));result.signalIndex=index;result.markers=[{time:chartTime(rows[index].time),position:'belowBar',shape:short?'arrowDown':'arrowUp',color:short?'#f43f5e':id==='flagPole'?'#d97706':'#14b8a6',size:.7,text:label}];}
 if(id==='flagPole'&&['1D','1W','1M'].includes(tf)){
  const start=annotationIndex(rows,w['Pole start'],tf),peak=annotationIndex(rows,w['High date'],tf),end=annotationIndex(rows,w['Flag as of']||w['Data through'],tf);
  const low=w['Pole low'],high=w['Flag high'],floor=w['Flag low'];
  if(start>=0&&peak>=start&&Number.isFinite(low)&&Number.isFinite(high)&&chartTime(rows[start].time)!==chartTime(rows[peak].time))result.guides.push({id:'pole',label:'Pole',color:'#d97706',points:[{time:chartTime(rows[start].time),value:low},{time:chartTime(rows[peak].time),value:high}]});
  if(peak>=0&&end>peak&&Number.isFinite(high)&&Number.isFinite(floor))result.guides.push({id:'flag',label:'Saved flag range',color:'#a855f7',fill:'rgba(168,85,247,.10)',dashed:true,points:[{time:chartTime(rows[peak].time),value:high},{time:chartTime(rows[end].time),value:high},{time:chartTime(rows[end].time),value:floor},{time:chartTime(rows[peak].time),value:floor},{time:chartTime(rows[peak].time),value:high}]});
  if(start>=0&&end>start&&result.guides.length)result.patternRange={from:Math.max(0,start-8),to:Math.min(rows.length+3,Math.max(end+10,index+10))};
 }
 return result;
}
