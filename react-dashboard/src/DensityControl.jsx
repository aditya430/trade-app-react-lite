import React,{useState} from 'react';
export const DENSITY_KEY='trade-app-density-v1';
export const densityValue=value=>value==='comfortable'?'comfortable':'compact';
let saved='compact';try{saved=densityValue(localStorage.getItem(DENSITY_KEY));}catch{}
if(typeof document!=='undefined')document.documentElement.dataset.density=saved;
export default function DensityControl(){
 const [value,setValue]=useState(saved);
 return <label className="appearanceControl"><span>Density</span><select aria-label="App display density" value={value} onChange={event=>{const next=densityValue(event.target.value);setValue(next);document.documentElement.dataset.density=next;try{localStorage.setItem(DENSITY_KEY,next);}catch{}}}><option value="compact">Compact</option><option value="comfortable">Comfortable</option></select></label>;
}
