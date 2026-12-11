// Shared data presentation for index-card popups and Screeners → Index Details.
const formatNumber = value => Number(value).toLocaleString('en-IN', {maximumFractionDigits: 2});
const fmtLabel = value => !value ? '—' : String(value).charAt(0).toUpperCase() + String(value).slice(1);
const fmtOI = value => value == null ? '—' : (Math.abs(value) >= 1e7 ? `${(value/1e7).toFixed(2)}Cr` : Math.abs(value) >= 1e5 ? `${(value/1e5).toFixed(1)}L` : formatNumber(value));
const fmtGate = value => value == null ? '—' : value === true || value === 'true' ? 'Pass ✓' : value === false || value === 'false' ? 'Fail ✗' : String(value);
const fmtSide = value => !value ? '—' : String(value).toLowerCase() === 'long' ? 'Long ▲' : String(value).toLowerCase() === 'short' ? 'Short ▼' : value;
const number=value=>value==null||value===''?null:Number.isFinite(Number(value))?Number(value):null;
const signed=value=>`${Number(value)>0?'+':''}${formatNumber(value)}`;
export function directionalText(value) {
  if(typeof value!=='string')return value;
  return value.replace(/\b(bullish|bearish)\b/gi,(word,match,offset,text)=>`${/[▲▼]\s*$/.test(text.slice(0,offset))?'':word.toLowerCase()==='bullish'?'▲ ':'▼ '}${word}`);
}
export function oiInterpretation(chain={}) {
  const bias=value=>/\bbullish\b/i.test(value||'')?'bullish':/\bbearish\b/i.test(value||'')?'bearish':String(value||'').toLowerCase()==='neutral'?'neutral':null;
  const market=bias(chain.market_bias),pcr=bias(chain.pcr_bias);
  if(!market&&!pcr&&!chain.oi_narrative)return null;
  let takeaway='OI bias unavailable — waiting for a complete chain snapshot.',tone='valueWarning';
  if(market&&market===pcr&&market!=='neutral'){
    takeaway=`${fmtLabel(market)} OI bias — PCR and OI pressure agree.`;tone=market==='bullish'?'positive':'negative';
  }else if(market&&pcr&&market!=='neutral'&&pcr!=='neutral'){
    takeaway='Mixed OI signals — PCR and OI pressure disagree.';
  }else if((market&&market!=='neutral')||(pcr&&pcr!=='neutral')){
    const direction=market&&market!=='neutral'?market:pcr;
    takeaway=`${fmtLabel(direction)} lean — directional agreement is incomplete.`;tone=direction==='bullish'?'positive':'negative';
  }else if(market==='neutral'||pcr==='neutral')takeaway='Neutral OI bias — no clear directional agreement.';
  const evidence=[];
  if(market||pcr)evidence.push(`OI pressure: ${fmtLabel(market)} · PCR bias: ${fmtLabel(pcr)}${number(chain.pcr)!=null?` (${formatNumber(chain.pcr)})`:''}.`);
  const support=number(chain.nearest_support),resistance=number(chain.nearest_resistance);
  if(support!=null||resistance!=null)evidence.push(`Nearest support ${support!=null?formatNumber(support):'unavailable'} · resistance ${resistance!=null?formatNumber(resistance):'unavailable'}.`);
  return {takeaway,tone,evidence,note:'OI is positioning context, not an entry trigger. Confirm with price; OI alone does not distinguish buyers from writers.'};
}
export const INDEX_CHOICES = {nifty50: {label:'Nifty 50',symbol:'NIFTY'},banknifty: {label:'Bank Nifty',symbol:'BANKNIFTY'},sensex: {label:'Sensex',symbol:'SENSEX'}};
export function indexDetailSections(g = {}, d = {}) {
    const ch = d.chain || {};
    const te = d.technicals || {};
    const conf = d.confidence || {};
    const divRows = d.divergence || [];
    const oib = d.oi_buildup || {};

    const spotPrice = [
      ['Spot Price', ch.spot_price != null ? formatNumber(ch.spot_price) : (g.ltp != null ? formatNumber(g.ltp) : '—')],
      ['Futures Price', ch.futures_price != null ? formatNumber(ch.futures_price) : '—'],
      ['Futures OI Change', ch.futures_oi_change != null ? signed(ch.futures_oi_change) : '—'],
      ['Futures Change %', ch.futures_change_pct != null ? `${signed(ch.futures_change_pct)}%` : '—'],
      ...(ch.futures_contract?[['Futures Contract',ch.futures_contract]]:[]),
      ['Expiry', ch.expiry || '—'],
    ];
    const oiAnalysis = [
      ['Total Call OI', fmtOI(ch.total_call_oi)],
      ['Total Put OI', fmtOI(ch.total_put_oi)],
      ['Call OI Change', fmtOI(ch.total_call_oi_change)],
      ['Put OI Change', fmtOI(ch.total_put_oi_change)],
      ['PCR', ch.pcr != null ? ch.pcr : '—'],
      ['PCR Bias', fmtLabel(ch.pcr_bias)],
      ['Market Bias', fmtLabel(ch.market_bias)],
      ['Pressure Score', ch.pressure_score != null ? ch.pressure_score : '—'],
      ['Top Put Strike', ch.top_put_strike != null ? formatNumber(ch.top_put_strike) : '—'],
      ['Top Call Strike', ch.top_call_strike != null ? formatNumber(ch.top_call_strike) : '—'],
      ['Nearest Support', ch.nearest_support != null ? formatNumber(ch.nearest_support) : '—'],
      ['Nearest Resistance', ch.nearest_resistance != null ? formatNumber(ch.nearest_resistance) : '—'],
    ];
    const emaStatus = [
      ['EMA 9', te.ema_9 != null ? formatNumber(te.ema_9) : '—'],
      ['EMA 21', te.ema_21 != null ? formatNumber(te.ema_21) : '—'],
      ['EMA 50', te.ema_50 != null ? formatNumber(te.ema_50) : '—'],
      ['EMA 100', te.ema_100 != null ? formatNumber(te.ema_100) : '—'],
      ['EMA 200', te.ema_200 != null ? formatNumber(te.ema_200) : '—'],
      ['VWAP', te.vwap != null ? formatNumber(te.vwap) : '—'],
      ['RSI 14', te.rsi_14 != null ? te.rsi_14 : '—'],
      ['RSI Breakout', fmtLabel(te.rsi_breakout)],
      ['ADX 14', te.adx_14 != null ? te.adx_14 : '—'],
      ['ADX Strength', fmtLabel(te.adx_breakout)],
      ['Trend Score', te.trend_score != null ? te.trend_score : '—'],
      ['Trend', fmtLabel(te.trend_label)],
      ['Momentum %', te.momentum_pct != null ? `${te.momentum_pct > 0 ? '+' : ''}${te.momentum_pct}%` : '—'],
      ['Momentum', fmtLabel(te.momentum_label)],
    ];
    const pnfSection = [
      ['LTF Status', g.status || '—'],
      ['LTF Column', g.column || '—'],
      ['LTF Timeframe', g.timeframe || '—'],
      ['PnF EMA', g.pnf_ema != null ? formatNumber(g.pnf_ema) : '—'],
      ['PnF Supertrend', g.pnf_supertrend != null ? formatNumber(g.pnf_supertrend) : '—'],
      ['EMA Gate', fmtGate(g.ema_gate)],
      ['Supertrend Gate', fmtGate(g.supertrend_gate)],
      ['Qualified', fmtGate(g.qualified)],
      ['HTF Status', g.htf?.status || '—'],
      ['HTF Column', g.htf?.column || g.htf_column || '—'],
      ['HTF Match', fmtGate(g.htf_match)],
      ['Side', fmtSide(g.side)],
      ['Entry Price', g.entry_price != null ? formatNumber(g.entry_price) : '—'],
      ['Stop Loss', g.sl != null ? formatNumber(g.sl) : '—'],
      ['Target 1', g.t1 != null ? formatNumber(g.t1) : '—'],
      ['DTB Level', g.dtb_level != null ? formatNumber(g.dtb_level) : '—'],
    ];
    const confidenceRows = conf.signal ? [
      ['Signal', fmtLabel(conf.signal)],
      ['Quality', fmtLabel(conf.quality)],
      ['Confidence', conf.confidence != null ? conf.confidence : '—'],
    ] : [];
    const sections = [
      {kind:'prices', title: 'Spot · Futures · Prices', rows: spotPrice},
      {kind:'positioning', title: 'OI Analysis · PCR · Market Bias', rows: oiAnalysis, narrative: ch.oi_narrative, interpretation:oiInterpretation(ch)},
      {kind:'technicals', title: 'EMA Status · Momentum · Trend', rows: emaStatus},
      {kind:'pnf', title: 'Index PnF · LTF + HTF', rows: pnfSection},
    ];
    sections.push({kind:'signals', title: 'Confidence · Signal', rows: confidenceRows});
    sections.push({kind:'divergence', title: 'Volume Divergence', rows: divRows.map(e => [e.timeframe, `${fmtLabel(e.price_trend)} price · ${fmtLabel(e.chain_bias)} chain · ${fmtLabel(e.divergence_label)}${e.volume_confirmation ? ' · vol ✓' : ''}`])});
    sections.push({kind:'levels', title: 'OI Buildup · Support + Resistance Zones', rows: [
      ...(oib.support || []).map(s => [`Support ${formatNumber(s.strike)}`, `Put OI ${fmtOI(s.put_oi)}${s.oi_change != null ? ` (Δ ${fmtOI(s.oi_change)})` : ''}`]),
      ...(oib.resistance || []).map(r => [`Resistance ${formatNumber(r.strike)}`, `Call OI ${fmtOI(r.call_oi)}${r.oi_change != null ? ` (Δ ${fmtOI(r.oi_change)})` : ''}`]),
    ]});
    sections.push({kind:'signals', title: 'Crossovers · Signals', rows: [...(te.ema_crossovers || []), ...(te.rsi_crossovers || [])].map((s, i) => [`Signal ${i+1}`, s])});
  return sections;
}
export const detailTone = value => /✓|▲|^bullish$/i.test(String(value)) ? 'gatePass' : /✗|▼|^bearish$/i.test(String(value)) ? 'gateFail' : '';

