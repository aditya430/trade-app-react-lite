export const canReadResearch=user=>!!user&&(!!user.is_admin||(user.scanner_permissions||[]).includes('researchAccess'));
export const researchWorkspace=workspace=>['home','cash','futures','index','options'].includes(workspace);
export const appSection=workspace=>['admin','telegram'].includes(workspace)?'admin':workspace==='otherAnalysis'?'screeners':'research';
export const allowedTradingWorkspace=(user,workspace)=>!!user&&(!!user.is_admin||workspace==='otherAnalysis'||researchWorkspace(workspace)&&canReadResearch(user));
export function clearTradingCaches(storage){try{for(const key of Object.keys(storage))if(/^(strategySnapshot|homeSnapshot|trade-app-home|trade-app-strategy|dashboardSnapshot|analysisSnapshot|terminalMembership|researchTradeAlerts):/.test(key)||/strategy-snapshots|home-snapshot/.test(key))storage.removeItem(key);}catch{}}
export function syncAccessScope(storage,scope){try{const old=storage.getItem('trade-access-scope:v1');if(old!==scope)clearTradingCaches(storage);storage.setItem('trade-access-scope:v1',scope);return old!==scope;}catch{return true;}}
