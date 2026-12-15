// End-to-end progress sync: the REAL public/js/storage.js + sync.js, each "device" in its own Node vm context,
// talking over real HTTP to a REAL running server.py. Only the phone's clock is faked (Date.now in its own context).
// Usage: node reconcile_live_harness.js <scenario> <port> <json: {key, uid, novel, vol, chapters:{A,B,C,D}}>
// Prints one JSON line.
'use strict';
const fs = require('fs');
const path = require('path');
const vm = require('vm');

const JS = path.join(__dirname, '..', 'public', 'js');
const scenario = process.argv[2];
const port = Number(process.argv[3]);
const cfg = JSON.parse(process.argv[4]);
const BASE = 'http://127.0.0.1:' + port;
const realFetch = globalThis.fetch;
const tick = (ms) => new Promise(r => setTimeout(r, ms || 0));

function makeLocalStorage() {
  const m = new Map();
  return {
    getItem: k => (m.has(k) ? m.get(k) : null),
    setItem: (k, v) => { m.set(k, String(v)); },
    removeItem: k => { m.delete(k); },
    key: i => Array.from(m.keys())[i] || null,
    get length() { return m.size; },
  };
}

async function makeDevice(name, skewMs) {
  const calls = [];
  const nodeFetch = (url, init) => {
    const u = new URL(String(url), BASE);
    const method = (init && init.method) || 'GET';
    let body = null;
    try { body = init && init.body ? JSON.parse(init.body) : null; } catch (e) { /* not json */ }
    calls.push({ method, path: u.pathname, chapter: body && body.chapter_id });
    return realFetch(u, init);
  };
  class SkewDate extends Date { static now() { return Date.now() + skewMs; } }
  const ctx = {
    console: { log() {}, warn() {}, error() {} },
    setTimeout, clearTimeout, setInterval, clearInterval, AbortController,
    Promise, JSON, Date: SkewDate, Math, Map, Set, Array, Object, Error, URL, Headers,
    performance: { now: () => Date.now() },
    navigator: { onLine: true },
    localStorage: makeLocalStorage(),
    document: { createElement: () => ({}), getElementById: () => null, querySelector: () => null, querySelectorAll: () => [], addEventListener() {}, documentElement: {}, body: {} },
    location: { href: BASE + '/', origin: BASE },
    fetch: nodeFetch,
  };
  ctx.window = ctx;
  ctx.addEventListener = () => {};
  vm.createContext(ctx);
  for (const [file, nm] of [['storage.js', 'Storage'], ['sync.js', 'SyncService']]) {
    const src = fs.readFileSync(path.join(JS, file), 'utf8');
    vm.runInContext(src + `\n;globalThis.__${nm} = ${nm};`, ctx, { filename: file });
    ctx[nm] = ctx['__' + nm];
  }
  const S = ctx.Storage;
  const Sync = ctx.SyncService;
  const token = S.getDeviceToken();
  const reg = await (await realFetch(BASE + '/api/auth/register-device', {
    method: 'POST', headers: { 'Content-Type': 'application/json' },
    body: JSON.stringify({ sync_key: cfg.key, device_token: token, device_name: name }),
  })).json();
  if (!reg.success || reg.user_id !== cfg.uid) throw new Error('register-device failed for ' + name + ': ' + JSON.stringify(reg));
  S.setUserId(reg.user_id);
  Sync.currentUserId = reg.user_id;
  return {
    ctx, S, Sync, calls, token,
    online(v) { ctx.navigator.onLine = v; },
    // a reading save made right now on this device (immediate = sent now when online, queued when offline)
    save(chapter, para) { Sync.syncReadingProgress(cfg.novel, cfg.vol, chapter, para || 0, 10, {}, true); },
    local() { const p = S.getLocalProgress(cfg.novel, cfg.uid); return p ? { chapterId: p.chapterId, savedAt: p.savedAt } : null; },
    reconcile() { return Sync.reconcileProgress([{ id: cfg.novel }]); },
    progressPosts() { return calls.filter(c => c.method === 'POST' && c.path === '/api/progress').length; },
    queueLen() { return S.getOfflineProgressQueue().length; },
  };
}

