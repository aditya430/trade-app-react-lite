// Display calculations only. No execution rules, requests, timers or global candle caches.
import {ema,rsi,atr,dmi,finite} from './chartStudies.js';
import {createStudyStream,STREAM_STUDIES} from './displayStudyStream.js';
export const STUDIES=Object.freeze({
 ema:{name:'EMA',group:'Price overlays',defaults:{period:21}},sma:{name:'SMA',group:'Price overlays',defaults:{period:50}},wma:{name:'WMA',group:'Price overlays',defaults:{period:21}},
 bb:{name:'Bollinger Bands',group:'Price overlays',defaults:{period:20,multiplier:2}},keltner:{name:'Keltner Channels',group:'Price overlays',defaults:{period:20,atrPeriod:10,multiplier:2}},donchian:{name:'Donchian Channels',group:'Price overlays',defaults:{period:20}},
 psar:{name:'Parabolic SAR',group:'Price overlays',defaults:{step:.02,maximum:.2}},supertrend:{name:'Supertrend',group:'Price overlays',defaults:{period:10,multiplier:3}},vwap:{name:'Session VWAP',group:'Price overlays',defaults:{}},
 volume:{name:'Volume + average',group:'Oscillators',defaults:{period:20}},rsi:{name:'RSI',group:'Oscillators',defaults:{period:14}},macd:{name:'MACD',group:'Oscillators',defaults:{fast:12,slow:26,signal:9}},atr:{name:'ATR',group:'Oscillators',defaults:{period:14}},atrpct:{name:'ATR %',group:'Oscillators',defaults:{period:14}},adx:{name:'ADX / DMI',group:'Oscillators',defaults:{period:14}},
 stochastic:{name:'Stochastic',group:'Oscillators',defaults:{period:14,k:3,d:3}},stochrsi:{name:'Stochastic RSI',group:'Oscillators',defaults:{period:14,smooth:14,k:3,d:3}},cci:{name:'CCI',group:'Oscillators',defaults:{period:20}},williams:{name:'Williams %R',group:'Oscillators',defaults:{period:14}},roc:{name:'ROC %',group:'Oscillators',defaults:{period:12}},rvol:{name:'RVOL',group:'Oscillators',defaults:{period:20}},
});
export const period=value=>Math.min(500,Math.max(1,Math.round(Number(value)||14)));
export function cleanStudies(value){
 const seen=new Set();return (Array.isArray(value)?value:[]).slice(0,12).filter(s=>s&&STUDIES[s.type]&&typeof s.id==='string'&&s.id.length<=64&&!seen.has(s.id)&&seen.add(s.id)).map(s=>({id:s.id,type:s.type,enabled:s.enabled!==false,params:Object.fromEntries(Object.entries(STUDIES[s.type].defaults).map(([key,defaultValue])=>{const raw=Number(s.params?.[key]),n=Number.isFinite(raw)&&raw>0&&raw<=500?raw:defaultValue;return [key,['multiplier','step','maximum'].includes(key)?n:period(n)];}))}));
}
export const studyName=s=>`${STUDIES[s.type]?.name||s.type}${Object.values(s.params||{}).length?` (${Object.values(s.params).join(', ')})`:''}`;
export const newStudy=type=>({id:`${type}-${globalThis.crypto?.randomUUID?.()||Date.now()+'-'+Math.random().toString(36).slice(2)}`,type,enabled:true,params:{...STUDIES[type].defaults}});
export function sma(values,n){n=period(n);let sum=0,count=0;return values.map((raw,i)=>{const v=finite(raw),old=i>=n?finite(values[i-n]):null;if(v!=null){sum+=v;count++;}if(old!=null){sum-=old;count--;}return i>=n-1&&count===n?sum/n:null;});}
export function extrema(values,n,maximum=true){
 n=period(n);const queue=[];let head=0,valid=0;
 return values.map((raw,i)=>{const v=finite(raw);if(v!=null)valid++;if(i>=n&&finite(values[i-n])!=null)valid--;while(head<queue.length&&queue[head]<=i-n)head++;
  if(v!=null){while(queue.length>head&&(maximum?values[queue.at(-1)]<=v:values[queue.at(-1)]>=v))queue.pop();queue.push(i);}
  if(head>1000){queue.splice(0,head);head=0;}return i>=n-1&&valid===n?values[queue[head]]:null;});
}
export function wma(values,n){n=period(n);let sum=0,weighted=0,valid=0;return values.map((raw,i)=>{const v=finite(raw),old=i>=n?finite(values[i-n]):null;weighted-=sum;weighted+=(v??0)*n;sum+=(v??0)-(old??0);if(v!=null)valid++;if(old!=null)valid--;return i>=n-1&&valid===n?weighted/(n*(n+1)/2):null;});}
export function sessionVwap(rows){let day='',pv=0,volume=0,missing=false;return rows.map(r=>{const at=Date.parse(r.time),d=Number.isFinite(at)?new Date(at+19800000).toISOString().slice(0,10):String(r.time).slice(0,10);if(d!==day){day=d;pv=0;volume=0;missing=false;}const v=finite(r.volume);if(v==null||v<0){missing=true;return null;}if(v>0){pv+=(r.high+r.low+r.close)/3*v;volume+=v;}return !missing&&volume>0?pv/volume:null;});}
export function supertrend(rows,n,multiplier){const ranges=atr(rows,n);let upper=null,lower=null,previous=null,up=true;
 return rows.map((r,i)=>{if(ranges[i]==null)return null;const mid=(r.high+r.low)/2,u=mid+multiplier*ranges[i],l=mid-multiplier*ranges[i],prev=rows[i-1]?.close;
  const nextU=upper==null||u<upper||prev>upper?u:upper,nextL=lower==null||l>lower||prev<lower?l:lower;
  if(previous==null)up=r.close>=mid;else if(previous===upper)up=r.close>nextU;else up=r.close>=nextL;
  upper=nextU;lower=nextL;previous=up?lower:upper;return previous;});}
