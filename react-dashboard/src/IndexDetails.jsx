import SmartTable from './SmartTable.jsx';
import React, {useCallback, useEffect, useState} from 'react';
import {INDEX_CHOICES, indexDetailSections, indexOverviewSections, indexPnfSections, indexValueTone, directionalText} from './indexDetailData.js';
import {useDisplayNames} from './displayNames';
import {indexDetailsReport,downloadDashboardPdf} from './dashboardReports.js';
import './indexDetails.css';

const stamp = value => value && Number.isFinite(Date.parse(value)) ? new Date(value).toLocaleString('en-IN', {timeZone:'Asia/Kolkata',dateStyle:'medium',timeStyle:'short'}) + ' IST' : 'Unavailable';

function DetailTable({section,spot}) {
  const analysis=section.interpretation;
  return <article className={`indexDetailCard current panel indexDetailCard--${section.kind||'signals'}`}><div className="panelHead indexDetailCardHeader"><h3>{section.title}</h3></div>
    {analysis&&<div className="indexOiConclusion" data-tone={analysis.tone}><p className="priceNote"><strong className={analysis.tone}>{directionalText(analysis.takeaway)}</strong></p>{analysis.evidence.map(line=><p key={line} className="muted priceNote">{directionalText(line)}</p>)}</div>}
    {section.rows.length?<div className="liveLayout stacked"><div className="tableWrap"><SmartTable tableId="IndexDetails:1"><thead><tr><th>Measure</th><th>Value</th></tr></thead><tbody>{section.rows.map(([label,value],i)=><tr key={`${label}-${i}`}><td><strong className="indexMeasure">{label}</strong></td><td className={`wrap ${indexValueTone(label,value,spot)}`} title={/^EMA|^VWAP/.test(label)?'Green: spot above this level. Red: spot below this level.':label==='Futures OI Change'?'Absolute OI change from the same futures contract’s previous trading-session close.':label==='Futures Change %'?'Actual futures price versus the same contract’s previous-session close.':undefined}><strong className={`indexDetailValue ${['positive','negative','valueWarning'].includes(indexValueTone(label,value,spot))?'indexValueBadge':''}`}>{typeof value==='object'?JSON.stringify(value):typeof value==='number'?value.toLocaleString('en-IN',{maximumFractionDigits:2}):directionalText(value)}</strong></td></tr>)}</tbody></SmartTable></div></div>:<p className="muted priceNote">No recorded data.</p>}
    {analysis&&<p className="muted priceNote">{analysis.note}</p>}
    {section.narrative&&<details className="scannerDetails muted"><summary>Full OI write-up</summary><p>{directionalText(section.narrative)}</p></details>}
  </article>;
}

