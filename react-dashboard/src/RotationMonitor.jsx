import SmartTable from './SmartTable.jsx';
import RsDataContext from './RsDataContext.jsx';
import useAnalysisView from './useAnalysisView.js';
import React, {useState} from 'react';
import {RankChange} from './GroupStrength';
const number = (v, d=2) => v == null ? '—' : Number(v).toFixed(d);
const pctClass = v => v == null ? '' : v > 0 ? 'positive' : v < 0 ? 'negative' : '';
const stateLabel = value => ({improving:'Improving', leading:'Leading', weakening:'Weakening', lagging:'Lagging', neutral:'Neutral', unavailable:'Unavailable'}[value] || value);
const states = ['improving','leading','weakening','lagging','neutral','unavailable'];

function RotationMap({rows, selected, onSelect}) {
  const points = rows.filter(r => r.rs_20d != null && r.momentum_pct != null);
  const W=560, H=350, L=52, T=28, R=18, B=38, width=W-L-R, height=H-T-B;
  const tails = points.flatMap(r => r.tail || []);
  const xmax = Math.max(2, ...points.map(r => Math.abs((r.rs_20d-1)*100)), ...tails.map(r => Math.abs((r.rs_20d-1)*100)))*1.12;
  const ymax = Math.max(1, ...points.map(r => Math.abs(r.momentum_pct)), ...tails.map(r => Math.abs(r.momentum_pct)))*1.15;
  const x = rs => L+width/2+((rs-1)*100/xmax)*width/2;
  const y = momentum => T+height/2-(momentum/ymax)*height/2;
  if (!points.length) return <div className="rotationMap"><h3>Strength × momentum</h3><p className="muted">No groups have enough complete data for this map.</p></div>;
  return <div className="rotationMap">
    <h3>Strength × momentum</h3>
    <svg viewBox={`0 0 ${W} ${H}`} role="img" aria-label="Sector or industry relative strength and momentum map">
      <rect x={L} y={T} width={width/2} height={height/2} className="rotQuadrant improving"/>
      <rect x={L+width/2} y={T} width={width/2} height={height/2} className="rotQuadrant leading"/>
      <rect x={L} y={T+height/2} width={width/2} height={height/2} className="rotQuadrant lagging"/>
      <rect x={L+width/2} y={T+height/2} width={width/2} height={height/2} className="rotQuadrant weakening"/>
      <line x1={L} y1={y(0)} x2={W-R} y2={y(0)} className="rotAxis"/><line x1={x(1)} y1={T} x2={x(1)} y2={H-B} className="rotAxis"/>
      <text x={L+10} y={T+18}>Improving</text><text x={W-R-10} y={T+18} textAnchor="end">Leading</text>
      <text x={L+10} y={H-B-10}>Lagging</text><text x={W-R-10} y={H-B-10} textAnchor="end">Weakening</text>
      {[-1,0,1].map(t => <g key={t}><text x={L+width/2+t*width/2} y={H-B+17} textAnchor="middle">{number(t*xmax,1)}%</text><text x={L-7} y={T+height/2-t*height/2+4} textAnchor="end">{number(t*ymax,1)}</text></g>)}
      <text x={L+width/2} y={H-2} textAnchor="middle">20-session outperformance %</text>
      <text transform={`translate(13,${T+height/2}) rotate(-90)`} textAnchor="middle">5-session RS momentum %</text>
      {points.map(r => <g key={r.name}>
        {r.name === selected && <polyline points={(r.tail || []).map(p => `${x(p.rs_20d)},${y(p.momentum_pct)}`).join(' ')} className={`rotTail ${r.state}`}/>}
        <circle cx={x(r.rs_20d)} cy={y(r.momentum_pct)} r={r.name === selected ? 7 : 5} className={`rotDot ${r.state}${r.name === selected ? ' selected' : ''}`} tabIndex="0" role="button"
          aria-label={`${r.name}, ${stateLabel(r.state)}`} onClick={() => onSelect(r.name)} onKeyDown={e => {if (e.key === 'Enter' || e.key === ' ') {e.preventDefault();onSelect(r.name);}}}>
          <title>{r.name} · {stateLabel(r.state)} · RS {number(r.rs_20d,3)} · momentum {number(r.momentum_pct)}%</title>
        </circle>
      </g>)}
    </svg>
    <p className="muted rsHelp">Select a dot or group row. The selected tail shows six completed sessions. This is a custom rotation map, not the proprietary JdK RRG model.</p>
  </div>;
}