export function parabolic(rows,step,maximum){let up=true,sar=null,extreme=null,af=step;return rows.map((r,i)=>{
 if(i===0){sar=r.low;extreme=r.high;return null;}if(i===1){up=r.close>=rows[0].close;sar=up?Math.min(rows[0].low,r.low):Math.max(rows[0].high,r.high);extreme=up?Math.max(rows[0].high,r.high):Math.min(rows[0].low,r.low);return sar;}
 sar+=af*(extreme-sar);sar=up?Math.min(sar,rows[i-1].low,rows[i-2].low):Math.max(sar,rows[i-1].high,rows[i-2].high);
 if(up&&r.low<sar||!up&&r.high>sar){up=!up;sar=extreme;extreme=up?r.high:r.low;af=step;}else if(up&&r.high>extreme||!up&&r.low<extreme){extreme=up?r.high:r.low;af=Math.min(maximum,af+step);}return sar;});}

export function computeStudy(rows,source){
 const s=cleanStudies([source])[0];if(!s)return null;const p=s.params,n=p.period,closes=rows.map(r=>finite(r.close)),volumes=rows.map(r=>finite(r.volume)),type=s.type;
 let values={},reason=null;
 if(['ema','sma','wma'].includes(type))values={main:({ema,sma,wma}[type])(closes,n)};
 if(type==='rsi')values={main:rsi(rows,n)};
 if(type==='atr'||type==='atrpct'){const a=atr(rows,n);values={main:type==='atr'?a:a.map((v,i)=>v==null||!closes[i]?null:v/closes[i]*100)};}
 if(type==='adx'){const a=dmi(rows,n);values={main:a.adx,plus:a.plus,minus:a.minus};}
 if(type==='macd'){const fast=ema(closes,p.fast),slow=ema(closes,p.slow),main=fast.map((v,i)=>v==null||slow[i]==null?null:v-slow[i]),signal=ema(main,p.signal);values={main,signal,histogram:main.map((v,i)=>v==null||signal[i]==null?null:v-signal[i])};}
 if(type==='bb'){const mid=sma(closes,n),squares=sma(closes.map(v=>v==null?null:v*v),n),sd=mid.map((v,i)=>v==null?null:Math.sqrt(Math.max(0,squares[i]-v*v)));values={main:mid,upper:mid.map((v,i)=>v==null?null:v+p.multiplier*sd[i]),lower:mid.map((v,i)=>v==null?null:v-p.multiplier*sd[i])};}
 if(type==='keltner'){const mid=ema(closes,n),a=atr(rows,p.atrPeriod);values={main:mid,upper:mid.map((v,i)=>v==null||a[i]==null?null:v+p.multiplier*a[i]),lower:mid.map((v,i)=>v==null||a[i]==null?null:v-p.multiplier*a[i])};}
 if(['donchian','stochastic','williams'].includes(type)){const high=extrema(rows.map(r=>r.high),n),low=extrema(rows.map(r=>r.low),n,false),raw=high.map((v,i)=>v==null||low[i]==null?null:v===low[i]?null:(closes[i]-low[i])/(v-low[i])*100);
  if(type==='donchian')values={upper:high,lower:low,main:high.map((v,i)=>v==null||low[i]==null?null:(v+low[i])/2)};
  else if(type==='williams')values={main:raw.map(v=>v==null?null:v-100)};else{const k=sma(raw,p.k);values={main:k,signal:sma(k,p.d)};}}
 if(type==='stochrsi'){const a=rsi(rows,n),high=extrema(a,p.smooth),low=extrema(a,p.smooth,false),raw=a.map((v,i)=>v==null||high[i]==null||low[i]==null||high[i]===low[i]?null:(v-low[i])/(high[i]-low[i])*100),k=sma(raw,p.k);values={main:k,signal:sma(k,p.d)};}
 if(type==='cci'){const typical=rows.map(r=>(r.high+r.low+r.close)/3),means=sma(typical,n);values={main:typical.map((v,i)=>{if(means[i]==null)return null;let sum=0;for(let j=i-n+1;j<=i;j++)sum+=Math.abs(typical[j]-means[i]);const dev=sum/n;return dev?(v-means[i])/(.015*dev):null;})};}
 if(type==='roc')values={main:closes.map((v,i)=>i<n||v==null||!closes[i-n]?null:(v/closes[i-n]-1)*100)};
 if(type==='psar')values={main:parabolic(rows,p.step,p.maximum)};
 if(type==='supertrend')values={main:supertrend(rows,n,p.multiplier)};
 if(type==='vwap')values={main:sessionVwap(rows)};
 if(type==='volume')values={histogram:volumes,main:sma(volumes,n)};
 if(type==='rvol'){const average=sma(volumes,n);values={main:volumes.map((v,i)=>i<n||v==null||!(average[i-1]>0)?null:v/average[i-1])};}
 if(['volume','rvol','vwap'].includes(type)&&!volumes.some(v=>v>0))reason='Comparable traded volume is unavailable for this instrument';
 if(!reason&&!Object.values(values).some(a=>a.some(v=>v!=null&&Number.isFinite(v))))reason='More completed history or a non-flat range is required';
 return {values,reason,overlay:STUDIES[type].group==='Price overlays',title:studyName(s)};
}

