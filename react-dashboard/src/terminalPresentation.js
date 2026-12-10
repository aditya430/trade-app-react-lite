export function setupPresentation(value,source){
 const id=typeof source==='string'?source:source?.id,text=String(value||''),state=text.toLowerCase();
 if(id==='emaScanner'&&/bounce$/i.test(text))return {label:text,tone:'green'};
 if(id==='emaScanner'&&/near\b/i.test(text))return {label:text,tone:/^below/i.test(text)?'sky':/^above/i.test(text)?'teal':/^at/i.test(text)?'violet':'sky'};
 if(state==='near 52w')return {label:'Near 52W',tone:'sky'};
 if(state==='near ath')return {label:'Near ATH',tone:'violet'};
 if(state==='forming flag')return {label:'Forming flag',tone:'violet'};
 if(state==='flag breakout')return {label:'Flag breakout',tone:'amber'};
 if(state==='breakout')return id==='athBreakout'?{label:'ATH breakout',tone:'teal'}:id==='high52Breakout'?{label:'52W breakout',tone:'green'}:{label:text,tone:'green'};
 return {label:text,tone:'neutral'};
}
export const scannerAccent=id=>({vcp:'violet',momentumLeaders:'amber',leaderPullback21:'teal',emaScanner:'teal',flagPole:'amber',high52Breakout:'sky',athBreakout:'violet',tightBaseBreakout:'green',ibrScanner:'sky',breakoutScanner:'green'})[id]||'neutral';
