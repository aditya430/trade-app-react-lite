// Map source timestamps exactly; never move an absent pattern onto another candle.
export function srRejectionOverlay(rows, selected, tf, instrument) {
 const setup=selected?.signal_at_entry||selected;
 if(instrument!=='futures'||!rows.length||!setup?.rejection_at)return {markers:[],levels:[]};
 const start=rows.find(r=>new Date(r.time).getTime()>=new Date(setup.rejection_at).getTime())?.time;
 const end=rows.at(-1).time;
 const markers=[];
 if(tf==='15m')for(const [name,time,bar] of [['Rejection',setup.rejection_at,setup.rejection],['Confirmation',setup.confirmation_at,setup.confirmation]]){
   const match=rows.find(r=>new Date(r.time).getTime()===new Date(time).getTime());
   if(match&&bar&&Math.abs(match.high-bar.high)<.011&&Math.abs(match.low-bar.low)<.011)markers.push({time:match.time,text:name,short:(setup.direction===-1)});
 }
 const levels=start&&start!==end?[
  [setup.zone?.timeframe==='1h'?'1h zone high':'Zone high',setup.zone?.top,'#e3b341'],[setup.zone?.timeframe==='1h'?'1h zone low':'Zone low',setup.zone?.bottom,'#e3b341'],
  ['Trigger',selected?.entry_trigger??setup.entry_trigger,'#58a6ff'],['Stop',selected?.stop_price??setup.stop_price,'#ef5350'],
  ['Target',selected?.target_1,'#35b86a']
 ].filter(([,v])=>Number.isFinite(v)).map(([label,value,color])=>({label,value,color,start,end})):[];
 return {markers,levels};
}