// Both the card popup and the full analysis page use these sources and sections.
export default function IndexDetails({apiFetch, initialIndex='nifty50', isLive, onClose}) {
  const naming=useDisplayNames();
  const [index,setIndex]=useState(INDEX_CHOICES[initialIndex]?initialIndex:'nifty50'), [tab,setTab]=useState('overview');
  const [snapshots,setSnapshots]=useState({}), [market,setMarket]=useState(null), [errors,setErrors]=useState({}), [busy,setBusy]=useState(false), [refresh,setRefresh]=useState(0);
  const [exportScope,setExportScope]=useState('all'),[exporting,setExporting]=useState(false),[exportError,setExportError]=useState('');
  useEffect(()=>{
    let active=true, inFlight=false;
    const controller=new AbortController();
    const load=async()=>{
      if(inFlight)return;
      inFlight=true;
      setBusy(true);
      const symbol=INDEX_CHOICES[index].symbol;
      const requests=[['market', '/market-status'], ...(symbol?[[index, `/index-detail/${symbol}`]]:[])];
      await Promise.allSettled(requests.map(async([key,path])=>{
        try {
          const result=await apiFetch(path,{signal:AbortSignal.any([controller.signal,AbortSignal.timeout(20000)])});
          if(result.status==='error')throw Error(result.reason || result.message || 'Data unavailable');
          if(!active)return;
          if(key==='market')setMarket(result);else setSnapshots(previous=>({...previous,[index]:result}));
          setErrors(previous=>({...previous,[key]:''}));
        } catch(error) {if(active && error.name!=='AbortError')setErrors(previous=>({...previous,[key]:error.message}));}
      }));
      inFlight=false;
      if(active)setBusy(false);
    };
    load();
    const timer=setInterval(()=>{if(!document.hidden&&isLive?.())load();},60000);
    return()=>{active=false;controller.abort();clearInterval(timer);};
  },[apiFetch,index,refresh,isLive]);
  const data=snapshots[index] || {}, context=market?.market || {};
  const gate=data.pnf || context.pnf_gates?.[index] || {};
  const sections=indexDetailSections(gate,data), overview=indexOverviewSections(sections);
  const spot=data.chain?.spot_price??data.technicals?.current_price??gate.ltp;
  const pnfSections=indexPnfSections(sections,gate);
  const sourceError=[errors.market,errors[index]].filter(Boolean).join(' · ');
  const choose=useCallback(key=>{setIndex(key);},[]);
  async function download(){
    setExporting(true);setExportError('');
    const keys=exportScope==='all'?Object.keys(INDEX_CHOICES):[index],captured={...snapshots},issues={...errors};let capturedMarket=market;
    try{
      const requests=keys.filter(key=>key!==index||!captured[key]).map(async key=>{
        try{const result=await apiFetch(`/index-detail/${INDEX_CHOICES[key].symbol}`,{signal:AbortSignal.timeout(20000)});if(result.status==='error')throw Error(result.reason||result.message||'Data unavailable');captured[key]=result;issues[key]='';}
        catch(e){issues[key]=`${INDEX_CHOICES[key].label}: ${e.message}. Any available values are the last stored snapshot.`;}
      });
      if(!capturedMarket)requests.push((async()=>{try{const result=await apiFetch('/market-status',{signal:AbortSignal.timeout(20000)});if(result.status==='error')throw Error(result.reason||result.message||'Data unavailable');capturedMarket=result;issues.market='';}catch(e){issues.market=`Market / PnF context unavailable: ${e.message}`;}})());
      await Promise.all(requests);
      await downloadDashboardPdf(apiFetch,'/index-detail/report/pdf',indexDetailsReport({keys,snapshots:captured,market:capturedMarket,errors:issues},naming.scanner('indexAnalysis')));
    }catch(e){setExportError(`PDF export failed: ${e.message}`);}finally{setExporting(false);}
  }
  return <section className={`indexAnalysis current ${onClose?'':'panel'}`} aria-label="Index Details">
    <div className={`panelHead ${onClose?'':'screenerViewToolbar'}`}>{onClose&&<h3>{naming.scanner('indexAnalysis')}</h3>}<div className="indexAnalysisActions watchlistFilters"><label>PDF scope <select aria-label="Index PDF scope" value={exportScope} onChange={e=>setExportScope(e.target.value)} disabled={exporting}><option value="all">All indices</option><option value="current">Current index</option></select></label><button onClick={download} disabled={busy||exporting} title="All index sections, including the PnF LTF and HTF tab">{exporting?'Generating PDF…':'Download PDF'}</button><button onClick={()=>setRefresh(value=>value+1)} disabled={busy}>{busy?'Updating…':'Refresh'}</button>{onClose&&<button onClick={onClose}>Close ×</button>}</div></div>
    {exportError&&<p className="priceNote warn" role="alert">{exportError}</p>}
    <div className="stateTabs" role="tablist" aria-label="Index selection">{Object.entries(INDEX_CHOICES).map(([key,choice])=><button key={key} role="tab" aria-selected={index===key} className={index===key?'selected':''} onClick={()=>choose(key)}><strong>{choice.label}</strong></button>)}</div>
    <div className="scannerMetaLine"><span>{data.status==='ok'&&!data.updated_at?'Chain / technicals: Stored data · capture time not recorded':data.status==='ok'&&data.technicals_updated_at!==data.chain_updated_at?`Chain: ${stamp(data.chain_updated_at)} · Technicals: ${stamp(data.technicals_updated_at)}`:`Chain / technicals: ${stamp(data.updated_at)}`}{data.last_captured?' · last captured':''}</span><span>PnF context: {stamp(gate.updated_at)}</span>{data.chain?.futures_updated_at&&<span>Futures: {stamp(data.chain.futures_updated_at)}</span>}</div>
    {['error','insufficient_data','last_captured'].includes(data.technicals?.status)&&<p className="priceNote warn" role="status">{data.technicals.status==='last_captured'?'Technicals show the last captured observation. ':''}{data.technicals.reasons?.join(' ')||'Technical indicators need more completed candles. Available option-chain values remain visible.'}</p>}
    {data.recovered&&<p className="priceNote" role="status">Showing recorded PostgreSQL observations while the collector snapshot is unavailable.{!data.chain_updated_at?' No saved option chain was found; technicals are shown where candle history is sufficient.':''} Capture times above show the age of each source.</p>}
    {sourceError&&<p className="priceNote warn" role="alert">Update unavailable: {sourceError}. Any values below are the last stored snapshot.</p>}
    {data.status && data.status!=='ok'&&<p className="muted indexAvailability" role="status">{data.reason || 'No stored index detail is available yet.'}</p>}
    {!data.status&&busy&&<p className="muted" role="status">Loading index details…</p>}
    <div className="stateTabs" role="tablist" aria-label="Index detail views">{[['overview','Overview'],['pnf','Index PnF · LTF + HTF']].map(([key,label])=><button key={key} id={`index-${index}-tab-${key}`} role="tab" aria-selected={tab===key} className={tab===key?'selected':''} onClick={()=>setTab(key)}><strong>{label}</strong></button>)}</div>
    <section className="indexGannReference indexDetailCard--levels current panel" aria-label="Gann support and resistance"><div className="panelHead indexDetailCardHeader"><h3>Gann daily references</h3><span className="scannerMetaLine">{data.gann?.as_of||'Stored daily candles'}{data.gann?.stale?' · dated observation':''}</span></div>{data.gann?.status==='ok'?<div className="indexGannLevels"><div className="indexGannLevel indexGannLevel--support"><span>Support</span><strong className="positive">{data.gann.support?.toLocaleString('en-IN',{maximumFractionDigits:2})??'—'}</strong></div><div className="indexGannLevel indexGannLevel--resistance"><span>Resistance</span><strong className="negative">{data.gann.resistance?.toLocaleString('en-IN',{maximumFractionDigits:2})??'—'}</strong></div><p className="scannerMetaLine" title={data.gann.basis}>Confirmed {data.gann.anchor?.kind||'swing'} anchor · {data.gann.anchor?.date||'—'} · Spot/cash · Daily levels</p></div>:<p className="scannerMetaLine">{data.gann?.reason||'Gann references need completed daily index candles.'}</p>}<details className="scannerDetails"><summary>Gann price basis and anchor</summary><p>These are spot/cash index levels from completed daily candles. Support and resistance are the nearest levels below and above the saved daily close. An intraday breach does not immediately move them; they are selected again after the next completed candle is saved.</p><p>A confirmed low is lower than the lows of three preceding and three following completed candles. A confirmed high uses the opposite rule. The swing becomes an anchor after those three following candles confirm it; a level breach alone does not reset the anchor.</p></details></section>
    <div className={`indexDataGrid ${tab==='pnf'?'indexPnfGrid':''}`} role="tabpanel" aria-labelledby={`index-${index}-tab-${tab}`}>{(tab==='pnf'?pnfSections:overview).map(section=><DetailTable key={section.title} section={section} spot={spot}/>)}</div>
    <p className="muted priceNote">Green/red identify direction or signed change; EMA colors compare with spot. Amber highlights risk or RSI extremes. Missing data is shown as —. PDF export includes both Overview and PnF sections.</p>
  </section>;
}
