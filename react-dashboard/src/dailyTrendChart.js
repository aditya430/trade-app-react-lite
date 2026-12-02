export function dailyTrendOverlay(rows, selected, instrument) {
 const setup=selected?.signal_at_entry||selected;
 if(!rows.length||!setup?.signal_date)return {markers:[],levels:[]};
 const end=rows.at(-1).time;
 const start=rows.find(r=>String(r.time).slice(0,10)>=String(instrument==='cash'?setup.signal_date:selected.entry_at||setup.signal_date).slice(0,10))?.time;
 const marker=instrument==='cash'?rows.find(r=>String(r.time).slice(0,10)===setup.signal_date):null;
 const values=instrument==='cash'?[['Daily breakout',setup.breakout_level,'#58a6ff'],['Signal EMA',setup.ema,'#c9a6ff'],['Exit channel',selected?.exit_channel_cash,'#e3b341']]:[['Futures entry',selected?.entry_price,'#58a6ff'],['Protective stop',selected?.stop_price,'#ef5350']];
 return {markers:marker?[{time:marker.time,text:'Daily breakout',short:setup.direction===-1}]:[],levels:start&&start!==end?values.filter(([,v])=>Number.isFinite(v)).map(([label,value,color])=>({label,value,color,start,end})):[]};
}
