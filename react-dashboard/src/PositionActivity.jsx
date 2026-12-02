import React,{createContext,useEffect,useMemo,useState} from 'react';
import {activityRows,activityView,exchangeDay,positionActivity,positionIdentity,defaultActivityDay} from './positionActivity.js';
export const PositionActivityContext=createContext(null);
const dayLabel=day=>day?new Date(day+'T12:00:00+05:30').toLocaleDateString('en-IN',{day:'numeric',month:'short',year:'numeric',timeZone:'Asia/Kolkata'}):'—';
export function usePositionActivity(config){
 const [dateChoice,setDateChoice]=useState({scope:null,day:null}),[focusState,setFocus]=useState({scope:null,kind:null});
 const {snapshot,view,onView,scanner,scope='',openView='open_positions',closedView='closed_trades'}=config||{};
 const dateScope=`${scanner||''}:${scope}`,automatic=defaultActivityDay(snapshot,scanner),manual=dateChoice.scope===dateScope&&Boolean(dateChoice.day),day=manual?dateChoice.day:automatic.day;
 const activity=useMemo(()=>positionActivity(snapshot,day),[snapshot,day]);
 const focus=focusState.scope===scope&&view===activityView(focusState.kind,openView,closedView)?focusState.kind:null;
 useEffect(()=>{if(focusState.kind&&(!config||focusState.scope!==scope||view!==activityView(focusState.kind,openView,closedView)))setFocus({scope:null,kind:null});},[scope,view,openView,closedView,Boolean(config)]);
 const choose=kind=>{setFocus({scope,kind});onView?.(activityView(kind,openView,closedView));};
 const matches=useMemo(()=>new Set(activityRows(activity,focus).map(positionIdentity)),[activity,focus]);
 return config?{...activity,focus,matches,choose,manual,dateBasis:automatic.basis,resetDate:()=>setDateChoice({scope:null,day:null}),clear:()=>setFocus({scope:null,kind:null}),setDay:value=>{if(exchangeDay(value)&&value<=exchangeDay())setDateChoice({scope:dateScope,day:value===automatic.day?null:value});},label:dayLabel(day)}:null;
}
export function PositionActivityControls({activity}){
 if(!activity)return null;
 const {focus,choose,clear,available}=activity;
 return <div className="positionActivityControls scannerMetaLine" role="group" aria-label="Position entries and exits">
  <button type="button" className={`activityCount ${focus==='new'||focus==='newClosed'?'selected':''}`} aria-pressed={focus==='new'||focus==='newClosed'} disabled={!available} onClick={()=>choose('new')} title="Actual entries on the selected date; highlight entries that remain open"><b className="positive">{activity.new}</b> new</button>
  <button type="button" className={`activityCount ${focus==='dropped'?'selected':''}`} aria-pressed={focus==='dropped'} disabled={!available} onClick={()=>choose('dropped')} title="Actual completed exits on the selected date; highlight the exact closed trades"><b className="negative">{activity.dropped}</b> dropped</button>
  <label>Activity date <input type="date" aria-label="Position activity date" value={activity.day||''} max={exchangeDay()} onChange={event=>activity.setDay(event.target.value)}/></label>
  {activity.manual?<button type="button" onClick={activity.resetDate}>{activity.dateBasis==='today'?'Use today':'Use latest activity'}</button>:<span title={activity.dateBasis==='entries'?'The book has no rebalance timestamp; using its latest recorded entry date.':undefined}>{activity.dateBasis==='rebalance'?'Latest rebalance':activity.dateBasis==='entries'?'Latest recorded entries':'Today'} · default</span>}
  {focus&&<><span role="status">{focus==='new'?`${activity.newOpen.length} still open · ${activity.newClosed.length} already closed`:focus==='newClosed'?`${activity.newClosed.length} entries already closed`:`${activity.dropped} recorded exits`} · {activity.label}</span>{(focus==='new'||focus==='newClosed')&&activity.newClosed.length>0&&<button type="button" onClick={()=>choose(focus==='newClosed'?'new':'newClosed')}>{focus==='newClosed'?'Highlight open entries':'Show entries already closed'}</button>}<button type="button" onClick={clear}>Clear highlight</button></>}
  {!available&&<span role="status">Waiting for the saved position book</span>}
  {available&&(activity.missingEntryDates>0||activity.missingExitDates>0)&&<span title={`${activity.missingEntryDates} records lack entry dates; ${activity.missingExitDates} closed records lack exit dates. They are not counted as activity.`}>Undated records excluded</span>}
 </div>;
}
