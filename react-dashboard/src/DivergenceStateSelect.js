import React from 'react';
import {DIVERGENCE_STATE_OPTIONS} from './divergencePresentation.js';

export default function DivergenceStateSelect({value='active', onChange}) {
  return React.createElement('label', null, 'State ',
    React.createElement('select', {value, onChange:event=>onChange(event.target.value), 'aria-label':'Divergence state'},
      DIVERGENCE_STATE_OPTIONS.map(([key,label])=>React.createElement('option',{key,value:key},label))));
}
