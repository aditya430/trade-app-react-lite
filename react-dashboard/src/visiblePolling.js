// Display refreshes pause while hidden. Trading workers run independently.
export function startVisiblePolling(load, {
  intervalMs,
  immediate = true,
  visibilitySource = globalThis.document,
  setTimer = setTimeout,
  clearTimer = clearTimeout,
  now = Date.now,
} = {}) {
  let stopped = false, busy = false, timer = null, nextAt = 0;
  const interval = Math.max(1, Number(intervalMs) || 1000);
  const visible = () => !visibilitySource?.hidden && visibilitySource?.visibilityState !== 'hidden';
  const clear = () => { if (timer !== null) clearTimer(timer); timer = null; };
  const schedule = () => {
    clear();
    if (!stopped && visible()) timer = setTimer(() => { timer = null; void run(); }, Math.max(0, nextAt - now()));
  };
  const run = async () => {
    if (stopped || busy || !visible()) return;
    busy = true;
    nextAt = now() + interval;
    try { await load(); } catch { /* Loaders own their visible error state. */ }
    finally { busy = false; schedule(); }
  };
  const wake = () => { clear(); if (visible()) void run(); };
  visibilitySource?.addEventListener('visibilitychange', wake);
  if (immediate) void run(); else { nextAt = now() + interval; schedule(); }
  return () => { stopped = true; clear(); visibilitySource?.removeEventListener('visibilitychange', wake); };
}