export function indexOverviewSections(sections) {
  const prices=sections.find(section=>section.title.startsWith('Spot'));
  const confidence=sections.find(section=>section.title.startsWith('Confidence'));
  return [
    {kind:'prices',title:'Prices & signal',rows:[...(prices?.rows||[]),...(confidence?.rows||[])]},
    ...sections.filter(section=>!['Spot','Confidence','Index PnF'].some(prefix=>section.title.startsWith(prefix))),
  ];
}

export function indexPnfSections(sections,gate={}){
  const rows=sections.find(section=>section.title.startsWith('Index PnF'))?.rows||[];
  return [{kind:'pnf',title:'LTF · Entry chart',rows:rows.filter(([label])=>!label.startsWith('HTF'))},
    {kind:'positioning',title:'HTF · Confirmation',rows:[...rows.filter(([label])=>label.startsWith('HTF')),['Timeframe',gate.htf?.timeframe||'—'],['PnF EMA',gate.htf?.pnf_ema??'—'],['PnF Supertrend',gate.htf?.pnf_supertrend??'—']]}];
}

export function indexValueTone(label,value,spot) {
  const text=String(value).trim().toLowerCase();
  if(!text || text==='—')return 'muted';
  if(/unavailable|unconfirmed|pending|neutral|mixed|disagree/.test(text))return 'valueWarning';
  if(/✓|▲|bullish|\blong\b|\brising\b|\bup\b|^x$/.test(text))return 'positive';
  if(/✗|▼|bearish|\bshort\b|\bfalling\b|\bdown\b|^o$/.test(text))return 'negative';
  const number=typeof value==='number'?value:Number(String(value).replaceAll(',','').replace(/%|Cr|L/gi,''));
  if(/^(?:PnF )?EMA\b|^VWAP$/.test(label)&&Number.isFinite(number)&&spot!=null&&Number.isFinite(Number(spot)))return Number(spot)>number?'positive':Number(spot)<number?'negative':'';
  if(/change|momentum %/i.test(label)&&Number.isFinite(number))return number>0?'positive':number<0?'negative':'';
  if(/support|put strike/i.test(label))return 'positive';
  if(/resistance|call strike/i.test(label))return 'negative';
  if(/stop loss/i.test(label))return 'valueWarning';
  if(label==='RSI 14'&&Number.isFinite(number))return number>=70||number<=30?'valueWarning':number>50?'positive':number<50?'negative':'';
  return '';
}
