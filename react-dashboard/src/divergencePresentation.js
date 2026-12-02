export const divergenceStage = row => ({provisional:'forming',confirmed:'swing_confirmed'}[row?.divergence_stage] || row?.divergence_stage || (row?.is_provisional ? 'forming' : 'unverified'));
export const divergenceStateLabel = value => ({provisional:'Forming',forming:'Forming',confirmed:'Swing confirmed',swing_confirmed:'Swing confirmed',reversal_confirmed:'Reversal confirmed',invalidated:'Invalidated',unverified:'Awaiting revalidation'}[value] || 'Awaiting revalidation');
export const divergenceLineColor = side => ['short','bearish','sell'].includes(String(side || '').toLowerCase()) ? '#ef6d70' : '#35d0b0';
// Always offer both confirmations, even when the current snapshot has no rows.
export const DIVERGENCE_STATE_OPTIONS = Object.freeze([
  ['all','All states'],['active','Active signals'],['forming','Forming'],
  ['confirmed','All confirmed'],['swing_confirmed','Swing confirmed'],
  ['reversal_confirmed','Reversal confirmed'],['invalidated','Invalidated'],
]);

export function matchesDivergenceView(row, view) {
  if (view === 'all' || view === 'regular') return true;
  if (view === 'active') return ['forming','swing_confirmed','reversal_confirmed'].includes(divergenceStage(row));
  if (view === 'confirmed') return ['swing_confirmed','reversal_confirmed'].includes(divergenceStage(row));
  if (['forming', 'swing_confirmed', 'reversal_confirmed', 'invalidated'].includes(view)) return divergenceStage(row) === view;
  if (['4h', 'daily', 'weekly'].includes(view)) return row.timeframe === view;
  return String(row.side || row.signal || '').toLowerCase() === view;
}

export const divergenceSelectionKey = row => row?.setup_id || [row?.symbol, row?.timeframe, row?.signal_time].join('|');

export function divergenceChartSelection(row) {
  return {setupId:divergenceSelectionKey(row), symbol:row.symbol, timeframe:row.timeframe, side:row.side || row.signal,
    divergenceStage:divergenceStage(row), divergenceStrength:row.divergence_strength ?? row.conviction, stateReason:row.state_reason,
    reversalPriceLevel:row.reversal_price_level,reversalRsiLevel:row.reversal_rsi_level,reversalConfirmationTime:row.reversal_confirmation_time,
    signalTime:row.signal_time, divergencePoints:row.divergence_points || [], divergenceChartCandles:row.divergence_chart_candles || row.chart_candles || [],
    divergencePattern:row.divergence_pattern, divergenceMeaning:row.divergence_meaning, pivotKind:row.pivot_kind,
    pricePrev:row.price_prev, priceNow:row.price_now, rsiPrev:row.rsi_prev, rsiNow:row.rsi_now};
}

export function divergenceExportRows(rows) {
  return rows.map(({conviction, divergence_chart_candles, chart_candles, ...row}) => ({...row, divergence_stage:divergenceStage(row), divergence_strength:row.divergence_strength ?? conviction}));
}

export function matchesDivergenceFilters(row, filters = {}) {
  return [filters.side, filters.timeframe, filters.status].every(value => !value || matchesDivergenceView(row, value));
}

export const watchlistDefaults=active=>({query:'',facet:'all',status:active==='divergenceScanner'?'active':'all',side:'all',timeframe:'all',recentDays:active==='divergenceScanner'?14:21});

export function divergenceSignalTime(value) {
  if(!value)return NaN;
  const text=String(value).trim().replace(' ','T');
  return Date.parse(/(?:Z|[+-]\d\d:?\d\d)$/i.test(text)?text:`${text.length===10?text+'T00:00:00':text}+05:30`);
}

// Calendar days in IST, not the browser timezone. This is a display window;
// historical signals and lifecycle records remain stored for audit/export.
export function recentDivergenceRows(rows,days=14,now=Date.now()) {
  const window=Number(days)===21?21:14;
  const start=Math.floor((now+19800000)/86400000)*86400000-19800000-(window-1)*86400000;
  return rows.filter(row=>{const time=divergenceSignalTime(row.signal_time);return Number.isFinite(time)&&time>=start&&time<=now;})
    .sort((a,b)=>divergenceSignalTime(b.signal_time)-divergenceSignalTime(a.signal_time)||divergenceSelectionKey(a).localeCompare(divergenceSelectionKey(b)));
}
