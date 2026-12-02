const dateKey = value => {
  const raw = String(value || '');
  if (/^\d{4}-\d{2}-\d{2}/.test(raw)) return raw.slice(0, 10);
  const parsed = new Date(value);
  return Number.isFinite(parsed.getTime()) ? parsed.toISOString().slice(0, 10) : '';
};

export function nearestCandleIndex(rows, time) {
  const target = Date.parse(time || '');
  if (!Number.isFinite(target) || !Array.isArray(rows) || !rows.length) return -1;
  let best = -1;
  let distance = Infinity;
  rows.forEach((row, index) => {
    const value = Date.parse(row?.time || row?.ts || '');
    if (!Number.isFinite(value)) return;
    const next = Math.abs(value - target);
    if (next < distance) {
      best = index;
      distance = next;
    }
  });
  return best;
}

/** Align price/RSI divergence pivots to the exact same chart candle timestamp. */
export function remapDivergencePoints(rows, points, pivotKind = 'low') {
  if (!Array.isArray(rows) || !Array.isArray(points)) return [];
  const useHigh = String(pivotKind || '').toLowerCase() === 'high';
  return points.map(point => {
    const stamp = Date.parse(point?.time || '');
    const first = Date.parse(rows[0]?.time || rows[0]?.ts || '');
    const last = Date.parse(rows.at(-1)?.time || rows.at(-1)?.ts || '');
    // A replay or truncated tail must not snap an unseen pivot onto its edge.
    if (!Number.isFinite(stamp) || stamp < first - 1000 || stamp > last + 1000) return null;
    const index = nearestCandleIndex(rows, point?.time);
    if (index < 0) return null;
    const row = rows[index];
    const savedPrice = Number(point?.price);
    const candlePrice = Number(useHigh ? row.high : row.low);
    const price = Number.isFinite(savedPrice) ? savedPrice : candlePrice;
    if (!Number.isFinite(price)) return null;
    return {...point, time: row.time || row.ts, price, chartIndex: index};
  }).filter(Boolean);
}

const EMPTY_CANDLES = [];
/** Prefer detector-seeded history, but never hide a new Forming anchor behind an older cache. */
export function chooseDivergenceChartRows(snapshotRows, fetchedRows, points = []) {
  const snapshot = Array.isArray(snapshotRows) ? snapshotRows : EMPTY_CANDLES;
  const fetched = Array.isArray(fetchedRows) ? fetchedRows : EMPTY_CANDLES;
  const coversPair = rows => rows.length >= 20 && (points.length < 2 || remapDivergencePoints(rows, points).length >= 2);
  if (coversPair(snapshot)) {
    // Keep detector-seeded RSI values at their recorded times, while extending
    // the display to the archive's earlier history and newest session.
    if (!fetched.length) return snapshot;
    const byTime=new Map(fetched.map(row=>[Date.parse(row.time||row.ts),row]));
    for(const row of snapshot)byTime.set(Date.parse(row.time||row.ts),row);
    return [...byTime.entries()].filter(([time])=>Number.isFinite(time)).sort((a,b)=>a[0]-b[0]).map(([,row])=>row);
  }
  if (coversPair(fetched)) return fetched;
  return snapshot.length >= 20 ? snapshot : fetched;
}

