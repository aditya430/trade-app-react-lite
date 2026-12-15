import test from 'node:test';
import assert from 'node:assert/strict';
import {createElement as h} from 'react';
import {isPnlColumn,pnlAmount,emphasizePnlCells} from './tablePnl.js';

test('all P&L columns share presentation without treating costs or prices as profit',()=>{
 for(const label of ['P&L ₹','Net P&L (₹)','F P&L (₹)','Hedged P&L','Gross P/L','Unrealized PnL','Daily P&L','Gross ₹','Net ₹','Realized (INR)','P&L pts'])assert.equal(isPnlColumn(label),true,label);
 for(const label of ['Entry price','Net exposure ₹','Costs ₹','Stop','RS','Profit factor','Max loss ₹','Return %'])assert.equal(isPnlColumn(label),false,label);
});
test('amounts retain their sign and missing values never become zero',()=>{
 for(const [value,expected] of [[1200.5,1200.5],['₹1,20,000',120000],['₹−1,200.50',-1200.5],['(₹1,200)',-1200],['INR +1200',1200],['₹0',0],['100 · last observed',100],[null,null],['—',null],['Unavailable',null],[false,null],[NaN,null],[Infinity,null]])assert.equal(pnlAmount(value),expected,String(value));
});
test('display wrappers, saved quotes and valuation components use their primary amount',()=>{
 const Component=()=>null;
 assert.equal(pnlAmount(h('td',{'data-sort-value':-500},h('strong',null,'₹500'))),-500);
 assert.equal(pnlAmount(h('td',null,'₹1,000',h('small',null,' · 2/3 priced'))),1000);
 assert.equal(pnlAmount(h('td',null,'—',h('small',null,'3 priced'))),null);
 assert.equal(pnlAmount(h('td',null,[h(Component,{key:'value',summary:{amount:-80}}),h('small',{key:'note'},'Saved')])), -80);
 assert.equal(pnlAmount(h(Component,{summary:{amount:null}})),null);
 assert.equal(pnlAmount(h(Component,{value:0})),0);
});
test('weekly option cells gain sign styling without changing values, handlers or sort data',()=>{
 const click=()=>{},cells=[h('td',{key:'symbol'},'TEST'),h('td',{key:'pnl',className:'pos',onClick:click,'data-sort-value':-250},'-250')];
 const styled=emphasizePnlCells(cells,['Symbol','P&L ₹']);
 assert.equal(styled[0],cells[0]);assert.equal(styled[1].props['data-pnl-tone'],'negative');
 assert.equal(styled[1].props.children,'-250');assert.equal(styled[1].props['data-sort-value'],-250);
 assert.equal(styled[1].props.onClick,click);assert.equal(cells[1].props['data-pnl-tone'],undefined);
 for(const [value,tone] of [[10,'positive'],[0,'positive'],[-10,'negative'],['—','unavailable']])assert.equal(emphasizePnlCells([h('td',null,value)],['Net P&L'])[0].props['data-pnl-tone'],tone);
});
test('spanning totals and plain accounting comparisons are styled in their original column positions',()=>{
 const totals=emphasizePnlCells([h('td',{colSpan:2},'Total'),h('td',null,'₹−500')],['Symbol','Quantity','Net P&L ₹']);
 assert.equal(totals[0].props['data-pnl-tone'],undefined);assert.equal(totals[1].props['data-pnl-tone'],'negative');
 const comparison=emphasizePnlCells([h('td',null,'Net P&L ₹'),h('td',null,'100'),h('td',null,'-200')],['Field','Saved','Proposed']);
 assert.equal(comparison[0].props['data-pnl-tone'],undefined);assert.equal(comparison[1].props['data-pnl-tone'],'positive');assert.equal(comparison[2].props['data-pnl-tone'],'negative');
 const costs=emphasizePnlCells([h('td',null,'Costs ₹'),h('td',null,'100')],['Field','Saved']);
 assert.ok(costs.every(cell=>cell.props['data-pnl-tone']===undefined));
});
