import React,{useEffect,useState} from 'react';
export const normalizeFontSize=value=>[10,11,12,13,14].includes(value)?value:11;
export function applyFontSize(value,root=document.documentElement){
 const size=normalizeFontSize(value);root.dataset.appFontSize=String(size);
 root.style.setProperty('--app-font-size',`${size}px`);
 root.style.setProperty('--app-table-font-size',`${size-1}px`);
 root.style.setProperty('--app-small-font-size',`${size-2}px`);
 root.style.setProperty('--app-heading-font-size',`${size+3}px`);
 return size;
}
export function AppTypography({apiFetch,account}){
 useEffect(()=>{applyFontSize(11);if(!account)return;const controller=new AbortController();apiFetch('/ui-typography',{signal:controller.signal}).then(value=>{if(!controller.signal.aborted)applyFontSize(value.font_size);}).catch(()=>{});return()=>controller.abort();},[apiFetch,account]);
 return null;
}
export function AdminTypography({apiFetch}){
 const [value,setValue]=useState(()=>normalizeFontSize(Number(document.documentElement.dataset.appFontSize))),[busy,setBusy]=useState(false),[message,setMessage]=useState('');
 const save=async event=>{event.preventDefault();setBusy(true);setMessage('');try{const result=await apiFetch('/admin/ui-typography',{method:'PATCH',headers:{'Content-Type':'application/json'},body:JSON.stringify({font_size:value}),invalidateSnapshots:false});applyFontSize(result.font_size);setMessage('Saved for all accounts. Other sessions apply it when reopened.');}catch{setMessage('Font size could not be saved. Please retry.');}finally{setBusy(false);}};
 return <section className="current panel"><div className="panelHead"><h3>Display size</h3></div><form className="watchlistFilters" onSubmit={save}><label>App text size <select aria-label="App text size" value={value} onChange={e=>setValue(Number(e.target.value))}>{[10,11,12,13,14].map(size=><option key={size} value={size}>{size} px{size===11?' · compact default':''}</option>)}</select></label><button disabled={busy}>{busy?'Saving…':'Save display size'}</button><span className="muted">Tables use one size smaller. Fonts, colours and layouts stay the same.</span></form>{message&&<p role="status" className="scannerMetaLine">{message}</p>}</section>;
}
