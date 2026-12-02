import {test} from 'node:test';
import assert from 'node:assert/strict';
import {INDEX_CHOICES,indexDetailSections,indexOverviewSections,indexValueTone,directionalText,oiInterpretation} from './indexDetailData.js';
test('analysis offers Nifty, Bank Nifty and Sensex, without a fictitious Nifty 500 contract',()=>{
  assert.deepEqual(Object.values(INDEX_CHOICES).map(value=>value.symbol),['NIFTY','BANKNIFTY','SENSEX']);
});
test('all popup sections survive and missing observations remain unavailable',()=>{
  const sections=indexDetailSections({status:'Bullish',ltp:25000,column:'X',htf:{column:'O'}},{status:'not_started'});
  assert.equal(sections.length,8);
  const row=label=>sections.flatMap(section=>section.rows).find(([name])=>name===label)?.[1];
  assert.equal(row('Spot Price'),'25,000');assert.equal(row('EMA 9'),'—');assert.equal(row('Qualified'),'—');
  assert.equal(row('HTF Column'),'O');assert.equal(sections.find(section=>section.title.startsWith('Crossovers')).rows.length,0);
});
test('Sensex chain and technicals remain distinct from other index observations',()=>{
  const sections=indexDetailSections({}, {chain:{spot_price:82000,pcr:1.2,oi_narrative:'Test observation'},technicals:{ema_9:81900,rsi_14:65},oi_buildup:{support:[{strike:81000,put_oi:200000}]},confidence:{signal:'long',confidence:80}});
  assert.equal(sections[0].rows[0][1],'82,000');assert.equal(sections[1].narrative,'Test observation');
  assert.equal(sections[2].rows[0][1],'81,900');assert.equal(sections[6].rows[0][0],'Support 81,000');
});

test('overview keeps every non-PnF observation once and folds confidence into prices',()=>{
 const sections=indexDetailSections({column:'X'}, {confidence:{signal:'long',quality:'strong',confidence:75}});
 const overview=indexOverviewSections(sections),rows=overview.flatMap(section=>section.rows);
 assert.equal(overview.length,6);
 assert.equal(rows.filter(([label])=>label==='Confidence').length,1);
 assert.equal(rows.some(([label])=>label==='LTF Column'),false);
 assert.equal(rows.length,sections.filter(section=>!section.title.startsWith('Index PnF')).flatMap(section=>section.rows).length);
});
test('index colors represent explicit direction, signed movement and spot-vs-average context',()=>{
 assert.equal(indexValueTone('EMA 9','25,000',25100),'positive');
 assert.equal(indexValueTone('EMA 21','25,000',24900),'negative');
 assert.equal(indexValueTone('EMA 21','25,000',null),'');
 assert.equal(indexValueTone('Futures Change %','-0.5%',25000),'negative');
 assert.equal(indexValueTone('Market Bias','Bullish'),'positive');
 assert.equal(indexValueTone('LTF Column','O'),'negative');
 assert.equal(indexValueTone('RSI 14',75),'valueWarning');
 assert.equal(indexValueTone('Nearest Support','—'),'muted');
});

test('direction is readable with icons without doubling stored markers',()=>{
 assert.equal(directionalText('Strong bearish'),'Strong ▼ bearish');
 assert.equal(directionalText('Bullish price · bearish divergence'),'▲ Bullish price · ▼ bearish divergence');
 assert.equal(directionalText('▲ Bullish / ▼ Bearish'),'▲ Bullish / ▼ Bearish');
 assert.equal(directionalText('Neutral / unconfirmed'),'Neutral / unconfirmed');
 assert.equal(directionalText(0),0);
});
test('futures display preserves zero and signs percentage changes consistently',()=>{
 const rows=indexDetailSections({}, {chain:{futures_price:25123.45,futures_oi_change:0,futures_change_pct:-.4567,futures_contract:'NIFTY NOV FUT'}})[0].rows;
 assert.equal(rows.find(([key])=>key==='Futures OI Change')[1],'0');
 assert.equal(rows.find(([key])=>key==='Futures Change %')[1],'-0.46%');
 assert.equal(rows.find(([key])=>key==='Futures Contract')[1],'NIFTY NOV FUT');
 assert.equal(indexValueTone('Call OI Change','-2.5L'),'negative');
});
test('OI takeaway distinguishes agreement, conflict, neutral and unavailable evidence',()=>{
 const bull=oiInterpretation({market_bias:'bullish',pcr_bias:'bullish',pcr:1.2,nearest_support:25000,nearest_resistance:25500});
 assert.equal(bull.tone,'positive');assert.match(bull.takeaway,/agree/);assert.equal(bull.evidence.length,2);
 const bear=oiInterpretation({market_bias:'bearish',pcr_bias:'bearish'});
 assert.equal(bear.tone,'negative');assert.match(bear.takeaway,/Bearish/);
 const mixed=oiInterpretation({market_bias:'bullish',pcr_bias:'bearish'});
 assert.equal(mixed.tone,'valueWarning');assert.match(mixed.takeaway,/disagree/);
 assert.match(oiInterpretation({market_bias:'neutral',pcr_bias:'neutral'}).takeaway,/Neutral/);
 assert.match(oiInterpretation({market_bias:'bullish'}).takeaway,/incomplete/);
 assert.equal(oiInterpretation({}),null);
 assert.match(oiInterpretation({oi_narrative:'Old stored text'}).takeaway,/unavailable/);
});
