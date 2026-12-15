import React,{useEffect,useLayoutEffect,useRef,useState} from 'react';
import {createPortal} from 'react-dom';
import {TIER_OPTIONS,normalizeTierSelection,toggleTier,tierSelectionLabel} from './terminalTiers.js';
import './terminalTierFilter.css';

export default function TerminalTierFilter({value,onChange}){
 const [open,setOpen]=useState(false),[position,setPosition]=useState(null),button=useRef(null),menu=useRef(null);
 const selected=normalizeTierSelection(value),all=selected==='all';
 const close=()=>setOpen(false);
 useLayoutEffect(()=>{
  if(!open)return;
  const rect=button.current.getBoundingClientRect(),width=Math.min(280,innerWidth-16),below=innerHeight-rect.bottom-12;
  setPosition({left:Math.max(8,Math.min(rect.left,innerWidth-width-8)),top:below>=240?rect.bottom+5:Math.max(8,rect.top-310),width,maxHeight:Math.max(160,Math.min(400,below>=240?below:rect.top-16))});
 },[open]);
 useEffect(()=>{
  if(!open||!position)return;
  menu.current?.querySelector('input')?.focus();
  const outside=event=>{if(!menu.current?.contains(event.target)&&!button.current?.contains(event.target))close();};
  const key=event=>{if(event.key==='Escape'){event.preventDefault();close();button.current?.focus();}};
  const resize=()=>close();
  const scroll=event=>{if(!menu.current?.contains(event.target))close();};
  document.addEventListener('pointerdown',outside);document.addEventListener('keydown',key);window.addEventListener('resize',resize);window.addEventListener('scroll',scroll,true);
  return()=>{document.removeEventListener('pointerdown',outside);document.removeEventListener('keydown',key);window.removeEventListener('resize',resize);window.removeEventListener('scroll',scroll,true);};
 },[open,position]);
 return <div className="terminalUniverse terminalFilterControl terminalTierControl" data-active={!all||undefined}><span>Leader tiers</span>
  <button ref={button} type="button" className="terminalTierTrigger" aria-label="Momentum Leaders tier filter" aria-haspopup="dialog" aria-expanded={open} onClick={()=>setOpen(current=>!current)}>{tierSelectionLabel(selected)} <span aria-hidden="true">▾</span></button>
  {open&&position&&createPortal(<div ref={menu} role="dialog" aria-label="Momentum Leaders tiers" className="smartColumnMenu terminalTierMenu" style={position}>
   <label><input type="checkbox" checked={all} onChange={()=>onChange('all')}/>All qualifying</label>
   {TIER_OPTIONS.map(option=><label key={option.value}><input type="checkbox" checked={!all&&selected.split(',').includes(option.value)} onChange={()=>onChange(toggleTier(selected,option.value))}/>{option.label}</label>)}
   <small>Choose one or more tiers. Choppy, Noise and unranked stocks still require RS above 85.</small>
   <button type="button" onClick={()=>{close();button.current?.focus();}}>Done</button>
  </div>,document.body)}
 </div>;
}
