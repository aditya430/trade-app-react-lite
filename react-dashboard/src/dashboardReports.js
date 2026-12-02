import {smartMoneyOverviewEvidence,futuresPositioningView,FUTURES_POSITIONING} from './smartMoneyIntelligence.js';
import {INDEX_CHOICES,indexDetailSections,indexOverviewSections,indexPnfSections,indexValueTone,directionalText} from './indexDetailData.js';

const text=value=>value==null||value===''?'—':typeof value==='object'?JSON.stringify(value):String(value);
const n=(value,d=2)=>value==null?'—':Number(value).toLocaleString('en-IN',{minimumFractionDigits:d,maximumFractionDigits:d});
const pct=value=>value==null?'—':`${n(value)}%`;
const label=value=>value?String(value).replaceAll('_',' ').replace(/\b\w/g,c=>c.toUpperCase()):'Unavailable';
const tone=value=>value==null?'muted':value>0?'positive':value<0?'negative':'';
const direction=value=>value==='bullish'?'positive':value==='bearish'?'negative':'muted';
const cell=(value,color='')=>({text:text(value),tone:['positive','negative','warning','muted'].includes(color)?color:''});
export const reportStamp=value=>value&&Number.isFinite(Date.parse(value))?new Date(value).toLocaleString('en-IN',{timeZone:'Asia/Kolkata',dateStyle:'medium',timeStyle:'short'})+' IST':'Unavailable';
const checksText=checks=>(checks||[]).map(c=>`${c.passed===true?'Passed':c.passed===false?'Failed':'Unavailable'}: ${c.label}${c.value!=null?` (${text(c.value)})`:''}`).join('\n');

export function smartMoneyOverviewReport(data,title='Smart Money Overview'){
 const d=data.diagnostics||{},e=smartMoneyOverviewEvidence(d),positioning=futuresPositioningView(e.futures),states=data.signal_states||{};
 const ready=d.status==='ready';
 const summary=[['Tracked F&O stocks',data.config?.symbols?.length??0],['Stored confirmed / active signals',(states.confirmed||0)+(states.active||0)],
  ['Confirmed bullish futures',positioning.counts.long_buildup+positioning.counts.short_covering],['Confirmed bearish futures',positioning.counts.short_buildup+positioning.counts.long_unwinding],
  ['Confirmed option activity',e.options.length],['Qualified daily accumulation/distribution',e.qualified],['Daily studies blocked by coverage',e.blocked],
  ['Signal publication gate',ready?'Passed':'Blocked / pending'],['Current daily coverage',pct(d.completeness_pct)]];
 const warnings=[!ready?d.reason||'Whole-universe data-readiness gate has not passed.':null,!d.updated_at?'No completed Smart Money evaluation timestamp is recorded.':null].filter(Boolean);
 return {title,subtitle:'Complete loaded Overview snapshot · research evidence, not trade recommendations or success probabilities.',groups:[{
  title:'Smart Money · Overview',metadata:[`Latest completed session: ${d.as_of||'Unavailable'} · Last evaluation: ${reportStamp(d.updated_at)}`,
   `Model: ${data.model_version||'Unavailable'} · Collection: ${data.settings?.collection_enabled?'On':'Off'} · Publication: ${ready?'Passed':'Blocked / pending'}`],warnings,
  sections:[
   {title:'Overview summary',columns:['Measure','Value'],rows:summary.map(([k,v])=>[cell(k),cell(v)]),notes:[data.note||'Scores describe evidence strength. This screener does not submit orders.']},
   {title:'Confirmed futures · interpretation counts',columns:['Interpretation','Stocks'],rows:FUTURES_POSITIONING.map(c=>[cell(c.label,c.tone),cell(positioning.counts[c.id],c.tone)])},
   {title:`Confirmed futures positioning · all ${positioning.total}`,columns:['Stock / contract','Interpretation','Price change','OI change','RVOL','Basis points','Observed confirmation checks'],
    rows:positioning.rows.map(r=>[cell(`${r.symbol}\n${r.contract||'Unavailable contract'}`),cell(r.label,direction(r.direction)),cell(pct(r.price_change_pct),tone(r.price_change_pct)),cell(pct(r.oi_change_pct),tone(r.oi_change_pct)),cell(n(r.rvol)),cell(n(r.basis_points)),cell(checksText(r.checks)||'No check detail recorded.')]),
    notes:['Confirmed futures are listed once. Publication may still be blocked by whole-universe coverage. Confirmed describes recorded checks; price/OI alone cannot identify who traded.']},
   {title:`Daily accumulation / distribution · all ${e.participation.length}`,columns:['Stock','Study','Direction','Outcome','Score / coverage','Reason / recorded checks'],
    rows:e.participation.map(r=>[cell(r.symbol),cell(r.type),cell(label(r.direction),direction(r.direction)),cell(label(r.state),r.state==='qualified'?'positive':'warning'),cell(`${n(r.score)} / ${r.coverage==null?'—':pct(r.coverage*100)}`),cell([r.reason,checksText(r.checks)].filter(Boolean).join('\n'))]),
    notes:['Only separate daily studies that are Qualified or Blocked by Coverage are included. Futures are not repeated here; all studies and frozen signal history remain in Participation Signals.']},
   {title:`Confirmed options activity · all ${e.options.length}`,columns:['Stock / exact contract','Strike / expiry','Premium','Volume / OI','RVOL / baseline','Turnover','Spread','Stock change','Observed (IST)'],
    rows:e.options.map(r=>[cell(`${r.symbol} ${r.option_type||''}\n${r.contract||r.instrument_key||'Unavailable contract'}`),cell(`${n(r.strike)}\n${r.expiry||'Unavailable'}`),cell(n(r.price)),cell(`${n(r.volume,0)} ${r.volume_unit||'(unknown unit)'}\n${n(r.oi,0)} ${r.oi_unit||'(unknown unit)'}`),cell(`${n(r.rvol)}\n${r.volume_baseline_count??'—'} / 20 sessions`),cell(r.premium_turnover==null?'—':`Rs ${n(r.premium_turnover/1e7)} Cr`),cell(pct(r.spread_pct)),cell(pct(r.underlying_change_pct),tone(r.underlying_change_pct)),cell(reportStamp(r.event_time))]),
    notes:['Exact-contract confirmed activity only. CE/PE activity can be buying, writing, hedging or spreads; it is not an option-buying instruction.']},
  ]}]};
}

