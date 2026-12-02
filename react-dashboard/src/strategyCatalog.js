import catalog from '../../app/data/strategy_catalog.json' with {type:'json'};
export const STRATEGIES=Object.freeze(catalog.strategies.map(row=>Object.freeze(row)));
export const STRATEGY_BY_ID=Object.freeze(Object.fromEntries(STRATEGIES.map(row=>[row.id,row])));
export const CATALOG_PATHS=Object.freeze(Object.fromEntries(STRATEGIES.filter(row=>row.api_path&&row.load_snapshot).map(row=>[row.id,row.api_path])));
export const CATALOG_NAMES=Object.freeze(Object.fromEntries(STRATEGIES.map(row=>[row.id,row.name])));
export const CATALOG_WORKSPACES=Object.freeze(Object.fromEntries(['cash','futures','index','options','otherAnalysis','telegram','auto'].map(ws=>[ws,STRATEGIES.filter(row=>row.workspace===ws).map(row=>row.id)])));
