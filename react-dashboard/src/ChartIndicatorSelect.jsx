import React, {useEffect, useId, useRef, useState, lazy, Suspense} from 'react';
import {useDisplayStudies} from './useDisplayStudies.js';
import {useStudyPreferences} from './ChartStudyPreferences.jsx';
import './chartStudyTools.css';
const StudyMenu=lazy(()=>import('./ChartStudyMenu.jsx'));

// Checking an indicator leaves the menu open for selecting several studies.
export default function ChartIndicatorSelect({options=[],studyTarget}) {
  const [open,setOpen]=useState(false),[query,setQuery]=useState(''),root=useRef(null),button=useRef(null),id=useId();
  const issues=useDisplayStudies(studyTarget),preferences=useStudyPreferences();
  const extras=studyTarget?(preferences?.profiles?.[studyTarget.profile||'stock']?.studies||[]).filter(s=>s.enabled!==false).length:0;
  const selected=options.filter(option=>option.checked);
  useEffect(()=>{
    if(!open)return;
    const outside=event=>{if(!root.current?.contains(event.target))setOpen(false);};
    const escape=event=>{if(event.key==='Escape'){event.preventDefault();setOpen(false);button.current?.focus();}};
    document.addEventListener('pointerdown',outside);
    document.addEventListener('keydown',escape);
    root.current?.querySelector('input:not(:disabled)')?.focus();
    return()=>{document.removeEventListener('pointerdown',outside);document.removeEventListener('keydown',escape);};
  },[open]);
  return <div className="chartIndicatorSelect" ref={root} onBlur={event=>{if(event.relatedTarget&&!event.currentTarget.contains(event.relatedTarget))setOpen(false);}}>
    <button type="button" ref={button} aria-haspopup="dialog" aria-expanded={open} aria-controls={id} onClick={()=>setOpen(value=>!value)} title={selected.map(option=>option.label).join(', ')||'No indicators selected'}>Indicators <b>{selected.length+extras}</b> <span aria-hidden="true">{open?'▴':'▾'}</span></button>
    {open&&<div id={id} className="chartIndicatorMenu chartStudyMenu" role="dialog" aria-label="Chart indicators"><label>Strategy overlays<input type="search" aria-label="Search strategy overlays" value={query} onChange={e=>setQuery(e.target.value)} placeholder="Find existing overlay"/></label>{options.filter(o=>o.label.toLowerCase().includes(query.toLowerCase())).map(option=><label key={option.key} className={`toolCheck ${option.checked?'on':''}`}><input type="checkbox" checked={option.checked} disabled={option.disabled} onChange={event=>option.onChange(event.target.checked)}/><span>{option.label}{option.disabled&&<small>Required</small>}</span></label>)}<Suspense fallback={<p role="status">Loading studies…</p>}><StudyMenu profile={studyTarget?.profile||'stock'} available={!!studyTarget}/></Suspense><button onClick={()=>{setOpen(false);button.current?.focus();}}>Close indicators</button></div>}
    {!!issues.length&&<details className="studyAvailability"><summary>{issues.length} studies unavailable</summary>{issues.map(i=><p key={i.id}>{i.title} · {i.reason}</p>)}</details>}
  </div>;
}
