import React,{useEffect,useRef} from 'react';
import {createPortal} from 'react-dom';

// One focus boundary for correction reviews and read-only evidence drawers.
export default function DeskDialog({title,children,onClose,busy=false,drawer=false}){
 const box=useRef(null),close=useRef(onClose),blocked=useRef(busy);close.current=onClose;blocked.current=busy;
 useEffect(()=>{
  const previous=document.activeElement,scroll=document.body.style.overflow,root=document.getElementById('root'),inert=root?.inert;
  if(root)root.inert=true;
  document.body.style.overflow='hidden';
  const frame=requestAnimationFrame(()=>box.current?.focus({preventScroll:true}));
  const keys=event=>{
   if(event.key==='Escape'&&!blocked.current){event.preventDefault();event.stopPropagation();close.current();}
   if(event.key!=='Tab')return;
   const nodes=[...box.current.querySelectorAll('button,input,select,textarea,a[href],[tabindex="0"]')].filter(n=>!n.disabled&&n.getClientRects().length);
   const first=nodes[0],last=nodes.at(-1);
   if(!first){event.preventDefault();box.current.focus();}
   else if(event.shiftKey&&(document.activeElement===first||document.activeElement===box.current)){event.preventDefault();last.focus();}
   else if(!event.shiftKey&&(document.activeElement===last||document.activeElement===box.current)){event.preventDefault();first.focus();}
  };
  document.addEventListener('keydown',keys,true);
  return()=>{cancelAnimationFrame(frame);document.removeEventListener('keydown',keys,true);document.body.style.overflow=scroll;if(root)root.inert=Boolean(inert);previous?.isConnected&&previous.focus({preventScroll:true});};
 },[]);
 return createPortal(<div onClick={event=>event.stopPropagation()} onKeyDown={event=>event.stopPropagation()} className={`modalOverlay deskDialogOverlay${drawer?' deskDrawerOverlay':''}`}><section ref={box} className={`modal deskDialog${drawer?' deskDrawer':''}`} role="dialog" aria-modal="true" aria-busy={busy} aria-label={title} tabIndex={-1}><div className="panelHead"><h3>{title}</h3><button type="button" disabled={busy} onClick={onClose}>Close</button></div>{children}</section></div>,document.body);
}
