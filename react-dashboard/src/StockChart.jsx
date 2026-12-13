import {CASH_CANDLE_STOP,leaderDailyStop} from './leaderDailyStop.js';
import {ema as studyEma,rsi as studyRsi,atr as studyAtr,dmi as studyDmi,macd as studyMacd,rvol as studyRvol} from './chartStudies.js';
import {sma as studySma,sessionVwap as studyVwap,supertrend as studySupertrend} from './displayStudies.js';
import {createSeriesReconciler} from './persistentCharts.js';
import {updateChartSeries,updateChartMarkers,mergeChartPages} from './chartIncremental.js';
import {chartCursorReady,mergeChartHistory,chartRetryAt} from './chartHistoryPaging.js';
import OperationsBoundary, {reportError} from './OperationsBoundary.jsx';
import {strategyChartTimeframe,strategyChartInstrument,defaultCashHistoryYears} from './strategyChartDefaults.js';
import {latestChartRange,updateChartViewport,observeChartInteraction} from './chartViewport.js';
import {contractLabel} from './workspaceViews.js';
import {panchakOverlay} from './panchakPresentation.js';
import {useWorkspaceView} from './WorkspaceViews.jsx';
import {leaderDailyOverlay} from './leaderDailyChart';
import {dailyTrendOverlay} from './dailyTrendChart';
import {srRejectionOverlay} from './srRejectionChart';
import {refreshChartAppearance,bindChartAppearance} from './appearance.js';
import React, {useEffect, useMemo, useRef, useState} from 'react';
import {CandlestickSeries, HistogramSeries, LineSeries, LineStyle, createChart, createSeriesMarkers} from 'lightweight-charts';
import IndexPnfChart from './IndexPnfChart';
import ChartIndicatorSelect from './ChartIndicatorSelect';
import {createIndicatorPanes} from './chartIndicatorPanes.js';
import {divergenceLineColor,divergenceStateLabel} from './divergencePresentation.js';
import {observeChartSize} from './chartResize.js';
import {fetchChartResponse} from './chartResponse.js';
import {chooseDivergenceChartRows, intradayEventBar, nearestCandleIndex, remapDivergencePoints, resolveInsideBarOverlay} from './chartOverlays.js';

const TIMEFRAMES = ['5m', '15m', '30m', '1h', '4h', '1D', '1W', '1M'];
const INTRADAY = new Set(['5m', '15m', '30m', '1h', '4h']);
const PIVOT_TYPES = [['floor', 'Floor'], ['camarilla', 'Camarilla'], ['fibonacci', 'Fibonacci'], ['swings', 'Swings']];
const PIVOT_COLORS = {floor: '#e3b341', camarilla: '#b392f0', fibonacci: '#58a6ff'};
const TRENDLINE_MODES = [['off', 'Off'], ['auto', 'Auto'], ['manual', 'Manual']];
const INDICATOR_DEFAULTS = {ema50: true, ema100: false, ema200: true, supertrend: false, vwap: false, rsi: true, atr: false, adx: false, macd: false, rvol: true};
const INDICATORS = [['ema50', 'EMA 50'], ['ema100', 'EMA 100'], ['ema200', 'EMA 200'], ['supertrend', 'Supertrend'], ['vwap', 'VWAP'], ['rsi', 'RSI'], ['atr', 'ATR'], ['adx', 'ADX/DMI'], ['macd', 'MACD'], ['rvol', 'RVOL']];
const EMPTY_ROWS = [];
const IST_OFFSET = 19800; // Charts label the time axis in UTC, so shift epochs to show IST wall-clock times.
const toChartTime = iso => Math.floor(new Date(iso).getTime() / 1000) + IST_OFFSET;
const fmt = value => typeof value === 'number' ? value.toLocaleString('en-IN', {maximumFractionDigits: 2}) : '—';

// Browser storage is a convenience only: it can be missing or throw (private windows, blocked storage).
const readStore = (key, fallback) => { try { const raw = localStorage.getItem(key); return raw == null ? fallback : JSON.parse(raw); } catch { return fallback; } };
const writeStore = (key, value) => { try { localStorage.setItem(key, JSON.stringify(value)); } catch { /* not persisted */ } };
const usePersisted = (key, fallback) => {
 const [saved,setSaved]=useState(()=>({key,value:readStore(key,fallback)}));
 const value=saved.key===key?saved.value:readStore(key,fallback);
 useEffect(()=>{if(saved.key!==key)setSaved({key,value});writeStore(key,value);},[key,value]);
 const setValue=change=>setSaved(previous=>{const current=previous.key===key?previous.value:readStore(key,fallback);return {key,value:typeof change==='function'?change(current):change};});
 return [value,setValue];
};

const stamp = time => { const d = typeof time === 'number' ? new Date((time - IST_OFFSET) * 1000) : new Date(time); return Number.isFinite(d.getTime()) ? d.toLocaleString('en-IN', {timeZone: 'Asia/Kolkata', day: '2-digit', month: 'short', year: 'numeric', hour: '2-digit', minute: '2-digit', hour12: false}) : '—'; };
const queryValue = key => { try { return new URLSearchParams(window.location.search).get(key); } catch { return null; } };

const seriesFor = (rows,key,rsiPeriod=14,leaderConfig={}) => {
 const values=rows.map(r=>r.close);
 if(key==='leaderFast')return studySma(values,leaderConfig.fast_sma||50);
 if(key==='leaderSlow')return studySma(values,leaderConfig.slow_sma||200);
 if(key==='leaderEma')return studyEma(values,leaderConfig.pullback_ema||21);
 if(/^ema\d+$/.test(key))return studyEma(values,Number(key.slice(3)));
 if(key==='supertrend')return studySupertrend(rows,10,3);
 if(key==='vwap')return studyVwap(rows);
 if(key==='rsi')return studyRsi(rows,rsiPeriod);
 if(key==='atr')return studyAtr(rows);
 if(key==='adx')return studyDmi(rows).adx;
 if(key==='macd')return studyMacd(rows).main;
 if(key==='rvol')return studyRvol(rows);
 return [];
};
const compactNumber = value => value == null || !Number.isFinite(Number(value)) ? '—' : Number(value).toLocaleString('en-IN', {maximumFractionDigits: 2});