export function indexDetailsReport({keys,snapshots,market,errors={}},title='Index Details'){
 return {title,subtitle:'Complete index analysis · prices, OI, technicals, zones, narratives and PnF LTF/HTF · all sections, independent of the active tab.',groups:keys.map(key=>{
  const choice=INDEX_CHOICES[key],data=snapshots[key]||{},gate=data.pnf||market?.market?.pnf_gates?.[key]||{};
  const source=indexDetailSections(gate,data),sections=[...indexOverviewSections(source),...indexPnfSections(source,gate)];
  const spot=data.chain?.spot_price??data.technicals?.current_price??gate.ltp;
  const extra=[['Technical timeframe',data.technicals?.timeframe],['Technical reference price',data.technicals?.current_price],
   ['Futures OI (absolute)',data.chain?.futures_oi],['Futures expiry',data.chain?.futures_expiry],
   ['Recorded support levels',data.chain?.support_levels],['Recorded resistance levels',data.chain?.resistance_levels],
   ...((data.technicals?.reasons||[]).map((v,i)=>[`Technical reason ${i+1}`,v])),...((data.confidence?.reasons||[]).map((v,i)=>[`Confidence reason ${i+1}`,v]))];
  return {title:`${choice.label} · ${choice.symbol}`,metadata:[`Chain / technicals: ${reportStamp(data.updated_at)} · PnF: ${reportStamp(gate.updated_at)}`,
   `Futures observation: ${reportStamp(data.chain?.futures_updated_at)} · Detail status: ${label(data.status)}`],
   warnings:[errors.market,errors[key],data.status!=='ok'?data.reason||'Complete chain / technical snapshot unavailable. Any available PnF context is shown separately.':null,!gate.updated_at?'PnF observation timestamp unavailable.':null].filter(Boolean),
   sections:[...sections.map(s=>({title:s.title,columns:['Measure','Value'],rows:s.rows.map(([k,v])=>[cell(k),cell(directionalText(v),indexValueTone(k,v,spot).replace('valueWarning','warning'))]),
     notes:[...(s.interpretation?.evidence||[]),s.interpretation?.note,s.narrative].filter(Boolean).map(text),
     ...(s.interpretation?{takeaway:cell(directionalText(s.interpretation.takeaway),s.interpretation.tone.replace('valueWarning','warning'))}:{})})),
     {title:'Additional source context & reasons',columns:['Measure','Value'],rows:extra.map(([k,v])=>[cell(k),cell(v)])}]
  };
 })};
}

export async function downloadDashboardPdf(apiFetch,path,report){
 const result=await apiFetch(path,{method:'POST',invalidateSnapshots:false,headers:{'Content-Type':'application/json'},body:JSON.stringify(report)});
 if(result.mime_type!=='application/pdf'||!result.content_base64)throw Error('The server did not return a PDF. Restart the updated API and try again.');
 const bytes=Uint8Array.from(atob(result.content_base64),c=>c.charCodeAt(0));
 const url=URL.createObjectURL(new Blob([bytes],{type:'application/pdf'})),a=document.createElement('a');
 a.href=url;a.download=result.filename;document.body.appendChild(a);a.click();a.remove();setTimeout(()=>URL.revokeObjectURL(url),1000);
}
