import React,{useLayoutEffect,useState} from 'react';
import {readoutTime} from './chartReadout.js';
import './chartReadout.css';
const num=value=>typeof value==='number'&&Number.isFinite(value)?value.toLocaleString('en-IN',{maximumFractionDigits:2}):'—';
export default function ChartReadout({bar:latest,identity,liveRef,children}){
 const [hover,setHover]=useState(null);
 useLayoutEffect(()=>{if(!liveRef)return;liveRef.current=bar=>setHover({identity,bar});return()=>{liveRef.current=null;};},[liveRef,identity]);
 const hovered=hover?.identity===identity&&!!hover.bar,bar=hovered?hover.bar:latest;
 const change=bar?bar.close-bar.open:null,pct=bar?.open>0?change/bar.open*100:null;
 return <div className="chartReadout" aria-label="Candle values"><span className="chartReadoutTime">{bar?readoutTime(bar.time):'Waiting for saved candles'}<small>{hovered?'Crosshair':'Latest candle'} · IST</small></span><div className="chartReadoutPrices">{['open','high','low','close'].map(key=><span key={key}><small>{key[0].toUpperCase()}</small><b>{num(bar?.[key])}</b></span>)}<span className={change>0?'positive':change<0?'negative':''} title="Candle close minus its open"><small>Bar</small><b>{change>0?'+':''}{num(change)}{pct!=null?` (${pct>0?'+':''}${num(pct)}%)`:''}</b></span>{typeof bar?.volume==='number'&&Number.isFinite(bar.volume)&&<span><small>Vol</small><b>{num(bar.volume)}</b></span>}</div>{children}</div>;
}
