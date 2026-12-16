// Runs the real App.loadLibrary(true) from public/js/app.js (with storage.js and sync.js) in Node's vm and prints one JSON
// object describing what it fetched and showed. Usage: node library_load_harness.js <mode> [path-to-app.js]
// Modes: 401, timeout, server-empty, server-has-them.
'use strict';
const fs = require('fs');
const path = require('path');
const vm = require('vm');

const JS = path.join(__dirname, '..', 'public', 'js');
const mode = process.argv[2];
const appPath = process.argv[3] || process.env.APP_JS || path.join(JS, 'app.js');

const MIRROR_NOVELS = [{ id: 'a', title: 'Book A' }, { id: 'b', title: 'Book B' }];
const jsonRes = (status, obj) => ({ ok: status >= 200 && status < 300, status, json: async () => obj });

function makeLocalStorage() {
  const m = new Map();
  return { getItem: k => (m.has(k) ? m.get(k) : null), setItem: (k, v) => { m.set(k, String(v)); }, removeItem: k => { m.delete(k); }, key: i => Array.from(m.keys())[i] || null, get length() { return m.size; } };
}

(async () => {
  const calls = [];
  const toasts = [];
  const restoreBodies = [];
  const fakeFetch = async (url, opts) => {
    const method = (opts && opts.method) || 'GET';
    const p = String(url).split('?')[0];
    calls.push({ method, path: p });
    if (p === '/api/restore') {
      restoreBodies.push(JSON.parse(opts.body));
      return jsonRes(200, { success: true, novels_restored: 2 });
    }
    if (p === '/api/novels') {
      if (mode === '401') return jsonRes(401, { error: 'unauthorized' });
      if (mode === 'timeout') throw new Error('network timeout');
      if (mode === 'server-empty') return jsonRes(200, { novels: [] });
      if (mode === 'server-has-them') return jsonRes(200, { novels: MIRROR_NOVELS });
    }
    if (p === '/api/last-read') {
      if (mode === '401') return jsonRes(401, {});
      if (mode === 'timeout') throw new Error('network timeout');
      return jsonRes(200, { last_read: null });
    }
    return jsonRes(200, {});
  };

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
    fetch: fakeFetch,
    Reader: {}, AutoScroll: {}, TTSEngine: {}, // other scripts app.js only re-exports at load
  };
  ctx.window = ctx;
  ctx.addEventListener = () => {};
  vm.createContext(ctx);
  const files = [[path.join(JS, 'storage.js'), 'Storage'], [path.join(JS, 'sync.js'), 'SyncService'], [appPath, 'App']];
  for (const [file, name] of files) {
    const src = fs.readFileSync(file, 'utf8');
    vm.runInContext(src + `\n;globalThis.__${name} = ${name};`, ctx, { filename: path.basename(file) });
    ctx[name] = ctx['__' + name];
  }
  const App = ctx.App;
  ctx.SyncService.currentUserId = 'u1';
  ctx.SyncService.reconcileProgress = async () => ({ pulled: 0 });
  ctx.IDB.getLibraryMirror = async () => ({ novels: MIRROR_NOVELS.map(n => ({ ...n })), volumes: [], chapters: [], progress: [] });
  ctx.IDB.saveLibraryMirror = async () => {};
  for (const fn of ['renderLibraryGrid', 'renderResumeHero', 'updateMirrorStatus', 'updateOfflineBadges', 'checkSleepTimerResume', 'retryPendingCovers', 'updateDeviceMirror']) App[fn] = () => {};
  App.showToast = m => { toasts.push(String(m)); };
  App.novels = [];

  await App.loadLibrary(true);

  console.log(JSON.stringify({
    mode,
    calls,
    restoreSent: calls.some(c => c.method === 'POST' && c.path === '/api/restore'),
    restoreNovelIds: restoreBodies.length ? (restoreBodies[0].backup_data.novels || []).map(n => n.id) : [],
    novels: (App.novels || []).map(n => n.id),
    toasts,
  }));
  process.exit(0);
})().catch(e => { console.error(e && e.stack || e); process.exit(1); });
