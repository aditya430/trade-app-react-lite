import {intradayEventBar} from './chartOverlays.js';

export function panchakSelection(row){
 if(!row)return null;
 return {...row,symbol:'NIFTY',setup_id:row.trade_id||row.setup_id||row.cycle_id,
  entryDate:row.entry_at,exitDate:row.exit_at,entryPrice:row.index_entry,
  exitPrice:row.exit_index_quote?.ltp,stopPrice:row.index_stop,targetPrice:row.index_target,
  side:row.side,direction:row.direction,
  _viewKey:row.trade_id||row.setup_id||row.cycle_id,
  _viewEntry:row.entry_price,_viewLtp:row.ltp,_viewStop:row.index_stop,_viewTarget:row.index_target,_viewPnl:row.net_pnl,
  _viewEntryLabel:'Futures entry',_viewLtpLabel:'Futures exit-side quote',_viewStopLabel:'NIFTY stop',_viewTargetLabel:'NIFTY target',_viewPnlLabel:'Net P&L ₹'};
}
export function panchakOverlay(rows,selected,tf){
 if(!rows.length||!selected)return {levels:[],markers:[]};
 const window=selected.range_at_entry||selected;
 const finite=value=>value!=null&&Number.isFinite(Number(value));
 const first=rows.find(r=>Date.parse(r.time)>=Date.parse(window.start_at||''))||rows[0];
 const last=rows.at(-1),levels=[];
 for(const [label,value,color] of [
  [window.range_complete?'Panchak high':'Forming high',window.high,'#58a6ff'],
  [window.range_complete?'Panchak low':'Forming low',window.low,'#e3b341'],
  ['NIFTY entry',selected.index_entry,'#58a6ff'],['NIFTY stop',selected.index_stop,'#ef5350'],
  ['NIFTY target',selected.index_target,'#35b86a']]){
  if(finite(value))levels.push({label,value:Number(value),color,start:first.time,end:last.time});
 }
 const markers=[];
 for(const [kind,time,price] of [['Entry',selected.entry_at,selected.index_entry],['Exit',selected.exit_at,selected.exit_index_quote?.ltp]]){
  if(!time||!finite(price))continue;
  const intraday=!['1D','1W','1M'].includes(tf);
  const bar=intraday?intradayEventBar(rows,time,tf):rows.find(r=>r.time.slice(0,10)>=time.slice(0,10));
  if(!bar)continue;
  const down=kind==='Entry'?selected.direction===-1:selected.direction!==-1;
  markers.push({time:bar.time,position:down?'aboveBar':'belowBar',shape:down?'arrowDown':'arrowUp',
   color:kind==='Entry'?(selected.direction===-1?'#ef5350':'#35b86a'):'#e3b341',text:`${kind} · NIFTY ${Number(price).toLocaleString('en-IN')}`});
 }
 return {levels,markers};
}
