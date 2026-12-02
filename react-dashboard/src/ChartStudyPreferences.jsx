import React,{createContext,useContext,useEffect,useMemo,useRef,useState} from 'react';
const Context=createContext(null);
const empty=()=>({studies:[],presets:{}});
export const useStudyPreferences=()=>useContext(Context);
export function ChartStudyPreferencesProvider({userId,apiFetch,children}){
 const key=`chart-studies:v1:${userId}`,readPending=()=>{try{return JSON.parse(localStorage.getItem(key+':pending')||'{}');}catch{return {}; }},read=()=>{try{return JSON.parse(localStorage.getItem(key)||'{}');}catch{return {};}};
 const [profiles,setProfiles]=useState(read),[error,setError]=useState(''),loaded=useRef(false),loading=useRef(null),pending=useRef(new Map(Object.entries(readPending()))),inFlight=useRef(null),saving=useRef(false),alive=useRef(true),touched=useRef(new Set(Object.keys(readPending()))),state=useRef(profiles);state.current=profiles;
 useEffect(()=>{alive.current=true;return()=>{alive.current=false;};},[]);
 const publish=next=>{if(!alive.current)return;state.current=next;setProfiles(next);try{localStorage.setItem(key,JSON.stringify(next));}catch{}};
 const persistPending=()=>{try{localStorage.setItem(key+':pending',JSON.stringify({...inFlight.current,...Object.fromEntries(pending.current)}));}catch{}};
 const load=()=>{if(loaded.current||loading.current||!userId)return;loading.current=apiFetch('/me/chart-preferences').then(data=>{loaded.current=true;const remote=data.profiles||{},local=Object.fromEntries([...touched.current].map(k=>[k,state.current[k]]));publish({...state.current,...remote,...local});setError('');if(pending.current.size)void flush();}).catch(()=>{loaded.current=true;if(alive.current)setError('Settings saved on this device; account sync unavailable');}).finally(()=>{loading.current=null;});};
 const flush=async()=>{if(saving.current)return;saving.current=true;try{while(alive.current&&pending.current.size){const [profile,settings]=pending.current.entries().next().value;pending.current.delete(profile);inFlight.current={[profile]:settings};persistPending();try{await apiFetch('/me/chart-preferences',{method:'PATCH',headers:{'Content-Type':'application/json'},body:JSON.stringify({profile,settings}),invalidateSnapshots:false});inFlight.current=null;persistPending();if(alive.current)setError('');}catch{if(!pending.current.has(profile))pending.current.set(profile,settings);inFlight.current=null;persistPending();if(alive.current)setError('Settings saved on this device; retry account sync');break;}}}finally{saving.current=false;}};
 const value={profiles,error,load,settings:profile=>profiles[profile]||empty(),edit(profile,settings){touched.current.add(profile);publish({...state.current,[profile]:settings});pending.current.set(profile,settings);persistPending();void flush();},retry:()=>{if(pending.current.size)void flush();else{loaded.current=false;load();}}};
 return <Context.Provider value={value}>{children}</Context.Provider>;
}