/** Resolve the actual mother candle and every valid nested inside candle. */
export function resolveInsideBarOverlay(rows, selected, timeframe) {
  if (!Array.isArray(rows) || rows.length < 2 || !selected) return null;
  const motherHigh = Number(selected.motherHigh);
  const motherLow = Number(selected.motherLow);
  if (!Number.isFinite(motherHigh) || !Number.isFinite(motherLow)) return null;

  const motherDay = dateKey(selected.motherDate);
  const setupDay = dateKey(selected.setupDate);
  let motherIndex = motherDay ? rows.findIndex(candle => dateKey(candle.time || candle.ts) === motherDay) : -1;
  let insideIndex = setupDay ? rows.findIndex(candle => dateKey(candle.time || candle.ts) === setupDay) : -1;
  const tolerance = Math.max(0.02, Math.abs(motherHigh) * 0.0001, Math.abs(motherLow) * 0.0001);
  const matchesMotherRange = index => index >= 0 && index < rows.length
    && Math.abs(Number(rows[index].high) - motherHigh) <= tolerance
    && Math.abs(Number(rows[index].low) - motherLow) <= tolerance;
  const isInsideCandle = index => index >= 0 && index < rows.length
    && Number(rows[index].high) < motherHigh && Number(rows[index].low) > motherLow;

  if (timeframe === '1D' && !matchesMotherRange(motherIndex)) motherIndex = -1;

  if (motherIndex < 0 && timeframe === '1D') {
    const candidates = [];
    for (let index = rows.length - 2; index >= 0; index -= 1) {
      if (!matchesMotherRange(index)) continue;
      candidates.push({index, hasInside: isInsideCandle(index + 1)});
    }
    const validCandidates = candidates.filter(candidate => candidate.hasInside);
    const pool = validCandidates.length ? validCandidates : candidates;
    if (pool.length) {
      const target = Date.parse(motherDay || '');
      const nearest = pool.reduce((best, candidate) => {
        if (!Number.isFinite(target)) return candidate.index > best.index ? candidate : best;
        const distance = Math.abs(Date.parse(rows[candidate.index].time || rows[candidate.index].ts) - target);
        const bestDistance = Math.abs(Date.parse(rows[best.index].time || rows[best.index].ts) - target);
        return distance < bestDistance ? candidate : best;
      }, pool[0]);
      motherIndex = nearest.index;
      insideIndex = nearest.hasInside ? motherIndex + 1 : -1;
    }
  }

  if (timeframe === '1D' && motherIndex >= 0 && !matchesMotherRange(motherIndex)) motherIndex = -1;
  if (timeframe === '1D' && motherIndex >= 0 && !isInsideCandle(insideIndex)) insideIndex = motherIndex + 1;
  if (timeframe === '1D' && !isInsideCandle(insideIndex)) insideIndex = -1;
  if (timeframe !== '1D') {
    if (motherIndex >= 0 && insideIndex < 0) insideIndex = motherIndex + 1;
    if (insideIndex >= 0 && motherIndex < 0) motherIndex = Math.max(0, insideIndex - 1);
  }

  let insideIndexes = [];
  if (motherIndex >= 0 && timeframe === '1D') {
    const storedDates = Array.isArray(selected.insideDates) ? selected.insideDates : [];
    const requestedDates = [...storedDates, selected.setupDate].map(dateKey).filter(Boolean);
    insideIndexes = [...new Set(requestedDates
      .map(day => rows.findIndex(candle => dateKey(candle.time || candle.ts) === day))
      .filter(index => index > motherIndex && isInsideCandle(index)))].sort((a, b) => a - b);
    if (!insideIndexes.length) {
      const storedCount = Number(selected.nestedCount);
      const count = Number.isFinite(storedCount) && storedCount > 0 ? Math.floor(storedCount) : Infinity;
      // If the original mother remains intact, keep marking every consecutive
      // candle that stays inside its range; stop at the first breakout candle.
      for (let index = motherIndex + 1; index <= Math.min(motherIndex + count, rows.length - 1); index += 1) {
        if (!isInsideCandle(index)) break;
        insideIndexes.push(index);
      }
    }
  } else if (motherIndex >= 0 && insideIndex >= 0 && isInsideCandle(insideIndex)) {
    insideIndexes = [insideIndex];
  }

  if (motherIndex < 0) return null;
  return {
    motherIndex,
    insideIndexes,
    motherTime: rows[motherIndex].time || rows[motherIndex].ts,
    endTime: rows.at(-1)?.time || rows.at(-1)?.ts,
    high: motherHigh,
    low: motherLow,
  };
}

// Match an intraday lifecycle event to its actual candle, never to the first
// candle of that day or the nearest visible edge when the event is off-screen.
export function intradayEventBar(rows, eventTime, timeframe) {
  const minutes={'5m':5,'15m':15,'30m':30,'1h':60,'4h':240}[timeframe];
  const event=Date.parse(eventTime);
  if(!minutes || !Number.isFinite(event))return null;
  return rows.findLast(row=>{const start=Date.parse(row.time);return start<=event && event<start+minutes*60000;})||null;
}
