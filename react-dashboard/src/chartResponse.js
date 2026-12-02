// Chart data is optional, but an API failure must never become an empty canvas.
export function normalizeChartResponse(payload) {
  if (!payload || !Array.isArray(payload.candles) || payload.status === 'error') {
    throw new Error(typeof payload?.detail === 'string' ? payload.detail : payload?.reason || payload?.message || 'Chart candles could not be loaded.');
  }
  const byTime = new Map();
  for (const row of payload.candles) {
    const time = Date.parse(row?.time);
    const values = ['open', 'high', 'low', 'close'].map(key => Number(row?.[key]));
    if (!Number.isFinite(time) || !values.every(value => Number.isFinite(value) && value > 0)) continue;
    const [open, high, low, close] = values;
    if (low > Math.min(open, close) || high < Math.max(open, close)) continue;
    byTime.set(time, {...row, open, high, low, close, volume: Number.isFinite(Number(row.volume)) ? Number(row.volume) : 0});
  }
  if (payload.candles.length && !byTime.size) throw new Error('The chart response contains no valid candles.');
  const candles=[...byTime].sort(([a], [b]) => a - b).map(([, row]) => row);
  return {...payload,...(!candles.length&&!payload.reason?{reason:payload.history?.pending?'Loading saved chart history…':'Chart history is unavailable. Retry shortly.'}:{}),candles};
}

export async function fetchChartResponse({apiFetch, api, path, signal}) {
  if (apiFetch) return normalizeChartResponse(await apiFetch(path, {signal}));
  const response = await fetch(`${api}${path}`, {signal});
  const payload = await response.json();
  if (!response.ok) throw new Error(typeof payload?.detail === 'string' ? payload.detail : `Chart request failed (${response.status}).`);
  return normalizeChartResponse(payload);
}