async function serverRow() {
  const url = `${BASE}/api/sync/state?user_id=${encodeURIComponent(cfg.uid)}&sync_key=${encodeURIComponent(cfg.key)}`;
  const st = await (await realFetch(url)).json();
  const r = (st.progress || []).find(p => p.novel_id === cfg.novel);
  return r ? { chapter: r.chapter_id, updatedAt: r.updated_at } : null;
}

async function waitServer(chapter) {
  for (let i = 0; i < 100; i++) {
    const r = await serverRow();
    if (r && r.chapter === chapter) return r;
    await tick(30);
  }
  throw new Error('server never held ' + chapter);
}

const C = cfg.chapters;
const scenarios = {
  // Phone clock +120 s saves A offline; the PC then saves B (really later). Reconnect + library open.
  async 'fast-clock'() {
    const phone = await makeDevice('phone', 120000);
    const pc = await makeDevice('pc', 0);
    phone.online(false);
    phone.save(C.A);
    const queuedAfterSave = phone.queueLen();
    await tick(400);
    pc.save(C.B);
    const bRow = await waitServer(C.B);
    phone.online(true);
    const first = await phone.reconcile();
    const server = await serverRow();
    const local = phone.local();
    const second = await phone.reconcile();
    return { queuedAfterSave, bRow, first, second, server, local, queueLeft: phone.queueLen(), phonePosts: phone.progressPosts() };
  },

  // PC saves B, then the phone (correct clock) saves C offline later. Reconnect + library open.
  async 'newer-phone'() {
    const phone = await makeDevice('phone', 0);
    const pc = await makeDevice('pc', 0);
    pc.save(C.B);
    await waitServer(C.B);
    await tick(400);
    phone.online(false);
    phone.save(C.C);
    const queuedAfterSave = phone.queueLen();
    phone.online(true);
    const first = await phone.reconcile();
    const server = await serverRow();
    const local = phone.local();
    const second = await phone.reconcile();
    return { queuedAfterSave, first, second, server, local, queueLeft: phone.queueLen() };
  },

  // Phone (clock +100 s) saved A online (server stores client_ts on the phone's clock). Its local spot then moves to D
  // with a stamp that looks newer than the server's A but is older than that stored client_ts: the push is refused.
  async 'refused-adopts'() {
    const phone = await makeDevice('phone', 100000);
    phone.online(true);
    phone.save(C.A);
    const aRow = await waitServer(C.A);
    await tick(200);
    phone.S.saveLocalProgress(cfg.novel, { volumeId: cfg.vol, chapterId: C.D, paragraphIndex: 0, scrollPercent: 5, savedAt: Math.round(aRow.updatedAt * 1000) + 10000 }, cfg.uid);
    const postsBefore = phone.progressPosts();
    const first = await phone.reconcile();
    const postsFirst = phone.progressPosts() - postsBefore;
    const server = await serverRow();
    const local = phone.local();
    const second = await phone.reconcile();
    const postsSecond = phone.progressPosts() - postsBefore - postsFirst;
    return { aRow, first, second, postsFirst, postsSecond, server, local };
  },

  // Empty queue, the PC saved something newer: reconcile pulls it with no progress POST.
  async 'pull-only'() {
    const phone = await makeDevice('phone', 0);
    const pc = await makeDevice('pc', 0);
    phone.save(C.A);
    const aRow = await waitServer(C.A);
    await tick(200);
    await tick(2200); // the PC's save must be clearly newer than the phone's (reconcile ignores gaps under 1.5 s)
    pc.save(C.B);
    const bRow = await waitServer(C.B);
    const postsBefore = phone.progressPosts();
    const queueBefore = phone.queueLen();
    const first = await phone.reconcile();
    const postsAfter = phone.progressPosts();
    const server = await serverRow();
    const local = phone.local();
    const second = await phone.reconcile();
    return { aRow, bRow, queueBefore, first, second, newPosts: postsAfter - postsBefore, server, local };
  },
};

(async () => {
  if (!scenarios[scenario]) { console.error('unknown scenario ' + scenario); process.exit(2); }
  const out = await scenarios[scenario]();
  process.stdout.write(JSON.stringify(out) + '\n');
  process.exit(0);
})().catch(e => { console.error(e && e.stack || e); process.exit(1); });
