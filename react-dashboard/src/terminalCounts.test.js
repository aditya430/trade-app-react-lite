import test from 'node:test';
import assert from 'node:assert/strict';
import {terminalSourceCounts} from './terminalCounts.js';
test('cold, cached and unchanged board values supply zero and nonzero chips',()=>{
 const saved={counts:{vcp:0,flagPole:12,momentumLeaders:34},cards:[{source:{id:'vcp'},total:0}]};
 assert.deepEqual(terminalSourceCounts(null),{});
 assert.deepEqual(terminalSourceCounts(saved),{vcp:0,flagPole:12,momentumLeaders:34});
 assert.deepEqual(terminalSourceCounts({...saved,client_saved_at:'2026-12-14'}),terminalSourceCounts(saved));
});
test('focused card wins and another filter response replaces all prior counts',()=>{
 assert.deepEqual(terminalSourceCounts({counts:{vcp:9,flagPole:12},cards:[{source:{id:'vcp'},total:2}]}),{vcp:2,flagPole:12});
 assert.deepEqual(terminalSourceCounts({counts:{vcp:0,flagPole:3},cards:[]}),{vcp:0,flagPole:3});
 assert.deepEqual(terminalSourceCounts({cards:[{source:{id:'vcp'},total:7}]}),{vcp:7});
 assert.deepEqual(terminalSourceCounts({counts:{bad:null,negative:-1,nan:NaN}}),{});
});
