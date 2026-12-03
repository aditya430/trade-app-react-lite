import React,{useMemo,useState} from 'react';
import {watchlistChanges} from './watchlistChanges.js';
import {positionSymbol} from './positionActivity.js';
const observed=at=>at?new Date(at).toLocaleString('en-IN',{timeZone:'Asia/Kolkata',day:'numeric',month:'short',hour:'2-digit',minute:'2-digit'}):'—';
export function useScannerChanges(config,user){
 const scope=JSON.stringify([config?.source,...(config?.context||[])]),[choice,setChoice]=useState({scope:null,focus:null});
 const members=config?.members??config?.rows?.map(positionSymbol),signature=Array.isArray(members)?[...new Set(members.filter(Boolean))].sort().join('|'):'';
 const observedAt=config?.at||config?.rows?.reduce((latest,row)=>{const at=row.event_time||row.available_at||row.scan_time||row.signal_time;return Date.parse(at)>Date.parse(latest||'1970-01-01')?at:latest;},null);
 const comparison=useMemo(()=>{
  if(!config)return null;if(Object.hasOwn(config,'changes'))return config.changes;
  return watchlistChanges(typeof localStorage==='undefined'?null:localStorage,user,['scanner',scope],{source:{id:config.source},source_at:observedAt,status:config.status||'ok',members});
 },[user,scope,observedAt,config?.status,config?.changes,signature]);
 if(!config)return null;
 return {scope,comparison,incomplete:config.status==='partial'||config.incomplete===true,newSymbols:comparison?.new_symbols||[],droppedSymbols:comparison?.dropped_symbols||[],
  focus:choice.scope===scope?choice.focus:null,choose:focus=>setChoice({scope,focus}),clear:()=>setChoice({scope,focus:null}),onChoose:config.onChoose};
}
export function ScannerChangesControls({activity}){
 if(!activity)return null;
 return <div className="scannerChangesControls scannerMetaLine" role="group" aria-label="Scanner watchlist changes">
  <button type="button" className="activityCount" disabled={activity.incomplete} aria-pressed={activity.focus==='new'} onClick={()=>activity.choose('new')}><b className="positive">{activity.incomplete?'—':activity.newSymbols.length}</b> new</button>
  <button type="button" className="activityCount" disabled={activity.incomplete} aria-pressed={activity.focus==='dropped'} onClick={()=>activity.choose('dropped')}><b className="negative">{activity.incomplete?'—':activity.droppedSymbols.length}</b> dropped</button>
  <span>{activity.comparison?`Watchlist vs ${observed(activity.comparison.baseline_at)}`:activity.incomplete?'Incomplete refresh · change comparison paused':'Watchlist comparison starts after the first complete saved list'}</span>
  {activity.focus&&<button type="button" onClick={activity.clear}>Clear highlight</button>}
 </div>;
}
export function ScannerChangeGroup({activity,Table}){
 if(!activity?.focus)return null;
 const dropped=activity.focus==='dropped',symbols=dropped?activity.droppedSymbols:activity.newSymbols;
 // The parent supplies its shared renderer, avoiding an import cycle while
 // retaining the same sorting, filters and bounded DOM as every other table.
 return <section className={`activityHighlight activityHighlight--${dropped?'dropped':'new'}`} aria-label={dropped?'Dropped scanner stocks highlighted':'New scanner stocks highlighted'}><div className="panelHead"><strong>{dropped?'Dropped from watchlist':'New in watchlist'}</strong><span>{symbols.length} stocks</span></div><p className="scannerMetaLine scannerChangeNote">Watchlist changes are analytical results, not position entries or exits.</p>{symbols.length?<Table tableId={`ScannerChanges:${activity.scope}:${activity.focus}`} activityGroup pageSize={50}><thead><tr><th>Stock</th><th>{dropped?'Previously observed':'Change'}</th></tr></thead><tbody>{symbols.map(symbol=><tr key={symbol} className={`activityMatched activityMatched--${dropped?'dropped':'new'}`} data-scanner-change={activity.focus}><td>{activity.onChoose?<button type="button" onClick={event=>activity.onChoose(symbol,event,symbols)}>{symbol}</button>:symbol}</td><td>{dropped?observed(activity.comparison?.baseline_at):'Added to this saved watchlist'}</td></tr>)}</tbody></Table>:<p className="emptyState">{activity.comparison?'No stocks changed in this group.':'A previous complete saved watchlist is needed before changes can be compared.'}</p>}</section>;
}
