// Display-only studies. Warm-up and unavailable values stay null, never zero.
export const finite = value => value == null || value === '' || !Number.isFinite(Number(value)) ? null : Number(value);
export const chartTime = iso => Math.floor(Date.parse(iso) / 1000) + 19800;
export function ema(values, period) {
  const result = values.map(() => null); let count = 0, sum = 0, previous = null;
  values.forEach((raw, index) => { const value = finite(raw); if (value == null) return;
    if (previous == null) { sum += value; count++; if (count === period) previous = sum / period; }
    else previous += (value - previous) * 2 / (period + 1);
    result[index] = previous;
  });
  return result;
}
export function rsi(rows, period = 14) {
  const result = rows.map(() => null); let gains = 0, losses = 0;
  for (let index = 1; index < rows.length; index++) {
    const delta = rows[index].close - rows[index - 1].close;
    if (index <= period) { gains += Math.max(delta, 0); losses += Math.max(-delta, 0); if (index < period) continue; gains /= period; losses /= period; }
    else { gains = (gains * (period - 1) + Math.max(delta, 0)) / period; losses = (losses * (period - 1) + Math.max(-delta, 0)) / period; }
    result[index] = gains === 0 && losses === 0 ? 50 : losses === 0 ? 100 : 100 - 100 / (1 + gains / losses);
  }
  return result;
}
function wilder(values, period) {
  const result = values.map(() => null); let count = 0, sum = 0, average = null;
  values.forEach((value, index) => { if (value == null) return;
    if (average == null) { sum += value; count++; if (count === period) average = sum / period; }
    else average = (average * (period - 1) + value) / period;
    result[index] = average;
  });
  return result;
}
export function atr(rows, period = 14) {
  return wilder(rows.map((row,index) => Math.max(row.high - row.low, Math.abs(row.high - (index ? rows[index-1].close : row.open)), Math.abs(row.low - (index ? rows[index-1].close : row.open)))), period);
}
export function dmi(rows, period = 14) {
  const ranges = wilder(rows.map((row,index)=>index ? Math.max(row.high-row.low,Math.abs(row.high-rows[index-1].close),Math.abs(row.low-rows[index-1].close)) : null),period);
  const positive = wilder(rows.map((row,index) => { if (!index) return null; const up = row.high - rows[index-1].high, down = rows[index-1].low - row.low; return up > down && up > 0 ? up : 0; }),period);
  const negative = wilder(rows.map((row,index) => { if (!index) return null; const up = row.high - rows[index-1].high, down = rows[index-1].low - row.low; return down > up && down > 0 ? down : 0; }),period);
  const plus = positive.map((value,index) => value == null || ranges[index] == null ? null : ranges[index] ? 100 * value / ranges[index] : 0);
  const minus = negative.map((value,index) => value == null || ranges[index] == null ? null : ranges[index] ? 100 * value / ranges[index] : 0);
  const dx = plus.map((value,index) => value == null ? null : value + minus[index] ? 100 * Math.abs(value - minus[index]) / (value + minus[index]) : 0);
  return {adx: wilder(dx,period), plus, minus};
}
export function macd(rows) {
  const closes = rows.map(row => row.close), fast = ema(closes,12), slow = ema(closes,26);
  const main = fast.map((value,index) => value == null || slow[index] == null ? null : value - slow[index]);
  const signal = ema(main,9);
  return {main, signal, histogram: main.map((value,index) => value == null || signal[index] == null ? null : value - signal[index])};
}
export function rvol(rows, period = 20) {
  return rows.map((row,index) => { const volume = finite(row.volume); if (index < period || volume == null || volume <= 0) return null;
    const previous = rows.slice(index-period,index).map(item => finite(item.volume));
    if (previous.some(value => value == null || value <= 0)) return null;
    const average = previous.reduce((sum,value) => sum + value,0) / period;
    return average > 0 ? volume / average : null;
  });
}
export function relativeStrength(rows, benchmark) {
  const reference = new Map(benchmark.map(row => [Date.parse(row.time),finite(row.close)]));
  let base = null;
  return rows.map(row => { const other = reference.get(Date.parse(row.time)); if (!(other > 0) || !(row.close > 0)) return null;
    const ratio = row.close / other; base ??= ratio; return ratio / base * 100;
  });
}
export const lineData = (rows,values) => rows.map((row,index) => values[index] == null || !Number.isFinite(values[index]) ? {time:chartTime(row.time)} : {time:chartTime(row.time),value:values[index]});
