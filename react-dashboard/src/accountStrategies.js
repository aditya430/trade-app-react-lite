export function accountStrategies(rows, broker) {
  return (rows || []).filter(row => broker === 'upstox' || row.demo)
    .sort((a, b) => ['cash', 'futures', 'options'].indexOf(a.segment) - ['cash', 'futures', 'options'].indexOf(b.segment));
}
export function sizingEnabled(strategy, field) {
  return field === 'max_positions' || (field === 'amount' ? strategy.segment === 'cash' : strategy.segment !== 'cash');
}
