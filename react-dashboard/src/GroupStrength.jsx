import SmartTable from './SmartTable.jsx';
import React,{useState} from 'react';
import {groupStrengthRows,groupStrengthCsv,groupLabels,strengthTone} from './groupStrengthData.js';

export function RankChange({value,reason}){
  return <span className={strengthTone(value)} title={reason||'Positive = places gained; negative = places lost'}>{value==null?'—':value>0?`↑ ${value}`:value<0?`↓ ${Math.abs(value)}`:'→ 0'}</span>;
}
const delta=value=>value==null?'—':`${value>0?'+':''}${value}`;
const number=value=>value==null?'—':Number(value).toFixed(2);

export default function GroupStrength({snapshot,dimension,query,universe,classification,onCompare}){
  const [sort,setSort]=useState('rating'),[selected,setSelected]=useState(''),[busy,setBusy]=useState(false),[error,setError]=useState('');
  if(!snapshot)return null;
  const rows=groupStrengthRows(snapshot.groups?.[dimension]||[],query,sort);
  const chosen=rows.find(r=>r.name===selected)||rows[0];
  function download(){
    const csv=groupStrengthCsv(rows,{as_of:snapshot.as_of,universe,model_version:snapshot.model_version,classification_version:classification?.version});
    const url=URL.createObjectURL(new Blob([csv],{type:'text/csv;charset=utf-8'}));
    const a=document.createElement('a');a.href=url;a.download=`group-strength-${dimension}-${universe}-${snapshot.as_of}.csv`;a.click();URL.revokeObjectURL(url);
  }
  async function inspect(){
    setBusy(true);setError('');
    try{if(await onCompare(dimension,chosen.name,{start:chosen.comparison_date_1w||snapshot.as_of,end:snapshot.as_of})===false)setError('Stock comparison could not load. Refresh and try again.');}
    catch(e){setError(e.message);}finally{setBusy(false);}
  }
  return <section className="groupStrength">
    <div className="panelHead"><h3>{groupLabels[dimension]} · RS ratings</h3></div>
    <div className="watchlistFilters"><label>Rankings sorted by<select aria-label="Group strength sort" value={sort} onChange={e=>setSort(e.target.value)}>{[['rating','RS rating'],['rank_change_1d','Daily rank gain'],['rank_change_1w','Weekly rank gain'],['rating_change_1d','Daily rating gain'],['rating_change_1w','Weekly rating gain'],['name','Group name']].map(([value,label])=><option key={value} value={value}>{label}</option>)}</select></label><button onClick={download}>Download group ratings</button></div>

    <div className="liveLayout stacked"><div className="tableWrap"><SmartTable tableId="GroupStrength:1"><thead><tr>{['Group','RS rating','Rank','Δ Rank 1D','Δ Rank 1W','Δ Rating 1D','Δ Rating 1W','Stocks / coverage'].map(label=><th key={label}>{label}</th>)}</tr></thead><tbody>{rows.map(row=><tr key={row.name} className={chosen?.name===row.name?'selectedRow':''}>
      <td><button className="rsGroupLink" onClick={()=>setSelected(row.name)}>{row.name}</button></td><td title={row.reason||'Percentile of weighted basket returns'}><b className={`strengthRating ${row.rating>=80?'leader':row.rating!=null&&row.rating<30?'laggard':''}`}>{row.rating??'—'}</b></td><td>{row.rank==null?'—':`${row.rank} / ${row.eligible_groups}`}</td>
      {['1d','1w'].map(period=><td key={period}><RankChange value={row[`rank_change_${period}`]} reason={row[`change_reason_${period}`]}/></td>)}
      {['1d','1w'].map(period=><td key={period} className={strengthTone(row[`rating_change_${period}`])} title={row[`change_reason_${period}`]||'Change in 1–99 rating points'}>{delta(row[`rating_change_${period}`])}</td>)}
      <td title="Stocks with complete 253-session history / classified stocks in this universe">{row.count}/{row.total_stocks} · {number(row.coverage_pct)}%</td>
    </tr>)}</tbody></SmartTable>{!rows.length&&<p className="emptyState">No groups match this search.</p>}</div></div>
    {chosen&&<details className="rsClassification" key={`${dimension}:${chosen.name}`} open><summary>{chosen.name} · Rating details and members</summary>
      {chosen.reason&&<p className="muted priceNote warn">{chosen.reason}</p>}
      <p>Weighted basket score: {number(chosen.weighted_score_pct)}% · 3M: {number(chosen.returns?.['63'])}% · 6M: {number(chosen.returns?.['126'])}% · 9M: {number(chosen.returns?.['189'])}% · 12M: {number(chosen.returns?.['252'])}%.</p>
      <p>Daily comparison: {chosen.comparison_date_1d||'Unavailable'} · Weekly comparison: {chosen.comparison_date_1w||'Unavailable'}.</p>
      {[...new Set([chosen.change_reason_1d,chosen.change_reason_1w].filter(Boolean))].map(message=><p className="muted" key={message}>{message}</p>)}
      <p>Rating basket members: {chosen.members?.join(', ')||'No stocks have the required complete history.'}</p>
      <button disabled={busy||!chosen.comparison_date_1w} onClick={inspect}>{busy?'Loading stocks…':'Compare member stocks ↗'}</button>{error&&<p role="alert">{error}</p>}
    </details>}
    <details className="rsClassification"><summary>Rating method and theme sources</summary><p>{snapshot.method}</p><p>The median returns above and the equal-weight rating basket use different calculations. Rotation Monitor’s Leading / Improving / Weakening / Lagging states measure 20-session benchmark RS and momentum, separately from this longer-term percentile.</p>
      {dimension==='theme'&&<><p>{classification?.themes?.note} Membership snapshot: {classification?.themes?.as_of||'Unavailable'}. A stock can belong to multiple themes; themes therefore cannot be added together as a portfolio.</p>{classification?.theme_definitions?.map(theme=><p key={theme.name}><a href={theme.source_url} target="_blank" rel="noreferrer">{theme.name} · {theme.source_name}</a> · retrieved {theme.retrieved_on}</p>)}</>}
    </details>
  </section>;
}