function Checks({title, checks=[]}) {
  return <div className="rotationChecks"><h4>{title}</h4><ul>{checks.map(c => <li key={c.label}><span className={c.passed ? 'positive' : 'negative'}>{c.passed ? '✓' : '✕'}</span>{c.label}</li>)}</ul></div>;
}

export default function RotationMonitor({apiFetch, universe, end, benchmark='nifty500', onBenchmarkChange, refreshKey, isLive, onCompare, onAlertScope}) {
  const [drilling,setDrilling]=useState(false);
  const [dimension,setDimension]=useState('sector');
  const [query,setQuery]=useState(''),[state,setState]=useState('all'),[signal,setSignal]=useState('all'),[selected,setSelected]=useState('');
  const sort='rs_20d';
  const {data:current,error,setError,busy}=useAnalysisView(apiFetch,`/scanners/relative-strength/rotation?${new URLSearchParams({universe,end,benchmark})}`,{refreshKey,isLive});
  const rows=current?.groups?.[dimension] || [];
  const visible=rows.filter(r => (state === 'all' || r.state === state) && (signal === 'all' || (signal === 'improving' ? r.early_watch : r.breakout_confirmed))
    && (!query || `${r.name} ${r.sector}`.toLowerCase().includes(query.toLowerCase())))
    .sort((a,b) => {const v=r=>sort==='strength_rating'?r.strength?.rating:sort==='strength_rank_1d'?r.strength?.rank_change_1d:sort==='strength_rank_1w'?r.strength?.rank_change_1w:r[sort];return (v(b)??-Infinity)-(v(a)??-Infinity)||a.name.localeCompare(b.name);});
  const chosen=visible.find(r => r.name === selected) || visible.find(r => r.state !== 'unavailable') || visible[0];
  async function compareMembers() {
    setDrilling(true);
    try {
      const opened=await onCompare(dimension,chosen.name,{start:current.comparison_start,end:current.as_of});
      if (opened === false) setError('Member comparison could not load. Refresh daily/index history and try again.');
    } finally {setDrilling(false);}
  }
  function download() {
    if (!current) return;
    const keys=['name','sector','state','rank','rank_change_5d','count','total_stocks','coverage_pct','rs_5d','rs_20d','rs_60d','momentum_pct','return_5d_pct','return_20d_pct','breadth20_pct','breadth50_pct','breadth50_change_pp','early_watch','breakout_confirmed','breakout_count','breakout_required','breakout_distance_pct','reason','strength_rating','strength_rank','rating_change_1d','rating_change_1w','strength_rank_change_1d','strength_rank_change_1w','strength_coverage_pct','strength_reason'];
    const meta={as_of:current.as_of,universe:current.universe,benchmark:current.benchmark_label,model_version:current.model_version};
    const headers=[...Object.keys(meta),...keys];
    const expanded=visible.map(r=>({...r,strength_rating:r.strength?.rating,strength_rank:r.strength?.rank,rating_change_1d:r.strength?.rating_change_1d,rating_change_1w:r.strength?.rating_change_1w,strength_rank_change_1d:r.strength?.rank_change_1d,strength_rank_change_1w:r.strength?.rank_change_1w,strength_coverage_pct:r.strength?.coverage_pct,strength_reason:r.strength?.reason}));
    const csv=[headers,...expanded.map(r => headers.map(k => meta[k] ?? r[k] ?? ''))].map(r => r.map(v => '"'+String(v).replaceAll('"','""')+'"').join(',')).join('\r\n');
    const url=URL.createObjectURL(new Blob(['\uFEFF'+csv],{type:'text/csv;charset=utf-8'}));
    const a=document.createElement('a');a.href=url;a.download=`rotation-${dimension}-${current.universe}-${current.benchmark}-${current.as_of}.csv`;a.click();URL.revokeObjectURL(url);
  }
  return <div className="rotationMonitor">
    {onAlertScope && (universe !== 'nifty750' || benchmark !== 'nifty500') && <button onClick={() => {onBenchmarkChange?.('nifty500');onAlertScope();}}>View current alert universe</button>}
    {error && <p className="researchError" role="alert">{error}</p>}
    {!current && !error && <p className="emptyState">Loading completed-session rotation…</p>}
    {current && <>

      <RsDataContext data={current} rotation/>
      <div className="subViewTabs" role="group" aria-label="Rotation group type">{[['sector','Sectors'],['industry','Industries'],['theme','Themes']].map(([id,label]) => <button key={id} aria-pressed={dimension === id} className={dimension === id ? 'selected' : ''} onClick={() => {setDimension(id);setSelected('');}}>{label}</button>)}</div>
      <div className="rotationStats">{states.map(s => <button key={s} className={`rotationStat ${s}${state === s ? ' selected' : ''}`} onClick={() => setState(state === s ? 'all' : s)}><b>{rows.filter(r => r.state === s).length}</b>{stateLabel(s)}</button>)}</div>
      <div className="watchlistFilters">
        <label>Search<input aria-label="Rotation search" value={query} onChange={e => setQuery(e.target.value)} placeholder="Sector, industry or theme"/></label>
        <label>State<select aria-label="Rotation state" value={state} onChange={e => setState(e.target.value)}><option value="all">All states</option>{states.map(s => <option value={s} key={s}>{stateLabel(s)}</option>)}</select></label>
        <label>Signal<select aria-label="Rotation signal" value={signal} onChange={e => setSignal(e.target.value)}><option value="all">All groups</option><option value="improving">Early recovery qualified</option><option value="breakout">Breakout confirmed</option></select></label>

        <button onClick={download}>Download rotation CSV</button>
      </div>
      <div className="rotationGrid">
        <RotationMap rows={visible} selected={chosen?.name} onSelect={setSelected}/>
        <div className="tableWrap rotationTable"><SmartTable tableId="RotationMonitor:1"><thead><tr>{['Group','State / signal','20D rank (Δ 5d)','RS rating','Strength rank','Δ Rank 1D','Δ Rank 1W','RS 5d','RS 20d','RS 60d','RS momentum %','Above EMA-50','Breadth Δ (pp)','Coverage'].map(h => <th key={h}>{h}</th>)}</tr></thead>
          <tbody>{visible.map(r => <tr key={r.name} className={chosen?.name === r.name ? 'selectedRow' : ''}>
            <td><button className="rsGroupLink" onClick={() => setSelected(r.name)}>{r.name}</button>{dimension === 'industry' && <small>{r.sector}</small>}</td>
            <td><span className={`rotationState ${r.state}`}>{stateLabel(r.state)}</span>{r.breakout_confirmed ? <small className="positive">Breakout confirmed{r.newly_confirmed ? ' · new' : ''}</small> : r.early_watch ? <small className="positive">Early recovery{r.newly_improving ? ' · new' : ''}</small> : null}{r.reason && <small>{r.reason}</small>}</td>
            <td>{r.rank ?? '—'}{r.rank_change_5d != null && <small className={pctClass(r.rank_change_5d)}>{r.rank_change_5d > 0 ? '↑' : r.rank_change_5d < 0 ? '↓' : '→'} {Math.abs(r.rank_change_5d)}</small>}</td>
            <td title={r.strength?.reason}>{r.strength?.rating??'—'}</td><td>{r.strength?.rank==null?'—':`${r.strength.rank} / ${r.strength.eligible_groups}`}</td>{['1d','1w'].map(period=><td key={period}><RankChange value={r.strength?.[`rank_change_${period}`]} reason={r.strength?.[`change_reason_${period}`]}/></td>)}
            {['rs_5d','rs_20d','rs_60d'].map(k => <td key={k} className={r[k] == null ? '' : r[k] > 1 ? 'positive' : r[k] < 1 ? 'negative' : ''}>{number(r[k],3)}</td>)}
            <td className={pctClass(r.momentum_pct)}>{number(r.momentum_pct)}</td><td>{number(r.breadth50_pct)}{r.breadth50_pct != null ? '%' : ''}</td><td className={pctClass(r.breadth50_change_pp)}>{number(r.breadth50_change_pp)}</td><td>{r.count}/{r.total_stocks}</td>
          </tr>)}</tbody></SmartTable>{!visible.length && <p className="muted">No groups match these filters.</p>}</div>
      </div>
      {chosen && <section className="rotationDetails"><div className="rotationHeading"><h3>{chosen.name} · {stateLabel(chosen.state)}</h3><button disabled={drilling} title="Compare the same members over this monitor's 20-session window" onClick={compareMembers}>{drilling ? 'Loading stock comparison…' : 'Compare member stocks ↗'}</button></div>
        {chosen.reason ? <p className="rotationWarning">{chosen.reason} Small or incomplete groups remain visible but cannot generate alerts.</p> : <>
          <p className="muted">Basket return: {number(chosen.return_5d_pct)}% over 5 sessions · {number(chosen.return_20d_pct)}% over 20 sessions. {chosen.breakout_count}/{chosen.count} stocks cleared their prior 20-session closing highs; {chosen.breakout_required} required. Basket distance from prior closing high: {number(chosen.breakout_distance_pct)}%.</p>
          <div className="rotationCheckGrid"><Checks title="Early recovery checks" checks={chosen.early_checks}/><Checks title="Breakout confirmation checks" checks={chosen.breakout_checks}/></div>
          <details><summary>Member participation and recent state history</summary>
            <div className="tableWrap"><SmartTable tableId="RotationMonitor:2" scannerChanges={{source:'rs:rotation-members',context:[universe,benchmark,dimension,chosen.name],rows:chosen.stocks||[],at:current.as_of}}><thead><tr><th>Stock</th><th>5-session return %</th><th>20-session RS</th><th>Above EMA-50</th><th>Closing breakout</th></tr></thead><tbody>{(chosen.stocks || []).map(s => <tr key={s.symbol}><td>{s.symbol}</td><td className={pctClass(s.return_5d_pct)}>{number(s.return_5d_pct)}</td><td className={s.rs_20d > 1 ? 'positive' : s.rs_20d < 1 ? 'negative' : ''}>{number(s.rs_20d,3)}</td><td>{s.above_ema50 ? 'Yes' : 'No'}</td><td>{s.breakout ? 'Yes' : 'No'}</td></tr>)}</tbody></SmartTable></div>
            <div className="rotationHistory">{(chosen.history || []).map(h => <div key={h.date}><time>{h.date}</time><span className={`rotationState ${h.state}`}>{stateLabel(h.state)}</span><span>RS {number(h.rs_20d,3)}</span><span>{h.breakout_confirmed ? 'Breakout confirmed' : h.early_watch ? 'Early recovery qualified' : 'Monitoring'}</span></div>)}</div>
          </details>
        </>}
      </section>}
      <details className="rsClassification"><summary>How to read this monitor · Rules and limitations</summary>
        {current.warning && <p className="rotationWarning" role="status">{current.warning}</p>}{current.history_refresh?.message && <p className="muted" role="status">{current.history_refresh.message}</p>}<p>Leading: 20-session RS above 1 and rising momentum. Weakening: RS above 1 with falling momentum. Improving: RS below 1 with rising momentum. Lagging: both weak. Neutral means RS or its momentum is flat.</p>
        <p>RS = group basket growth / benchmark growth. Momentum = percentage change of the 20-session RS ratio over five sessions. Rank change compares the same members five sessions earlier. At least three stocks and 70% complete group coverage are required; member changes suppress transition alerts.</p>
        <p>Early recovery alerts require an Improving phase, 5-session RS above 1 and rising EMA-50 breadth. Breakout alerts require a close above the previous 20 basket closing values, positive absolute 5-session return, 5/20-session RS above 1, at least 50% EMA-50 breadth and at least 30% of members (minimum two) making closing breakouts. Alerts fire on new qualifications, not on every refresh.</p>
        <p>{current.strength_method}</p><p>The 1–99 rating and strength rank use longer-term basket returns. The existing 20D rank and rotation state retain their original benchmark comparison. Themes may overlap; current memberships are used for historical previews.</p><p>{current.note}</p><p>Relative strength can improve while prices fall. No profitability or forecasting accuracy is claimed. Volume confirmation is not used because the shared history stores daily closes.</p>
      </details>
    </>}
  </div>;
}
