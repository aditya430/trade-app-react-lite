import React,{useContext,useRef,useState} from 'react';
import {TablePreferencesContext} from './SmartTable.jsx';
import {paneLimits,paneShare,readPaneShare,keyboardPaneShare} from './deskPaneSizing.js';

export function useDeskPaneSize(view,host){
 const user=useContext(TablePreferencesContext),key=`trade-desk-pane:v1:${user}:${view}`;
 const read=()=>{try{return readPaneShare(localStorage,key,view);}catch{return paneLimits(view).initial;}};
 const [saved,setSaved]=useState(()=>({key,value:read()})),drag=useRef(null);
 const share=saved.key===key?saved.value:read(),limits=paneLimits(view);
 const commit=value=>{setSaved({key,value});try{localStorage.setItem(key,String(value));}catch{}};
 const restore=target=>{host.current?.style.setProperty('--desk-primary-share',`${share}%`);target.setAttribute('aria-valuenow',String(Math.round(share)));};
 const divider={role:'separator',tabIndex:0,'aria-orientation':'vertical','aria-label':view==='positions'?'Resize positions and chart panes':'Resize chart and details panes','aria-valuemin':limits.min,'aria-valuemax':limits.max,'aria-valuenow':Math.round(share),
  onKeyDown:event=>{const next=keyboardPaneShare(share,event.key,view);if(next!=null){event.preventDefault();commit(next);}},
  onPointerDown:event=>{if(event.button!==0)return;const bounds=host.current?.getBoundingClientRect();if(!bounds?.width)return;drag.current={id:event.pointerId,bounds,value:share};event.currentTarget.setPointerCapture(event.pointerId);},
  onPointerMove:event=>{const d=drag.current;if(!d||event.pointerId!==d.id)return;d.value=paneShare((event.clientX-d.bounds.left)/d.bounds.width*100,view);host.current?.style.setProperty('--desk-primary-share',`${d.value}%`);event.currentTarget.setAttribute('aria-valuenow',String(Math.round(d.value)));},
  onPointerUp:event=>{if(drag.current?.id!==event.pointerId)return;commit(drag.current.value);drag.current=null;if(event.currentTarget.hasPointerCapture(event.pointerId))event.currentTarget.releasePointerCapture(event.pointerId);},
  onPointerCancel:event=>{drag.current=null;restore(event.currentTarget);},
  onDoubleClick:()=>commit(limits.initial),title:'Drag to resize · arrow keys adjust · Enter resets'};
 return {share,divider};
}
export default function DeskPaneDivider({divider}){return <div className="deskPaneTrack"><div className="deskPaneDivider" {...divider}><span aria-hidden="true"/></div></div>;}
