import OperationsBoundary from './OperationsBoundary.jsx';
import React,{createContext,useContext,useEffect,useLayoutEffect,useMemo,useRef,useState,useSyncExternalStore,useCallback} from 'react';
import {createViewPreferences} from './viewPreferences.js';
import {WORKSPACE_VIEWS,VIEW_WORKSPACES,workspaceView,firstField,detailValue,numericTone,rowIdentity,contractLabel} from './workspaceViews.js';
import './workspaceViews.css';
import {withRevaluationColumns} from './revaluationColumns.jsx';
import {StrategyTableContext} from './SmartTable.jsx';
import {useStrategyDesk,deskEmptyContent} from './StrategyDesk.jsx';
import {presentedTrade} from './tradePresentation.js';
import DeskPaneDivider,{useDeskPaneSize} from './DeskPaneDivider.jsx';
import {PositionActivityContext,PositionActivityControls,usePositionActivity} from './PositionActivity.jsx';

const ViewContext=createContext('classic');
export const WorkspaceViewProvider=ViewContext.Provider;
export const useWorkspaceView=()=>useContext(ViewContext);

export function useWorkspacePreferences(userId,storage,request){
  const store=useMemo(()=>createViewPreferences({userId,storage,request}),[userId,storage,request]);
  useEffect(()=>{void store.load();return()=>store.dispose();},[store]);
  const state=useSyncExternalStore(store.subscribe,store.getSnapshot,store.getSnapshot);
  return {...state,choose:store.choose,retry:store.retry};
}
export function WorkspaceViewControl({workspace,preferences}){
  if(!VIEW_WORKSPACES.includes(workspace))return null;
  const {views,choose,error,saving,retry}=preferences;
  return <div className="workspaceViewControl"><label className="appearanceControl"><span>View</span><select aria-label="Workspace view" value={workspaceView(views,workspace)} onChange={event=>choose(workspace,event.target.value)}>{Object.entries(WORKSPACE_VIEWS).map(([id,label])=><option key={id} value={id}>{label}</option>)}</select></label>{saving&&<span className="viewSaveStatus" role="status">Saving…</span>}{error&&<><span className="viewSyncError" role="status">{error}</span><button type="button" className="viewSyncRetry" onClick={retry}>Retry view sync</button></>}</div>;
}

export function useAutoDeskSelection(rows,selection,choose,viewOverride){
  const contextView=useWorkspaceView(),view=viewOverride??contextView,key=rowIdentity(selection),first=rows[0];
  const matched=rows.some(row=>rowIdentity(row)===key);
  useEffect(()=>{if(['positions','chart'].includes(view)&&first&&!matched)choose(first);},[view,first,matched,choose]);
}

