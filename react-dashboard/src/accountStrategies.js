export function accountStrategies(rows, broker) {
  return (rows || []).filter(row => broker === 'upstox' || row.demo)
    .sort((a, b) => ['cash', 'futures', 'options'].indexOf(a.segment) - ['cash', 'futures', 'options'].indexOf(b.segment));
}
export function sizingEnabled(strategy, field) {
  return field === 'max_positions' || (field === 'amount' ? strategy.segment === 'cash' : strategy.segment !== 'cash');
}

export function editableAccountConfig(config) {
  const fields = new Set(['enabled','mode','amount','lots','max_positions','cost_per_roundtrip','sizing_mode','lot_fraction']);
  return {...config,strategies:Object.fromEntries(Object.entries(config.strategies||{}).map(([id,values])=>[id,Object.fromEntries(Object.entries(values).filter(([key])=>fields.has(key)))]))};
}
