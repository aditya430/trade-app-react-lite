export const paneLimits=view=>view==='positions'?{min:28,max:58,initial:36}:{min:55,max:82,initial:74};
export function paneShare(value,view){const {min,max,initial}=paneLimits(view),n=value==null||value===''?NaN:Number(value);return Number.isFinite(n)?Math.min(max,Math.max(min,n)):initial;}
export function readPaneShare(storage,key,view){try{return paneShare(storage?.getItem(key),view);}catch{return paneLimits(view).initial;}}
export function keyboardPaneShare(current,key,view){const {min,max,initial}=paneLimits(view);return key==='ArrowLeft'?paneShare(current-2,view):key==='ArrowRight'?paneShare(current+2,view):key==='Home'?min:key==='End'?max:key==='Enter'?initial:null;}