export function TradeInspector({row,children}){
  const desk=useStrategyDesk();row=presentedTrade(row,desk?.scanner);
  const stopLabel=row?._viewStopLabel||(row?.premium_stop!=null?'Premium stop':row?.stop_price!=null||row?.stop!=null?'Stop':row?.cash_stop!=null?'Underlying stop':row?.index_stop!=null?'Index stop':'Stop');
  const pnlLabel=row?._viewPnlLabel||(row?.net_pnl!=null||row?.net_pnl_inr!=null?'Net P&L ₹':'Recorded P&L ₹');
  const fields=[[row?._viewEntryLabel||'Entry', ['_viewEntry','entry_price','entryPrice','option_entry_price','futures_entry_price','cash_entry_price','Price']],[row?._viewLtpLabel||'Last price / bid',['_viewLtp','ltp','last_price','option_bid','bid','futures_ltp','option_ltp','cmp']],[stopLabel,['_viewStop','premium_stop','stop_price','stop','stopPrice','cash_stop','futures_stop_price','futures_stop','index_stop']],[row?._viewTargetLabel||(row?.premium_target!=null?'Premium target':'Target'),['_viewTarget','premium_target','target_1','target_2r','target_price','targetPrice','cash_target','r2']],[row?.remaining_lots!=null?'Remaining lots':'Lots',['remaining_lots','lots','lots_per_trade']],[row?.remaining_quantity!=null?'Remaining quantity':'Quantity',['remaining_quantity','quantity','qty','shares']],[pnlLabel,['_viewPnl','net_pnl','net_pnl_inr','pnl_inr','unrealized_pnl','pnl']]];
  const checks=row?.signal_at_entry?.checks||row?.checks||{},fills=row?.fills||[];
  return <aside className="tradeInspector" aria-label="Selected position details"><div className="panelHead"><div><p className="eyebrow">Selected record</p><h3>{row?.symbol||row?.Symbol||'Trade details'}</h3></div><span className={numericTone(row?.side==='PE'?-1:row?.side==='CE'?1:null)}>{row?.side||row?.signal||''}</span></div>{!row?<p className="emptyState">Select a table row to inspect its chart and recorded details.</p>:<><p className="scannerMetaLine viewContract">{contractLabel(row)}</p><dl>{fields.map(([label,keys])=>{const value=firstField(row,keys),display=value!=null&&value!==''&&Number.isFinite(Number(value))?Number(value):value;return <div key={label}><dt>{label}</dt><dd className={keys.includes('_viewPnl')?numericTone(value):''}>{detailValue(display)}</dd></div>;})}</dl>{(row.price_stale||row.quote_stale||row.quote_status||row.pending_exit_reason)&&<p className="priceNote warn">{row.pending_exit_reason?`Pending exit · ${row.pending_exit_reason}`:row.quote_status||'Stored price · awaiting a fresh quote'}</p>}<details><summary>Recorded checks ({Object.keys(checks).length})</summary>{Object.entries(checks).map(([key,check])=><p key={key} className={check?.passed===true?'positive':check?.passed===false?'negative':'muted'}><b>{key.replaceAll('_',' ')}</b> · {detailValue(check?.reason??check)}</p>)}{!Object.keys(checks).length&&<p className="muted">No checks were stored with this record.</p>}</details><details><summary>Fill history ({fills.length})</summary>{fills.map((fill,i)=><p key={fill.id||i}>{detailValue(fill.time||fill.at)} · {detailValue(fill.kind)} · {detailValue(fill.lots)} lots · {detailValue(fill.price)}</p>)}{!fills.length&&<p className="muted">Use this strategy’s recorded checks or ledger for available execution history.</p>}</details><details><summary>All recorded fields</summary><dl className="viewAllFields">{Object.entries(row).filter(([key])=>!key.startsWith('_')&&!/candles|chart_data/.test(key)).map(([key,value])=><div key={key}><dt>{key.replaceAll('_',' ')}</dt><dd>{detailValue(value)}</dd></div>)}</dl></details>{children}</>}</aside>;
}

const essentialHeader=text=>!(/gross|cost|daily|date|time|sector|expiry|strike|underlying|quantity|lots|entry|^f entr|^f exit/i.test(text))&&/stop|target|action|symbol|stock|side|signal|ltp|last|bid|cmp|price|change|trade.*%|return.*%|net|p.?&.?l|eligib|state|rank|setup|decision|trigger|checks|review|^edit/i.test(text);
export function TradingPanel({children,activity:activityConfig,...props}){
  const view=useWorkspaceView(),nodes=React.Children.toArray(children);
  const desk=useStrategyDesk(),activity=usePositionActivity(activityConfig?{scanner:desk?.scanner,...activityConfig}:undefined);
  const deskIndex=nodes.findIndex(node=>React.isValidElement(node)&&node.type===TradeDesk);
  const controls=deskIndex<0?[]:nodes.filter((node,index)=>index<deskIndex&&React.isValidElement(node)&&/(^|\s)(stateTabs|watchlistFilters|metrics|subViewTabs|ibProToolbar)(\s|$)/.test(node.props.className||''));
  const activityControls=activity?<PositionActivityControls key="position-activity" activity={activity}/>:null;
  const moved=new Set(view==='chart'?controls:[]);
  return <PositionActivityContext.Provider value={activity}><section {...props}>{deskIndex<0&&activityControls}{nodes.filter(node=>!moved.has(node)).map(node=>React.isValidElement(node)&&node.type===TradeDesk?<React.Fragment key={node.key}>{view!=='chart'&&activityControls}{React.cloneElement(node,{controls:view==='chart'?[...controls,activityControls]:null})}</React.Fragment>:node)}</section></PositionActivityContext.Provider>;
}

