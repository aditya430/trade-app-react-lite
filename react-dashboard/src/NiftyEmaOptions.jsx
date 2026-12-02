import SmartTable from './SmartTable.jsx';
import {TradeDesk,useAutoDeskSelection,TradingPanel} from './WorkspaceViews.jsx';
import {useStrategySnapshot} from './useStrategySnapshot';
import {useDisplayNames} from './displayNames';
import React, {useState} from 'react';
import NiftyEmaChart from './NiftyEmaChart.jsx';
import ExitReviewForm from './ExitReviewForm.jsx';

const number = value => value == null || value === '' || !Number.isFinite(Number(value)) ? null : Number(value);
const money = value => number(value) == null ? '—' : number(value).toLocaleString('en-IN', {maximumFractionDigits: 2});
const when = value => value ? new Date(value).toLocaleString('en-IN', {timeZone: 'Asia/Kolkata', dateStyle: 'medium', timeStyle: 'short'}) : '—';
const tone = value => Number(value) > 0 ? 'positive pos' : Number(value) < 0 ? 'negative neg' : '';
const mark = row => row.status === 'closed' ? number(row.exit_price) : number(row.ltp);
const netPnl = row => number(row.net_pnl ?? row.unrealized_pnl);
const total = (rows, field) => rows.reduce((sum, row) => sum + (field(row) ?? 0), 0);
const percent = value => number(value) == null ? '—' : `${value >= 0 ? '+' : ''}${Number(value).toFixed(2)}%`;
function downloadLedger(data, visibleRows = null, filename = 'nifty-9-21-ema-paper-ledger.csv') {
  const rows = visibleRows || [...(data?.open_positions || []), ...(data?.closed_trades || [])];
  const fields = ['id', 'status', 'side', 'setup', 'instrument_key', 'strike', 'expiry', 'signal_bar_time', 'entry_time', 'entry_price', 'ltp', 'quantity', 'lots', 'index_entry', 'index_stop', 'gross_pnl', 'net_pnl', 'exit_time', 'exit_price', 'exit_reason', 'quote_stale', 'price_observed_at', 'pending_exit_reason', 'cost_per_lot_roundtrip', 'cost', 'version', 'rule_version', 'signal_at_entry', 'parameters', 'exit_signal'];
  const cell = value => `"${(value && typeof value === 'object' ? JSON.stringify(value) : String(value ?? '')).replaceAll('"', '""')}"`;
  const csv = [fields.map(cell).join(','), ...rows.map(row => fields.map(key => cell(key === 'net_pnl' ? netPnl(row) : row[key])).join(','))].join('\r\n');
  const url = URL.createObjectURL(new Blob(['\ufeff', csv], {type: 'text/csv;charset=utf-8'}));
  const link = document.createElement('a');
  link.href = url;
  link.download = filename;
  link.click();
  setTimeout(() => URL.revokeObjectURL(url), 1000);
}

