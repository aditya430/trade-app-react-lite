import OptionWeeklyRanking from './OptionWeeklyRanking.jsx';
import {optionWeeklyHeader,WEEKLY_RANKING_KEYS} from './optionWeeklyRanking.js';
import {profitTotal} from './strategyProfit.js';
import SymbolContract,{symbolContractText} from './SymbolContract.jsx';
import SmartTable from './SmartTable.jsx';
import {TradeDesk,useAutoDeskSelection,TradingPanel} from './WorkspaceViews.jsx';
import StockChart from './StockChart';
import {homeTradeSelection} from './homeTradeSelection.js';
import {rowIdentity} from './workspaceViews.js';
import {useStrategySnapshot} from './useStrategySnapshot';
import {useDisplayNames} from './displayNames';
import React, {useEffect, useState} from 'react';
import OptionBuyingBookTabs from './OptionBuyingBookTabs.jsx';
import {DEFAULT_BUYING_VARIANT,optionBuyingVariant} from './optionBuyingVariants.js';

const paths = {weeklyOptionBuying: 'weekly-leadership-option-buying', weeklyOptionSelling: 'weekly-leadership-option-selling'};
const tabs = [['watchlist', 'Watchlist'], ['holdings', 'Open positions'], ['closed_trades', 'Closed positions']];
const number = value => value == null || value === '' || !Number.isFinite(Number(value)) ? null : Number(value);
const fmt = value => number(value) == null ? '—' : number(value).toLocaleString('en-IN', {maximumFractionDigits: 2});
const color = value => Number(value) > 0 ? 'pos' : Number(value) < 0 ? 'neg' : '';
const date = value => value ? new Date(value).toLocaleString('en-IN', {timeZone: 'Asia/Kolkata', dateStyle: 'medium', timeStyle: 'short'}) : '—';

function displayRow(row) {
  const legs = row.legs || row.proposed_legs || [];
  const result = {...row, lots: row.lots || 1, lot_size: legs[0]?.quantity ?? row.lot_size,
    pnl_inr: row.net_pnl, premium_return_pct: row.change_pct, eligibility_reason: row.reason,
    quote_status: row.execution_warning || (row.price_stale ? 'Stale quote; valuation unavailable' : 'Tracked')};
  for (const leg of legs) {
    const prefix = leg.side === 'BUY' ? 'buy' : 'sell';
    result[`${prefix}_contract`] = leg.contract || `${leg.strike} ${leg.option_type}`;
    for (const [key, source] of [['entry', 'entry_price'], ['ltp', 'ltp'], ['exit', 'exit_price'], ['return_pct', 'change_pct'], ['pnl_inr', 'pnl_inr']]) result[`${prefix}_${key}`] = leg[source];
  }
  return result;
}

function saveCsv(filename, csv) {
  const url = URL.createObjectURL(new Blob(['\ufeff', csv], {type: 'text/csv;charset=utf-8'}));
  const link = document.createElement('a');
  link.href = url; link.download = filename; link.click();
  setTimeout(() => URL.revokeObjectURL(url), 1000);
}

