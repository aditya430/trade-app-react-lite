import React from 'react';
import {valuationLabel} from './valuation.js';
export default function ValuationPnl({summary,label='Net P&L',className='pnlChip'}){
 const value=summary.amount,note=valuationLabel(summary);
 return <span className={`${className} ${value>0?'positive':value<0?'negative':''}`} role="status" title={summary.asOf?`Oldest included quote: ${new Date(summary.asOf).toLocaleString('en-IN',{timeZone:'Asia/Kolkata'})} IST`:'Quote observation time is not available for every included value'}>
  {label} {value==null?'—':`₹${value.toLocaleString('en-IN',{maximumFractionDigits:2})}`}
  {note&&<small> · {note}</small>}
 </span>;
}
