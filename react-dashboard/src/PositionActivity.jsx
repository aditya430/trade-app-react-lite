import React,{createContext,useEffect,useMemo,useState} from 'react';
import {activityRows,activityView,exchangeDay,positionActivity,positionIdentity,defaultActivityDay} from './positionActivity.js';
export const PositionActivityContext=createContext(null);
const dayLabel=day=>day?new Date(day+'T12:00:00+05:30').toLocaleDateString('en-IN',{day:'numeric',month:'short',year:'numeric',timeZone:'Asia/Kolkata'}):'—';
export function usePositionActivity(config){
 const [dateChoice,setDateChoice]=useState({scope:null,day:null}),[focusState,setFocus]=useState({scope:null,kind:null});
 const {snapshot,view,onView,scanner,scope='',openView='open_positions',closedView='closed_trades'}=config||{};
 const dateScope=`${scanner||''}:${scope}`,automatic=defaultActivityDay(snapshot,scanner),manual=dateChoice.scope===dateScope&&Boolean(dateChoice.day),day=manual?dateChoice.day:automatic.day;
 const activity=useMemo(()=>positionActivity(snapshot,day),[snapshot,day]);
 const focus=focusState.scope===dateScope&&view===activityView(focusState.kind,openView,closedView)?focusState.kind:null;
 useEffect(()=>{if(focusState.kind&&(!config||focusState.scope!==dateScope||view!==activityView(focusState.kind,openView,closedView)))setFocus({scope:null,kind:null});},[dateScope,view,openView,closedView,Boolean(config)]);
 const choose=kind=>{setFocus({scope:dateScope,kind});onView?.(activityView(kind,openView,closedView));};
 const matches=useMemo(()=>new Set(activityRows(activity,focus).map(positionIdentity)),[activity,focus]);
 const badges=useMemo(()=>({new:new Set([...activity.newOpen,...activity.newClosed].map(positionIdentity)),dropped:new Set(activity.droppedRows.map(positionIdentity))}),[activity]);
 return config?{...activity,scope:dateScope,tableActive:view===openView||view===closedView,focus,matches,badges,choose,manual,dateBasis:automatic.basis,resetDate:()=>setDateChoice({scope:null,day:null}),clear:()=>setFocus({scope:null,kind:null}),setDay:value=>{if(exchangeDay(value)&&value<=exchangeDay())setDateChoice({scope:dateScope,day:value===automatic.day?null:value});},label:dayLabel(day)}:null;
}
export function PositionActivityControls({activity}){
 if(!activity)return null;
 const {focus,choose,clear,available}=activity;
 return <div className="positionActivityControls scannerMetaLine" role="group" aria-label="Position entries and exits">
  <button type="button" className={`activityCount ${!focus&&activity.tableActive?'selected':''}`} aria-pressed={!focus&&activity.tableActive} onClick={clear}>All positions</button>
  <button type="button" className={`activityCount ${focus==='new'||focus==='newClosed'?'selected':''}`} aria-pressed={focus==='new'||focus==='newClosed'} disabled={!available} onClick={()=>choose(activity.newOpen.length||!activity.newClosed.length?'new':'newClosed')} title="Actual entries on the selected date; filter entries that remain open"><span className="activityBadge">New</span><b>{activity.new}</b></button>
  <button type="button" className={`activityCount activityMatched--dropped ${focus==='dropped'?'selected':''}`} aria-pressed={focus==='dropped'} disabled={!available} onClick={()=>choose('dropped')} title="Actual completed exits on the selected date; filter the exact closed trades"><span className="activityBadge">Dropped</span><b>{activity.dropped}</b></button>
  <label>Activity date <input type="date" aria-label="Position activity date" value={activity.day||''} max={exchangeDay()} onChange={event=>activity.setDay(event.target.value)}/></label>
  {activity.manual?<button type="button" onClick={activity.resetDate}>{activity.dateBasis==='today'?'Use today':'Use latest activity'}</button>:<span title={activity.dateBasis==='entries'?'The book has no rebalance timestamp; using its latest recorded entry date.':undefined}>{activity.dateBasis==='rebalance'?'Latest rebalance':activity.dateBasis==='entries'?'Latest recorded entries':'Today'} · default</span>}
  {focus&&<><span role="status">{focus==='new'?`${activity.newOpen.length} still open · ${activity.newClosed.length} already closed`:focus==='newClosed'?`${activity.newClosed.length} entries already closed`:`${activity.dropped} recorded exits`} · {activity.label}</span>{(focus==='new'||focus==='newClosed')&&activity.newClosed.length>0&&<button type="button" onClick={()=>choose(focus==='newClosed'?'new':'newClosed')}>{focus==='newClosed'?'Show open entries':'Show entries already closed'}</button>}<button type="button" onClick={clear}>Clear activity filter</button></>}
  {!available&&<span role="status">Waiting for the saved position book</span>}
  {available&&(activity.missingEntryDates>0||activity.missingExitDates>0)&&<span title={`${activity.missingEntryDates} records lack entry dates; ${activity.missingExitDates} closed records lack exit dates. They are not counted as activity.`}>Undated records excluded</span>}
 </div>;
}
