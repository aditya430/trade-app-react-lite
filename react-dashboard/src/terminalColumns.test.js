import test from 'node:test';import assert from 'node:assert/strict';
import {terminalColumns,terminalCell,terminalName,terminalNumber,insideBarFields,terminalSchemas,terminalDisplayValue,terminalNativeColumns} from './terminalColumns.js';
const keys=(id,rows=[])=>terminalColumns({source:{id,group:'cash',terminal:true},rows}).map(c=>c.key);
test('every visible scanner has its own stable ordered columns and shared RS',()=>{
 const ids=['vcp','momentumLeaders','leaderPullback21','emaScanner','tightBaseBreakout','ibrScanner','breakoutScanner','flagPole','high52Breakout','athBreakout'];
 assert.deepEqual(Object.keys(terminalSchemas).sort(),ids.toSorted());
 assert.equal(new Set(ids.map(id=>JSON.stringify(keys(id)))).size,ids.length);
 for(const id of ids){
  assert.equal(keys(id)[0],'rs_rating');
  assert.deepEqual(keys(id),keys(id,[{watchlist:{unrelated:'ignored',base_high:20,Status:'Different page'}}]));
  assert(!keys(id).some(key=>/rank|score|watchlists/.test(key)&&!(id==='vcp'&&key==='watchlist:VCP score')&&!(id==='momentumLeaders'&&key==='score')));
 }
 assert.deepEqual(keys('momentumLeaders'),['rs_rating','tier','score','price','change_pct','momentum_3m_pct','volume_10d_vs_avg_pct','range_10w_pct']);
});
test('VCP preserves its own analytical watchlist, with no generic momentum columns',()=>{
 const columns=terminalColumns({source:{group:'cash',id:'vcp'},rows:[]});
 for(const key of ['VCP score','Status','Pivot','Distance to pivot %','RVOL','5d range %','10d range %','20d range %','Weekly trend'])assert(keys('vcp').includes('watchlist:'+key));
 for(const key of ['momentum_3m_pct','volume_10d_vs_avg_pct','range_10w_pct','watchlist:DMA exit rule','watchlist:Data through','watchlist:Entry reference','watchlist:Set','watchlist:DMA value'])assert(!keys('vcp').includes(key));
 assert(terminalNativeColumns('vcp').some(c=>c.key==='watchlist:Data through'));
 assert(columns.find(c=>c.key==='watchlist:VCP score').numeric);
 assert.equal(terminalDisplayValue(0,columns.find(c=>c.key==='watchlist:VCP score')),'0');
 assert(columns.find(c=>c.key==='watchlist:Distance to pivot %').percent);
 assert(!columns.find(c=>c.key==='watchlist:Weekly trend').numeric);
 assert.equal(terminalCell({watchlist:{'Distance to pivot %':-11.5}},'watchlist:Distance to pivot %'),-11.5);
});
test('Tight Base and PnF expose different saved evidence, without entry fills or trading gates',()=>{
 for(const key of ['signal_date','signal_close','base_high','base_low','base_range_pct','volume_ratio','signal_gain_pct','sma50','sma200'])assert(keys('tightBaseBreakout').includes('watchlist:'+key));
 for(const key of ['side','pnf_breakout_type','momentum_trend','pnf_column','dtb_level','dbs_level','rvol','rsi_14','rsi_14_previous','rsi_trend','rsi_zone','rsi_crossover','rsi_divergence_label','rsi_divergence_rsi_delta','rsi_divergence_price_delta_pct','adx_14','dmi_plus_14','dmi_minus_14'])assert(keys('breakoutScanner').includes('watchlist:'+key));
 for(const id of ['tightBaseBreakout','breakoutScanner'])assert(!keys(id).some(key=>/entry_price|entry_check|eligibility|status|pnl/.test(key)));
 assert(!keys('breakoutScanner').includes('watchlist:base_high'));
 for(const key of ['momentum_3m_pct','volume_10d_vs_avg_pct','range_10w_pct'])assert(!keys('breakoutScanner').includes(key));
 assert(!keys('tightBaseBreakout').includes('volume_10d_vs_avg_pct'));
});
test('Inside Bar retains candle evidence and its analytical watchlist, without generic momentum fields',()=>{
 for(const key of ['mother_high','mother_low','child_high','child_low','setup_basis','side','rsi_at_entry','rvol_at_entry','rvol_tod_at_entry'])assert(keys('ibrScanner').includes('watchlist:'+key));
 for(const key of ['mother_date','child_date','child_open','child_close','mother_open','mother_close','nested_count','inside_dates','data_through','futures_contract','entry_trigger_long','entry_trigger_short','entry_trigger','stop_price','stop_long','stop_short','risk_pct','lots_per_trade','lot_size']){
  assert(!keys('ibrScanner').includes('watchlist:'+key));
  assert(insideBarFields.some(c=>c.key==='watchlist:'+key),'Popup lost '+key);
 }
 assert(!keys('ibrScanner').some(key=>/status|entry_check|momentum_3m_pct|volume_10d_vs_avg_pct|range_10w_pct/.test(key)));
 assert(insideBarFields.find(c=>c.key==='watchlist:child_high').numeric);
});
test('Terminal aliases stay local and Momentum Leaders omits the Watchlists column',()=>{
 const naming={scanner:()=> 'Research label'};
 assert.equal(terminalName({id:'ibrScanner',name:'Inside Bar',terminal:true},naming),'Inside Bar');
 assert.equal(terminalName({id:'ibrScanner',name:'Inside Bar'},naming),'Research label');
 assert(!keys('momentumLeaders').includes('watchlists'));
});
test('fixed precision, percentage signs, ratios and missing fields display consistently',()=>{
 assert.equal(terminalNumber(-11.5),'-11.50');assert.equal(terminalNumber(10.6),'10.60');
 assert.equal(terminalNumber(null),'—');assert.equal(terminalNumber(0),'0.00');
 assert.equal(terminalDisplayValue(-11.5,{numeric:true,percent:true,signed:true}),'-11.50%');
 assert.equal(terminalDisplayValue('10.6%',{numeric:true,percent:true,signed:true}),'+10.60%');
 assert.equal(terminalDisplayValue(1.5,{numeric:true,suffix:'×'}),'1.50×');
 assert.equal(terminalDisplayValue(null,{numeric:true,suffix:'×'}),'—');
 assert.equal(terminalDisplayValue(false,{}),'No');
});