function CandlestickChart({api, apiFetch, selected: selectedRow, isLive, scanner, marketStatus}) {
  const layoutView=useWorkspaceView();
  const [toolsExpanded,setToolsExpanded]=useState(false);
  const requestedTf = queryValue('tf');
  const requestedInstrument = queryValue('instrument');
  const [tf, setTf] = useState(TIMEFRAMES.includes(requestedTf) ? requestedTf : strategyChartTimeframe(scanner,selectedRow));
  const [instrument, setInstrument] = useState(['cash', 'futures'].includes(requestedInstrument) ? requestedInstrument : strategyChartInstrument(scanner));
  const [cashYears,setCashYears]=useState(()=>defaultCashHistoryYears(scanner)),[cashRepair,setCashRepair]=useState(null);
  const recoverCash=useRef(null),dailyCash=instrument==='cash'&&['1D','1W','1M'].includes(tf),futureCash=dailyCash&&defaultCashHistoryYears(scanner)===10;
  const futuresTimeframe=useRef(null);
  useEffect(()=>setCashYears(defaultCashHistoryYears(scanner)),[scanner]);
  useEffect(()=>{futuresTimeframe.current=null;},[scanner,selectedRow?.symbol]);
  const selectInstrument=id=>{
    if(id===instrument)return;
    if(defaultCashHistoryYears(scanner)===10){
      if(id==='cash'){
        futuresTimeframe.current=tf;setCashYears(10);
        if(!['1D','1W','1M'].includes(tf))setTf('1D');
      }else if(futuresTimeframe.current){setTf(futuresTimeframe.current);futuresTimeframe.current=null;}
    }
    setInstrument(id);
  };
  const [contractView,setContractView]=useState('current'),[displayContract,setDisplayContract]=useState(null);
  useEffect(()=>{setContractView('current');},[scanner,selectedRow?.symbol]);
  const selected = useMemo(() => {
   const recordedKey=selectedRow?.futures_instrument_key||selectedRow?.contract?.instrument_key||selectedRow?.entry_contract?.instrument_key;
   if(instrument==='futures'&&contractView==='current'&&(!recordedKey||displayContract?.symbol!==selectedRow?.symbol||displayContract?.key!==recordedKey))return selectedRow?{symbol:selectedRow.symbol,timeframe:selectedRow.timeframe}:selectedRow;
   return ['tightBaseBreakout','leaderPullback21','dailyTrendFutures','weeklyMomentum12m'].includes(scanner) && selectedRow && instrument==='cash' ? {...selectedRow,entryPrice:undefined,exitPrice:undefined,stopPrice:undefined,targetPrice:undefined} : selectedRow;}, [scanner, selectedRow, instrument,contractView,displayContract]);
  const divergenceMode=scanner==='divergenceScanner';
  const [pivotsOn, setPivotsOn] = usePersisted(divergenceMode?'chart:divergence:pivots':'chart:pivots', {floor: !divergenceMode, camarilla: false, fibonacci: false, swings: false});
  const [trendMode, setTrendMode] = usePersisted(divergenceMode?'chart:divergence:trendlines':'chart:trendlines', divergenceMode?'off':'auto');
  // Version the preference so a stale saved "off" value from older chart
  // behavior cannot override the requested checked-by-default state.
  const [ibLinesOn, setIbLinesOn] = usePersisted('chart:ibLines:v2', true);
  const leaderChart=['tightBaseBreakout','leaderPullback21'].includes(scanner);
  const leaderConfig=selectedRow?.parameters||selectedRow?.signal_at_entry?.parameters||{};
  const [regularIndicators,setRegularIndicators]=usePersisted(divergenceMode?'chart:divergence:indicators':'chart:indicators',divergenceMode?{...INDICATOR_DEFAULTS,ema50:false,ema200:false,rvol:false}:INDICATOR_DEFAULTS);
  const [leaderIndicators,setLeaderIndicators]=usePersisted('chart:leaderDailyIndicators',{...INDICATOR_DEFAULTS,ema50:false,ema200:false,leaderFast:true,leaderSlow:true,leaderEma:true});
  const indicatorsOn=leaderChart?leaderIndicators:regularIndicators,setIndicatorsOn=leaderChart?setLeaderIndicators:setRegularIndicators;
  const indicatorOptions=leaderChart?[["leaderFast",`SMA ${leaderConfig.fast_sma||50}`],["leaderSlow",`SMA ${leaderConfig.slow_sma||200}`],["leaderEma",`EMA ${leaderConfig.pullback_ema||21}`],...INDICATORS]:INDICATORS;
  const [divergenceRvolOn, setDivergenceRvolOn] = usePersisted('chart:divergenceRvol', false);
  const [compare, setCompare] = usePersisted('chart:compare', 'none');
  const [replayOn, setReplayOn] = useState(false); const [replayIndex, setReplayIndex] = useState(null);
  const [fullscreen, setFullscreen] = useState(false);
  const [compareData, setCompareData] = useState(null);
  const [data, setData] = useState(null); const [loading, setLoading] = useState(false); const [hover, setHover] = useState(null);
  const [chartError, setChartError] = useState(''); const reloadChart = useRef(null); const viewport = useRef(null); const olderChart = useRef(null);
  const [pending, setPending] = useState(null); const [manualLines, setManualLines] = useState([]);
  const box = useRef(null); const chartRef = useRef(null); const studyPanesRef = useRef(null); const seriesRef = useRef({}); const overlayRef = useRef({lines: [], priceLines: [], markers: null});
  const symbol = selected?.symbol; const lineKey = symbol ? `trendlines:${symbol}:${tf}${instrument === 'futures' ? ':fut' : ''}` : null;
  const isDivergence = scanner === 'divergenceScanner';
  const isIB = scanner === 'ibrScanner';
  useEffect(()=>{setTf(TIMEFRAMES.includes(requestedTf)?requestedTf:strategyChartTimeframe(scanner,selectedRow));},[scanner,selectedRow?.symbol,selectedRow?.timeframe]);
  useEffect(() => { setInstrument(['cash','futures'].includes(requestedInstrument)?requestedInstrument:strategyChartInstrument(scanner)); }, [scanner, selected?.symbol]);
  const isMtf = scanner === 'mtfScanner';
  const [mtfChannelsOn,setMtfChannelsOn] = useState({linreg:true,parallel:false});
  // Divergence snapshots carry the exact candle tail used by the scanner. Use
  // it when available so the price line, RSI line and pivot timestamps cannot
  // drift apart from the generic chart endpoint's independently refreshed tail.
  const selectedTf = String(selected?.timeframe || '').toLowerCase();
  const expectedDivergenceTf = {'1h': '1h', '4h': '4h', daily: '1D', weekly: '1W'}[selectedTf];
  const divergenceRows = useMemo(() => isDivergence && instrument === 'cash' && (!expectedDivergenceTf || expectedDivergenceTf === tf) && Array.isArray(selected?.divergenceChartCandles)
    ? selected.divergenceChartCandles.map(candle => ({...candle, time: candle.time || candle.ts})).filter(candle => candle.time)
    : EMPTY_ROWS, [isDivergence, instrument, expectedDivergenceTf, tf, selected?.divergenceChartCandles]);
  const rawDivergencePoints = Array.isArray(selected?.divergencePoints) ? selected.divergencePoints : EMPTY_ROWS;
  const fullRows = useMemo(() => isDivergence ? chooseDivergenceChartRows(divergenceRows, data?.candles, rawDivergencePoints) : (data?.candles || EMPTY_ROWS), [isDivergence,divergenceRows,data?.candles,rawDivergencePoints]);
  const chartRows = useMemo(() => replayOn && replayIndex != null ? fullRows.slice(0, replayIndex + 1) : fullRows, [fullRows,replayOn,replayIndex]);
  const divergencePoints = useMemo(() => {
    if (isDivergence && (instrument !== 'cash' || (expectedDivergenceTf && tf !== expectedDivergenceTf))) return EMPTY_ROWS;
    if (!isDivergence || !chartRows.length) return rawDivergencePoints;
    // Snapshot points can be generated a few seconds before the chart API and
    // may carry UTC/IST formatting differences. Always remap them to the
    // currently selected chart candles so the price and RSI overlays share the
    // exact same x coordinates. Ignore points from another snapshot timeframe.
    const expectedTf = expectedDivergenceTf;
    const rawMatchesCurrentTf = !expectedTf || expectedTf === tf;
    if (rawDivergencePoints.length >= 2 && rawMatchesCurrentTf) {
      const pivotKind = String(selected?.pivotKind || (String(selected?.side || '').toLowerCase() === 'short' ? 'high' : 'low')).toLowerCase();
      const remapped = remapDivergencePoints(chartRows, rawDivergencePoints, pivotKind);
      return remapped;
    }
    const signalStamp = Date.parse(selected?.signalTime || '');
    if (Number.isFinite(signalStamp) && signalStamp > Date.parse(chartRows.at(-1)?.time || '') + 1000) return EMPTY_ROWS;
    let nowIndex = Number.isFinite(signalStamp) ? chartRows.reduce((best, row, index) => Math.abs(Date.parse(row.time) - signalStamp) < Math.abs(Date.parse(chartRows[best]?.time) - signalStamp) ? index : best, chartRows.length - 1) : chartRows.length - 1;
    nowIndex = Math.max(0, Math.min(nowIndex, chartRows.length - 1));
    const priceNow = Number(selected?.priceNow);
    const pricePrev = Number(selected?.pricePrev);
    const rsiNow = Number(selected?.rsiNow);
    const rsiPrev = Number(selected?.rsiPrev);
    if (![priceNow, pricePrev, rsiNow, rsiPrev].every(Number.isFinite)) return rawDivergencePoints;
    const pivotKind = String(selected?.pivotKind || (String(selected?.side || '').toLowerCase() === 'short' ? 'high' : 'low')).toLowerCase();
    const pivotValue = row => pivotKind === 'high' ? Number(row.high) : Number(row.low);
    // Cached/legacy rows may not contain divergence_points. Reconstruct only
    // from confirmed local pivots; never use an arbitrary nearest candle.
    const pivotIndexes = [];
    // Include the signal candle and scan the full chart so the latest
    // confirmed swing can be recovered even when the signal is not the last
    // candle returned by the chart endpoint.
    for (let index = 2; index < chartRows.length - 2; index += 1) {
      const value = pivotValue(chartRows[index]);
      const window = chartRows.slice(index - 2, index + 3).map(pivotValue);
      if (!Number.isFinite(value) || window.some(item => !Number.isFinite(item))) continue;
      const extreme = pivotKind === 'high' ? window.every((item, offset) => offset === 2 || value > item) : window.every((item, offset) => offset === 2 || value < item);
      if (extreme) pivotIndexes.push(index);
    }
    const currentCandidates = pivotIndexes.filter(index => Math.abs(index - nowIndex) <= 3);
    const currentPivot = currentCandidates.reduce((best, index) => {
      if (best == null) return index;
      const distance = Math.abs(index - nowIndex);
      const bestDistance = Math.abs(best - nowIndex);
      const priceDistance = Math.abs(pivotValue(chartRows[index]) - priceNow);
      const bestPriceDistance = Math.abs(pivotValue(chartRows[best]) - priceNow);
      return distance < bestDistance || (distance === bestDistance && priceDistance < bestPriceDistance) ? index : best;
    }, null);
    const previousIndexes = pivotIndexes.filter(index => index < (currentPivot ?? nowIndex));
    if (currentPivot == null || Math.abs(currentPivot - nowIndex) > 3 || !previousIndexes.length) return rawDivergencePoints;
    const previousIndex = previousIndexes.reduce((best, index) => {
      const distance = Math.abs(pivotValue(chartRows[index]) - pricePrev);
      const bestDistance = Math.abs(pivotValue(chartRows[best]) - pricePrev);
      return distance < bestDistance || (distance === bestDistance && index > best) ? index : best;
    }, previousIndexes[0]);
    const previousPrice = pivotValue(chartRows[previousIndex]);
    if (!Number.isFinite(previousPrice) || Math.abs(previousPrice - pricePrev) / Math.max(Math.abs(pricePrev), 1) > 0.01) return rawDivergencePoints;
    return [{time: chartRows[previousIndex].time, price: previousPrice, rsi: rsiPrev}, {time: chartRows[currentPivot].time, price: pivotValue(chartRows[currentPivot]), rsi: rsiNow}];
  }, [isDivergence, instrument, expectedDivergenceTf, tf, chartRows, rawDivergencePoints, selected]);
  const divergenceRsiPeriod = isDivergence ? 11 : 14;
  const indicatorEnabled = key => isDivergence && key === 'rsi' ? true : isDivergence && key === 'rvol' ? divergenceRvolOn : !!indicatorsOn[key];
  const paneCount = ['rsi','macd','atr','adx','rvol'].filter(indicatorEnabled).length + (compare !== 'none' ? 1 : 0);
  const toggleIndicator = key => { if (isDivergence && key === 'rvol') setDivergenceRvolOn(value => !value); else setIndicatorsOn({...indicatorsOn, [key]: !indicatorsOn[key]}); };

  useEffect(() => {
    if ((!isDivergence && scanner !== 'mtfScanner') || !selected?.timeframe) return;
    const preferred = { '1h': '1h', '4h': '4h', daily: '1D', weekly: '1W' }[String(selected.timeframe).toLowerCase()];
    if (preferred && tf !== preferred) setTf(preferred);
  }, [isDivergence, scanner, selected?.symbol, selected?.timeframe]);
  useEffect(() => { if (isDivergence) setInstrument('cash'); }, [isDivergence, selected?.symbol, selected?.timeframe]);

  // Manual lines belong to one stock + timeframe.
  useEffect(() => { setManualLines(lineKey ? readStore(lineKey, []) : []); setPending(null); }, [lineKey]);
  const saveLines = lines => { setManualLines(lines); if (lineKey) writeStore(lineKey, lines); };

  // Fetch candles; during market hours refresh in place so zoom/pan are kept.
  useEffect(() => {
    if (!symbol) { setData(null); return undefined; }
    let controller = new AbortController(); const olderController=new AbortController(); let first = true, historyPending=false, olderPending=false, lastLoad=0, retryAt=0, busy=false, olderBusy=false, current=null; const loadedCursors=new Set();let cashAsked=false,repairTimer;setCashRepair(null); setData(null); setHover(null); setChartError('');
    const path = `${instrument==='futures'&&contractView==='current'?'/charts':scanner === 'tightBaseBreakout' ? '/scanners/tight-base-breakout/charts' : scanner === 'leaderPullback21' ? '/scanners/leader-pullback-21/charts' : scanner === 'panchak' ? '/scanners/panchak/charts' : scanner === 'weeklyMomentum12m' ? '/scanners/weekly-momentum-12m/charts' : scanner === 'dailyTrendFutures' ? '/scanners/daily-trend-futures/charts' : scanner === 'srRejection' ? '/scanners/sr-rejection/charts' : '/charts'}/${encodeURIComponent(symbol)}?tf=${tf}&instrument=${instrument}${['tightBaseBreakout','leaderPullback21','srRejection','dailyTrendFutures','weeklyMomentum12m','panchak'].includes(scanner) ? '&setup_id='+encodeURIComponent(selectedRow?.setup_id||'') : ''}${isMtf ? '&overlays=mtf' : ''}${dailyCash?'&years='+cashYears:''}`;
    const monitorCash=(value,wasPending=false)=>{
      setCashRepair(value);clearTimeout(repairTimer);
      if(value?.pending)repairTimer=setTimeout(async()=>{if(olderController.signal.aborted)return;if(document.hidden){monitorCash(value,true);return;}try{const next=await apiFetch(`/screeners/terminal/history/${encodeURIComponent(symbol)}?source=${encodeURIComponent(scanner)}`,{signal:olderController.signal});if(!olderController.signal.aborted)monitorCash(next,true);}catch(e){if(e.name!=='AbortError')setCashRepair({state:'failed',message:'History progress unavailable. Saved candles remain visible.'});}},5000);
      else if(wasPending&&!olderController.signal.aborted)load();
    };
    const requestCash=async(retry=false)=>{
      if(!futureCash||!apiFetch||cashAsked&&!retry)return;cashAsked=true;
      setCashRepair({state:'queued',pending:true,message:`Checking saved ${cashYears}Y cash history…`});
      try{const value=await apiFetch(`/screeners/terminal/history/${encodeURIComponent(symbol)}`,{method:'POST',headers:{'Content-Type':'application/json'},body:JSON.stringify({source:scanner,years:cashYears,retry}),signal:olderController.signal,invalidateSnapshots:false});if(!olderController.signal.aborted)monitorCash(value);}
      catch(e){if(!olderController.signal.aborted&&e.name!=='AbortError')setCashRepair({state:'failed',message:'Missing cash history could not be requested. Saved candles remain visible.'});}
    };
    recoverCash.current=()=>requestCash(true);
    const load = () => { if(busy||olderBusy)return;busy=true;controller = new AbortController(); const request = controller; if (first) setLoading(true); setChartError('');
      fetchChartResponse({apiFetch, api, path, signal: request.signal})
        .then(payload => {
          if (request.signal.aborted) return;
          setDisplayContract({symbol,key:payload.instrument_key});
          historyPending=!!payload.history?.pending;retryAt=chartRetryAt(payload.history);lastLoad=Date.now();
          // A failed live refresh must not erase an already displayed chart.
          if (!payload.candles.length && !first) {reportError(`chart:${symbol}`,payload.reason||'Chart data unavailable');setChartError('Chart update unavailable.');setData(old=>old?.candles?.length?{...old,history:payload.history}:{...payload,refreshed:'live'});}
          else {
            const history=mergeChartHistory(current?.history,payload.history);
            current={...payload,candles:mergeChartPages(current?.candles,payload.candles),history,refreshed:first?'initial':'live'};
            setData(current); first = false;
          }
          setLoading(false);if(futureCash&&!cashAsked)void requestCash();
        })
        .catch(error => { if (!request.signal.aborted && error.name !== 'AbortError') { reportError(`chart:${symbol}`,error);setChartError('Chart unavailable.'); setLoading(false); } }).finally(()=>{busy=false;}); };
    reloadChart.current = load;
    olderChart.current=async()=>{
      const cursor=current?.history?.next_before;
      if(olderBusy||busy||Date.now()<retryAt||!current?.history?.has_older||!cursor||loadedCursors.has(cursor))return;
      olderBusy=true;
      try{
        const page=await fetchChartResponse({apiFetch,api,path:`${path}&before=${encodeURIComponent(cursor)}`,signal:olderController.signal});
        if(olderController.signal.aborted)return;
        retryAt=chartRetryAt(page.history);olderPending=!!page.history?.pending&&!chartCursorReady(cursor,page.history);
        if(!olderPending)loadedCursors.add(cursor);
        // Preserve the newest overlays/pivots while extending only the history.
        current={...current,candles:mergeChartPages(page.candles,current.candles),history:mergeChartHistory(current.history,page.history,true,cursor)};
        setData(current);
      }catch(error){if(error.name!=='AbortError'){reportError(`chart:${symbol}`,error);setChartError('Older candles unavailable.');}}
      finally{olderBusy=false;}
    };
    load();
    const timer = setInterval(() => {if(document.visibilityState!=='visible'||Date.now()<retryAt)return;if(olderPending)olderChart.current?.();else if(historyPending||(isLive()&&Date.now()-lastLoad>=(INTRADAY.has(tf)?30000:60000)))load();},2000);
    return () => { clearInterval(timer);clearTimeout(repairTimer);recoverCash.current=null; controller.abort(); olderController.abort(); reloadChart.current = null; olderChart.current=null; };
  }, [api, apiFetch, symbol, tf, instrument,contractView,isLive,isMtf,scanner,selectedRow?.trade_id,selectedRow?.setup_id,dailyCash,futureCash,cashYears]);

  useEffect(() => {
    if (!compare || compare === 'none' || !symbol) { setCompareData(null); return undefined; }
    const controller = new AbortController();
    (apiFetch ? apiFetch(`/charts/${encodeURIComponent(compare)}?tf=${tf}&instrument=cash`, {signal: controller.signal}) : fetch(`${api}/charts/${encodeURIComponent(compare)}?tf=${tf}&instrument=cash`, {signal: controller.signal}).then(r => r.json()))
      .then(setCompareData).catch(error => { if (error.name !== 'AbortError') setCompareData(null); });
    return () => controller.abort();
  }, [api, apiFetch, compare, symbol, tf]);

  // Create the chart once per mounted container.
  useEffect(() => {
    if (!box.current) return undefined;
    const chart = createChart(box.current, {autoSize: false, layout: {background: {color: '#0b121d'}, textColor: '#9aa8bd', fontSize: 11, panes: {enableResize:true, separatorColor:'#34465c', separatorHoverColor:'#55a99c'}},
      grid: {vertLines: {color: '#16202e'}, horzLines: {color: '#16202e'}}, rightPriceScale: {borderColor: '#273449'},
      timeScale: {borderColor: '#273449', rightOffset: 4, lockVisibleTimeRangeOnResize:true}, crosshair: {mode: 0}, handleScroll:{mouseWheel:true,pressedMouseMove:true,horzTouchDrag:true,vertTouchDrag:false}, handleScale:{mouseWheel:true,pinch:true,axisPressedMouseMove:true}});const stopAppearance=bindChartAppearance(chart);
    const candles = chart.addSeries(CandlestickSeries, {upColor: '#35b86a', downColor: '#ef5350', borderVisible: false, wickUpColor: '#35b86a', wickDownColor: '#ef5350'});
    const volume = chart.addSeries(HistogramSeries, {priceFormat: {type: 'volume'}, priceScaleId: 'volume', lastValueVisible: false, priceLineVisible: false});
    chart.priceScale('volume').applyOptions({scaleMargins: {top: .82, bottom: 0}});
    studyPanesRef.current = createIndicatorPanes(chart);
    chart.subscribeCrosshairMove(param => { const bar = param.seriesData?.get(candles); setHover(bar ? {...bar, volume: param.seriesData.get(volume)?.value} : null); studyPanesRef.current?.hover(param); });
    chartRef.current = chart; seriesRef.current = {candles, volume}; overlayRef.current = {lines: [], priceLines: [], markers: createSeriesMarkers(candles, [])};
    viewport.current=null;
    const stopInteraction=observeChartInteraction(box.current,()=>{if(viewport.current)viewport.current.following=false;});
    const loadOlder=range=>{if(range&&range.from<60&&viewport.current?.following===false)olderChart.current?.();};
    chart.timeScale().subscribeVisibleLogicalRangeChange(loadOlder);
    const stopResize=observeChartSize(box.current,chart);
    return () => { chart.timeScale().unsubscribeVisibleLogicalRangeChange(loadOlder); stopInteraction(); stopResize(); studyPanesRef.current?.clear(); studyPanesRef.current = null; stopAppearance();chart.remove(); chartRef.current = null; };
  }, [symbol]);

  // Candles and volume. A live refresh keeps the user's visible range.
  useEffect(() => {
    const chart = chartRef.current; const {candles, volume} = seriesRef.current; if (!chart || !candles) return;
    const rows = chartRows;
    const previous=viewport.current?{...viewport.current,range:chart.timeScale().getVisibleLogicalRange()}:null;
    updateChartSeries(candles, rows.map(c => ({time: toChartTime(c.time), open: c.open, high: c.high, low: c.low, close: c.close})));
    updateChartSeries(volume, rows.map(c => ({time: toChartTime(c.time), value: c.volume, color: c.close >= c.open ? 'rgba(53,184,106,.35)' : 'rgba(239,83,80,.35)'})));
    chart.applyOptions({timeScale: {timeVisible: INTRADAY.has(tf), secondsVisible: false}});
    const times=rows.map(row=>toChartTime(row.time));
    const key=`${symbol}:${tf}:${instrument}:${contractView}:${selected?.setup_id||selected?.trade_id||selected?.signalTime||''}:${replayOn}`;
    viewport.current=updateChartViewport(chart,previous,times,key,tf);
    let frame;
    if(times.length&&previous?.key!==key)frame=requestAnimationFrame(()=>{
      if(chartRef.current===chart&&viewport.current?.key===key&&viewport.current.following)chart.timeScale().setVisibleLogicalRange(latestChartRange(times,tf));
    });
    return()=>cancelAnimationFrame(frame);
  }, [chartRows, tf, instrument, replayOn, replayIndex, isDivergence, selected?.symbol, selected?.timeframe, selected?.signalTime, selected?.divergencePoints, selected?.divergenceChartCandles]);

  // Pivots, swings, entry marker and trendlines are redrawn whenever their inputs change.
  useEffect(() => {
    const rawChart = chartRef.current, rawCandles=seriesRef.current.candles, overlay=overlayRef.current; if(!rawChart||!rawCandles)return;
    const pool=overlay.pool||(overlay.pool=createSeriesReconciler(rawChart));
    const chart=pool.begin(`${symbol}:${tf}:${instrument}`),candles=pool.wrapSeries(rawCandles);
    overlay.priceLines=[];overlay.lines=[];
    const rows = chartRows; if (!rows.length) { updateChartMarkers(overlay.markers,[]); pool.end(); return; }
    for (const [type] of PIVOT_TYPES.filter(([type]) => type !== 'swings' && pivotsOn[type])) {
      Object.entries(data?.pivots?.[type] || {}).forEach(([label, price]) => overlay.priceLines.push(candles.createPriceLine({price, color: PIVOT_COLORS[type], lineWidth: 2,
        lineStyle: label === 'P' ? LineStyle.Solid : LineStyle.Dashed, axisLabelVisible: true, title: `${type === 'floor' ? '' : type[0].toUpperCase()}${label}`})));
    }
    const markers = pivotsOn.swings ? (data?.swings || []).map(s => ({time: toChartTime(s.time), position: s.kind === 'high' ? 'aboveBar' : 'belowBar',
      color: s.kind === 'high' ? '#ef5350' : '#35b86a', shape: s.kind === 'high' ? 'arrowDown' : 'arrowUp', size: .6})) : [];
    const entryDay = String(selected?.entryDate || '').slice(0, 10); const entryBar = ['tightBaseBreakout','leaderPullback21','stockOptionIntraBuy','srRejection','dailyTrendFutures','weeklyMomentum12m'].includes(scanner) && INTRADAY.has(tf) ? intradayEventBar(rows,selected?.entryDate,tf) : entryDay && rows.find(c => c.time.slice(0, 10) >= entryDay);
    if (pending) markers.push({time: pending.time, position: 'inBar', color: '#f0f6fc', shape: 'circle', text: 'Start'});
    if (scanner!=='panchak' && entryBar && !(['tightBaseBreakout','leaderPullback21','srRejection','dailyTrendFutures','weeklyMomentum12m'].includes(scanner) && instrument!=='futures')) markers.push({time: toChartTime(entryBar.time), position: ['tightBaseBreakout','leaderPullback21','srRejection','dailyTrendFutures','weeklyMomentum12m'].includes(scanner) && selected?.direction===-1?'aboveBar':'belowBar', color: '#61d69b', shape: ['tightBaseBreakout','leaderPullback21','srRejection','dailyTrendFutures','weeklyMomentum12m'].includes(scanner) && selected?.direction===-1?'arrowDown':'arrowUp', text: `Entry ${fmt(Number(selected.entryPrice))}`});
    const exitDay = String(selected?.exitDate || '').slice(0, 10); const exitBar = ['tightBaseBreakout','leaderPullback21','stockOptionIntraBuy','srRejection','dailyTrendFutures','weeklyMomentum12m'].includes(scanner) && INTRADAY.has(tf) ? intradayEventBar(rows,selected?.exitDate,tf) : exitDay && rows.find(c => c.time.slice(0, 10) >= exitDay);
    if (scanner!=='panchak' && exitBar && !(['tightBaseBreakout','leaderPullback21','srRejection','dailyTrendFutures','weeklyMomentum12m'].includes(scanner) && instrument!=='futures')) markers.push({time: toChartTime(exitBar.time), position: 'aboveBar', color: '#ef6d70', shape: 'arrowDown', text: `Exit ${fmt(Number(selected.exitPrice))}`});

    // Divergence overlays: connect the two price pivots and mark their RSI readings.
    if (isDivergence && divergencePoints.length >= 2) {
      const pivotKind = String(selected?.pivotKind || (String(selected?.side || '').toLowerCase() === 'short' ? 'high' : 'low')).toLowerCase();
      const pricePoints = remapDivergencePoints(rows, divergencePoints, pivotKind)
        .map(point => ({time: toChartTime(point.time), value: point.price}));
      const divColor = divergenceLineColor(selected?.side);
      if (pricePoints.length >= 2) {
        const line = chart.addSeries(LineSeries, {color: divColor, lineWidth: 3, lineStyle: ['forming','provisional'].includes(selected?.divergenceStage) ? LineStyle.Dashed : LineStyle.Solid, lastValueVisible: false, priceLineVisible: false, crosshairMarkerVisible: false, autoscaleInfoProvider: () => null});
        updateChartSeries(line, pricePoints.map(point => ({time: point.time, value: point.value}))); overlay.lines.push(line);
        pricePoints.forEach((point, index) => markers.push({time: point.time, position: selected?.side === 'short' ? 'aboveBar' : 'belowBar', color: divColor, shape: index === pricePoints.length - 1 ? (selected?.side === 'short' ? 'arrowDown' : 'arrowUp') : 'circle', text: `P${index+1} · ${fmt(point.value)}`}));
      }
    }

    // Resolve annotations through the same pure helper that the chart
    // regression tests exercise, so the table's mother range and markers stay aligned.
    const ibOverlay = isIB ? resolveInsideBarOverlay(rows, selected, tf) : null;
    const ibTrigger = Number(selected?.entryTrigger);
    const ibStop = Number(selected?.stopPrice);
    const ibTarget = Number(selected?.targetPrice);
    if (ibOverlay) {
      const {motherIndex, insideIndexes} = ibOverlay;
      if (insideIndexes.length && rows[motherIndex]) {
        const motherTime = toChartTime(ibOverlay.motherTime);
        // Highlight the original mother and each contained candle. The newest
        // nested bar carries the label, avoiding a crowd of overlapping tags.
        markers.push({time: motherTime, position: 'aboveBar', color: '#ffd166', shape: 'arrowDown', size: 2, text: 'MOTHER'});
        insideIndexes.forEach((index, offset) => markers.push({
          time: toChartTime(rows[index].time),
          position: 'belowBar',
          color: '#47e3bb',
          shape: offset === insideIndexes.length - 1 ? 'arrowUp' : 'circle',
          size: offset === insideIndexes.length - 1 ? 2 : 1,
          text: offset === insideIndexes.length - 1 ? `INSIDE ×${insideIndexes.length}` : '',
        }));
      }

      if (ibLinesOn) {
        const motherTime = toChartTime(ibOverlay.motherTime);
        const endTime = toChartTime(ibOverlay.endTime);
        const ibSegs = [
          {v: ibOverlay.high, color: '#f0c040', style: LineStyle.Dashed, w: 1.5},
          {v: ibOverlay.low, color: '#f0c040', style: LineStyle.Dashed, w: 1.5},
          ...(Number.isFinite(ibTrigger) ? [{v: ibTrigger, color: '#58a6ff', style: LineStyle.Solid, w: 1.5}] : []),
          ...(Number.isFinite(ibStop) ? [{v: ibStop, color: '#ef5350', style: LineStyle.Solid, w: 1.5}] : []),
          ...(Number.isFinite(ibTarget) ? [{v: ibTarget, color: '#35b86a', style: LineStyle.Solid, w: 1.5}] : []),
        ];
        ibSegs.forEach(({v, color, style, w}) => {
          const s = chart.addSeries(LineSeries, {color, lineWidth: w, lineStyle: style, lastValueVisible: true, priceLineVisible: false, crosshairMarkerVisible: false, autoscaleInfoProvider: () => null});
          updateChartSeries(s, [{time: motherTime, value: v}, {time: endTime, value: v}]);
          overlay.lines.push(s);
        });
      }
    }

    const panchak=scanner==='panchak'?panchakOverlay(rows,selected,tf):{levels:[],markers:[]};
    for(const m of panchak.markers)markers.push({...m,time:toChartTime(m.time)});
    const rejectionOverlay = ['tightBaseBreakout','leaderPullback21'].includes(scanner) ? leaderDailyOverlay(rows,selected,instrument) : scanner==='dailyTrendFutures' ? dailyTrendOverlay(rows,selected,instrument) : scanner==='srRejection' ? srRejectionOverlay(rows, selected, tf, instrument) : {markers:[],levels:[]};
    for(const m of rejectionOverlay.markers) markers.push({time:toChartTime(m.time),position:m.short?'aboveBar':'belowBar',shape:'circle',color:'#e3b341',text:m.text});
    updateChartMarkers(overlay.markers, markers.sort((a, b) => a.time - b.time));
    const addLine = (points, color, style = LineStyle.Solid, lineWidth = 2) => { const series = chart.addSeries(LineSeries, {color, lineWidth, lineStyle: style, lastValueVisible: false, priceLineVisible: false, crosshairMarkerVisible: false, autoscaleInfoProvider: () => null});
      updateChartSeries(series, points.sort((a, b) => a.time - b.time)); overlay.lines.push(series); };
    for(const level of panchak.levels){if(level.start!==level.end)addLine([{time:toChartTime(level.start),value:level.value},{time:toChartTime(level.end),value:level.value}],level.color,LineStyle.Dashed,1);overlay.priceLines.push(candles.createPriceLine({price:level.value,color:level.color,lineWidth:1,lineStyle:LineStyle.Dashed,axisLabelVisible:true,title:level.label}));}
    for (const level of rejectionOverlay.levels) addLine([{time:toChartTime(level.start),value:level.value},{time:toChartTime(level.end),value:level.value}],level.color,LineStyle.Dashed,1);
    if (scanner === 'stockOptionIntraBuy' && instrument === 'cash') {
      for (const [title,price,color] of [['Stock entry',selected?.entryPrice,'#58a6ff'],['Stock stop',selected?.stopPrice,'#ef5350'],['Stock target',selected?.targetPrice,'#35b86a']]) {
        if (Number.isFinite(price)) overlay.priceLines.push(candles.createPriceLine({price,color,lineWidth:1,lineStyle:LineStyle.Dashed,axisLabelVisible:true,title}));
      }
    }
    if (isMtf && !replayOn && data?.tf === tf && data?.instrument === instrument) {
      for (const channel of data?.mtf_channels?.channels || []) {
        if (!mtfChannelsOn[channel.kind]) continue;
        const color = channel.kind === 'linreg' ? '#58baff' : '#e3a2ff';
        for (const rail of ['upper','mid','lower']) {
          const points=channel.points.map(p=>({time:toChartTime(p.time),value:p[rail]})).filter(p=>Number.isFinite(p.time)&&Number.isFinite(p.value));
          if(points.length>1)addLine(points,color,rail==='mid'?LineStyle.Dashed:LineStyle.Solid,rail==='mid'?1:2);
        }
      }
    }
    if (trendMode === 'auto') (data?.auto_trendlines || []).forEach(line => addLine([{time: toChartTime(line.start.time), value: line.start.price}, {time: toChartTime(line.end.time), value: line.end.price}], line.kind === 'high' ? '#ef8a50' : '#35d0b0', line.primary ? LineStyle.Solid : LineStyle.Dashed, line.primary ? 2.4 : 1.4));
    if (trendMode === 'manual') {
      const lastTime = toChartTime(rows.at(-1).time);
      manualLines.forEach(line => { const [a, b] = [...line.points].sort((x, y) => x.time - y.time); const slope = b.time === a.time ? 0 : (b.value - a.value) / (b.time - a.time);
        // Extend each manual line to the latest bar so it acts as a ray.
        addLine(b.time < lastTime ? [a, b, {time: lastTime, value: b.value + slope * (lastTime - b.time)}] : [a, b], '#f0f6fc'); });
    }
    const addIndicatorLine = (key, color) => { const values = seriesFor(rows, key, divergenceRsiPeriod, leaderConfig); const points = values.map((value, index) => value == null ? null : {time: toChartTime(rows[index].time), value}).filter(Boolean); if (points.length > 1) addLine(points, color); };
    if(leaderChart){if(indicatorsOn.leaderFast)addIndicatorLine('leaderFast','#f0c040');if(indicatorsOn.leaderSlow)addIndicatorLine('leaderSlow','#c9a6ff');if(indicatorsOn.leaderEma)addIndicatorLine('leaderEma','#58a6fa');}
    if (indicatorsOn.ema50) addIndicatorLine('ema50', '#f0c040');
    if (indicatorsOn.ema100) addIndicatorLine('ema100', '#58a6fa');
    if (indicatorsOn.ema200) addIndicatorLine('ema200', '#c9a6ff');
    if (indicatorsOn.supertrend) addIndicatorLine('supertrend', '#35d0b0');
    if (indicatorsOn.vwap) addIndicatorLine('vwap', '#ef8a50');
    pool.end();
    refreshChartAppearance(rawChart);
  }, [data, pivotsOn, trendMode, manualLines, pending, selected, ibLinesOn, replayOn, replayIndex, indicatorsOn, divergencePoints, isDivergence, isIB, tf, instrument, isMtf, mtfChannelsOn]);

  // All studies share the price chart's native time scale and crosshair.
  // A live data update reuses pane objects, preserving dragged pane separators.
  useEffect(() => {
    studyPanesRef.current?.update({rows:chartRows, enabled:{rsi:indicatorEnabled('rsi'),macd:!!indicatorsOn.macd,atr:!!indicatorsOn.atr,adx:!!indicatorsOn.adx,rvol:indicatorEnabled('rvol')},rsiPeriod:divergenceRsiPeriod,isDivergence,divergencePoints,divergenceSide:selected?.side,divergenceStage:selected?.divergenceStage,compareRows:compareData?.candles || EMPTY_ROWS,compareLabel:compare==='none'?'':compare==='NIFTY'?'Nifty 50':'Bank Nifty'});
  }, [symbol,chartRows,indicatorsOn,divergenceRvolOn,divergenceRsiPeriod,isDivergence,divergencePoints,selected?.side,selected?.divergenceStage,compareData,compare]);

  // Manual mode: two clicks on the chart define a line.
  useEffect(() => {
    const chart = chartRef.current; const {candles} = seriesRef.current; if (!chart || trendMode !== 'manual') return undefined;
    const onClick = param => { if (!param.point || param.time == null) return; const value = candles.coordinateToPrice(param.point.y); if (value == null) return;
      const point = {time: param.time, value: Math.round(value * 100) / 100};
      if (!pending) setPending(point); else { if (point.time !== pending.time) saveLines([...manualLines, {id: Date.now(), points: [pending, point]}]); setPending(null); } };
    chart.subscribeClick(onClick); return () => chart.unsubscribeClick(onClick);
  }, [trendMode, pending, manualLines, symbol]);

  if (!selected) return <div className="chartEmpty">{scanner==='panchak'?'Select a NIFTY record to view its chart.':'Select a stock to view its chart.'}</div>;
  const rows = chartRows; const last = rows.at(-1); const shown = hover || last;
  const openChartTab = () => {
    const url = new URL(window.location.href);
    url.searchParams.set('chart', selected.symbol);
    url.searchParams.set('tf', tf);
    url.searchParams.set('instrument', instrument);
    if (['futuresIndexPnf','index003'].includes(scanner)) { url.searchParams.set('scanner', scanner); url.searchParams.set('chartMode', 'candles'); }
    if (['tightBaseBreakout','leaderPullback21','srRejection','dailyTrendFutures','weeklyMomentum12m','panchak'].includes(scanner)) { url.searchParams.set('scanner',scanner);url.searchParams.set('setup_id',selected.setup_id||''); }
    if (selected.entryDate) url.searchParams.set('entryDate', selected.entryDate);
    if (selected.entryPrice) url.searchParams.set('entryPrice', selected.entryPrice);
    window.open(url.toString(), '_blank', 'noopener,noreferrer');
  };
  const downloadCsv = () => { const header = ['time', 'open', 'high', 'low', 'close', 'volume']; const csv = [header.join(','), ...fullRows.map(row => header.map(key => row[key] ?? '').join(','))].join('\n'); const blob = new Blob([csv], {type: 'text/csv;charset=utf-8'}); const url = URL.createObjectURL(blob); const anchor = document.createElement('a'); anchor.href = url; anchor.download = `${selected.symbol}-${tf}-chart.csv`; anchor.click(); URL.revokeObjectURL(url); };
  const downloadPng = () => { const canvas = chartRef.current?.takeScreenshot?.(); if (!canvas) return; const anchor = document.createElement('a'); anchor.href = canvas.toDataURL('image/png'); anchor.download = `${selected.symbol}-${tf}-chart.png`; anchor.click(); };
  const entryPrice = Number(selected.entryPrice) > 0 ? Number(selected.entryPrice) : NaN; const stopPrice = Number(selected.stopPrice); const targetPrice = Number(selected.targetPrice); const lastPrice = Number(last?.close); const side = String(selected.side || '').toLowerCase(); const liveReturn = Number.isFinite(entryPrice) && Number.isFinite(lastPrice) ? ((lastPrice - entryPrice) / entryPrice * (side === 'short' ? -1 : 1)) * 100 : null;
  const entryIndex = fullRows.findIndex(row => String(row.time).slice(0, 10) >= String(selected.entryDate || '').slice(0, 10)); const tradeRows = entryIndex >= 0 ? fullRows.slice(entryIndex) : []; const mfe = Number.isFinite(entryPrice) && tradeRows.length ? Math.max(...tradeRows.map(row => side === 'short' ? (entryPrice - Number(row.low)) / entryPrice * 100 : (Number(row.high) - entryPrice) / entryPrice * 100)) : null; const mae = Number.isFinite(entryPrice) && tradeRows.length ? Math.min(...tradeRows.map(row => side === 'short' ? (entryPrice - Number(row.high)) / entryPrice * 100 : (Number(row.low) - entryPrice) / entryPrice * 100)) : null;
  const market = marketStatus?.market || {}; const breadth = market.ema50_breadth; const totalMarket = market.nifty_total_market; const sectorGate = market.sector_gate; const pnfGates = market.pnf_gates || {};
  return <div className={`chartPanel stockChart ${fullscreen ? 'chartFullscreen' : ''}`}>
    <div className="chartTitle"><div><p className="eyebrow">Chart · {instrument === 'futures' ? (contractLabel(data) || 'Futures') : 'Cash'} · {tf}{isDivergence ? ' · RSI-11 divergence' : ''}{isLive() ? ' · live' : ''}</p><h3>{selected.symbol}</h3></div>
      <div className="quote"><button className="miniAction" onClick={openChartTab} title="Open this chart in a new browser tab">Open tab ↗</button><button className="miniAction" onClick={() => setFullscreen(v => !v)}>{fullscreen ? 'Exit full screen' : 'Full screen'}</button><button className="miniAction" onClick={downloadCsv}>CSV ↓</button><button className="miniAction" onClick={downloadPng}>PNG ↓</button></div></div>
    {isDivergence && <div className="divergenceChartContext"><span className={`divergenceState divergenceState--${selected.divergenceStage || 'forming'}`}>{divergenceStateLabel(selected.divergenceStage)}</span><span>Strength {selected.divergenceStrength ?? '—'}/100 · magnitude score</span><span>{instrument !== 'cash' || tf !== expectedDivergenceTf ? `Overlay belongs to the cash ${expectedDivergenceTf} signal.` : rawDivergencePoints.length >= 2 && divergencePoints.length < 2 ? (replayOn ? 'Replay has not reached both divergence anchors yet.' : 'Waiting for chart candles covering both signal anchors. Refreshing the chart does not require swing confirmation.') : selected.stateReason}</span></div>}
    <div className="chartToolbar">
      <div className="chartPrimaryControls">
        <div className="stateTabs chartModeRow" role="group" aria-label="Instrument"><span className="toolLabel">Instrument</span>{[['cash', 'Cash'], ['futures', 'Futures']].map(([id, label]) => <button className={instrument === id ? 'selected' : ''} onClick={() => selectInstrument(id)} key={id}>{label}</button>)}</div>
        {instrument==='futures'&&(selectedRow?.setup_id||selectedRow?.trade_id)&&<label>Contract view<select aria-label="Futures contract view" value={contractView} onChange={event=>setContractView(event.target.value)}><option value="current">Current futures</option><option value="recorded">Recorded trade contract</option></select></label>}<div className="stateTabs chartModeRow" role="group" aria-label="Timeframe"><span className="toolLabel">Timeframe</span>{layoutView==='classic'?TIMEFRAMES.map(item => <button className={tf === item ? 'selected' : ''} onClick={() => setTf(item)} key={item}>{item}</button>):<select className="chartTfSelect" aria-label="Chart timeframe" value={tf} onChange={event=>setTf(event.target.value)}>{TIMEFRAMES.map(item=><option key={item} value={item}>{item}</option>)}</select>}</div>
        {dailyCash&&<div className="stateTabs chartModeRow" role="group" aria-label="Cash history range">{[1,3,5,10].map(value=><button key={value} className={cashYears===value?'selected':''} aria-pressed={cashYears===value} onClick={()=>setCashYears(value)}>{value}Y</button>)}</div>}
        <div className="chartCompareControl" role="group" aria-label="Compare"><span className="toolLabel">Compare</span><select value={compare} onChange={event => setCompare(event.target.value)}><option value="none">None</option><option value="NIFTY">Nifty 50</option><option value="BANKNIFTY">Bank Nifty</option></select></div>
        {isMtf && <div className="chartMtfControl" role="group" aria-label="MTF channels"><span className="toolLabel">MTF channels</span>{[['linreg','LinReg','#58baff']].map(([key,label,color])=><label key={key} className={`toolCheck ${mtfChannelsOn[key]?'on':''}`}><input type="checkbox" checked={mtfChannelsOn[key]} onChange={()=>setMtfChannelsOn(v=>({...v,[key]:!v[key]}))}/><i style={{background:color}}/>{label}</label>)}<span className="muted">Upper / lower rails + dashed midpoint{replayOn?' · Hidden in replay to avoid future-anchor leakage':''}</span></div>}
      </div>
      <div className="toolRow chartControlRow" hidden={layoutView!=='classic'&&!toolsExpanded}><span className="toolLabel">Pivots</span>{PIVOT_TYPES.map(([type, label]) => <label className={`toolCheck ${pivotsOn[type] ? 'on' : ''}`} key={type}><input type="checkbox" checked={!!pivotsOn[type]} onChange={() => setPivotsOn({...pivotsOn, [type]: !pivotsOn[type]})}/>{type !== 'swings' && <i style={{background: PIVOT_COLORS[type]}}/>}{label}</label>)}{selected?.motherHigh != null && <label className={`toolCheck ${ibLinesOn ? 'on' : ''}`}><input type="checkbox" checked={ibLinesOn} onChange={() => setIbLinesOn(v => !v)}/>IB Levels</label>}<span className="toolLabel secondaryToolLabel">Trendlines</span><div className="stateTabs" role="group" aria-label="Trendlines">{TRENDLINE_MODES.map(([mode, label]) => <button className={trendMode === mode ? 'selected' : ''} onClick={() => { setTrendMode(mode); setPending(null); }} key={mode}>{label}</button>)}</div>{trendMode === 'manual' && <button onClick={() => { saveLines([]); setPending(null); }} disabled={!manualLines.length && !pending}>Clear lines</button>}<label className={`toolCheck ${replayOn ? 'on' : ''}`}><input type="checkbox" checked={replayOn} onChange={event => { setReplayOn(event.target.checked); setReplayIndex(event.target.checked ? Math.max(fullRows.length - 40, 0) : null); }}/>Replay</label>{replayOn && <input className="replaySlider" type="range" min="1" max={Math.max(fullRows.length, 1)} value={Math.min(replayIndex || 1, Math.max(fullRows.length, 1))} onChange={event => setReplayIndex(Number(event.target.value))}/>}<span className="muted">{replayOn ? `${rows.length}/${fullRows.length} candles` : 'Live history'}</span></div>
      <div className="toolRow indicatorControlRow">{layoutView!=='classic'&&<button type="button" aria-expanded={toolsExpanded} onClick={()=>setToolsExpanded(value=>!value)}>{toolsExpanded?'Hide tools':`Chart tools${replayOn?' · Replay':trendMode==='manual'?' · Manual':''}`}</button>}<button type="button" onClick={()=>{if(!chartRef.current||!chartRows.length)return;viewport.current={...viewport.current,following:true};chartRef.current.timeScale().setVisibleLogicalRange(latestChartRange(chartRows.map(row=>toChartTime(row.time)),tf));}}>Latest candles</button>{(selected.signalTime||selected.entryDate)&&<button type="button" onClick={()=>{const index=nearestCandleIndex(chartRows,selected.signalTime||selected.entryDate);if(index<0||!chartRef.current)return;viewport.current={...viewport.current,following:false};chartRef.current.timeScale().setVisibleLogicalRange({from:Math.max(0,index-45),to:index+20});}}>Focus {isDivergence?'signal':'trade'}</button>}<ChartIndicatorSelect studyTarget={{chartRef,rows:chartRows,identity:`${symbol}:${tf}:${instrument}`,profile:'stock'}} options={indicatorOptions.map(([key,label])=>({key,label,checked:indicatorEnabled(key),disabled:isDivergence&&key==='rsi',onChange:()=>toggleIndicator(key)}))}/></div>
      {trendMode === 'manual' && <div className="toolHint">{pending ? 'Click a second point to finish the line.' : 'Click two points on the chart to draw a trendline.'}{manualLines.map((line, i) => <button className="lineChip" onClick={() => saveLines(manualLines.filter(item => item.id !== line.id))} title="Delete this line" key={line.id}>Line {i + 1} ×</button>)}</div>}
    </div>
    {futureCash&&cashRepair?.message&&<p className="priceNote" role="status">{cashRepair.message}{!cashRepair.pending&&['failed','partial','no_history','waiting_login'].includes(cashRepair.state)&&<button onClick={()=>recoverCash.current?.()}>Retry cash history</button>}</p>}
    {(chartError || data?.warning) && <p className="priceNote warn" role="status">{rows.length?'Saved candles · update unavailable.':'Chart unavailable.'} <button className="miniAction" onClick={() => reloadChart.current?.()}>Retry chart</button></p>}
    {selectedRow?.stop_rule===CASH_CANDLE_STOP&&leaderDailyStop(selectedRow).value!=null&&<div className="chartLegend"><span className="negative" title={leaderDailyStop(selectedRow).note}>{leaderDailyStop(selectedRow).active?'Trailing closing SL (cash)':'Closing SL (cash)'} <b>{fmt(leaderDailyStop(selectedRow).value)}</b> · {leaderDailyStop(selectedRow).active?'level as of':'candle'} {leaderDailyStop(selectedRow).date||'unavailable'}{leaderDailyStop(selectedRow).trailing&&!leaderDailyStop(selectedRow).active?(selectedRow.trailing_unavailable_reason?' · ATR trail unavailable':selectedRow.trailing_data_pending?' · ATR data pending':' · ATR trail waiting for +2R'):''}</span></div>}
    <div className="chartCanvas integratedChart" style={{height:fullscreen ? "calc(100vh - 250px)" : `${(isDivergence ? 540 : 360) + paneCount * (isDivergence ? 240 : 150)}px`}} ref={box}>
      {loading && <div className="chartOverlay">Loading {tf}…</div>}
      {!loading && data && !rows.length && <div className="chartOverlay">{data.reason || `No ${tf} data available for ${selected.symbol}.`}</div>}
      {shown && <div className="ohlcLegend">
        {shown.time && <span className="ohlcDate">{stamp(shown.time)}</span>}
        <span>O <b>{fmt(shown.open)}</b></span>
        <span>H <b style={{color:'#35b86a'}}>{fmt(shown.high)}</b></span>
        <span>L <b style={{color:'#ef5350'}}>{fmt(shown.low)}</b></span>
        <span>C <b>{fmt(shown.close)}</b></span>
        {shown.volume != null && <span>V <b>{fmt(shown.volume)}</b></span>}
        {selected.motherHigh != null && <><span className="ohlcSep"/>
          <span style={{color:'#f0c040'}}>M-H <b>{fmt(Number(selected.motherHigh))}</b></span>
          <span style={{color:'#f0c040'}}>M-L <b>{fmt(Number(selected.motherLow))}</b></span>
          {selected.entryTrigger != null && <span style={{color:'#58a6ff'}}>Trigger <b>{fmt(Number(selected.entryTrigger))}</b></span>}
          {selected.stopPrice   != null && <span style={{color:'#ef5350'}}>SL <b>{fmt(Number(selected.stopPrice))}</b></span>}
          {selected.targetPrice != null && <span style={{color:'#35b86a'}}>TGT <b>{fmt(Number(selected.targetPrice))}</b></span>}
        </>}
      </div>}
    </div>
    <p className="chartNavigationHint">{data?.history?.pending?'Loading older candles from PostgreSQL · ':''}Drag to pan · Wheel or pinch to zoom · Drag pane separators to resize indicators</p>

    {isMtf && <div className="chartLegend"><span>{data?.mtf_channels?.message || ''} {data?.mtf_channels?.note || 'MTF channel overlays require 1h or 4h candles.'}</span></div>}
    {data?.pivots?.basis && Object.values(pivotsOn).some(Boolean) && <div className="chartLegend"><span>Pivots from previous {data.pivots.basis.period}: H {fmt(data.pivots.basis.high)} · L {fmt(data.pivots.basis.low)} · C {fmt(data.pivots.basis.close)}</span></div>}
  </div>;
}

function IndexScannerChart(props) {
  const [view, setView] = useState(() => queryValue('chartMode') === 'pnf' ? 'pnf' : 'candles');
  return <div className="indexScannerChart"><div className="stateTabs" role="group" aria-label="Index chart type"><button className={view==='pnf'?'selected':''} onClick={()=>setView('pnf')}>PnF</button><button className={view==='candles'?'selected':''} onClick={()=>setView('candles')}>Candles</button></div>{view==='pnf'?<IndexPnfChart {...props}/>:<CandlestickChart {...props}/>}</div>;
}

export default function StockChart(props) {
  return <OperationsBoundary key={`${props.scanner}:${props.selected?.symbol}`} source={`chart:${props.scanner}`} label="Chart">{['futuresIndexPnf','index003'].includes(props.scanner) ? <IndexScannerChart key={props.scanner} {...props}/> : <CandlestickChart {...props}/>}</OperationsBoundary>;
}
