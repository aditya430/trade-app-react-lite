export const TIER_OPTIONS=Object.freeze([
 {value:'leadership',label:'Leadership'}, {value:'trend',label:'Trend'},
 {value:'choppy',label:'Choppy · RS > 85'}, {value:'noise',label:'Noise · RS > 85'}, {value:'unranked',label:'Unranked · RS > 85'},
]);
export function normalizeTierSelection(value='all'){
 const selected=new Set(String(value).toLowerCase().split(',').map(part=>part.trim()));
 const tiers=TIER_OPTIONS.filter(option=>selected.has(option.value)).map(option=>option.value);
 return selected.has('all')||!tiers.length||tiers.length===TIER_OPTIONS.length?'all':tiers.join(',');
}
export function toggleTier(value,tier){
 const current=normalizeTierSelection(value),selected=new Set(current==='all'?[]:current.split(','));
 if(selected.has(tier))selected.delete(tier);else selected.add(tier);
 return normalizeTierSelection([...selected].join(','));
}
export function tierSelectionLabel(value){
 const normalized=normalizeTierSelection(value);if(normalized==='all')return 'All qualifying';
 const names=normalized.split(',').map(tier=>TIER_OPTIONS.find(option=>option.value===tier).label.split(' · ')[0]);
 return names.length<=2?names.join(' + '):`${names.length} tiers`;
}
