import test from 'node:test';
import assert from 'node:assert/strict';
import {closedRows,exitDateColumn,exitMonth,exitTimestamp,pnlColumn} from './closedTradeMonths.js';
test('exit dates use exchange months across UTC midnight and formatted labels',()=>{
 assert.equal(exitMonth('2026-10-31T20:00:00Z'),'2026-11');
 for(const value of ['2026-11-25','25 Nov 2026, 10:30 am','25/11/2026, 10:30:00','2026-11-25T10:30:00'])assert.equal(exitMonth(value),'2026-11',value);
 assert.equal(exitMonth('—'),'unknown');assert.equal(exitTimestamp('2026-11-25T10:30:00'),Date.parse('2026-11-25T10:30:00+05:30'));
});
test('all closed books filter and total after costs without using entry month',()=>{
 const rows=[{id:'old-entry',entry:'2026-09-01',exit:'2026-11-02',net:100},{id:'new-entry',entry:'2026-11-01',exit:'2026-11-01',net:-30},{id:'other',exit:'2026-10-31',net:900},{id:'unpriced',exit:'2026-11-03',net:null},{id:'unknown',net:5}];
 const options={dateValue:r=>r.exit,pnlValue:r=>r.net};
 const result=closedRows(rows,{...options,month:'2026-11'});
 assert.deepEqual(result.rows.map(r=>r.id),['unpriced','old-entry','new-entry']);assert.equal(result.pnl,70);assert.equal(result.priced,2);assert.equal(result.unpriced,1);
 assert.deepEqual(result.months,['2026-11','2026-10','unknown']);
 assert.equal(closedRows(rows,options).rows.at(-1).id,'unknown');assert.equal(closedRows(rows,{...options,month:'2025-01'}).rows.length,0);
});
test('closed date detection excludes exit reasons and execution prices',()=>{
 assert.equal(exitDateColumn(['Entry date','Exit price','Exit date','Net P&L']),2);
 assert.equal(exitDateColumn(['Exit reason','Exit premium','Net P&L']),-1);
 assert.equal(exitDateColumn(['Futures exit time','Total P&L']),0);
});
test('monthly totals use net P&L even when a legacy table shows gross first',()=>{
 assert.equal(pnlColumn(['Gross P&L ₹','P&L ₹']),1);
 assert.equal(pnlColumn(['Gross ₹','Costs ₹','Net ₹']),2);
 assert.equal(pnlColumn(['Realized net P&L','Unrealized net P&L','Total net P&L']),2);
 assert.equal(pnlColumn(['Gross P&L']),-1);
});
