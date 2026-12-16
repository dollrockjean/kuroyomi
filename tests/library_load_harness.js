// Runs the real App.loadLibrary(true) from public/js/app.js (with storage.js and sync.js) in Node's vm and prints one JSON
// object describing what it fetched and showed. Usage: node library_load_harness.js <mode> [path-to-app.js]
// Modes: 401, timeout, server-empty, server-has-them, plus (round 3): bad-json (200 with a body json() rejects on),
// no-novels-array (200 JSON without a novels array), stall-body (headers arrive, body waits for the abort signal; the
// 20000 ms timer is a fake the harness fires, with a real 2 s race so old code reports hung:true instead of hanging),
// empty-mirror-401 / empty-mirror-timeout (nothing saved on the device), offline (navigator.onLine false), and
// seq:a,b,c (loads in a row, each step one of 401|ok|timeout; toasts are recorded per step in toastsPerStep).
'use strict';
const fs = require('fs');
const path = require('path');
const vm = require('vm');

const JS = path.join(__dirname, '..', 'public', 'js');
const mode = process.argv[2];
const seq = mode.startsWith('seq:') ? mode.slice(4).split(',') : null;
let stepMode = seq ? seq[0] : mode.replace('empty-mirror-', '');
const emptyMirror = mode.startsWith('empty-mirror-');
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
    if (p === '/api/auth/register-device') {
      return stepMode === 'tap-fail' ? jsonRes(500, { error: 'waking up' }) : jsonRes(200, { success: true, user_id: 'u1', sync_key: 'KEY-A' });
    }
    if (p === '/api/restore') {
      restoreBodies.push(JSON.parse(opts.body));
      return jsonRes(200, { success: true, novels_restored: 2 });
    }
    if (p === '/api/novels') {
      if (stepMode === 'bad-json') return { ok: true, status: 200, json: async () => { throw new SyntaxError('Unexpected token <'); } };
      if (stepMode === 'no-novels-array') return jsonRes(200, { error: 'waking up' });
      if (stepMode === 'stall-body') {
        return { ok: true, status: 200, json: () => new Promise((_, rej) => { opts.signal.addEventListener('abort', () => rej(new Error('aborted'))); }) };
      }
      if (stepMode === 'ok') return jsonRes(200, { novels: MIRROR_NOVELS });
      if (stepMode === '401') return jsonRes(401, { error: 'unauthorized' });
      if (stepMode === 'timeout') throw new Error('network timeout');
      if (stepMode === 'server-empty') return jsonRes(200, { novels: [] });
      if (stepMode === 'server-has-them') return jsonRes(200, { novels: MIRROR_NOVELS });
    }
    if (p === '/api/last-read') {
      if (stepMode === '401') return jsonRes(401, {});
      if (stepMode === 'timeout') throw new Error('network timeout');
      return jsonRes(200, { last_read: null });
    }
    return jsonRes(200, {});
  };

  // Timers of 15 s or more are fake and only fire when the harness says so; shorter ones are real.
  const fakeTimers = [];
  const fakeSetTimeout = (fn, ms, ...a) => {
    if (!(ms >= 15000)) return setTimeout(fn, ms, ...a);
    const t = { fn, ms, cleared: false, fired: false };
    fakeTimers.push(t);
    return t;
  };
  const fakeClearTimeout = (t) => { if (t && typeof t === 'object' && 'cleared' in t) t.cleared = true; else clearTimeout(t); };
  const statuses = [];
  const ctx = {
    console: { log() {}, warn() {}, error() {} },
    setTimeout: fakeSetTimeout, clearTimeout: fakeClearTimeout, setInterval, clearInterval, AbortController,
    Promise, JSON, Date, Math, Map, Set, Array, Object, Error, URLSearchParams, encodeURIComponent,
    performance: { now: () => Date.now() },
    requestAnimationFrame: () => 0, cancelAnimationFrame() {},
    navigator: { onLine: mode !== 'offline' },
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
  ctx.IDB.getLibraryMirror = async () => (emptyMirror ? null : { novels: MIRROR_NOVELS.map(n => ({ ...n })), volumes: [], chapters: [], progress: [] });
  const realUpdateStatus = ctx.SyncService.updateStatus.bind(ctx.SyncService);
  const label = { textContent: '' };
  const pill = { hidden: true };
  ctx.document.getElementById = (id) => (id === 'syncStatusText' ? label : (id === 'syncDot' ? { className: '', style: {}, classList: { add() {} } } : (id === 'syncStatusBadge' ? pill : null)));
  ctx.Storage.setSyncKey('KEY-A');
  ctx.Storage.setUserId('u1');
  ctx.SyncService.updateStatus = (st, text) => { statuses.push([st, text]); realUpdateStatus(st, text); };
  ctx.IDB.saveLibraryMirror = async () => {};
  for (const fn of ['renderLibraryGrid', 'renderResumeHero', 'updateMirrorStatus', 'updateOfflineBadges', 'checkSleepTimerResume', 'retryPendingCovers', 'updateDeviceMirror']) App[fn] = () => {};
  App.showToast = m => { toasts.push(String(m)); };
  App.novels = [];

  let hung = false;
  const toastsPerStep = [];
  if (seq) {
    for (const step of seq) {
      // 'mark-local-only': the badge already says a save is waiting, before the next load
      if (step === 'mark-local-only') { label.textContent = 'LOCAL ONLY'; toastsPerStep.push([]); continue; }
      if (step === 'mark-offline') { ctx.SyncService.updateStatus('offline', 'OFFLINE'); toastsPerStep.push([]); continue; }
      if (step === 'note-missing') {
        const before = toasts.length;
        App.noteOfflineCopy('missing', true);
        toastsPerStep.push(toasts.slice(before));
        continue;
      }
      // 'online': the phone gets signal back and the server now answers 'ok'
      if (step === 'online') {
        stepMode = 'ok';
        const before = toasts.length;
        await ctx.SyncService.handleOnline();
        toastsPerStep.push(toasts.slice(before));
        continue;
      }
      // 'tap' / 'tap-fail': he taps the sync pill (relink cooldown still running), the server then answers 'ok'
      if (step === 'tap' || step === 'tap-fail') {
        stepMode = step;
        const before = toasts.length;
        ctx.SyncService._relinkAt = Date.now();
        const origLoad = App.loadLibrary.bind(App);
        App.loadLibrary = (a) => { stepMode = 'ok'; return origLoad(a); };
        await App.retrySyncNow();
        App.loadLibrary = origLoad;
        toastsPerStep.push(toasts.slice(before));
        continue;
      }
      stepMode = step;
      const before = toasts.length;
      ctx.SyncService._relinkAt = 0;
      await App.loadLibrary(true);
      toastsPerStep.push(toasts.slice(before));
    }
  } else if (stepMode === 'stall-body') {
    const run = App.loadLibrary(true);
    await new Promise(r => setTimeout(r, 50));
    for (const t of fakeTimers) if (t.ms === 20000 && !t.cleared && !t.fired) { t.fired = true; t.fn(); }
    hung = await Promise.race([run.then(() => false), new Promise(r => setTimeout(() => r(true), 2000))]);
  } else {
    await App.loadLibrary(true);
  }

  console.log(JSON.stringify({
    hung, toastsPerStep, statuses, badgeText: label.textContent, pillHidden: pill.hidden,
    registers: calls.filter(c => c.path === '/api/auth/register-device').length,
    mode,
    calls,
    restoreSent: calls.some(c => c.method === 'POST' && c.path === '/api/restore'),
    restoreNovelIds: restoreBodies.length ? (restoreBodies[0].backup_data.novels || []).map(n => n.id) : [],
    novels: (App.novels || []).map(n => n.id),
    toasts,
  }));
  process.exit(0);
})().catch(e => { console.error(e && e.stack || e); process.exit(1); });
