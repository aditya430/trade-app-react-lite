import test from 'node:test';
import assert from 'node:assert/strict';
import {createNaming} from './displayNameLabels.js';

test('workspace and scanner names resolve by stable IDs', () => {
  const naming=createNaming({workspaces:{cash:'Equity Desk'},scanners:{momentum15:'Trend Basket'}});
  assert.equal(naming.workspace('cash'),'Equity Desk');
  assert.equal(naming.scanner('momentum15'),'Trend Basket');
  assert.equal(naming.scanner('cashv2'),'Weekly Cash 2.0');
  assert.equal(naming.text('Monthly 15 in Cash; EMA-50 > EMA-200'),'Trend Basket in Equity Desk; EMA-50 > EMA-200');
});

test('longer canonical names protect other scanner references', () => {
  const naming=createNaming({scanners:{cash:'Weekly Equity'}});
  assert.equal(naming.text('Weekly Cash 2.0 and Weekly Cash'),'Weekly Cash 2.0 and Weekly Equity');
  assert.equal(naming.text('Cashless; EMA 50'),'Cashless; EMA 50');
});

test('replacement labels cannot cascade or treat punctuation as patterns', () => {
  const naming=createNaming({scanners:{futuresMomentum:'Weekly Cash 2.0 Plus',cashv2:'Weekly Quality'}});
  assert.equal(naming.text('Monthly Momentum + Weekly Cash 2.0'),'Weekly Cash 2.0 Plus + Weekly Quality');
  assert.equal(naming.text('Weekly Cash 2X0'),'Weekly Cash 2X0');
  assert.equal(naming.text('Weekly Cash 2.0'),'Weekly Quality');
});

test('Screeners replaces the legacy analysis label without renaming its stable ID',()=>{
  assert.equal(createNaming().workspace('otherAnalysis'),'Screeners');
  assert.equal(createNaming({workspaces:{otherAnalysis:'Other Analysis'}}).workspace('otherAnalysis'),'Screeners');
  assert.equal(createNaming().text('Other Analysis and scanner rules'),'Screeners and strategy rules');
  assert.equal(createNaming({workspaces:{otherAnalysis:'Custom Research'}}).workspace('otherAnalysis'),'Custom Research');
});

test('Dashboard replaces default and cached Home labels while preserving custom workspace names',()=>{
 assert.equal(createNaming().workspace('home'),'Dashboard');
 assert.equal(createNaming({workspaces:{home:'Home'}}).workspace('home'),'Dashboard');
 assert.equal(createNaming().text('Home · open positions'),'Dashboard · open positions');
 assert.equal(createNaming({workspaces:{home:'My Portfolio'}}).workspace('home'),'My Portfolio');
 assert.equal(createNaming({workspaces:{home:'My Portfolio'}}).text('Home and Dashboard'),'My Portfolio and My Portfolio');
});
