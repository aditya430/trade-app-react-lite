
 import React from 'react';
 import {renderToStaticMarkup} from 'react-dom/server';
 import SmartTable,{StrategyTableContext} from './SmartTable.jsx';
 import {PositionActivityControls} from './PositionActivity.jsx';
 import {positionActivity,positionIdentity,activityRows} from './positionActivity.js';
 export function render(rows,book,{focus=null,active=true,closed=false,pageSize=100}={}){
  const actual=positionActivity(book,'2026-12-10',Date.parse('2026-12-10T17:00:00+05:30'));
  const activity={...actual,focus,tableActive:active,label:'10 Dec 2026',matches:new Set(activityRows(actual,focus).map(positionIdentity)),
   badges:{new:new Set([...actual.newOpen,...actual.newClosed].map(positionIdentity)),dropped:new Set(actual.droppedRows.map(positionIdentity))}};
  return renderToStaticMarkup(<StrategyTableContext.Provider value={{records:rows,activity}}><SmartTable tableId="activity-test" pageSize={pageSize}>
   <thead><tr><th>#</th><th>Symbol / contract</th><th>{closed?'Exit date':'Entry date'}</th><th>Net P&amp;L (₹)</th></tr></thead>
   <tbody>{rows.map((row,i)=><tr key={row.trade_id}><td>{i+1}</td><td>{row.symbol}</td><td>{closed?row.exit_at:row.entry_at}</td><td>{row.pnl||0}</td></tr>)}</tbody>
   <tfoot><tr><td colSpan={4}>Full book total</td></tr></tfoot>
  </SmartTable></StrategyTableContext.Provider>);
 }
 export function controls(){return renderToStaticMarkup(<PositionActivityControls activity={{available:true,new:2,dropped:1,day:'2026-12-10',choose(){},clear(){}}}/>);}
