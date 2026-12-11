import React from 'react';
import {dailyChangeNumber,dailyChangeTitle} from './dailyChange.js';
import {strategyTableNumber} from './strategyTableFormat.js';

export default function DailyChange({row}){
 const value=dailyChangeNumber(row?.daily_change_pct);
 return <span title={dailyChangeTitle(row)} data-sort-value={value??''} className={value>0?'positive':value<0?'negative':''}>{value==null?'—':`${value>0?'+':''}${strategyTableNumber(value)}`}</span>;
}
