export const WORKSPACE_VIEWS = Object.freeze({classic:'Classic',positions:'Positions Console',compact:'Compact Portfolio',chart:'Chart-first Desk'});
export const VIEW_WORKSPACES = Object.freeze(['home','cash','futures','index','options']);
export const viewStorageKey = userId => `trade-app-workspace-views-v1:${userId}`;
export const validView = value => Object.hasOwn(WORKSPACE_VIEWS,value) ? value : 'classic';
export const cleanViews = value => Object.fromEntries(VIEW_WORKSPACES.filter(ws=>Object.hasOwn(WORKSPACE_VIEWS,value?.[ws])).map(ws=>[ws,value[ws]]));
export const workspaceView = (views,workspace) => VIEW_WORKSPACES.includes(workspace) ? validView(views?.[workspace]) : 'classic';
export function readViews(storage,userId){
  if(userId==null)return {};
  try{return cleanViews(JSON.parse(storage?.getItem(viewStorageKey(userId))||'{}'));}catch{return {};}
}
export function writeViews(storage,userId,views){
  if(userId==null)return;
  try{storage?.setItem(viewStorageKey(userId),JSON.stringify(cleanViews(views)));}catch{}
}
export function readPendingViews(storage,userId){
  if(userId==null)return {};
  try{return cleanViews(JSON.parse(storage?.getItem(`${viewStorageKey(userId)}:pending`)||'{}'));}catch{return {};}
}
export function writePendingViews(storage,userId,views){
  if(userId==null)return;
  try{storage?.setItem(`${viewStorageKey(userId)}:pending`,JSON.stringify(cleanViews(views)));}catch{}
}
// Field selection is presentation-only. In particular, zero is a valid value.
export function firstField(row,keys){for(const key of keys){const value=row?.[key];if(value!==null&&value!==undefined&&value!=='')return value;}return null;}
// S/R setups retain the complete contract descriptor for execution. React text
// must receive its label, never that object (even in a hidden details panel).
export function contractLabel(row){
  for(const key of ['futures_contract','option_contract','contract','contract_name']){
    const value=row?.[key];
    if(typeof value==='string'&&value.trim())return value;
    if(value&&typeof value==='object')for(const field of ['contract','trading_symbol','tradingSymbol','name','label','instrument_key']){
      if(typeof value[field]==='string'&&value[field].trim())return value[field];
    }
  }
  return '';
}
export const rowIdentity = row => row ? String(firstField(row,['_viewKey','_key','trade_id','position_id','setup_id','id','signal_key']) ?? `${row.symbol||row.Symbol||''}:${contractLabel(row)}:${row.entry_at||row.entry_time||row.date||''}`) : '';
export function selectedRow(rows,selection,fallback=false){
  const key=rowIdentity(selection);
  return rows.find(row=>rowIdentity(row)===key) || (fallback ? rows[0] : null) || null;
}
export const numericTone = value => value==null||value===''||!Number.isFinite(Number(value)) ? '' : Number(value)>0?'positive':Number(value)<0?'negative':'';
export function detailValue(value){
  if(value==null||value==='')return '—';
  if(typeof value==='number')return Number.isFinite(value)?value.toLocaleString('en-IN',{maximumFractionDigits:2}):'—';
  if(typeof value==='boolean')return value?'Yes':'No';
  if(Array.isArray(value))return value.map(detailValue).join(' · ')||'—';
  if(typeof value==='object')return Object.entries(value).map(([key,v])=>`${key.replaceAll('_',' ')}: ${detailValue(v)}`).join('; ')||'—';
  return String(value);
}
// The detail pane follows the fields chosen by the existing table. Missing
// futures/option values must not fall back to a cash reference or another P&L.
export function tradeViewRecord(row,options={}){
  if(!row)return null;
  const copy={...row};
  for(const [option,alias] of [['pnlFields','_viewPnl'],['entryKeys','_viewEntry'],['ltpKeys','_viewLtp'],['stopKeys','_viewStop'],['targetKeys','_viewTarget']]){
    if(Array.isArray(options[option]))copy[alias]=firstField(row,options[option])??NaN;
  }
  if(options.pnlLabel)copy._viewPnlLabel=options.pnlLabel;
  if(options.stopLabel)copy._viewStopLabel=options.stopLabel;
  return copy;
}
