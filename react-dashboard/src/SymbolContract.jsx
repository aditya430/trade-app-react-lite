import React from 'react';
import {contractLabel} from './symbolContract.js';
export {symbolContractText} from './symbolContract.js';
export default function SymbolContract({row,contractKey='futures_contract',children}) {
 const contract=contractLabel(row,contractKey);
 return <><strong>{row.symbol||row.Symbol||'—'}</strong>{children}{contract&&<div className="muted">{contract}</div>}</>;
}
