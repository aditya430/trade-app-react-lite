export function contractLabel(row, key='futures_contract') {
 const value=row?.[key]??row?.contract??row?.entry_contract;
 return typeof value==='string'?value:typeof value?.contract==='string'?value.contract:'';
}
export function mergedSymbolColumns(keys,enabled,contractKey='futures_contract') {
 return enabled&&keys.includes('symbol')?keys.filter(key=>key!==contractKey):keys;
}
export function symbolContractText(row,key) {
 return [row?.symbol||row?.Symbol,contractLabel(row,key)].filter(Boolean).join(' · ');
}