export default function WeeklyLeadershipOptions({scanner, apiFetch, isLive, snapshot, loadSnapshot, isAdmin=false}) {
  const naming = useDisplayNames();
  const [tab, setTab] = useState('holdings'), [query, setQuery] = useState(''), [selection,setSelection]=useState(null),[exiting,setExiting]=useState(null),[variant,setVariant]=useState(DEFAULT_BUYING_VARIANT);
  const path = `/scanners/${paths[scanner]}`;
  const {data:allData,error,setError,refresh}=useStrategySnapshot({path,apiFetch,isLive,snapshot,loadSnapshot});
  const data=scanner==='weeklyOptionBuying'?optionBuyingVariant(allData,variant):allData;
  useEffect(()=>{setTab('holdings');setQuery('');setVariant(DEFAULT_BUYING_VARIANT);},[scanner]);
  useEffect(()=>{setSelection(null);},[variant]);
  const records = (data?.[tab] || []).map(displayRow);
  const rows = records.filter(row => String(row.symbol || '').toLowerCase().includes(query.toLowerCase()));
  const chosen=rows.find(row=>rowIdentity(row)===rowIdentity(selection))||null;
  const buying = scanner === 'weeklyOptionBuying', closed = tab === 'closed_trades', watchlist = tab === 'watchlist';
  const legacy=buying&&records.some(r=>(r.legs||r.proposed_legs||[]).some(l=>l.side==='SELL'));
  const sellColumns=[...(legacy?[['sell_contract','Sell contract']]:[]),['sell_entry','Sell entry'],...(closed?[['sell_exit','Sell exit']]:[['sell_ltp','Sell LTP']])];
  const baseColumns=watchlist?[['symbol','Symbol / contract'],['expiry','Expiry'],['eligibility_reason','Eligibility reason']]:[
    ['symbol','Symbol / contract'],['expiry','Expiry'],['entry_at','Entry date'],...(closed?[['exit_at','Exit date']]:[]),['lots','Lots'],['lot_size','Quantity'],
    ...(buying?[['buy_entry','Entry premium'],...(closed?[['buy_exit','Exit premium']]:[['buy_ltp','Option LTP'],...(variant==='unhedged'?[['premium_stop','Premium stop'],['premium_target','Premium target']]:[['cash_stop','Stock stop'],['cash_target','Stock target']])]),...(legacy?sellColumns:[])]:sellColumns),
    ...(closed?[['exit_reason','Exit reason']]:buying&&isAdmin?[['manual_exit','Action']]:[]),['premium_return_pct',closed?'Return %':'Unrealized return %'],['pnl_inr','P&L ₹']];
  const columns=buying?[baseColumns[0],...WEEKLY_RANKING_KEYS.map(key=>[key,optionWeeklyHeader(key,watchlist)]),...baseColumns.slice(1)]:baseColumns;
  const manualExit=async row=>{
    if(!isAdmin)return;
    if(!window.confirm(`Close ${row.symbol} at a fresh executable option price? If unavailable, the exit stays pending.`))return;
    setExiting(row.trade_id);
    try{const result=await apiFetch(path+'/manual-exit',{method:'POST',headers:{'Content-Type':'application/json'},body:JSON.stringify({trade_id:row.trade_id})});if(result.status==='pending')window.alert(result.message);await refresh();}catch(e){setError(e.message);}finally{setExiting(null);}
  };
  const summary=profitTotal(rows,['pnl_inr']);
  const total=summary.pnl;
  const download = async () => {
    try {
      const response = await apiFetch(path + '/export');
      if (!response || response.detail) throw Error(response?.detail || 'Ledger unavailable');
      saveCsv(`${paths[scanner]}-historical-data.csv`, response.csv);
    } catch (e) { setError(e.message); }
  };
  const downloadVisible = () => {
    const escape = value => `"${String(value ?? '').replaceAll('"', '""')}"`;
    saveCsv(`${paths[scanner]}-${tab}.csv`, [columns.map(([, label]) => escape(label)).join(','), ...rows.map(row => columns.map(([key]) => escape(key==='symbol'?[row.symbol,row[buying?'buy_contract':'sell_contract']].filter(Boolean).join(' · '):row[key])).join(','))].join('\r\n'));
  };
  const value = (row, key) => {
    if(WEEKLY_RANKING_KEYS.includes(key))return <OptionWeeklyRanking row={row} field={key} watchlist={watchlist}/>;
    if(key==='symbol')return <SymbolContract row={row} contractKey={buying?'buy_contract':'sell_contract'}/>;
    if(key==='manual_exit')return <button disabled={exiting===row.trade_id||!!row.manual_exit_requested_at} onClick={e=>{e.stopPropagation();manualExit(row);}}>{row.manual_exit_requested_at?'Exit pending':exiting===row.trade_id?'Closing…':'Exit manually'}</button>;
    if (key.endsWith('_at')) return date(row[key]);
    if (key.endsWith('_pct')) return number(row[key]) == null ? '—' : `${fmt(row[key])}%`;
    return typeof row[key] === 'number' ? fmt(row[key]) : row[key] || '—';
  };
  useAutoDeskSelection(rows,chosen,setSelection);
 return <TradingPanel activity={{snapshot:data,view:tab,onView:setTab,openView:'holdings',scope:`${scanner}:${variant}`}} className="current panel weeklyOptions">
    <div className="panelHead"/>
    <div className="scannerMetaLine">
      <span className={error || data?.health?.error || !data ? 'stale' : 'healthy'}>Strategy {error || data?.health?.error ? 'unavailable' : data ? 'ready' : 'loading'}</span>
      <span>Last checked {date(data?.health?.checked_at)}</span><span>{naming.scanner('fnoLeadership')} futures · One lot per leg</span>
      <button onClick={download}>Download trade ledger</button><button onClick={downloadVisible} disabled={!data}>Download visible list</button>
    </div>
    {(error || data?.health?.error) && <p className="researchError" role="alert">{error || data.health.error}</p>}
    {buying&&<OptionBuyingBookTabs data={allData} value={variant} onChange={setVariant}/>}
    <div className="stateTabs" role="group" aria-label="Weekly option positions">
      {tabs.map(([key, label]) => <button key={key} className={tab === key ? 'selected' : ''} onClick={() => setTab(key)}>{label} <b>{data?.[key]?.length || 0}</b></button>)}
      {!watchlist && rows.length > 0 && <span className={`pnlChip ${color(total)}`}>Total P&amp;L ₹{fmt(total)}{summary.priced<summary.total?` · ${summary.priced}/${summary.total} priced`:''}{summary.stale?' · last observed':''}</span>}
    </div>
    <div className="watchlistFilters" role="search" aria-label="Weekly option table filters">
      <label>Filter <input type="search" placeholder="Symbol" value={query} onChange={event => setQuery(event.target.value)}/></label>
      <button type="button" onClick={() => setQuery('')}>Clear</button><span>{rows.length} of {records.length} shown</span>
    </div>
    <TradeDesk rows={rows} row={chosen} chart={<StockChart api="/api" apiFetch={apiFetch} selected={homeTradeSelection(chosen?{...chosen,_scannerId:scanner}:null)} isLive={isLive} scanner={scanner}/>}>
      {rows.length ? <div className="tableWrap"><SmartTable tableId="WeeklyLeadershipOptions:1"><thead><tr>{columns.map(([key, label]) => <th key={key}>{label}</th>)}</tr></thead><tbody>{rows.map((row, index) => <tr key={row.trade_id || row.lineage_id || `${row.symbol}-${index}`} className={chosen===row?'selectedRow':''} tabIndex={0} onClick={()=>setSelection(row)} onKeyDown={event=>{if(event.key==='Enter')setSelection(row);}}>
        {columns.map(([key]) => <td key={key} data-sort-value={key==='symbol'?symbolContractText(row,buying?'buy_contract':'sell_contract'):undefined} className={key.endsWith('_pct') || key.endsWith('_inr') ? color(row[key]) : ''}>{value(row, key)}</td>)}
      </tr>)}</tbody></SmartTable></div> : <div className="emptyState">{!data ? 'Loading…' : query ? 'No symbols match this filter.' : data?.message||naming.text('No records. A fresh, open Weekly Leadership futures position and valid option quotes are required.')}</div>}
    </TradeDesk>


  </TradingPanel>;
}
