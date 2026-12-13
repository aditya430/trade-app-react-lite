import DailyChange from './DailyChange.jsx';
import SymbolContract,{symbolContractText} from './SymbolContract.jsx';
import React from 'react';
import SmartTable from './SmartTable.jsx';
import {strategyTableDate,strategyTableNumber as num} from './strategyTableFormat.js';
import {tradeSide,tradeExitReason} from './strategyPresentation.js';
import {useStrategyDesk,DeskEmpty} from './StrategyDesk.jsx';
const tone=v=>v==null?'':v>0?'positive':v<0?'negative':'';
export default function FuturesPositionTable({rows,closed,selected,onSelect,tableId,showSide=false,showTarget=false,showDailyChange=false,stopLabel='Stop',stopNote,stopValue,stopCaption,loading=false}){
 const desk=useStrategyDesk();
 const columns=['Symbol / contract',...(showSide?['Side']:[]),'Entry date','Entry price',...(closed?['Exit date','Exit price','Exit reason','Return %']:['LTP',...(showDailyChange?['Daily %']:[]),stopLabel,...(showTarget?['Target']:[]),'Unrealized return %']),'Net P&L (₹)'];
 return <div className="tableWrap"><SmartTable tableId={tableId}><thead><tr>{columns.map(label=><th key={label}>{label}</th>)}</tr></thead><tbody>{rows.map(r=><tr data-exit-at={closed?r.exit_at:undefined} key={r.trade_id||r.setup_id} className={(selected?.trade_id||selected?.setup_id)===(r.trade_id||r.setup_id)?'selectedRow':''} tabIndex={0} onClick={()=>onSelect(r)} onKeyDown={e=>{if(e.key==='Enter'||e.key===' '){e.preventDefault();onSelect(r);}}}>
  <td data-sort-value={symbolContractText(r)}><SymbolContract row={r}/></td>{showSide&&<td>{tradeSide(r.side)}</td>}<td>{r.entry_at?strategyTableDate(r.entry_at):'—'}</td><td>{num(r.entry_price)}</td>
  {closed?<><td>{r.exit_at?(r.exit_time_precision==='session'?new Date(r.exit_at).toLocaleDateString('en-IN',{timeZone:'Asia/Kolkata',day:'2-digit',month:'short',year:'numeric'}):strategyTableDate(r.exit_at)):'—'}</td><td>{num(r.exit_price)}</td><td className="wrap">{tradeExitReason(r.exit_reason)}</td><td className={tone(r.trade_return_pct)}>{num(r.trade_return_pct)}</td></>:<><td>{num(r.ltp)}{r.price_stale?' · stale':''}</td>{showDailyChange&&<td data-sort-value={r.daily_change_pct??''}><DailyChange row={r}/></td>}<td title={stopNote?.(r)} data-sort-value={stopValue?stopValue(r):r.stop_price}>{num(stopValue?stopValue(r):r.stop_price)}{stopCaption&&<div className="muted">{stopCaption(r)}</div>}</td>{showTarget&&<td>{num(r.target_1)}</td>}<td className={tone(r.trade_return_pct)}>{num(r.trade_return_pct)}</td></>}<td className={tone(r.net_pnl)}>{num(r.net_pnl)}</td>
 </tr>)}</tbody></SmartTable>{!rows.length&&(desk?<DeskEmpty snapshot={desk.snapshot} error={desk.error} rows={rows}/>:<p className="emptyState">{loading?'Loading strategy…':'No matching positions.'}</p>)}</div>;
}
