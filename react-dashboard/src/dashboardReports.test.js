import test from 'node:test';
import assert from 'node:assert/strict';
import {smartMoneyOverviewReport,indexDetailsReport} from './dashboardReports.js';

test('Smart Money PDF includes every confirmed row beyond preview and distinct daily studies',()=>{
 const futures=Object.fromEntries(Array.from({length:24},(_,i)=>['FULL'+i,{status:'confirmed',label:'Possible long buildup',direction:'bullish',price_change_pct:2,oi_change_pct:7,checks:[{label:'RVOL confirmation',passed:true}]}]));
 futures.PENDING={status:'detected',label:'Possible short buildup'};
 const options=Array.from({length:23},(_,i)=>({symbol:'OPT'+i,status:'confirmed',contract:'Exact monthly '+i,option_type:'CE',strike:100.5,volume:0,oi:50,volume_unit:'units',oi_unit:'units'}));
 options.push({symbol:'WARMING',status:'detected'});
 const data={config:{symbols:Object.keys(futures)},settings:{collection_enabled:true},diagnostics:{status:'blocked',reason:'Coverage below 99%',as_of:'2026-11-13',futures,intelligence:{options},diagnostics:[{symbol:'FULL0',diagnostics:[{candidate:true,confirmed:true,direction:'bullish',checks:[],coverage:.8,score:90}]}]}};
 const original=JSON.stringify(data),r=smartMoneyOverviewReport(data),sections=r.groups[0].sections;
 assert.equal(sections.find(s=>s.title.startsWith('Confirmed futures positioning')).rows.length,24);
 assert.equal(sections.find(s=>s.title.startsWith('Confirmed options')).rows.length,23);
 assert.equal(sections.find(s=>s.title.startsWith('Daily accumulation')).rows.length,1);
 const all=JSON.stringify(r);assert.ok(all.includes('FULL23')&&all.includes('OPT22'));
 assert.ok(!all.includes('WARMING')&&!all.includes('PENDING'));
 assert.ok(all.includes('Coverage below 99%')&&all.includes('100.50'));
 assert.equal(JSON.stringify(data),original);
});

test('Index PDF includes all indices, all sections and full narratives independently of the visible tab',()=>{
 const spec=indexDetailsReport({keys:['nifty50','banknifty','sensex'],snapshots:{nifty50:{status:'ok',updated_at:'2026-11-13T10:00:00+05:30',
  chain:{spot_price:25000,futures_price:25050,futures_oi_change:0,futures_change_pct:-.5,oi_narrative:'Full OI narrative, including <literal> symbols.',support_levels:[24500]},
  technicals:{timeframe:'5m',ema_9:24900,ema_21:24800,ema_50:24000,ema_100:23000,ema_200:22000,vwap:24990,rsi_14:65,adx_14:28,reasons:['Technical reason preserved']},
  confidence:{signal:'long',confidence:80,reasons:['Confidence reason preserved']},
  divergence:[{timeframe:'4h',price_trend:'up',chain_bias:'bullish',divergence_label:'divergence',volume_confirmation:true}],
  oi_buildup:{support:[{strike:24500,put_oi:150000}],resistance:[{strike:25500,call_oi:200000}]}},
  banknifty:{status:'not_started',reason:'Bank Nifty chain unavailable'}},
  market:{market:{pnf_gates:{nifty50:{updated_at:'2026-11-13T10:00:00+05:30',column:'X',qualified:false,htf:{timeframe:'15m',pnf_ema:24678,pnf_supertrend:24567,column:'O'}},sensex:{ltp:82000}}}},
  errors:{sensex:'Sensex fetch failed; saved context only'}});
 assert.equal(spec.groups.length,3);
 for(const group of spec.groups){
  assert.equal(group.sections.length,9);
  for(const part of ['Prices','OI Analysis','EMA Status','Volume Divergence','OI Buildup','Crossovers','LTF','HTF','Additional'])assert.ok(group.sections.some(s=>s.title.startsWith(part)),part);
 }
 const all=JSON.stringify(spec);
 for(const value of ['Full OI narrative','Technical reason preserved','Confidence reason preserved','24678','24567','15m','Sensex fetch failed','Bank Nifty chain unavailable','82,000'])assert.ok(all.includes(value),value);
 const prices=spec.groups[0].sections[0].rows;
 assert.equal(prices.find(r=>r[0].text==='Futures OI Change')[1].text,'0');
 assert.equal(prices.find(r=>r[0].text==='Futures Change %')[1].tone,'negative');
 assert.ok(spec.groups[1].warnings.length>0&&spec.groups[2].warnings.length>0);
 assert.equal(indexDetailsReport({keys:['banknifty'],snapshots:{},market:null}).groups.length,1);
});
