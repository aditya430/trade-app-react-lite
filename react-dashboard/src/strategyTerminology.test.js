import test from 'node:test';
import assert from 'node:assert/strict';
import {strategyText,strategyPresentation} from './strategyTerminology.js';
import {createNaming} from './displayNameLabels.js';
test('strategy labels cover singular, plural, rules and assistant descriptions',()=>{
  assert.equal(strategyText('Scanner AI · All scanners · scanner rules'),'Strategy AI · All strategies · strategy rules');
  assert.equal(createNaming().text('Monthly 15 scanner criteria'),'Monthly 15 strategy criteria');
});
test('presentation translation preserves permissions, endpoint IDs and trade identities',()=>{
  const value={scanner:'breakout-scanner',scanner_id:'breakout-scanner',scanner_permissions:['ibrScanner'],message:'Scanner unavailable',rules:['This scanner uses RSI'],settings:[{key:'scanner',description:'Enable the scanner'}]};
  const result=strategyPresentation(value);
  assert.equal(result.scanner,'breakout-scanner');assert.equal(result.scanner_id,'breakout-scanner');
  assert.deepEqual(result.scanner_permissions,['ibrScanner']);assert.equal(result.settings[0].key,'scanner');
  assert.equal(result.message,'Strategy unavailable');assert.equal(result.rules[0],'This strategy uses RSI');
  assert.equal(value.message,'Scanner unavailable');
});
