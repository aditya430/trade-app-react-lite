import React,{useEffect,useState} from 'react';
import DeskIcon from './DeskIcon.jsx';

// Native disclosure on phones; the same controls stay open on desktop. It adds
// no polling and shares one presentation between filters and drawing tools.
export default function TerminalDisclosure({label,summary,children,className=''}){
 const [open,setOpen]=useState(()=>!window.matchMedia('(max-width:600px)').matches);
 useEffect(()=>{const media=window.matchMedia('(max-width:600px)'),change=()=>setOpen(!media.matches);media.addEventListener('change',change);return()=>media.removeEventListener('change',change);},[]);
 return <details className={`terminalResponsiveDisclosure ${className}`} open={open} onToggle={e=>setOpen(e.currentTarget.open)}><summary className="terminalResponsiveSummary"><span className="terminalDisclosureArrow"><DeskIcon name="next"/></span><strong>{label}</strong>{summary}</summary>{children}</details>;
}
