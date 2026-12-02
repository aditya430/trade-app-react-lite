import SmartTable from './SmartTable.jsx';
import DeskDialog from './DeskDialog.jsx';
import React,{useEffect,useRef,useState} from 'react';
import {istInput,exitTimeForSave} from './exitReviewTime.js';
import {accountingRequest,correctionRequestId} from './accountingRequest.js';
export {istInput} from './exitReviewTime.js';

const money=value=>value==null?'—':Number(value).toLocaleString('en-IN',{maximumFractionDigits:2});
const reviewPath='/admin/nifty-ema-otm/closed-exit';

export default function ExitReviewForm({row,apiFetch,onSaved,onClose}){
 const [record,setRecord]=useState(null),[price,setPrice]=useState(''),[at,setAt]=useState('');
 const [note,setNote]=useState(''),[loading,setLoading]=useState(true),[busy,setBusy]=useState(false),[error,setError]=useState(''),[reload,setReload]=useState(0);
 const pending=useRef(null),writing=useRef(false),initialized=useRef(null);
 const [saved,setSaved]=useState(null);
 useEffect(()=>{
  let active=true;
  setLoading(true);setRecord(null);setError('');
  accountingRequest(apiFetch,`${reviewPath}/${encodeURIComponent(row.id)}`,{cache:'no-store'}).then(value=>{
   if(!active)return;
   if(String(value?.id)!==String(row.id)||value.status!=='closed'||!value.exit_review_version)throw Error(value?.detail||'Saved trade could not be loaded. Retry before editing');
   setRecord(value);if(initialized.current!==String(row.id)){setPrice(String(value.exit_price??''));setAt(istInput(value.exit_time));setNote('');pending.current=null;initialized.current=String(row.id);}
  }).catch(failure=>{if(active)setError(failure.message);}).finally(()=>{if(active)setLoading(false);});
  return()=>{active=false;};
 },[row.id,apiFetch,reload]);

 const save=async event=>{
  event.preventDefault();if(!record||loading||busy||writing.current||saved)return;writing.current=true;
  setBusy(true);setError('');
  try{
   const payload={trade_id:record.id,price:Number(price),exit_time:exitTimeForSave(at,record.exit_time),note,expected_version:record.exit_review_version};
   const fingerprint=JSON.stringify(payload);
   if(pending.current?.fingerprint!==fingerprint)pending.current={fingerprint,request_id:correctionRequestId()};
   const value=await accountingRequest(apiFetch,reviewPath,{method:'POST',headers:{'Content-Type':'application/json'},body:JSON.stringify({...payload,request_id:pending.current.request_id})});
   if(value.detail||value.status!=='closed'||String(value.id)!==String(record.id))throw Error(value.detail||'Correction was not saved. Reload the saved trade before retrying');
   setSaved(value);onSaved(value);window.dispatchEvent(new CustomEvent('futures-exit-corrected',{detail:{...value,scanner:'niftyEmaOtm'}}));
  }catch(failure){setError(failure.message);}finally{writing.current=false;setBusy(false);}
 };

 return <DeskDialog title={`Correct exit · NIFTY ${row.strike} ${row.side}`} busy={busy} onClose={onClose}>
  <p className="scannerMetaLine">Paper correction · Trade {row.id} · {row.expiry} · {row.instrument_key}</p>
  {loading&&<p className="muted" role="status">Loading saved exit…</p>}
  {record&&<div className="liveLayout stacked"><div className="tableWrap"><SmartTable plain tableId="ExitReview:comparison"><thead><tr><th>Field</th><th>Saved</th><th>Proposed</th></tr></thead><tbody><tr><td>Exit premium ₹</td><td>{money(record.exit_price)}</td><td>{money(saved?.exit_price??(price===''?null:Number(price)))}</td></tr><tr><td>Exit time · IST</td><td>{istInput(record.exit_time).replace('T',' ')}</td><td>{at.replace('T',' ')}</td></tr><tr><td>Net P&amp;L ₹</td><td className={record.net_pnl>0?'positive':record.net_pnl<0?'negative':''}>{money(record.net_pnl)}</td><td className={saved?.net_pnl>0?'positive':saved?.net_pnl<0?'negative':''}>{saved?.net_pnl==null?'Recalculated by the server on save':money(saved.net_pnl)}</td></tr></tbody></SmartTable></div></div>}
  {!saved&&<form onSubmit={save}><div className="watchlistFilters">
   <label>Exit premium ₹<input autoFocus required disabled={loading||busy||!record} type="number" min="0.01" step="0.01" value={price} onChange={event=>setPrice(event.target.value)}/></label>
   <label>Exit time · IST<input required disabled={loading||busy||!record} type="datetime-local" step="0.001" value={at} onChange={event=>setAt(event.target.value)}/></label>
   <label>Correction note<input required disabled={loading||busy||!record} maxLength={500} value={note} onChange={event=>setNote(event.target.value)}/></label>
   <button type="submit" disabled={loading||busy||!record}>{busy?'Saving…':'Apply correction'}</button>
  </div></form>}
  <p className="muted">Updates the closed ledger and net P&amp;L. Original values and your correction remain in the audit history.</p>
  {error&&<div><p role="alert" className="priceNote warn">{error}</p><button disabled={loading||busy} onClick={()=>setReload(value=>value+1)}>{record?'Reload saved values':'Retry loading saved exit'}</button></div>}
  {record?.exit_corrections?.length>0&&<details><summary>Previous corrections · {record.exit_corrections.length}</summary>{record.exit_corrections.map((review,index)=><p className="muted" key={index}>{review.actor} · ₹{review.old_price} → ₹{review.new_price} · {review.note}</p>)}</details>}
  {saved&&<div role="status"><b className="positive">Exit correction saved.</b><p>Exit premium ₹{saved.exit_price} · {istInput(saved.exit_time).replace('T',' ')} IST · Net P&amp;L <span className={saved.net_pnl>0?'positive':saved.net_pnl<0?'negative':''}>₹{money(saved.net_pnl)}</span></p><button onClick={onClose}>Done</button></div>}
 </DeskDialog>;
}
