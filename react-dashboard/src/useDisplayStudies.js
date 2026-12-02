import {useEffect,useRef,useState} from 'react';
import {useStudyPreferences} from './ChartStudyPreferences.jsx';
// Shared settings are loaded only after a chart is actually mounted.
export function useDisplayStudies(target){
 const context=useStudyPreferences(),renderer=useRef(null),[issues,setIssues]=useState([]),profile=target?.profile||'stock';
 const studies=context?.profiles?.[profile]?.studies||[],signature=JSON.stringify(studies);
 useEffect(()=>{if(target&&context)context.load();},[!!target]);
 useEffect(()=>{
  if(!target?.rows||!context)return;let active=true;
  const chart=target.chartRef?.current||target.chart?.();
  if(!chart)return;
  if(!studies.some(s=>s.enabled!==false)){renderer.current?.value.clear();renderer.current=null;setIssues([]);return;}
  import('./displayStudyRenderer.js').then(({createStudyRenderer})=>{if(!active)return;if(renderer.current?.chart!==chart){renderer.current?.value.clear();renderer.current={chart,value:createStudyRenderer(chart)};}setIssues(renderer.current.value.update(target.rows,studies,target.identity));});
  return()=>{active=false;};
 },[target?.rows,target?.identity,target?.chartRef,signature,!!context]);
 useEffect(()=>()=>{renderer.current?.value.clear();renderer.current=null;},[]);
 return issues.filter(v=>v.reason);
}
