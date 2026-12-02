import test from 'node:test';
import assert from 'node:assert/strict';
import {startVisiblePolling} from './visiblePolling.js';

const settle = async () => { await Promise.resolve(); await Promise.resolve(); };
function clock(hidden = false) {
  let time = 0, id = 0;
  const timers = new Map(), listeners = new Set();
  const visibilitySource = {hidden, visibilityState: hidden ? 'hidden' : 'visible',
    addEventListener: (_, fn) => listeners.add(fn), removeEventListener: (_, fn) => listeners.delete(fn)};
  return {timers, listeners, options: {visibilitySource, now: () => time,
    setTimer: (fn, delay) => { timers.set(++id, {at: time + delay, fn}); return id; },
    clearTimer: id => timers.delete(id)},
    show(value) { visibilitySource.hidden = !value; visibilitySource.visibilityState = value ? 'visible' : 'hidden'; for (const fn of listeners) fn(); },
    async tick(ms) { const until = time + ms; for (;;) { const next = [...timers].sort((a,b) => a[1].at-b[1].at)[0]; if (!next || next[1].at > until) break; time = next[1].at; timers.delete(next[0]); next[1].fn(); await settle(); } time = until; await settle(); },
  };
}

test('hidden views make no requests or timers; visibility resumes immediately', async () => {
  const c = clock(true); let calls = 0;
  const stop = startVisiblePolling(() => { calls++; }, {...c.options, intervalMs: 10000});
  await c.tick(120000); assert.equal(calls, 0); assert.equal(c.timers.size, 0);
  c.show(true); await settle(); assert.equal(calls, 1);
  await c.tick(30000); assert.equal(calls, 4);
  c.show(false); await c.tick(120000); assert.equal(calls, 4); assert.equal(c.timers.size, 0);
  c.show(true); await settle(); assert.equal(calls, 5);
  stop(); assert.equal(c.timers.size, 0); assert.equal(c.listeners.size, 0);
});

test('slow requests never overlap and stopping prevents late rescheduling', async () => {
  const c = clock(); let finish, calls = 0;
  const stop = startVisiblePolling(() => { calls++; return new Promise(resolve => { finish = resolve; }); }, {...c.options, intervalMs: 1000});
  await c.tick(30000); assert.equal(calls, 1); assert.equal(c.timers.size, 0);
  c.show(false); c.show(true); assert.equal(calls, 1);
  stop(); finish(); await settle();
  assert.equal(c.timers.size, 0); assert.equal(c.listeners.size, 0);
});

test('errors retry at the normal cadence and a deferred first poll stays deferred', async () => {
  const c = clock(); let calls = 0;
  const stop = startVisiblePolling(() => { calls++; throw Error('offline'); }, {...c.options, intervalMs: 2000, immediate: false});
  assert.equal(calls, 0); await c.tick(1999); assert.equal(calls, 0);
  await c.tick(1); assert.equal(calls, 1); await c.tick(2000); assert.equal(calls, 2);
  stop();
});
