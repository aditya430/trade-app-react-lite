import React,{Children,cloneElement,createContext,isValidElement,useContext,useEffect,useLayoutEffect,useRef,useState} from 'react';
import {createPortal} from 'react-dom';
import {popoverPlacement} from './popoverPlacement.js';
import {compareCells,cellMatches,nextColumnSort,reconcileOrder,moveColumn,columnType,columnLabel,COLUMN_OPERATORS} from './tableData.js';
import {emphasizePnlCells} from './tablePnl.js';
import './smartTable.css';
import {positionColumnOrder,tradeSide,tradeExitReason} from './strategyPresentation.js';
import {closedRows,exitDateColumn,exitTimestamp,monthLabel,pnlColumn} from './closedTradeMonths.js';
import {positionIdentity} from './positionActivity.js';
import {useScannerChanges,ScannerChangesControls,ScannerChangeGroup} from './ScannerChanges.jsx';
export const TablePreferencesContext=createContext('public');
export const StrategyTableContext=createContext(null);
const parts=(children,prefix='')=>Children.toArray(children).flatMap(c=>{if(!isValidElement(c))return [c];const key=prefix+'/'+c.key;return c.type===React.Fragment?parts(c.props.children,key):[cloneElement(c,{key})];});
const text=node=>node==null||typeof node==='boolean'?'':typeof node==='string'||typeof node==='number'?String(node):Array.isArray(node)?node.map(text).join(' '):isValidElement(node)?text(node.props['data-sort-value']??node.props.value??node.props.children):'';
const cellValue=cell=>text(cell?.props?.['data-sort-value']??cell?.props?.children);
const read=key=>{try{return JSON.parse(localStorage.getItem(key)||'{}');}catch{return {};}};
export default function SmartTable({children,tableId='table',pageSize:requestedPageSize=100,paginate=true,plain=false,activityGroup=false,scannerChanges,defaultSort=null,...props}){
 const [page,setPage]=useState(0),[pageSize,setPageSize]=useState(requestedPageSize),[monthChoice,setMonthChoice]=useState({key:null,value:'all'});
 const policy=useContext(StrategyTableContext),user=useContext(TablePreferencesContext),nodes=parts(children),head=nodes.find(n=>n.type==='thead'),headRows=parts(head?.props.children).filter(n=>n.type==='tr'),headers=parts(headRows.at(-1)?.props.children).filter(n=>n.type==='th');
 const scannerActivity=useScannerChanges(scannerChanges,user);
 const labels=headers.map((h,i)=>text(h.props.children).trim()||`Column ${i+1}`),ids=headers.map((h,i)=>`${h.key||labels[i]}:${i}`),schema=JSON.stringify(labels),key=`table:v1:${user}:${tableId}:${schema}`;
 const [saved,setSaved]=useState(()=>({key,value:read(key)})),[menu,setMenu]=useState(null),popup=useRef(null),button=useRef(null),drag=useRef(null),tableNode=useRef(null);
 const preferences=saved.key===key?saved.value:read(key),order=reconcileOrder(preferences.order,ids),filters=preferences.filters||{},savedSort=preferences.sort;
 const update=change=>{if('sort' in change)change={...change,closedExitSort:1};if('filters' in change || 'sort' in change)setPage(0);const value={...preferences,...change};setSaved({key,value});try{localStorage.setItem(key,JSON.stringify(value));}catch{}};
 useLayoutEffect(()=>{tableNode.current?.dispatchEvent(new CustomEvent('strategy-table-layout',{bubbles:true}));},[key,preferences,policy]);
 useEffect(()=>{setMenu(null);},[key]);
 useEffect(()=>{setPage(0);},[policy?.activity?.scope,policy?.activity?.focus,policy?.activity?.day]);
 useLayoutEffect(()=>{
  if(!menu||!popup.current||!button.current)return;
  const id=menu.id,viewport=window.visualViewport;
  const place=()=>{
   const panel=popup.current,anchor=button.current;if(!panel||!anchor)return;
   const size={width:viewport?.width||window.innerWidth,height:viewport?.height||window.innerHeight,
     offsetLeft:viewport?.offsetLeft||0,offsetTop:viewport?.offsetTop||0};
   panel.style.maxHeight=`${Math.max(1,size.height-16)}px`;panel.style.maxWidth=`${Math.max(1,size.width-16)}px`;
   const position=popoverPlacement(anchor.getBoundingClientRect(),panel.getBoundingClientRect(),size);
   setMenu(current=>!current||current.id!==id||current.left===position.left&&current.top===position.top?current:{...current,...position});
  };
  place();const observer=typeof ResizeObserver==='function'?new ResizeObserver(place):null;observer?.observe(popup.current);
  window.addEventListener('resize',place);viewport?.addEventListener('resize',place);viewport?.addEventListener('scroll',place);
  return()=>{observer?.disconnect();window.removeEventListener('resize',place);viewport?.removeEventListener('resize',place);viewport?.removeEventListener('scroll',place);};
 },[menu?.id]);
 useEffect(()=>{if(!menu)return;const focus=requestAnimationFrame(()=>popup.current?.querySelector('button,input')?.focus({preventScroll:true}));const outside=e=>{if(!popup.current?.contains(e.target)&&!button.current?.contains(e.target))setMenu(null);};const escape=e=>{if(e.key==='Escape'){e.preventDefault();e.stopPropagation();setMenu(null);button.current?.focus();}else if(e.key==='Tab'&&popup.current?.contains(document.activeElement)){const nodes=[...popup.current.querySelectorAll('button:not(:disabled),input,select')];const first=nodes[0],last=nodes.at(-1);if(e.shiftKey&&document.activeElement===first){e.preventDefault();e.stopPropagation();last?.focus();}else if(!e.shiftKey&&document.activeElement===last){e.preventDefault();e.stopPropagation();first?.focus();}}};document.addEventListener('pointerdown',outside);document.addEventListener('keydown',escape,true);window.addEventListener('wheel',outside,{capture:true,passive:true});window.addEventListener('touchmove',outside,{capture:true,passive:true});return()=>{cancelAnimationFrame(focus);document.removeEventListener('pointerdown',outside);document.removeEventListener('keydown',escape,true);window.removeEventListener('wheel',outside,true);window.removeEventListener('touchmove',outside,true);};},[menu?.id]);
 const pnlLabels=labels.flatMap((label,i)=>Array(Math.max(1,Number(headers[i].props.colSpan)||1)).fill(label));
 const pnlRow=row=>isValidElement(row)&&row.type==='tr'?cloneElement(row,{},emphasizePnlCells(parts(row.props.children),pnlLabels)):row;
 const pnlSection=node=>isValidElement(node)&&['tbody','tfoot'].includes(node.type)?cloneElement(node,{},Children.toArray(node.props.children).map(pnlRow)):node;
 if(plain||!headers.length||headRows.length!==1||headers.some(h=>Number(h.props.colSpan||1)>1))return <><ScannerChangesControls activity={scannerActivity}/><ScannerChangeGroup activity={scannerActivity} Table={SmartTable}/><table ref={tableNode} data-table-id={tableId} {...props}>{nodes.map(pnlSection)}</table></>;
 const ordered=order.map(id=>ids.indexOf(id)),closed=labels.some(label=>/^exit\b/i.test(label)),hasPnl=labels.some(label=>/(?:p&l|p\/l|^net\s*₹)/i.test(label));
 const columns=(policy&&hasPnl?positionColumnOrder(ordered.map(i=>labels[i])).map(i=>ordered[i]):ordered).filter(i=>!policy?.omitColumns?.includes(labels[i]));
 const samples=nodes.filter(n=>n.type==='tbody').flatMap(n=>Children.toArray(n.props.children)).slice(0,30);
 const types=labels.map((label,i)=>columnType(label,samples.map(row=>cellValue(parts(row.props?.children)[i]))));
 const index=menu?ids.indexOf(menu.id):-1,kind=types[index]||'text',defaultOperator=COLUMN_OPERATORS[kind][0][0],activeFilter=index>=0?filters[menu.id]||{op:defaultOperator,value:''}:null;
 const activeFilters=Object.entries(filters).filter(([id,f])=>ids.includes(id)&&f?.op&&(f.value||['empty','notEmpty'].includes(f.op)));
 const operators=[...COLUMN_OPERATORS[kind],['empty','Is empty'],['notEmpty','Is not empty']];
 if(activeFilter&&!operators.some(([id])=>id===activeFilter.op))operators.unshift([activeFilter.op,`Saved filter: ${activeFilter.op}`]);
 const reorder=target=>{if(drag.current&&drag.current!==target)update({order:moveColumn(order,drag.current,target)});drag.current=null;};
 const filter=(id,value)=>update({filters:{...filters,[id]:value}});
 const format=(node,kind)=>typeof node==='string'?(kind==='side'?tradeSide(node):tradeExitReason(node)):Array.isArray(node)?node.map(n=>format(n,kind)):isValidElement(node)&&node.type!=='button'?cloneElement(node,{},format(node.props.children,kind)):node;
 const reorderRow=row=>{const cells=emphasizePnlCells(parts(row.props?.children),pnlLabels),slots=cells.flatMap((c,i)=>Array(Number(c.props?.colSpan||1)).fill(i));if(slots.length!==ids.length)return cloneElement(row,{},cells);const runs=[];for(const i of columns){const c=slots[i],last=runs.at(-1);if(last?.cell===c)last.span++;else runs.push({cell:c,span:1});}const seen=new Set();return cloneElement(row,{},runs.map((r,i)=>{const first=!seen.has(r.cell);seen.add(r.cell);const label=labels[r.cell],kind=/^side$/i.test(label)?'side':/(^| )(exit reason|reason)$/i.test(label)&&hasPnl?'exit':null;return cloneElement(cells[r.cell],{key:i,colSpan:r.span},first?(kind?format(cells[r.cell].props.children,kind):cells[r.cell].props.children):null);}));};
 let pagination=null,monthControls=null;const activity=!activityGroup&&policy?.activity?.tableActive?policy.activity:null;
 const cellsFor=row=>parts(row.props?.children).filter(isValidElement);
 const exitIndex=exitDateColumn(labels),pnlIndex=pnlColumn(labels);
 const monthly=!activityGroup&&exitIndex>=0&&hasPnl&&(/\b(date|time|at|exited)\b/i.test(labels[exitIndex])||nodes.filter(n=>n.type==='tbody').some(body=>Children.toArray(body.props.children).some(row=>exitTimestamp(row.props?.['data-exit-at']??cellValue(cellsFor(row)[exitIndex]))!=null)));
 const sort=monthly&&preferences.closedExitSort!==1?null:savedSort;
 const defaultIndex=defaultSort?labels.indexOf(defaultSort.column):-1,fallbackSort=defaultIndex>=0?{id:ids[defaultIndex],direction:defaultSort.direction||'desc'}:null;
 const shownSort=sort||(monthly?{id:ids[exitIndex],direction:'desc'}:fallbackSort),rowSort=sort||(!monthly?fallbackSort:null);
 const month=activity?.focus?'all':monthChoice.key===key?monthChoice.value:'all';
 const renderBody=node=>{
  const rows=Children.toArray(node.props.children),dataRows=[],other=[];
  for(const row of rows){const cells=cellsFor(row);(row.type==='tr'&&cells.length===ids.length&&!cells.some(c=>Number(c.props?.colSpan||1)>1)?dataRows:other).push(row);}
  let data=dataRows,availableMonths=[];
  if(activity&&policy?.records?.length===dataRows.length){
   const symbolIndex=labels.findIndex(label=>/^(?:stock|symbol|option \/ expiry)(?:\s|$|\s*\/)/i.test(label));
   data=dataRows.flatMap((row,i)=>{
    const identity=positionIdentity(policy.records[i]);
    if(activity.focus&&!activity.matches.has(identity))return [];
    const kinds=['new','dropped'].filter(kind=>activity.badges[kind].has(identity));
    if(!kinds.length)return [row];
    const cells=cellsFor(row),tone=kinds.includes('dropped')?'dropped':'new';
    return [cloneElement(row,{'data-position-change':kinds.join(' '),'data-position-id':identity,className:[row.props.className,'activityMatched',`activityMatched--${tone}`].filter(Boolean).join(' ')},cells.map((cell,j)=>j!==(symbolIndex<0?0:symbolIndex)?cell:cloneElement(cell,{'data-sort-value':cellValue(cell)},cell.props.children,...kinds.map(kind=><span key={`activity-${kind}`} className={`activityBadgeWrap activityMatched--${kind}`}><span className="pnlChip activityBadge">{kind==='dropped'?'Dropped':'New'}</span></span>))))];
   });
  }
  if(scannerActivity?.comparison){
   const symbolIndex=labels.findIndex(label=>/^(?:stock|symbol|option \/ expiry)(?:\s|$|\s*\/)/i.test(label)),added=new Set(scannerActivity.newSymbols);
   if(symbolIndex>=0)data=data.map(row=>{
    const cells=cellsFor(row),symbol=cellValue(cells[symbolIndex]).trim().split(/\s|·/)[0].toUpperCase();
    if(!added.has(symbol))return row;
    return cloneElement(row,{'data-scanner-change':'new',className:[row.props.className,'activityMatched--new'].filter(Boolean).join(' ')},cells.map((cell,i)=>i!==symbolIndex?cell:cloneElement(cell,{'data-sort-value':cellValue(cell)},cell.props.children,<span key="scanner-new" className="pnlChip activityBadge">New</span>)));
   });
  }
  if(monthly){
   const summary=closedRows(data,{dateValue:row=>row.props['data-exit-at']??cellValue(cellsFor(row)[exitIndex]),pnlValue:row=>cellValue(cellsFor(row)[pnlIndex]),month});
   data=summary.rows;
   availableMonths=summary.months;
  }
  const active=Object.entries(filters).filter(([,f])=>f?.op&&(f.value||['empty','notEmpty'].includes(f.op)));
  if(active.length)data=data.filter(row=>{const cells=cellsFor(row);return active.every(([id,value])=>cellMatches(cellValue(cells[ids.indexOf(id)]),value));});
  if(monthly){
   const summary=closedRows(data,{dateValue:row=>row.props['data-exit-at']??cellValue(cellsFor(row)[exitIndex]),pnlValue:row=>cellValue(cellsFor(row)[pnlIndex])});
   monthControls=<div className="watchlistFilters" role="group" aria-label="Closed trade month filter"><label>Exit month<select aria-label="Closed trade month" disabled={Boolean(activity?.focus)} title={activity?.focus?'Clear the activity filter to choose a different month':undefined} value={month} onChange={event=>{setMonthChoice({key,value:event.target.value});setPage(0);}}><option value="all">All months</option>{availableMonths.map(value=><option key={value} value={value}>{monthLabel(value)}</option>)}</select></label><span>{data.length} closed trades</span><button type="button" onClick={()=>update({sort:null})}>Newest exits first</button>{summary.priced>0&&<span className={`pnlChip ${summary.pnl>0?'positive':summary.pnl<0?'negative':''}`}>{month==='all'?'Closed':'Monthly'} P&amp;L ₹{summary.pnl.toLocaleString('en-IN',{maximumFractionDigits:2})}</span>}{summary.unpriced>0&&<span>{summary.unpriced} with unavailable P&amp;L</span>}</div>;
  }
  if(rowSort&&ids.includes(rowSort.id)){const i=ids.indexOf(rowSort.id);data=data.map((r,j)=>({r,j})).sort((a,b)=>compareCells(cellValue(cellsFor(a.r)[i]),cellValue(cellsFor(b.r)[i]),rowSort.direction)||a.j-b.j).map(v=>v.r);}
  if(paginate&&data.length>pageSize){
   const pages=Math.ceil(data.length/pageSize),current=Math.min(page,pages-1),start=current*pageSize;
   pagination=<div className="tablePagination" role="group" aria-label="Table pages"><span>{start+1}–{Math.min(start+pageSize,data.length)} of {data.length}</span><button disabled={current===0} onClick={()=>setPage(0)}>First</button><button disabled={current===0} onClick={()=>setPage(current-1)}>Previous</button><span>Page {current+1} / {pages}</span><button disabled={current===pages-1} onClick={()=>setPage(current+1)}>Next</button><button disabled={current===pages-1} onClick={()=>setPage(pages-1)}>Last</button><label>Rows <select aria-label="Rows per page" value={pageSize} onChange={event=>{setPageSize(Number(event.target.value));setPage(0);}}>{[50,100,200].map(size=><option key={size} value={size}>{size}</option>)}</select></label></div>;
   data=data.slice(start,start+pageSize);
  }
  return cloneElement(node,{},[...data.map(reorderRow),...other.map(reorderRow),...(!data.length&&(activity?.focus||month!=='all'||Object.values(filters).some(f=>f?.op&&(f.value||['empty','notEmpty'].includes(f.op))))?[<tr key="column-filter-empty"><td colSpan={ids.length} className="emptyState">{activity?.focus?'No positions match this activity date and the current filters.':'No rows match these filters.'}</td></tr>]:[])]);
 };
 const renderedNodes=nodes.map(node=>node.type==='tbody'?renderBody(node):node);
 return <><ScannerChangesControls activity={scannerActivity}/><ScannerChangeGroup activity={scannerActivity} Table={SmartTable}/>{monthControls}{activeFilters.length>0&&<div className="watchlistFilters tableActiveFilters" aria-label="Active column filters">{activeFilters.map(([id,f])=><button type="button" key={id} onClick={()=>filter(id,null)} aria-label={`Clear ${labels[ids.indexOf(id)]} filter`}>{columnLabel(labels[ids.indexOf(id)])}: {([...COLUMN_OPERATORS.text,...COLUMN_OPERATORS.number,...COLUMN_OPERATORS.date,['empty','Is empty'],['notEmpty','Is not empty']].find(([op])=>op===f.op)?.[1]||f.op)} {f.value} ×</button>)}<button type="button" onClick={()=>update({filters:{}})}>Clear column filters</button></div>}<table ref={tableNode} {...props} data-table-id={tableId} data-activity-filter={activity?.focus||undefined}>{renderedNodes.map(node=>node===head?cloneElement(head,{},cloneElement(headRows[0],{},columns.map(i=>{const id=ids[i],filtered=!!filters[id]?.op&&(filters[id].value||['empty','notEmpty'].includes(filters[id].op));return cloneElement(headers[i],{key:id,draggable:true,onDragStart:e=>{drag.current=id;e.dataTransfer.setData('text/plain',id);e.dataTransfer.effectAllowed='move';},onDragOver:e=>e.preventDefault(),onDrop:e=>{e.preventDefault();reorder(id);},onDragEnd:()=>{drag.current=null;},'aria-sort':shownSort?.id===id?(shownSort.direction==='asc'?'ascending':'descending'):'none'},<div className="smartColumnHead"><button type="button" className="smartColumnSort" aria-label={`Sort ${labels[i]} ${nextColumnSort(sort,id)?.direction==='asc'?'ascending':nextColumnSort(sort,id)?.direction==='desc'?'descending':'in original order'}`} title="Click to sort ascending, descending, then restore row order" onClick={e=>{e.stopPropagation();update({sort:nextColumnSort(sort,id)});}}><span>{policy&&hasPnl&&!closed&&/^(Trade %|Trade return %|Change %|Change|Return %|Return on premium %|Premium return %)$/.test(labels[i])?'Unrealized return %':columnLabel(labels[i])}</span><span className={`smartSortArrow ${shownSort?.id===id?'active':''}`} aria-hidden="true">{shownSort?.id===id?(shownSort.direction==='asc'?'↑':'↓'):'↕'}</span></button><button type="button" className={filtered?'smartColumnButton active':'smartColumnButton'} aria-label={`${labels[i]} column filter`} aria-haspopup="dialog" aria-expanded={menu?.id===id} onClick={e=>{e.stopPropagation();button.current=e.currentTarget;const rect=e.currentTarget.getBoundingClientRect();setMenu(menu?.id===id?null:{id,left:Math.max(8,Math.min(rect.left,window.innerWidth-294)),top:Math.max(8,Math.min(rect.bottom+4,window.innerHeight-420))});}}><svg width="12" height="12" viewBox="0 0 16 16" aria-hidden="true" fill="none" stroke="currentColor" strokeWidth="1.5"><path d="M2 3h12L9.5 8v4L6.5 14V8Z"/></svg></button></div>);}))) :node.type==='tfoot'&&(activity?.focus||monthly&&month!=='all')?null:node.type==='tfoot'?cloneElement(node,{},parts(node.props.children).map(reorderRow)):node.type==='colgroup'&&parts(node.props.children).length===ids.length?cloneElement(node,{},columns.map(i=>parts(node.props.children)[i])):node)}</table>{pagination}
 {menu&&createPortal(<div className="watchlistFilters smartColumnContext"><div ref={popup} className="smartColumnMenu" role="dialog" aria-label={`${labels[index]} column settings`} style={{left:menu.left,top:menu.top}} onClick={e=>e.stopPropagation()}><strong>{labels[index]}</strong><label>Column filter<select aria-label={`${labels[index]} filter operator`} value={activeFilter.op} onChange={e=>filter(menu.id,{...activeFilter,op:e.target.value})}>{operators.map(([v,label])=><option key={v} value={v}>{label}</option>)}</select></label>{!['empty','notEmpty'].includes(activeFilter.op)&&<input type={activeFilter.op.startsWith('date')?'date':kind==='number'&&!['contains','notContains','equals'].includes(activeFilter.op)?'number':'text'} step="any" aria-label={`${labels[index]} filter value`} value={activeFilter.value||''} placeholder="Filter this column" onChange={e=>filter(menu.id,{...activeFilter,value:e.target.value})}/>}<button onClick={()=>filter(menu.id,null)}>Clear this filter</button><div className="smartColumnActions"><button disabled={order.indexOf(menu.id)===0} onClick={()=>update({order:moveColumn(order,menu.id,order[order.indexOf(menu.id)-1])})}>Move left ←</button><button disabled={order.indexOf(menu.id)===order.length-1} onClick={()=>update({order:moveColumn(order,menu.id,order[order.indexOf(menu.id)+1])})}>Move right →</button></div><small>Drag a column header to rearrange. Preferences are saved for this user.</small><button onClick={()=>{update({order:ids,sort:null,filters:{}});setMenu(null);}}>Reset table</button><button onClick={()=>{setMenu(null);button.current?.focus();}}>Close</button></div></div>,document.body)}</>;
}
