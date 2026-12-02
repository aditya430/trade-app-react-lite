"""React adapter for the same MTF scanner engines used by Streamlit."""
from app.services.fo_scanner_channel_combo import scan_channel_combo_setups
from app.services.fo_scanner_mtf import scan_linreg_fo_setups
from app.services.fo_scanner_parallel import scan_parallel_fo_setups
from app.services.fo_scanner import filter_fo_stock_results
from app.services.runtime_state import get_runtime_state


def build_mtf_watchlist(cache):
    results = cache.get('results') if isinstance(cache, dict) else None
    if not isinstance(results, list) or not results:
        return {'status':'not_started','watchlist':[], 'universe_count':0,
                'reason':'Waiting for the collector’s F&O MTF snapshots. Streamlit does not need to be running.'}
    rows=[]
    combos,combo_stats=scan_channel_combo_setups(results, strength_filter='all', direction_filter='all',timeframes=('1h','4h'))
    for row in combos:
        rows.append({**row,'strategy':'Channel Combo','tier':str(row.get('strength') or '').title(),
                     'side':str(row.get('signal') or '').upper(),'setup':row.get('rule'),
                     'channel':row.get('channel_trigger'),'rsi':row.get('rsi_trigger'),
                     'detail':' · '.join(str(v) for v in [f"EMA conflict: {row.get('ema_stack')}" if row.get('ema_conflict') else None,
                                                          row.get('bo_fail_detail') or row.get('bd_fail_detail')] if v)})
    stats={'combo':combo_stats}
    for name,scan,prefix in [('LinReg',scan_linreg_fo_setups,'linreg'),('Parallel',scan_parallel_fo_setups,'parallel')]:
        for kind,side in [('bd','LONG'),('bo','SHORT')]:
            candidates,summary=scan(results,setup_kind=kind,only_both_pass=False,timeframes=('1h','4h'))
            stats[f'{prefix}_{kind}']=summary
            for row in candidates:
                channel=bool(row.get(f'{prefix}_{kind}_ok'))
                rsi=bool(row.get('rsi_swing_low_bd_ok' if kind=='bd' else 'rsi_swing_high_bo_ok'))
                # A partial match needs at least one criterion, not neither.
                if not row.get('passed') and not (channel or rsi):continue
                rows.append({**row,'strategy':name,'tier':'Final' if row.get('passed') else 'Partial','side':side,
                             'setup':f'{name} {kind.upper()} + RSI swing {"low BD" if kind=="bd" else "high BO"}',
                             'channel':'Passed' if channel else 'Not passed','rsi':'Passed' if rsi else 'Not passed',
                             'detail':' · '.join(str(v) for v in [row.get('channel_anchor_detail'),row.get('channel_detail'),row.get('rsi_detail')] if v)})
    rows.sort(key=lambda r:(str(r.get('scan_time') or ''),r.get('symbol','')),reverse=True)
    for row in rows:row['id']=':'.join(str(row.get(k) or '') for k in ('symbol','timeframe','strategy','side','tier','scan_time'))
    stocks=filter_fo_stock_results(results)
    ready=sum(any((stock.get('chain_overview',{}).get(key) or {}).get('status')=='ok'
                  for key in ('fo_scanner_1h','fo_scanner_4h','fo_scanner_channel_combo_1h','fo_scanner_channel_combo_4h','fo_scanner_parallel_1h','fo_scanner_parallel_4h')) for stock in stocks)
    return {'status':'ok' if ready else 'not_started','watchlist':rows,'snapshot_updated_at':cache.get('updated_at'),
            'universe_count':len(stocks),'ready_count':ready,'stats':stats,
            'reason':None if ready else 'F&O records exist but MTF candle history is not ready. At least 100 channel bars are required.',
            'note':'Same Channel Combo, LinReg and Parallel engines as Streamlit. Snapshot signals may include the forming candle. This is an analysis watchlist, not an executed-trade ledger.'}


def mtf_watchlist():
    return build_mtf_watchlist(get_runtime_state('chain_results_cache',default={}) or {})
