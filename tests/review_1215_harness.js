// 12-15 review: runs the real public/js storage.js, sync.js (and app.js for the app scenarios) in Node's vm with
// browser stubs and prints one JSON object for the scenario named on the command line.
// Usage: node review_1215_harness.js <scenario>   (APP_JS / SYNC_JS env vars may point at other copies)
'use strict';
const fs = require('fs');
const path = require('path');
const vm = require('vm');

const JS = path.join(__dirname, '..', 'public', 'js');
const scenario = process.argv[2];

const tick = (ms) => new Promise(r => setTimeout(r, ms || 0));
const jsonRes = (obj) => ({ ok: true, status: 200, json: async () => obj });
const statusRes = (status, obj) => ({ ok: status >= 200 && status < 300, status, json: async () => obj });
// A 503 error page: ok false and json() rejects, like the HTML a waking server sends.
const htmlRes = (status) => ({ ok: false, status, json: async () => { throw new SyntaxError('Unexpected token <'); } });

function makeLocalStorage() {
  const m = new Map();
  return { getItem: k => (m.has(k) ? m.get(k) : null), setItem: (k, v) => { m.set(k, String(v)); }, removeItem: k => { m.delete(k); }, key: i => Array.from(m.keys())[i] || null, get length() { return m.size; } };
}

function makeContext(files, extra) {
  const ctx = {
    console: { log() {}, warn() {}, error() {} },
    setTimeout, clearTimeout, setInterval, clearInterval, AbortController,
    Promise, JSON, Date, Math, Map, Set, Array, Object, Error, URLSearchParams, encodeURIComponent,
    performance: { now: () => Date.now() },
    requestAnimationFrame: () => 0, cancelAnimationFrame() {},
    navigator: { onLine: true },
    localStorage: makeLocalStorage(),
    document: { createElement: () => ({}), getElementById: () => null, querySelector: () => null, querySelectorAll: () => [], addEventListener() {}, documentElement: {}, body: {} },
    location: { href: 'http://localhost/', origin: 'http://localhost' },
    Headers: class { constructor() { this.m = new Map(); } has(k) { return this.m.has(k); } set(k, v) { this.m.set(k, v); } },
    Reader: {}, AutoScroll: {}, TTSEngine: {},
  };
  ctx.window = ctx;
  ctx.addEventListener = () => {};
  Object.assign(ctx, extra || {});
  vm.createContext(ctx);
  for (const [file, name] of files) {
    const src = fs.readFileSync(file, 'utf8');
    vm.runInContext(src + `\n;globalThis.__${name} = ${name};`, ctx, { filename: path.basename(file) });
    ctx[name] = ctx['__' + name];
  }
  return ctx;
}

function makeBadge(ctx) {
  const label = { textContent: '' };
  const dot = { className: '', style: {}, classList: { add() {} } };
  ctx.document.getElementById = (id) => (id === 'syncStatusText' ? label : id === 'syncDot' ? dot : id === 'syncStatusBadge' ? {} : null);
  return label;
}

const SYNC_JS = process.env.SYNC_JS || path.join(JS, 'sync.js');
const APP_JS = process.env.APP_JS || path.join(JS, 'app.js');

// Sync context: u1 is the account; `answers` maps a novel id to a response (or a function) for POST /api/progress.
function syncSetup(answers, extra) {
  const calls = [];
  const bodies = [];
  const fetchFn = async (url, opts) => {
    const p = String(url).split('?')[0];
    const body = opts && opts.body ? JSON.parse(opts.body) : null;
    calls.push({ path: p, method: (opts && opts.method) || 'GET' });
    bodies.push({ path: p, body });
    if (p === '/api/progress') {
      const a = answers[body.novel_id];
      return typeof a === 'function' ? a() : a;
    }
    if (extra && extra[p]) return extra[p]();
    return jsonRes({});
  };
  const ctx = makeContext([[path.join(JS, 'storage.js'), 'Storage'], [SYNC_JS, 'SyncService']], { fetch: fetchFn });
  const label = makeBadge(ctx);
  ctx.SyncService.currentUserId = 'u1';
  ctx.Storage.setUserId('u1');
  return { ctx, S: ctx.Storage, Sync: ctx.SyncService, label, calls, bodies };
}
const save = (S, novel, uid) => S.queueOfflineProgress({ user_id: uid || 'u1', novel_id: novel, volume_id: 'v', chapter_id: 'c_' + novel, paragraph_index: 1, scroll_percent: 5, client_id: 'cl', client_ts: 1000 });
const queued = (S) => S.getOfflineProgressQueue().map(r => r.novel_id).sort();
const OK = () => jsonRes({ success: true, applied: true, updated_at: 5000 });

