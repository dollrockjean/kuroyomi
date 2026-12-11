// Runs the real public/sw.js fetch handler for a general GET /api/ request in Node with a fake clock
// and prints the outcome as JSON. Usage: node sw_api_timeout_harness.js <cold-start|dead-host>
// The fault (2026-12-11 audit): the worker gave up after 20 s and answered "offline", but a sleeping
// free host takes 30-60 s to wake, so the phone said "offline" while online.
//   cold-start: the host answers after 60 s of (fake) time. Expect the real answer, status 200.
//   dead-host:  the host never answers. Expect the worker to give up with its 503 "offline" reply.
'use strict';
const fs = require('fs');
const path = require('path');
const vm = require('vm');

const scenario = process.argv[2];
const timers = [];   // fake clock: {at, fn, live}
let now = 0;
const fakeSetTimeout = (fn, ms) => { const t = { at: now + ms, fn, live: true }; timers.push(t); return t; };
const fakeClearTimeout = (t) => { if (t) t.live = false; };
function advance(ms) {
  const end = now + ms;
  for (;;) {
    const due = timers.filter((t) => t.live && t.at <= end).sort((a, b) => a.at - b.at)[0];
    if (!due) break;
    due.live = false; now = due.at; due.fn();
  }
  now = end;
}

let finishFetch = null;
const fakeFetch = (req, opts) => new Promise((resolve, reject) => {
  const signal = opts && opts.signal;
  if (signal) signal.addEventListener('abort', () => reject(new Error('aborted')));
  finishFetch = () => resolve({ status: 200, ok: true });
});

const listeners = {};
const sandbox = {
  caches: { async open() { return { async addAll() {}, async put() {}, async match() {} }; }, async keys() { return []; }, async delete() {}, async match() {} },
  fetch: fakeFetch, console: { log() {}, warn() {} }, navigator: { onLine: true },
  setTimeout: fakeSetTimeout, clearTimeout: fakeClearTimeout,
  Promise, URL, Date, Math, JSON, Set, Map, AbortController, Response: class { constructor(body, init) { this.body = body; this.status = init.status; } },
};
sandbox.self = { addEventListener: (n, fn) => { listeners[n] = fn; }, skipWaiting() {}, clients: { claim: async () => {}, matchAll: async () => [] }, registration: { scope: 'https://byob.test/' } };
sandbox.globalThis = sandbox;
vm.createContext(sandbox);
vm.runInContext(fs.readFileSync(path.join(__dirname, '..', 'public', 'sw.js'), 'utf8'), sandbox);

(async () => {
  let answer = null;
  const event = {
    request: { url: 'https://byob.test/api/novels?user_id=x', method: 'GET', mode: 'cors', destination: '' },
    respondWith: (p) => { answer = p; },
  };
  listeners.fetch(event);
  if (!answer) { console.log(JSON.stringify({ scenario, error: 'handler did not respond' })); return; }
  const result = answer.then((r) => ({ status: r.status }));
  await new Promise((r) => setImmediate(r));
  if (scenario === 'cold-start') {
    advance(60000);              // the host wakes up after 60 s
    finishFetch();
  } else {
    advance(10 * 60 * 1000);     // never answers: ten minutes pass
  }
  const out = await result;
  console.log(JSON.stringify({ scenario, status: out.status }));
})();
