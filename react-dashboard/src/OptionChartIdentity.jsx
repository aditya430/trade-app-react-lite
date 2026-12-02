import React,{useEffect,useState} from 'react';
import {duration} from './deskPresentation.js';
const money=value=>value==null||!Number.isFinite(Number(value))?'—':Number(value).toLocaleString('en-IN',{maximumFractionDigits:2});
const stamp=value=>value&&Number.isFinite(Date.parse(value))?new Date(value).toLocaleString('en-IN',{timeZone:'Asia/Kolkata',dateStyle:'medium',timeStyle:'short'}):'Not recorded';
export default function OptionChartIdentity({row={},data={}}){
 const [now,setNow]=useState(Date.now);useEffect(()=>{const timer=setInterval(()=>setNow(Date.now()),30000);return()=>clearInterval(timer);},[]);
 const quote=data.option_quote||{},selected=row.selected_contract||{};
 const contract=[data.option_contract,row.option_contract,selected.contract,row.contract,row.option_instrument_key,row.instrument_key].find(value=>typeof value==='string'&&value)||'Exact option not selected';
 const at=quote.quoted_at||quote.observed_at||row.price_observed_at||row.quote_at||row.quoted_at;
 return <div className="optionChartIdentity scannerMetaLine" aria-label="Exact option chart identity"><b>Option premium · {contract}</b><span>{row.side||data.option_side||'Side unavailable'} · Strike {money(row.strike??selected.strike??data.option_strike)} · Expiry {row.expiry||selected.expiry||data.option_expiry||'not recorded'}</span><span>Recorded bid ₹{money(quote.bid??row.option_bid??row.bid)} / ask ₹{money(quote.ask??row.option_ask??row.ask)} · {stamp(at)} IST{at&&Number.isFinite(Date.parse(at))?` · ${Date.parse(at)>now?'ahead of current clock':duration(now-Date.parse(at))+' old'}`:''}</span><span>Candles are premium OHLC; arrows are recorded fills. A saved quote is not a fresh executable price.</span></div>;
}
