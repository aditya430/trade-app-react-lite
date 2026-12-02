import test from 'node:test';
import assert from 'node:assert/strict';
import {performanceRows,performanceBar} from './groupPerformanceData.js';
test('sorts returns descending, retains unavailable groups, and searches by sector',()=>{
 const rows=[{name:'B',return_pct:-3,sector:'Health'},{name:'A',return_pct:1,sector:'Finance'},{name:'C',return_pct:null,sector:'Health'}];
 assert.deepEqual(performanceRows(rows).rows.map(r=>r.name),['A','B','C']);
 assert.deepEqual(performanceRows(rows,'HEALTH').rows.map(r=>r.name),['B','C']);
 assert.equal(rows[0].name,'B');
});
test('collapsed rankings preserve leaders and laggards and can reveal every middle group',()=>{
 const rows=Array.from({length:25},(_,i)=>({name:String(i),return_pct:12-i}));
 const compact=performanceRows(rows);
 assert.equal(compact.hidden,12);assert.equal(compact.rows.length,13);
 assert.deepEqual(compact.rows.slice(-5).map(r=>r.return_pct),[-8,-9,-10,-11,-12]);
 assert.equal(performanceRows(rows,'',true).rows.length,25);
 assert.equal(performanceRows(rows,'not found').rows.length,0);
});
test('bars extend from zero with the correct sign and no invented width at zero or missing',()=>{
 assert.deepEqual(performanceBar(5,10),{left:'50%',width:'25%'});
 assert.deepEqual(performanceBar(-10,10),{left:'0%',width:'50%'});
 assert.equal(performanceBar(0,0).width,'0%');
 assert.equal(performanceBar(null,0).width,'0%');
});
