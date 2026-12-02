import RsDataContext from './RsDataContext.jsx';
import useAnalysisView from './useAnalysisView.js';
import React,{useState} from 'react';
import {performanceRows,performanceBar} from './groupPerformanceData.js';
import {groupLabels} from './groupStrengthData.js';
import GroupStrength from './GroupStrength';

export default function GroupPerformance({apiFetch,universe,end,refreshKey,isLive,onCompare}) {
  const [dimension,setDimension]=useState('industry'),[query,setQuery]=useState(''),[expanded,setExpanded]=useState({}),[drilling,setDrilling]=useState('');
  const {data:current,error,setError,busy}=useAnalysisView(apiFetch,`/scanners/relative-strength/group-performance?${new URLSearchParams({universe,end})}`,{refreshKey,isLive});
  async function inspect(period,row){
    setDrilling(`${period.id}:${row.name}`);
    try{if(await onCompare(dimension,row.name,{start:period.start_date,end:period.end_date})===false)setError('Stock comparison could not load. Please refresh and retry.');}
    catch(e){setError(e.message);}finally{setDrilling('');}
  }
  function download(){
    const fields=['period','start_date','end_date','universe','kind','name','sector','count','total_stocks','coverage_pct','return_pct'];
    const rows=(current?.periods||[]).flatMap(p=>performanceRows(p.groups?.[dimension]||[],query,true).rows.map(r=>({...r,period:p.label,start_date:p.start_date,end_date:p.end_date,universe,kind:dimension})));
    const cell=v=>'"'+String(v??'').replaceAll('"','""')+'"';
    const url=URL.createObjectURL(new Blob(['\uFEFF'+[fields,...rows.map(r=>fields.map(f=>r[f]))].map(r=>r.map(cell).join(',')).join('\r\n')],{type:'text/csv;charset=utf-8'}));
    const a=document.createElement('a');a.href=url;a.download=`group-performance-${dimension}-${universe}-${current.as_of}.csv`;a.click();URL.revokeObjectURL(url);
  }
  return <div className="groupPerformance">
    <div className="groupPerformanceHead"><span className="scannerMetaLine">{groupLabels[dimension]}</span>
      <div className="subViewTabs" aria-label="Performance grouping">{['industry','sector','theme'].map(v=><button key={v} aria-pressed={dimension===v} className={dimension===v?'selected':''} onClick={()=>{setDimension(v);setExpanded({});}}>{groupLabels[v]}</button>)}</div>
    </div>
    <div className="watchlistFilters"><label>Find a group<input type="search" placeholder="Industry, sector or theme" value={query} onChange={e=>setQuery(e.target.value)}/></label>{query&&<button onClick={()=>setQuery('')}>Clear</button>}<button disabled={!current} onClick={download}>Download group returns</button></div>
    {error&&<p role="alert" className="rotationWarning">{error}{current?' Showing the last available snapshot.':''}</p>}

    {!current&&!error&&<p className="muted" role="status">Loading group performance…</p>}
    <RsDataContext data={current}/>
    <div className="groupPerformanceGrid">{current?.periods?.map(period=>{
      const {rows,hidden,split,scale}=performanceRows(period.groups?.[dimension]||[],query,expanded[period.id]);
      return <article key={period.id} className="groupPerformanceCard"><header><h4>{period.label}</h4></header>
        <div className="groupPerformanceColumns"><span>Group</span><span>Stocks</span><span>Median return</span></div>
        <div className="groupPerformanceList">{rows.map((row,index)=>{
          const value=row.return_pct,bar=performanceBar(value,scale),id=`${period.id}:${row.name}`;
          return <React.Fragment key={row.name}>{hidden>0&&index===split&&<button className="groupMore" onClick={()=>setExpanded(v=>({...v,[period.id]:true}))}>Show {hidden} more groups</button>}
            <button className={`groupPerformanceRow ${value>0?'gaining':value<0?'losing':'neutral'}`} disabled={value==null||!!drilling} onClick={()=>inspect(period,row)} title={`${row.name}: ${row.count}/${row.total_stocks} stocks have both required closes. Click to compare stocks.`}>
              <span className="groupPerformanceName">{drilling===id?'Loading stocks…':row.name}</span><span className={`groupPerformanceCount ${row.count<row.total_stocks?'partial':''}`}>{row.count}<small>/{row.total_stocks}</small></span>
              <span className="groupPerformanceBar" aria-hidden="true"><i style={bar}/></span><strong>{value==null?'—':`${value>0?'+':''}${value.toFixed(2)}%`}</strong>
            </button></React.Fragment>;
        })}{!rows.length&&<p className="muted">No groups match this search.</p>}</div>
        {expanded[period.id]&&!query&&rows.length>16&&<button className="groupMore" onClick={()=>setExpanded(v=>({...v,[period.id]:false}))}>Show leaders and laggards</button>}
      </article>;
    })}</div>
    {current&&<details className="rsClassification"><summary>How to read group returns · coverage and classification</summary>{current?.warning&&<p className="rotationWarning" role="status">{current.warning}</p>}<p>{current.note}</p><p>Bars are scaled separately within each period. Stocks shows available / total constituents in this universe. Amber counts indicate partial coverage. A dash means no matching price pair. {current.unmapped?.[dimension]||0} stocks have no {dimension} mapping. Themes overlap and use a dated NSE constituent snapshot; membership does not indicate the percentage of a company's revenue exposed to that theme.</p><p>Select any group to compare its stocks over that column’s exact dates. Rotation Monitor and benchmark RS comparisons remain in the other tabs.</p></details>}
    {current&&<GroupStrength key={dimension} snapshot={current.strength} dimension={dimension} query={query} universe={universe} classification={current.classification} onCompare={onCompare}/>}
  </div>;
}
