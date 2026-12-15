import React from 'react';
import {weeklyRankingValue} from './optionWeeklyRanking.js';
export default function OptionWeeklyRanking({row,field,watchlist=false}){
 const tier=row.weekly_tier,value=weeklyRankingValue(row,field,watchlist);
 const title=(!watchlist&&!row.weekly_ranking_status?'Weekly ranking was not recorded at entry. Today’s ranking is not substituted.':`${watchlist?'Latest saved Weekly Cash ranking':'Weekly Cash ranking captured at entry'}${row.weekly_ranking_date?` · ${row.weekly_ranking_date}`:''}${row.weekly_ranking_reason?` · ${row.weekly_ranking_reason}`:''}`);
 return <span title={title} className={field==='weekly_tier'?`pnlChip ${tier==='Leadership'||tier==='Trend'?'positive':tier==='Noise'||tier==='Choppy'?'warn':''}`:undefined}>{value}</span>;
}
