import React,{createContext,useContext} from 'react';
import {STRATEGY_BY_ID} from './strategyCatalog.js';
import {screenState,entryState} from './deskState.js';
export const StrategyDeskContext=createContext(null);
export const useStrategyDesk=()=>useContext(StrategyDeskContext);
export function DeskReadiness({snapshot,freshness,scanner,marketOpen}){
 if(!snapshot&&!freshness)return null;
 const meta=STRATEGY_BY_ID[scanner],at=snapshot?.source_at||snapshot?.source_data_at||snapshot?.updated_at;
 const state=freshness?.state||'unavailable',saved=Boolean(at||snapshot?.holdings?.length||snapshot?.open_positions?.length);
 const label=marketOpen?({current:'Current source',saved:'Saved source',paused:'Paused',unavailable:'Source unavailable'}[state]||'Saved source'):`Market closed · ${saved?'saved values':'no saved source'}`;
 return <div className="scannerMetaLine" aria-label="Data and execution readiness"><span className={`pnlChip ${marketOpen&&state==='current'?'pos':''}`} title={`Strategy source data, not an executable quote${at?` · ${new Date(at).toLocaleString('en-IN',{timeZone:'Asia/Kolkata'})} IST`:''}`}>{label}</span>{meta?.positions&&<span className="pnlChip" title="Authentication and stored candles do not prove that a current executable quote, timing, funding and strategy checks pass.">{entryState(snapshot)}</span>}</div>;
}
export function DeskEmpty({snapshot,error,rows}){
 const state=screenState(snapshot,{error,rows});
 return <p className="emptyState" role="status">{state.message}</p>;
}
// Only replace an empty table's placeholder. Charts retain their own boundaries.
export function deskEmptyContent(children,context,rows){
 if(!context||!Array.isArray(rows)||rows.length)return children;
 return React.Children.map(children,node=>{
  if(!React.isValidElement(node)||typeof node.type!=='string')return node;
  if(/\bemptyState\b/.test(node.props.className||''))return <DeskEmpty snapshot={context.snapshot} error={context.error} rows={rows}/>;
  return node.props.children?React.cloneElement(node,{},deskEmptyContent(node.props.children,context,rows)):node;
 });
}
