import React,{useSyncExternalStore} from 'react';
import {THEMES,THEME_KEY,readTheme,applyTheme,nextThemeBoundary} from './appearance.js';
import DensityControl from './DensityControl.jsx';
let storage;try{storage=window.localStorage;}catch{}
applyTheme(readTheme(storage),document.documentElement);
const subscribers=new Set();let timer;
const publish=()=>{for(const callback of subscribers)callback();};
const schedule=()=>{clearTimeout(timer);if(readTheme(storage)==='auto'&&!document.hidden)timer=setTimeout(refresh,nextThemeBoundary());};
const refresh=()=>{applyTheme(readTheme(storage),document.documentElement);publish();schedule();};
const onStorage=event=>{if(event.key===THEME_KEY||event.key===null)refresh();};
const onVisible=()=>{if(!document.hidden)refresh();};
const onAppearance=()=>{publish();schedule();};
const subscribe=callback=>{
 subscribers.add(callback);if(subscribers.size===1){window.addEventListener('app-appearance',onAppearance);window.addEventListener('storage',onStorage);document.addEventListener('visibilitychange',onVisible);window.addEventListener('focus',onVisible);schedule();}
 return()=>{subscribers.delete(callback);if(!subscribers.size){clearTimeout(timer);window.removeEventListener('app-appearance',onAppearance);window.removeEventListener('storage',onStorage);document.removeEventListener('visibilitychange',onVisible);window.removeEventListener('focus',onVisible);}};
};
export function ThemeControl(){
 const theme=useSyncExternalStore(subscribe,()=>document.documentElement.dataset.themePreference||'auto');
 return <><label className="appearanceControl"><span>Theme</span><select aria-label="App color theme" title={theme==='auto'?'Daily colours follow the India calendar; choose a colour to override.':'Saved colour choice'} value={theme} onChange={event=>{applyTheme(event.target.value,document.documentElement,storage);window.dispatchEvent(new Event('app-appearance'));}}>{Object.entries(THEMES).map(([value,label])=><option value={value} key={value}>{label}</option>)}</select></label><DensityControl/></>;
}