export default function NiftyEmaOptions({apiFetch, isLive, snapshot, loadSnapshot, initialTradeId=null, chartOnly=false,isAdmin=false}) {
  const naming = useDisplayNames();
  const [tab, setTab] = useState('open_positions');
  const [query, setQuery] = useState('');
  const [side, setSide] = useState('all');
  const [selectedId, setSelectedId] = useState(initialTradeId);
  const [editing,setEditing]=useState(null),[reviews,setReviews]=useState({});
  const {data:source,error,setError,refresh:load}=useStrategySnapshot({path:'/scanners/nifty-ema-otm',apiFetch,isLive,snapshot,loadSnapshot});
  const data=source?{...source,closed_trades:(source.closed_trades||[]).map(row=>reviews[row.id]||row)}:source;
  const signal = data?.signal || {};
  const records = data?.[tab] || [];
  const rows = records.filter(row => (side === 'all' || row.side === side) && `${row.symbol || 'NIFTY'} ${row.side || ''} ${row.setup || ''}`.replaceAll('_', ' ').toLowerCase().includes(query.trim().toLowerCase()));
  const learning = data?.learning || {};
  const learningMessage = learning.state === 'advisory' ? `${(learning.probability * 100).toFixed(1)}% estimated net-profit rate from ${learning.samples} comparable completed trades; advisory only.` : learning.state === 'unvalidated' ? `Validation has not passed. No probability is shown (${learning.total_samples || 0} completed trades).` : `Collecting labelled exits; no probability yet (${learning.total_samples || 0} completed trades).`;
  const hasPnl = rows.some(row => netPnl(row) != null);
  const selectedTrade = [...(data?.open_positions || []), ...(data?.closed_trades || [])].find(row => String(row.id) === String(selectedId)) || null;
  const selectedRecord=rows.find(row=>String(row.id??row.signal_key??row.symbol)===String(selectedId))||selectedTrade;
  useAutoDeskSelection(rows,selectedRecord,row=>setSelectedId(row.id??row.signal_key??row.symbol));
 if (chartOnly) return <NiftyEmaChart apiFetch={apiFetch} snapshot={data} isLive={isLive} selectedTrade={selectedTrade} onSelectTrade={setSelectedId} chartOnly/>;
  return <TradingPanel activity={{snapshot:data,view:tab,onView:setTab,scope:'niftyEmaOtm'}} className="current panel niftyEmaOptions">
    <div className="panelHead"/>
    <div className="scannerMetaLine">
      <span className={error || data?.last_error || !data ? 'stale' : 'healthy'}>Strategy {error || data?.last_error ? 'unavailable' : data ? 'ready' : 'loading'}</span>
      <span>Last checked {when(data?.updated_at)}</span>
      <span>Paper only · NIFTY 5-minute · One lot</span>
      <span className="mlBadge" title={learningMessage}>ML {learning.state === 'advisory' ? `${(learning.probability * 100).toFixed(1)}% advisory` : learning.state === 'unvalidated' ? 'validation pending' : 'collecting outcomes'}</span>
      <button onClick={() => downloadLedger(data)} disabled={!data}>Download trade ledger</button>
      <button onClick={() => downloadLedger(data, rows, `nifty-9-21-ema-${tab}.csv`)} disabled={!data}>Download visible list</button>
      <button onClick={load}>Refresh</button>
    </div>
    {(error || data?.last_error) && <p className="researchError" role="alert">{error || data.last_error}</p>}
    {signal.ema9!=null&&signal.ema21!=null&&<p className="muted">Signal EMA 9: {money(signal.ema9)} · EMA 21: {money(signal.ema21)} · Close: {money(signal.index_close)} · {signal.alignment || 'Alignment unavailable'} · Completed 5m candle {when(signal.bar_time)}</p>}
    <p className="muted priceNote" role="status">Signal: {signal.status?.replaceAll('_', ' ') || 'Waiting for market data'}{signal.side ? ` · ${signal.side}` : ''}{signal.setup ? ` · ${signal.setup.replaceAll('_', ' ')}` : ''}{signal.reasons?.length ? ` · ${signal.reasons.join(' · ')}` : ''}</p>
    <div className="stateTabs" role="group" aria-label={`${naming.scanner('niftyEmaOtm')} positions`}>
      {[['open_positions', 'Open positions'], ['closed_trades', 'Closed positions']].map(([id, label]) => <button key={id} className={tab === id ? 'selected' : ''} onClick={() => {setTab(id);setSelectedId(null);}}>{label} <b>{data?.[id]?.length || 0}</b></button>)}
      {hasPnl && <span className={`pnlChip ${tone(total(rows, netPnl))}`}>Total P&amp;L ₹{money(total(rows, netPnl))}</span>}
    </div>
    <div className="watchlistFilters" role="search" aria-label="NIFTY EMA option filters">
      <label>Filter <input type="search" value={query} placeholder="Symbol or setup" onChange={event => setQuery(event.target.value)}/></label>
      <label>Option <select value={side} onChange={event => setSide(event.target.value)}><option value="all">All</option><option value="CE">CE</option><option value="PE">PE</option></select></label>
      <button type="button" onClick={() => { setQuery(''); setSide('all'); }}>Clear</button><span>{rows.length} of {records.length} shown</span>
    </div>
    <p className="muted">Net P&amp;L includes round-trip costs{rows.some(row => row.quote_stale) ? ' · Stale quotes use the last observed bid' : ''}</p>
    {editing&&<ExitReviewForm row={editing} apiFetch={apiFetch} onClose={()=>setEditing(null)} onSaved={row=>{setReviews(previous=>({...previous,[row.id]:row}));load();}}/>}
    <TradeDesk rows={rows} row={selectedRecord} chart={<NiftyEmaChart apiFetch={apiFetch} snapshot={data} isLive={isLive} selectedTrade={selectedTrade} onSelectTrade={setSelectedId}/>}>
      {rows.length ? <div className="tableWrap"><SmartTable tableId="NiftyEmaOptions:1"><thead><tr>{['Symbol', 'Option', 'Setup', 'Entry date', 'Strike', 'Expiry', 'Entry premium', tab === 'closed_trades' ? 'Exit premium' : 'Option bid', 'Return on premium %', 'Quantity', 'Index stop', 'Net P&L (₹)', ...(tab === 'closed_trades' ? ['Exit date', 'Exit reason', ...(isAdmin?['Review exit']:[])] : ['Quote status'])].map(label => <th key={label}>{label}</th>)}</tr></thead><tbody>{rows.map(row => {
        const change = number(row.entry_price) > 0 && mark(row) != null ? (mark(row) / row.entry_price - 1) * 100 : null;
        const net = netPnl(row);
        return <tr data-exit-at={row.exit_time} key={row.id} className={String(selectedId) === String(row.id) ? 'selectedRow' : ''} onClick={() => setSelectedId(String(row.id))} tabIndex="0" onKeyDown={event => {if (event.key === 'Enter' || event.key === ' ') {event.preventDefault();setSelectedId(String(row.id));}}} title="Show this trade's entry and exit on the chart"><td>{row.symbol || 'NIFTY'}</td><td>{row.side}</td><td>{row.setup?.replaceAll('_', ' ')}</td><td>{when(row.entry_time)}</td><td>{money(row.strike)}</td><td>{row.expiry}</td><td>{money(row.entry_price)}</td><td>{money(mark(row))}</td><td className={tone(change)}>{percent(change)}</td><td>{money(row.quantity)}</td><td>{money(row.index_stop)}</td><td className={tone(net)}>{money(net)}</td>{tab === 'closed_trades' ? <><td>{when(row.exit_time)}</td><td className="wrap">{row.exit_reason?.replaceAll('_', ' ')}</td>{isAdmin&&<td><button onClick={event=>{event.stopPropagation();setEditing(row);}}>Edit exit</button></td>}</> : <td className={`wrap ${row.quote_stale || row.pending_exit_reason ? 'warn' : ''}`}>{row.quote_stale ? 'Stale quote — last observed bid' : row.price_observed_at ? `Bid observed ${when(row.price_observed_at)}` : 'Waiting for quote check'}{row.pending_exit_reason && <><br/>Exit pending: {row.pending_exit_reason.replaceAll('_', ' ')}</>}</td>}</tr>;
      })}</tbody></SmartTable></div> : <div className="emptyState">{!data ? 'Loading…' : records.length ? 'No positions match these filters.' : 'No paper trades in this view.'}</div>}

    </TradeDesk>
    <details className="scannerDetails"><summary>Strategy details and learning</summary>
      <p className="muted">{naming.scanner('niftyEmaOtm')}: completed index candles select the first listed OTM CE or PE. Paper entry uses the option ask; marks and exits use its bid. One open position, one lot, intraday flat at 15:20 IST.</p>
      <p className="muted">Learning: {learningMessage} The score does not change the fixed entry rules.</p>
      <p className="muted">OTM option buying can lose the full premium. The 35% premium rule is an exit trigger, not a guaranteed maximum loss.</p>
    </details>
  </TradingPanel>;
}