export function candleFingerprint(rows){let hash=2166136261;for(const row of rows){const str=[row.time,row.open,row.high,row.low,row.close,row.volume].join('|');for(let j=0;j<str.length;j++){hash^=str.charCodeAt(j);hash=Math.imul(hash,16777619);}}return `${rows.length}:${hash>>>0}`;}
const barSignature=row=>[row.time,row.open,row.high,row.low,row.close,row.volume].join('|');
export function createStudyCalculator(){
 let signatures=[],cache=new Map();
 return {compute(rows,studies){
  const next=rows.map(barSignature);let changed=0;while(changed<Math.min(next.length,signatures.length)&&next[changed]===signatures[changed])changed++;
  const unchanged=changed===next.length&&next.length===signatures.length,active=cleanStudies(studies).filter(s=>s.enabled),keep=new Set(),computedKeys=new Set();
  const result=active.map(s=>{
   const key=JSON.stringify([s.type,s.params]);keep.add(key);let record=cache.get(key);
   if(!record||!unchanged&&!computedKeys.has(key)){
    const tail=record&&changed>=signatures.length-1&&rows.length>=signatures.length&&signatures.length>0;
    let computed,stream=record?.stream;
    if(tail&&stream){
     if(changed===signatures.length-1)stream.rewind();
     const values=Object.fromEntries(Object.entries(record.result.values).map(([name,data])=>[name,data.slice(0,changed)]));
     for(let i=changed;i<rows.length;i++){const point=stream.step(rows,i);for(const [name,data] of Object.entries(values))data.push(point[name]??null);}
     computed={...record.result,values};
    }else if(tail&&!STREAM_STUDIES.has(s.type)){
     // Finite-window studies need only their warm-up window and changed bars.
     const warmup=(s.params.period||1)+(s.params.k||0)+(s.params.d||0)+2,start=Math.max(0,changed-warmup),part=computeStudy(rows.slice(start),s);
     computed={...part,values:Object.fromEntries(Object.entries(part.values).map(([name,data])=>[name,[...record.result.values[name].slice(0,changed),...data.slice(changed-start)]]))};
    }else{
     computed=computeStudy(rows,s);stream=STREAM_STUDIES.has(s.type)?createStudyStream(s):null;
     if(stream)for(let i=0;i<rows.length;i++)stream.step(rows,i,i===rows.length-1);
    }
    const hasValues=Object.values(computed.values).some(a=>a.some(v=>v!=null&&Number.isFinite(v)));
    computed.reason=['volume','rvol','vwap'].includes(s.type)&&!rows.some(r=>finite(r.volume)>0)?'Comparable traded volume is unavailable for this instrument':hasValues?null:'More completed history or a non-flat range is required';
    record={result:computed,stream};cache.set(key,record);
   }
   computedKeys.add(key);return {id:s.id,...record.result};
  });
  signatures=next;for(const key of cache.keys())if(!keep.has(key))cache.delete(key);return result;
 },clear(){cache.clear();signatures=[];},get size(){return cache.size;}};
}
