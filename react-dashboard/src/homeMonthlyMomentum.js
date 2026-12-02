const firstNumber = (row, keys) => {
  for (const key of keys) {
    const value = row?.[key];
    if (value == null || value === '') continue;
    const number = Number(value);
    if (Number.isFinite(number)) return number;
  }
  return null;
};

// Home always presents Monthly Momentum's future-only view. Combined/hedge
// P&L and cash-proxy prices must never become substitutes for futures values.
export function monthlyMomentumHome(row) {
  const entry = firstNumber(row, ['futures_entry_price', 'entry_price']);
  const ltp = firstNumber(row, ['futures_ltp', 'futures_last_price', 'last_price', 'ltp']);
  const quantity = firstNumber(row, ['quantity', 'qty', 'shares']) ||
    ((firstNumber(row, ['lot_size']) || 0) * (firstNumber(row, ['lots', 'lots_per_trade']) || 0));
  const recorded = firstNumber(row, ['unhedged_pnl_inr', 'futures_pnl_inr']);
  const pnl = recorded ?? (entry > 0 && ltp > 0 && quantity > 0 ? (ltp-entry)*quantity : null);
  return {entry, ltp, pnl};
}
