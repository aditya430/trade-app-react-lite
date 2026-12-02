import SmartTable from './SmartTable.jsx';
import React,{createContext,useContext} from 'react';
import {createPortal} from 'react-dom';

// Views retain ownership of their data; the shared header needs no extra read.
export const RsDataContextTarget=createContext(undefined);

export function RotationExplanation(){
 return <details className="rsClassification"><summary>Why can a rising group show “Weakening”?</summary>
  <p>Rotation uses completed-session 20-session performance relative to the benchmark, and the change in that RS ratio over five sessions. It does not describe today’s price direction. Selecting 1, 5 or 20 sessions changes return and leadership comparisons; it does not change this rotation model.</p>
  <div className="tableWrap"><SmartTable tableId="RsDataContext:1"><thead><tr><th>Rotation label</th><th>20-session RS</th><th>Five-session RS momentum</th></tr></thead><tbody>
   <tr><td className="positive">Leading</td><td>Above 1 · outperforming</td><td>Positive · advantage growing</td></tr>
   <tr><td>Weakening</td><td>Above 1 · still outperforming</td><td>Negative · advantage shrinking</td></tr>
   <tr><td className="positive">Improving</td><td>Below 1 · still underperforming</td><td>Positive · recovering</td></tr>
   <tr><td className="negative">Lagging</td><td>Below 1 · underperforming</td><td>Negative · falling further behind</td></tr>
  </tbody></SmartTable></div><p>Neutral means RS is 1 or momentum is flat. Unavailable means required observations are missing. An industry can gain today while its completed-session relative advantage is shrinking. The separate 1–99 rating uses longer-term returns.</p>
 </details>;
}

export default function RsDataContext({data,rotation=false}){
 const target=useContext(RsDataContextTarget);
 if(!data)return null;
 const basis=<div className="scannerMetaLine" aria-label="Completed RS data basis"><b>Completed sessions · {data.as_of||data.end_date||'Date unavailable'}</b>
  {data.client_saved_at&&<span>Saved view · checking for updates</span>}
  {data.fresh===false&&<span className="negative">{data.expected_session?`Latest completed session: ${data.expected_session} · data pending`:'Check data coverage'}</span>}
  {rotation&&<span>Rotation: 20-session RS · five-session momentum</span>}
 </div>;
 return <>{target?createPortal(basis,target):target===undefined?basis:null}{rotation&&<RotationExplanation/>}</>;
}