test('Flag & Pole shows saved pole, pullback and age evidence without trading columns',()=>{
 assert.match(terminalSchemas.flagPole.description,/prior 20-session low/);
 for(const key of ['rs_rating','watchlist:Flag status','price','watchlist:Pole gain %','watchlist:Pullback %','watchlist:Peak age','watchlist:Flag high','watchlist:Flag low','watchlist:High date'])assert(keys('flagPole').includes(key));
 for(const key of ['entry','stop','target','momentum_3m_pct','volume_10d_vs_avg_pct','range_10w_pct'])assert(!keys('flagPole').includes(key));
});

test('high breakouts keep their own levels and visible history coverage',()=>{
 assert(keys('high52Breakout').includes('watchlist:High status'));
 assert(keys('high52Breakout').includes('watchlist:Screening high'));
 assert(terminalNativeColumns('high52Breakout').some(c=>c.key==='watchlist:Prior 52-week high'));
 assert(keys('athBreakout').includes('watchlist:High status'));
 assert(terminalNativeColumns('athBreakout').some(c=>c.key==='watchlist:Prior saved high'));
 assert(keys('athBreakout').includes('watchlist:History from'));
 assert(keys('athBreakout').includes('watchlist:History sessions'));
 assert.match(terminalSchemas.athBreakout.note,/lifetime ATH is unverified/);
 for(const id of ['high52Breakout','athBreakout'])assert(!keys(id).some(k=>/entry|stop|target|score/.test(k)));
});


test('Leader Pullback keeps the saved EMA touch and reclaim evidence without paper-book fields',()=>{
 const columns=keys('leaderPullback21');
 for(const key of ['rs_rating','signal_date','signal_close','ema21','prior_high','from_high_pct','sma50','sma200','touch_dates'])assert(columns.includes(key==='rs_rating'?key:'watchlist:'+key));
 assert(terminalNativeColumns('leaderPullback21').some(c=>c.key==='watchlist:high_52w'));
 assert(!columns.some(k=>/entry|stop|target|status|pnl|rank|score|contract/.test(k)));
 assert.match(terminalSchemas.leaderPullback21.note,/independent of paper fills/);
});


test('combined latest saved timestamps use India display time without changing sort evidence',()=>{
 const column={datetime:true};
 assert.match(terminalDisplayValue('2026-12-09T12:30:00Z',column),/09.*Dec.*2026.*06:00/i);
 assert.equal(terminalDisplayValue('invalid',column),'—');
});
