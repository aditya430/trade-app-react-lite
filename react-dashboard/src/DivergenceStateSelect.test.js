import test from 'node:test';
import assert from 'node:assert/strict';
import React from 'react';
import {renderToStaticMarkup} from 'react-dom/server';
import DivergenceStateSelect from './DivergenceStateSelect.js';
import {matchesDivergenceView} from './divergencePresentation.js';

test('rendered state dropdown always includes both independent confirmations',()=>{
  for(const value of ['confirmed','swing_confirmed','reversal_confirmed']) {
    const html=renderToStaticMarkup(React.createElement(DivergenceStateSelect,{value,onChange(){}}));
    assert.match(html,/<option value="swing_confirmed"[^>]*>Swing confirmed<\/option>/);
    assert.match(html,/<option value="reversal_confirmed"[^>]*>Reversal confirmed<\/option>/);
    assert.equal((html.match(/<option /g)||[]).length,7);
    assert.match(html,new RegExp(`<option value="${value}" selected=""`));
  }
  assert.equal(matchesDivergenceView({divergence_stage:'swing_confirmed'},'reversal_confirmed'),false);
});
