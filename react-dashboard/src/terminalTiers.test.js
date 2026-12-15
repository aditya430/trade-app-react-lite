import test from 'node:test';import assert from 'node:assert/strict';
import {normalizeTierSelection,toggleTier,tierSelectionLabel} from './terminalTiers.js';
import {terminalBoardPath} from './terminalData.js';
test('tier checkboxes combine and remove choices without modifier keys',()=>{
 let value=toggleTier('all','leadership');assert.equal(value,'leadership');value=toggleTier(value,'trend');assert.equal(value,'leadership,trend');
 assert.equal(tierSelectionLabel(value),'Leadership + Trend');assert.equal(toggleTier(value,'leadership'),'trend');assert.equal(toggleTier('trend','trend'),'all');
});
test('tier order and duplicates use one request/cache identity, and selecting all resets',()=>{
 assert.equal(normalizeTierSelection('trend,leadership,trend'),'leadership,trend');
 assert.equal(normalizeTierSelection('noise,leadership,unranked,trend,choppy'),'all');
 assert.equal(terminalBoardPath({momentumTier:'trend,leadership'}),terminalBoardPath({momentumTier:'leadership,trend'}));
 assert.equal(new URL(terminalBoardPath({momentumTier:'trend,leadership'}),'http://test').searchParams.get('momentum_tier'),'leadership,trend');
});

test('Choppy has its own multi-select filter and request identity',()=>{
 assert.equal(toggleTier('noise','choppy'),'choppy,noise');
 assert.equal(tierSelectionLabel('choppy'),'Choppy');
 const url=new URL(terminalBoardPath({momentumTier:'noise,choppy'}),'http://test');
 assert.equal(url.searchParams.get('momentum_tier'),'choppy,noise');
});