const scenarios = {
  async 'flush-fail'() {
    const { S, Sync, label } = syncSetup({ a: htmlRes(503) });
    label.textContent = 'ONLINE';
    save(S, 'a');
    await Sync.flushOfflineQueue();
    return { label: label.textContent, queue: queued(S) };
  },
  async 'flush-partial'() {
    const { S, Sync, label } = syncSetup({ a: OK, b: htmlRes(503) });
    save(S, 'a'); save(S, 'b');
    await Sync.flushOfflineQueue();
    return { label: label.textContent, queue: queued(S) };
  },
  async 'flush-all-sent'() {
    const { S, Sync, label } = syncSetup({ a: OK, b: OK });
    save(S, 'a'); save(S, 'b');
    await Sync.flushOfflineQueue();
    return { label: label.textContent, queue: queued(S) };
  },
  async 'flush-foreign-only'() {
    const { S, Sync, label } = syncSetup({ f: statusRes(401, { error: 'no' }) });
    label.textContent = 'SAVED';
    save(S, 'f', 'other');
    await Sync.flushOfflineQueue();
    return { label: label.textContent, queue: queued(S) };
  },
  async 'flush-keeps-saved-copy'() {
    const { S, Sync, label } = syncSetup({ a: htmlRes(503) });
    label.textContent = 'SAVED COPY';
    save(S, 'a');
    await Sync.flushOfflineQueue();
    return { label: label.textContent, queue: queued(S) };
  },
  async 'online-with-queue'() {
    const out = {};
    for (const withQueue of [true, false]) {
      const { S, Sync, label } = syncSetup({ a: htmlRes(503) });
      const calls = [];
      const real = Sync.updateStatus.bind(Sync);
      Sync.updateStatus = (st, text) => { calls.push([st, text]); real(st, text); };
      if (withQueue) save(S, 'a');
      Sync.handleOnline();
      if (Sync._flushPromise) { try { await Sync._flushPromise; } catch (e) {} }
      await tick(20);
      out[withQueue ? 'queued' : 'empty'] = { label: label.textContent, calls };
    }
    return out;
  },
  async 'live-save-with-queue'() {
    const { S, Sync, label } = syncSetup({ q: htmlRes(503), live: OK });
    save(S, 'q');
    Sync.lastPendingProgress = { seq: 1, client_id: 'cl', client_ts: 2000, user_id: 'u1', novel_id: 'live', volume_id: 'v', chapter_id: 'c_live', paragraph_index: 0, scroll_percent: 1, extraMeta: {} };
    Sync.flushPendingSync();
    await tick(30);
    if (Sync._flushPromise) { try { await Sync._flushPromise; } catch (e) {} }
    await tick(30);
    return { label: label.textContent, queue: queued(S) };
  },
  async 'reconcile-unclaimed'() {
    const out = {};
    for (const unclaimed of [true, false]) {
      const { S, Sync, calls } = syncSetup({}, {
        '/api/sync/state': () => jsonRes({ exists: true, unclaimed, novels: [], progress: [] }),
        '/api/auth/register-device': () => jsonRes({ success: true, user_id: 'u1', sync_key: 'KEY-AAAA-BBBB' }),
      });
      S.setSyncKey('KEY-AAAA-BBBB');
      await Sync.reconcileProgress([]);
      await tick(30);
      out[unclaimed ? 'unclaimed' : 'claimed'] = calls.filter(c => c.path === '/api/auth/register-device').length;
    }
    return out;
  },
  async 'unlink-sends-key'() {
    const { S, Sync, bodies } = syncSetup({});
    S.setSyncKey('KEY-AAAA-BBBB');
    await Sync.unlinkDevice('dev_x');
    const b = bodies.find(x => x.path === '/api/devices/unlink');
    return { body: b && b.body };
  },

  async 'restore-refused'() {
    const toasts = [];
    const restores = [];
    let mode = '401';
    const fetchFn = async (url, opts) => {
      const p = String(url).split('?')[0];
      if (p !== '/api/restore') return jsonRes({});
      restores.push(JSON.parse(opts.body));
      if (mode === '401') return statusRes(401, { error: 'nope' });
      if (mode === 'net') throw new Error('network down');
      return statusRes(200, { success: true, novels_restored: 2 });
    };
    const ctx = makeContext([[path.join(JS, 'storage.js'), 'Storage'], [SYNC_JS, 'SyncService'], [APP_JS, 'App']], { fetch: fetchFn });
    makeBadge(ctx);
    ctx.SyncService.currentUserId = 'u1';
    ctx.Storage.setUserId('u1');
    ctx.Storage.setSyncKey('KEY-AAAA-BBBB');
    const App = ctx.App;
    App.showToast = m => { toasts.push(String(m)); };
    const backup = { novels: [{ id: 'n1' }], progress: [] };
    const out = {};
    out.first = await App.restoreMirrorToServer(backup, 'u1', 2);
    out.toastsFirst = toasts.slice();
    out.keySent = restores[0] && restores[0].sync_key;
    const n = restores.length;
    out.second = await App.restoreMirrorToServer(backup, 'u1', 2);
    out.secondFetches = restores.length - n;
    // the 10-minute wait is only for the refused account: another account on this phone still tries
    const m = restores.length;
    await App.restoreMirrorToServer(backup, 'u2', 1);
    out.otherAccountFetches = restores.length - m;
    App._restoreRefusedUntil = 0;
    mode = 'ok';
    toasts.length = 0;
    out.third = await App.restoreMirrorToServer(backup, 'u1', 2);
    out.toastsThird = toasts.slice();
    App._restoreRefusedUntil = 0;
    mode = 'net';
    toasts.length = 0;
    out.fourth = await App.restoreMirrorToServer(backup, 'u1', 2);
    out.toastsFourth = toasts.slice();
    return out;
  },
  async 'delete-refused'() {
    // 2026-12-21: a delete the server refused (401 not linked, 5xx) was toasted as "Deleted" with the book still there.
    const out = {};
    for (const mode of ['ok', '401', '500']) {
      const toasts = [], alerts = [], deletes = [];
      const fetchFn = async (url, opts) => {
        const p = String(url).split('?')[0];
        if (p !== '/api/novels/delete') return jsonRes({});
        deletes.push(JSON.parse(opts.body));
        if (mode === '401') return statusRes(401, { error: 'This device is not linked to that account.' });
        if (mode === '500') return htmlRes(500);
        return jsonRes({ success: true });
      };
      const ctx = makeContext([[path.join(JS, 'storage.js'), 'Storage'], [SYNC_JS, 'SyncService'], [APP_JS, 'App']],
        { fetch: fetchFn, confirm: () => true, alert: m => { alerts.push(String(m)); } });
      makeBadge(ctx);
      ctx.SyncService.currentUserId = 'u1';
      ctx.Storage.setUserId('u1');
      ctx.Storage.setSyncKey('KEY-AAAA-BBBB');
      ctx.IDB = { removeNovelFromMirror: async () => {} };
      const App = ctx.App;
      App.showToast = m => { toasts.push(String(m)); };
      App.showLoading = () => {};
      App.hideLoading = () => {};
      App.loadLibrary = async () => {};
      await App.deleteNovel('n1', 'Book One');
      out[mode] = { toasts, alerts, keySent: deletes[0] && deletes[0].sync_key };
    }
    return out;
  },
  async 'clear-offline-copy'() {
    const out = {};
    for (const withQueue of [true, false]) {
      const ctx = makeContext([[path.join(JS, 'storage.js'), 'Storage'], [SYNC_JS, 'SyncService'], [APP_JS, 'App']], { fetch: async () => jsonRes({}) });
      const label = makeBadge(ctx);
      ctx.SyncService.currentUserId = 'u1';
      ctx.Storage.setUserId('u1');
      label.textContent = 'SAVED COPY';
      if (withQueue) save(ctx.Storage, 'a');
      ctx.App.clearOfflineCopy();
      out[withQueue ? 'queued' : 'empty'] = label.textContent;
    }
    return out;
  },
};

(async () => {
  let result;
  try {
    if (!scenarios[scenario]) throw new Error('unknown scenario ' + scenario);
    result = await scenarios[scenario]();
  } catch (e) {
    result = { harnessError: String(e && e.stack || e) };
  }
  process.stdout.write(JSON.stringify(result) + '\n');
  process.exit(0);
})();