export function TradeDesk({children,chart,row,rows,controls,stacked=true,hideClassicChart=false,omitColumns=[]}){
  const activity=useContext(PositionActivityContext);
  const desk=useStrategyDesk();children=deskEmptyContent(children,desk,rows);
  children=withRevaluationColumns(children,rows);
  const view=useWorkspaceView(),tableRef=useRef(null),[allFields,setAllFields]=useState(false),[chartOpen,setChartOpen]=useState(false),[detailsOpen,setDetailsOpen]=useState(false);
  const paneRef=useRef(null),{share,divider}=useDeskPaneSize(view,paneRef),[mobileFocused,setMobileFocused]=useState(false),priorChartOpen=useRef(false),recordScroll=useRef(0);
  const openMobileChart=()=>{recordScroll.current=tableRef.current?.querySelector('.tradeDeskTableScroll')?.scrollTop||0;priorChartOpen.current=chartOpen;setChartOpen(true);setMobileFocused(true);requestAnimationFrame(()=>paneRef.current?.scrollIntoView({block:'start'}));};
  const backToRecords=()=>{setMobileFocused(false);setChartOpen(priorChartOpen.current);requestAnimationFrame(()=>{tableRef.current?.scrollIntoView({block:'start'});const pane=tableRef.current?.querySelector('.tradeDeskTableScroll');if(pane){pane.scrollTop=recordScroll.current;pane.focus({preventScroll:true});}});};
  const fresh=Array.isArray(rows)&&row?rows.find(record=>rowIdentity(record)===rowIdentity(row)):null;
  if(fresh)row={...row,...fresh};
  if(view!=='classic'&&Array.isArray(rows)&&!rows.length){row=null;chart=null;}
  // Annotate only our data tables, never the chart library's internal tables.
  useLayoutEffect(()=>{
    const host=tableRef.current;
    const annotateTables=()=>{
    tableRef.current?.querySelectorAll('table').forEach(table=>{
      const headers=[...(table.tHead?.rows[0]?.cells||[])];
      let entryIndex=headers.findIndex(cell=>/f entr|futures entry|premium entry|^buy entry$/i.test(cell.textContent));
      if(entryIndex<0)entryIndex=headers.findIndex(cell=>/entry/i.test(cell.textContent)&&!/date|time|entry.at|entry \(ist\)/i.test(cell.textContent));
      const essential=headers.map((cell,index)=>index===0||essentialHeader(cell.textContent)||(view==='positions'&&index===entryIndex)||(view==='chart'&&/entry|f entr|qty|quantity|lots|stop|target/i.test(cell.textContent)));
      const numeric=headers.map(cell=>/price|ltp|cmp|bid|%|₹|p.?&.?l|^entry$|^stop$|^target$|quantity|lots|qty|score|rank/i.test(cell.textContent)&&!/date|time|status|monitor|contract|entry.at|entry \(ist\)/i.test(cell.textContent));
      const pnlIndex=headers.reduce((last,cell,i)=>/p.?&.?l|net ₹/i.test(cell.textContent)&&!/gross/i.test(cell.textContent)?i:last,-1);
      const annotate=(cell,i)=>{cell.dataset.viewSecondary=essential[i]?'false':'true';cell.dataset.viewNumeric=numeric[i]?'true':'false';cell.dataset.viewPnl=i===pnlIndex?'true':'false';cell.dataset.viewMobileSecondary=i===0||i===pnlIndex||/side|ltp|last|bid|cmp|eligib|decision|action|review|^edit|return|change|stop|target/i.test(headers[i]?.textContent||'')?'false':'true';};
      [...(table.tBodies||[])].forEach(body=>[...body.rows].forEach(tr=>[...tr.cells].forEach(annotate)));
      headers.forEach(annotate);
    });
    };
    annotateTables();host?.addEventListener('strategy-table-layout',annotateTables);
    return()=>host?.removeEventListener('strategy-table-layout',annotateTables);
  },[children,view]);
  const symbol=row?.symbol||row?.Symbol;
  const showChart=mobileFocused||(view==='classic'?!hideClassicChart:view==='positions'||view==='chart'||chartOpen);
  const activated=useRef(false),liveSource=useRef(null),visible=useRef(showChart);
  visible.current=showChart;
  const findLive=node=>{if(!React.isValidElement(node))return null;if(typeof node.props.isLive==='function')return node.props.isLive;return React.Children.toArray(node.props.children).map(findLive).find(Boolean);};
  liveSource.current=findLive(chart);
  const chartLive=useCallback(()=>Boolean(visible.current&&liveSource.current?.()),[]);
  const gateLive=node=>{if(!React.isValidElement(node))return node;if(typeof node.props.isLive==='function')return React.cloneElement(node,{isLive:chartLive});if(node.props.children)return React.cloneElement(node,{},React.Children.map(node.props.children,gateLive));return node;};
  if(showChart&&chart)activated.current=true;
  const tablePart=<div key="table" className="tradeDeskTable" ref={tableRef}>{controls}{row&&chart&&<button type="button" className="mobileDeskAction" onClick={openMobileChart}>Open {symbol} chart & checks</button>}{view!=='classic'&&<div className="tradeDeskToolbar"><button type="button" aria-pressed={allFields} onClick={()=>setAllFields(v=>!v)}>{allFields?'Essential columns':'All columns'}</button>{view==='compact'&&<><button type="button" disabled={!row} aria-expanded={chartOpen} onClick={()=>setChartOpen(v=>!v)}>{chartOpen?'Hide chart':'View chart'}</button><button type="button" disabled={!row} aria-expanded={detailsOpen} onClick={()=>setDetailsOpen(v=>!v)}>{detailsOpen?'Hide details':'Trade details'}</button></>}<span className="muted">{symbol?`${symbol} selected`:'Select a row for its chart and details'}</span></div>}<div className="tradeDeskTableScroll" role="region" aria-label="Strategy records" tabIndex={0}>{activity?.focus&&Array.isArray(rows)&&!rows.length&&<section className={`activityHighlight activityHighlight--${activity.focus==='dropped'?'dropped':'new'}`} aria-label={activity.focus==='dropped'?'Dropped positions highlighted':'New positions highlighted'}><div className="panelHead"><strong>{activity.focus==='dropped'?'Dropped · completed exits':'New entries'}</strong><span>{activity.label}</span></div><p className="emptyState">{activity.matches.size?'No matching positions are visible with the current strategy filters.':'No recorded activity in this view on the selected date.'}</p></section>}{children}</div></div>;
  const chartPart=<div key="chart" className="tradeDeskChart" hidden={!showChart}><div className="mobileDeskReturn" hidden={!mobileFocused}><button type="button" onClick={backToRecords}>← Back to records</button><span>{symbol} · selected record</span></div><OperationsBoundary key={`${symbol||'chart'}:${rowIdentity(row)}`} source={`chart:${symbol||'selection'}`} label="Chart">{activated.current?gateLive(chart):null}</OperationsBoundary>{!chart&&<div className="emptyState">Select a record with chart data to view its chart.</div>}</div>;
  const detailPart=<div key="details" className="tradeDeskDetails" hidden={view==='classic'||(view==='compact'&&!detailsOpen)}><TradeInspector row={row}/></div>;
  // Keyed siblings move without remounting charts; keyboard order follows the layout.
  const resize=<DeskPaneDivider key="resize" divider={divider}/>;
  return <StrategyTableContext.Provider value={{omitColumns,records:rows,activity}}><div ref={paneRef} data-mobile-focused={mobileFocused} style={{'--desk-primary-share':`${share}%`}} className={`tradeDesk liveLayout ${stacked?'stacked':''} tradeDesk--${view} ${allFields?'allFields':''}`}>{view==='positions'?[tablePart,resize,<div key="focus" className="tradeDeskFocus">{chartPart}{detailPart}</div>]:view==='chart'?[chartPart,resize,detailPart,tablePart]:[tablePart,chartPart,detailPart]}{mobileFocused&&<div className="mobileFocusedChecks"><TradeInspector row={row}/></div>}</div></StrategyTableContext.Provider>;
}

export function ResearchSection({children,title='Backtest and historical research'}){
  const view=useWorkspaceView(),[expanded,setExpanded]=useState(true);
  // Classic has no collapse control. Never put its results in a closed details
  // element: hiding that control would make saved backtests inaccessible.
  if(view==='classic')return <section className="viewResearch viewResearch--classic" aria-label={title}>{children}</section>;
  return <details className={`viewResearch viewResearch--${view}`} open={expanded} onToggle={event=>setExpanded(event.currentTarget.open)}><summary>{title}</summary><div>{children}</div></details>;
}
