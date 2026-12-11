// Runs the real public/sw.js install + activate in Node with a fake Cache Storage and prints which
// caches survive, as JSON. Usage: node sw_activate_harness.js <precache-ok|precache-fails>
// The fault (2026-12-11 audit): a failed pre-cache was swallowed, then activate deleted every older
// cache, so the phone had no offline copy of the app until it was next online.
'use strict';
const fs = require('fs');
const path = require('path');
const vm = require('vm');

const scenario = process.argv[2];
const stores = new Map();
function store(name) { if (!stores.has(name)) stores.set(name, new Map()); return stores.get(name); }
function resp(body) { return { status: 200, clone() { return resp(body); }, async text() { return body; } }; }
const cachesApi = {
  async open(name) {
    const s = store(name);
    return {
      async addAll(urls) {
        if (scenario === 'precache-fails') throw new Error('404 on /icons/icon-512.png');
        for (const u of urls) s.set(u, resp('new ' + u));
      },
      async put(req, r) { s.set(typeof req === 'string' ? req : req.url, r); },
      async match(req) { return s.get(typeof req === 'string' ? req : req.url); },
    };
  },
  async keys() { return [...stores.keys()]; },
  async delete(name) { return stores.delete(name); },
};
const listeners = {};
const sandbox = {
  caches: cachesApi, fetch: async () => resp('net'), console: { log() {}, warn() {} },
  setTimeout, clearTimeout, Promise, URL, Date, Math, JSON, Set, Map, AbortController,
};
sandbox.self = {
  addEventListener: (n, fn) => { listeners[n] = fn; },
  skipWaiting: () => {},
  clients: { claim: async () => {}, matchAll: async () => [] },
  registration: { scope: 'https://byob.test/' },
};
sandbox.globalThis = sandbox;
vm.createContext(sandbox);
vm.runInContext(fs.readFileSync(path.join(__dirname, '..', 'public', 'sw.js'), 'utf8'), sandbox);

(async () => {
  store('byob-v1.0').set('/index.html', resp('old shell'));
  for (const name of ['install', 'activate']) {
    const waits = [];
    listeners[name]({ waitUntil: (p) => waits.push(p) });
    await Promise.all(waits);
  }
  console.log(JSON.stringify({ scenario, caches: [...stores.keys()].sort() }));
})();
