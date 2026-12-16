// Runs the real public/js reader.js, sync.js, storage.js and autoscroll.js in Node's vm with minimal browser stubs
// and prints one JSON object for the scenario named on the command line.
// Usage: node reader_sync_harness.js <scenario>
'use strict';
const fs = require('fs');
const path = require('path');
const vm = require('vm');

const JS = path.join(__dirname, '..', 'public', 'js');
const scenario = process.argv[2];

function deferred() {
  let resolve, reject;
  const promise = new Promise((a, b) => { resolve = a; reject = b; });
  return { promise, resolve, reject };
}
const tick = (ms) => new Promise(r => setTimeout(r, ms || 0));
const jsonRes = (obj) => ({ ok: true, status: 200, json: async () => obj });

function makeLocalStorage(initial) {
  const m = new Map(Object.entries(initial || {}));
  return {
    getItem: k => (m.has(k) ? m.get(k) : null),
    setItem: (k, v) => { m.set(k, String(v)); },
    removeItem: k => { m.delete(k); },
    key: i => Array.from(m.keys())[i] || null,
    get length() { return m.size; },
  };
}

// Fresh context; `files` are run in order, each exposing its top-level const as globalThis[name].
function makeContext(files, extra) {
  const ctx = {
    console: { log() {}, warn() {}, error() {} },
    setTimeout, clearTimeout, setInterval, clearInterval, AbortController,
    Promise, JSON, Date, Math, Map, Set, Array, Object, Error,
    performance: { now: () => Date.now() },
    requestAnimationFrame: () => 0, cancelAnimationFrame() {},
    navigator: { onLine: true },
    localStorage: makeLocalStorage(),
    document: { createElement: () => { const el = { set textContent(v) { el._t = String(v); }, get innerHTML() { return el._t || ''; } }; return el; }, getElementById: () => null, querySelector: () => null, querySelectorAll: () => [], addEventListener() {}, documentElement: {}, body: {} },
    location: { href: 'http://localhost/', origin: 'http://localhost' },
    Headers: class { constructor() { this.m = new Map(); } has(k) { return this.m.has(k); } set(k, v) { this.m.set(k, v); } },
  };
  ctx.window = ctx;
  ctx.addEventListener = () => {};
  ctx.scrollBy = () => {};
  ctx.scrollTo = () => {};
  Object.assign(ctx, extra || {});
  vm.createContext(ctx);
  for (const [file, name] of files) {
    const src = fs.readFileSync(path.join(JS, file), 'utf8');
    vm.runInContext(src + `\n;globalThis.__${name} = ${name};`, ctx, { filename: file });
    ctx[name] = ctx['__' + name];
  }
  return ctx;
}

// Fake sync badge: SyncService.updateStatus writes its text into label.textContent.
function makeBadge(ctx) {
  const label = { textContent: '' };
  const dot = { className: '', style: {}, classList: { add() {} } };
  ctx.document.getElementById = (id) => (id === 'syncStatusText' ? label : id === 'syncDot' ? dot : id === 'syncStatusBadge' ? {} : null);
  return { label, dot };
}

const scenarios = {
  // Two taps: A's fetch returns after B's. B must stay the open chapter.
  async 'load-race'() {
    const fetches = { A: deferred(), B: deferred() };
    const progressSaves = [];
    const toasts = [];
    const ctx = makeContext([['reader.js', 'Reader']], {
      App: { showLoading() {}, hideLoading() {}, showToast: m => toasts.push(m), switchView() {} },
      Storage: { getUserId: () => 'u1' },
      SyncService: { currentUserId: 'u1' },
      TTSEngine: { refreshParagraphs() {} },
      IDB: { saveCachedChapter() {}, getChapter: async () => null, getCachedChapter: async () => null },
      fetch: (url) => fetches[decodeURIComponent(url.split('/').pop())].promise,
    });
    const R = ctx.Reader;
    R.renderChapterHtml = () => {};
    R.renderTOC = () => {};
    R.updateProgressPill = () => {};
    R.prefetchUpcomingChapters = () => {};
    R.saveCurrentProgress = () => { progressSaves.push(R.currentChapter && R.currentChapter.id); };
    const chap = id => ({ id, title: id, novel_title: 'N', volume_id: 'v' });
    const pA = R.loadChapter('A');
    const pB = R.loadChapter('B');
    fetches.B.resolve(jsonRes(chap('B')));
    const rB = await pB;
    fetches.A.resolve(jsonRes(chap('A')));
    const rA = await pA;
    return { current: R.currentChapter && R.currentChapter.id, resultA: rA && rA.id, resultB: rB && rB.id, progressSaves, toasts };
  },

  // The older load FAILS after the newer one succeeded: no error toast, newer chapter untouched.
  async 'load-race-error'() {
    const fetches = { A: deferred(), B: deferred() };
    const toasts = [];
    const painted = [];
    const ctx = makeContext([['reader.js', 'Reader']], {
      App: { showLoading() {}, hideLoading() {}, showToast: m => toasts.push(m), switchView() {} },
      Storage: { getUserId: () => 'u1' },
      SyncService: { currentUserId: 'u1' },
      TTSEngine: { refreshParagraphs() {} },
      IDB: { saveCachedChapter() {}, getChapter: async () => null, getCachedChapter: async () => null },
      fetch: (url) => fetches[decodeURIComponent(url.split('/').pop())].promise,
    });
    ctx.document.getElementById = (id) => (id === 'readerContent' ? { set innerHTML(v) { painted.push(v); } } : null);
    const R = ctx.Reader;
    R.renderChapterHtml = () => {};
    R.renderTOC = () => {};
    R.updateProgressPill = () => {};
    R.prefetchUpcomingChapters = () => {};
    R.saveCurrentProgress = () => {};
    const pA = R.loadChapter('A');
    const pB = R.loadChapter('B');
    fetches.B.resolve(jsonRes({ id: 'B', title: 'B', novel_title: 'N', volume_id: 'v' }));
    await pB;
    fetches.A.reject(new Error('boom'));
    const rA = await pA;
    return { current: R.currentChapter && R.currentChapter.id, resultA: rA, toasts, errorPaints: painted.length };
  },

  // The remote answer arrives after the user opened another book (switch=1) or not (switch=0, control).
  async 'remote-sync'() {
    const doSwitch = process.argv[3] === '1';
    const fetchD = deferred();
    const saves = [];
    const loads = [];
    const ctx = makeContext([['reader.js', 'Reader']], {
      App: { currentView: 'reader', showToast() {} },
      Storage: { getUserId: () => 'u1', getLocalProgress: () => null, saveLocalProgress: (n, p) => saves.push([n, p.chapterId]) },
      fetch: () => fetchD.promise,
    });
    const R = ctx.Reader;
    R.currentNovel = { id: 'novel-old' };
    R.currentChapter = { id: 'c1' };
    R.chapterList = [{ id: 'c1' }, { id: 'c9' }];
    R.loadChapter = async (id) => { loads.push(id); };
    const p = R.checkRemoteSync();
    if (doSwitch) { R.currentNovel = { id: 'novel-new' }; R.currentChapter = { id: 'x1' }; }
    fetchD.resolve(jsonRes({ progress: { chapter_id: 'c9', volume_id: 'v', updated_at: 4102444800, paragraph_index: 3, scroll_percent: 10 } }));
    await p;
    return { saves, loads };
  },

  async 'queue-keeps-newer'() {
    const ctx = makeContext([['storage.js', 'Storage']]);
    const S = ctx.Storage;
    S.queueOfflineProgress({ novel_id: 'n', chapter_id: 'new', client_ts: 200 });
    S.queueOfflineProgress({ novel_id: 'n', chapter_id: 'old', client_ts: 100 });
    const afterOlder = S.getOfflineProgressQueue().map(r => r.chapter_id);
    S.queueOfflineProgress({ novel_id: 'n', chapter_id: 'newest', client_ts: 300 });
    const afterNewer = S.getOfflineProgressQueue().map(r => r.chapter_id);
    return { afterOlder, afterNewer };
  },

  async 'queue-corrupt'() {
    const ctx = makeContext([['storage.js', 'Storage']]);
    const S = ctx.Storage;
    ctx.localStorage.setItem(S.OFFLINE_QUEUE_KEY, '{}');
    const objectQueue = S.getOfflineProgressQueue();
    ctx.localStorage.setItem(S.OFFLINE_QUEUE_KEY, '"text"');
    const stringQueue = S.getOfflineProgressQueue();
    S.queueOfflineProgress({ novel_id: 'n', chapter_id: 'c', client_ts: 1 }); // must not throw on a corrupt queue
    return { objectQueue, stringQueue };
  },

  // A throw inside the flush must not leave _flushingQueue set forever.
  async 'flush-throws'() {
    let fetchCalls = 0;
    const ctx = makeContext([['storage.js', 'Storage'], ['sync.js', 'SyncService']]);
    ctx.fetch = async () => { fetchCalls++; return jsonRes({ success: true, applied: true, updated_at: 5 }); };
    const S = ctx.Storage;
    const Sync = ctx.SyncService;
    S.queueOfflineProgress({ novel_id: 'n', chapter_id: 'c', client_ts: 1 });
    const realGetUserId = S.getUserId;
    S.getUserId = () => { throw new Error('storage blocked'); };
    let threw = false;
    try { await Sync.flushOfflineQueue(); } catch (e) { threw = true; }
    const flagAfterThrow = !!Sync._flushingQueue;
    S.getUserId = realGetUserId;
    await Sync.flushOfflineQueue();
    return { threw, flagAfterThrow, fetchCallsAfterRecovery: fetchCalls };
  },

  // Server answers applied:false (stale save): local progress must stay as it was.
  async 'applied-false'() {
    const applied = process.argv[3] !== 'false';
    const ctx = makeContext([['storage.js', 'Storage'], ['sync.js', 'SyncService']]);
    ctx.fetch = async () => jsonRes({ success: true, applied, updated_at: 9999 });
    const S = ctx.Storage;
    const Sync = ctx.SyncService;
    S.saveLocalProgress('n', { volumeId: 'v', chapterId: 'mine', paragraphIndex: 1, scrollPercent: 1, savedAt: 1000 }, 'u1');
    Sync._syncSeq = 1;
    Sync.lastPendingProgress = { user_id: 'u1', novel_id: 'n', chapter_id: 'rejected', paragraph_index: 5, scroll_percent: 50, seq: 1, client_ts: 1 };
    Sync.flushPendingSync();
    await tick(20);
    const local = S.getLocalProgress('n', 'u1');
    return { chapterId: local.chapterId, savedAt: local.savedAt };
  },

  // A refused save whose spot is still the local one: its device-clock stamp (here far "newer" than the winner)
  // must be re-stamped just older than the server's winner, so it is never pushed over the newer spot.
  async 'refused-restamp'() {
    const viaQueue = process.argv[3] === 'queue';
    const ctx = makeContext([['storage.js', 'Storage'], ['sync.js', 'SyncService']]);
    ctx.fetch = async () => jsonRes({ success: true, applied: false, updated_at: 5000 });
    const S = ctx.Storage;
    const Sync = ctx.SyncService;
    S.saveLocalProgress('n', { volumeId: 'v', chapterId: 'c8', paragraphIndex: 5, scrollPercent: 50, savedAt: 5180000 }, 'u1');
    const rec = { user_id: 'u1', novel_id: 'n', chapter_id: 'c8', paragraph_index: 5, scroll_percent: 50, seq: 1, client_ts: 5180000, queued_at: 1 };
    if (viaQueue) {
      S.setOfflineProgressQueue([rec]);
      await Sync.flushOfflineQueue();
    } else {
      Sync._syncSeq = 1;
      Sync.lastPendingProgress = rec;
      Sync.flushPendingSync();
    }
    await tick(20);
    const local = S.getLocalProgress('n', 'u1');
    return { chapterId: local.chapterId, paragraphIndex: local.paragraphIndex, savedAt: local.savedAt };
  },

  // Library-open reconcile. mode: refused | accepted | newer-remote
  async 'reconcile'() {
    const mode = process.argv[3];
    const ctx = makeContext([['storage.js', 'Storage'], ['sync.js', 'SyncService']]);
    const S = ctx.Storage;
    const Sync = ctx.SyncService;
    Sync.currentUserId = 'u1';
    let posts = 0;
    const remoteRow = { novel_id: 'n', volume_id: 'v', chapter_id: 'theirs', paragraph_index: 7, scroll_percent: 70, updated_at: mode === 'newer-remote' ? 5000 : 2000 };
    ctx.fetch = async (url) => {
      if (String(url).includes('/api/sync/state')) return jsonRes({ progress: [remoteRow], novels: [{ id: 'n' }] });
      posts++;
      return jsonRes({ success: true, applied: mode === 'accepted', updated_at: mode === 'accepted' ? 4000 : 2000 });
    };
    S.saveLocalProgress('n', { volumeId: 'v', chapterId: 'mine', paragraphIndex: 1, scrollPercent: 1, savedAt: mode === 'newer-remote' ? 1000 : 9000000 }, 'u1');
    const first = await Sync.reconcileProgress([{ id: 'n' }]);
    const afterFirst = S.getLocalProgress('n', 'u1');
    const second = await Sync.reconcileProgress([{ id: 'n' }]);
    return { first, second, posts, chapterId: afterFirst.chapterId, savedAt: afterFirst.savedAt, paragraphIndex: afterFirst.paragraphIndex };
  },

  // Library open with a save still in the offline queue: reconcile must send the queue and wait for it BEFORE it
  // reads the server state, so the state it decides on already holds that save (one time base).
  // mode: first (queue sent by reconcile) | running (a flush the 'online' event started is still in flight)
  //       | fails (the queued save cannot be sent: the book is neither pushed nor pulled over)
  async 'reconcile-queue-first'() {
    const mode = process.argv[3] || 'first';
    const ctx = makeContext([['storage.js', 'Storage'], ['sync.js', 'SyncService']]);
    const S = ctx.Storage;
    const Sync = ctx.SyncService;
    Sync.currentUserId = 'u1';
    const log = [];
    let serverRow = { novel_id: 'n', volume_id: 'v', chapter_id: 'theirs', paragraph_index: 7, scroll_percent: 70, updated_at: 2000 };
    const postGate = deferred();
    ctx.fetch = async (url, opts) => {
      if (String(url).includes('/api/sync/state')) {
        log.push('state');
        return jsonRes({ progress: [serverRow], novels: [{ id: 'n' }] });
      }
      log.push('post-start');
      if (mode === 'running') await postGate.promise;
      if (mode === 'fails') { log.push('post-fail'); throw new TypeError('Failed to fetch'); }
      const b = JSON.parse(opts.body);
      serverRow = { novel_id: 'n', volume_id: b.volume_id, chapter_id: b.chapter_id, paragraph_index: b.paragraph_index, scroll_percent: b.scroll_percent, updated_at: 3000 };
      log.push('post-done');
      return jsonRes({ success: true, applied: true, updated_at: 3000 });
    };
    // Offline save on a phone whose clock runs fast: device-time stamp far ahead of the server's.
    S.saveLocalProgress('n', { volumeId: 'v', chapterId: 'mine', paragraphIndex: 3, scrollPercent: 30, savedAt: 9000000 }, 'u1');
    S.setOfflineProgressQueue([{ user_id: 'u1', novel_id: 'n', volume_id: 'v', chapter_id: 'mine', paragraph_index: 3, scroll_percent: 30, client_ts: 9000000, queued_at: 1 }]);
    let running = null;
    if (mode === 'running') { running = Sync.flushOfflineQueue(); await tick(5); }
    const rp = Sync.reconcileProgress([{ id: 'n' }]);
    if (mode === 'running') { await tick(20); log.push('release'); postGate.resolve(); await running; }
    const result = await rp;
    const local = S.getLocalProgress('n', 'u1');
    return { log, result, chapterId: local.chapterId, savedAt: local.savedAt, queued: S.getOfflineProgressQueue().length,
      posts: log.filter(x => x === 'post-start').length };
  },

  // Sync-badge stub: records the last label updateStatus wrote.
  // (helper scenarios below share it through makeBadge)

  // An errored live save (HTTP 500 with a non-JSON body, or 200 without success) must be queued, not dropped.
  async 'errored-live-save'() {
    const mode = process.argv[3]; // 500-html | ok-nosuccess | 500-json
    const warns = [];
    const ctx = makeContext([['storage.js', 'Storage'], ['sync.js', 'SyncService']]);
    ctx.console = { log() {}, warn: (...a) => warns.push(a.map(String).join(' ')), error() {} };
    const badge = makeBadge(ctx);
    ctx.fetch = async () => {
      if (mode === '500-html') return { ok: false, status: 500, json: async () => { throw new SyntaxError('Unexpected token <'); } };
      if (mode === '500-json') return { ok: false, status: 500, json: async () => ({ error: 'boom' }) };
      return { ok: true, status: 200, json: async () => ({ hello: 'world' }) };
    };
    const Sync = ctx.SyncService;
    Sync._syncSeq = 1;
    Sync.lastPendingProgress = { user_id: 'u1', novel_id: 'nov-x', chapter_id: 'c3', paragraph_index: 2, scroll_percent: 20, seq: 1, client_ts: 7 };
    Sync.flushPendingSync();
    await tick(20);
    const q = ctx.Storage.getOfflineProgressQueue();
    return { queued: q.map(r => [r.novel_id, r.chapter_id]), label: badge.label.textContent, warned: warns.some(w => w.includes('nov-x') && w.includes('500')) };
  },

  // A save the server refused as stale (applied:false) was not saved: no SAVED badge, not counted in the replay toast.
  async 'refused-not-saved'() {
    const mode = process.argv[3]; // live | queue
    const ctx = makeContext([['storage.js', 'Storage'], ['sync.js', 'SyncService']]);
    const badge = makeBadge(ctx);
    const toasts = [];
    ctx.App = { showToast: m => toasts.push(m) };
    // queue mode: novel a is refused, novel b is accepted
    ctx.fetch = async (url, opts) => {
      const body = JSON.parse(opts.body);
      return jsonRes({ success: true, applied: mode === 'queue' ? body.novel_id === 'b' : false, updated_at: 5000 });
    };
    const S = ctx.Storage;
    const Sync = ctx.SyncService;
    if (mode === 'live') {
      Sync._syncSeq = 1;
      Sync.lastPendingProgress = { user_id: 'u1', novel_id: 'a', chapter_id: 'c1', paragraph_index: 1, scroll_percent: 1, seq: 1, client_ts: 1 };
      Sync.flushPendingSync();
      await tick(20);
    } else {
      S.setOfflineProgressQueue([
        { user_id: 'u1', novel_id: 'a', chapter_id: 'c1', paragraph_index: 1, scroll_percent: 1, client_ts: 1, queued_at: 1 },
        { user_id: 'u1', novel_id: 'b', chapter_id: 'c1', paragraph_index: 1, scroll_percent: 1, client_ts: 1, queued_at: 2 },
      ]);
      await Sync.flushOfflineQueue();
    }
    return { label: badge.label.textContent, toasts, queueLeft: S.getOfflineProgressQueue().length };
  },

  // A hung progress POST must be aborted by the timeout (fake timers: the 15 s timer is fired by hand).
  async 'progress-timeout'() {
    const mode = process.argv[3]; // live | queue | reconcile
    const timers = [];
    let seq = 0;
    const signals = [];
    const ctx = makeContext([['storage.js', 'Storage'], ['sync.js', 'SyncService']], {
      setTimeout: (fn, ms) => { const id = ++seq; timers.push({ id, fn, ms }); return id; },
      clearTimeout: (id) => { const i = timers.findIndex(t => t.id === id); if (i >= 0) timers.splice(i, 1); },
    });
    const S = ctx.Storage;
    const Sync = ctx.SyncService;
    Sync.currentUserId = 'u1';
    let progressOpts = null;
    ctx.fetch = (url, opts) => {
      if (String(url).includes('/api/sync/state')) {
        return Promise.resolve(jsonRes({ progress: [], novels: [{ id: 'n' }] }));
      }
      progressOpts = opts;
      signals.push(opts && opts.signal);
      return new Promise((_, reject) => {
        opts.signal.addEventListener('abort', () => reject(new Error('aborted')));
      });
    };
    const fire = () => { const t = timers.find(x => x.ms === 15000); if (t) t.fn(); return !!t; };
    let result = {};
    if (mode === 'live') {
      Sync._syncSeq = 1;
      Sync.lastPendingProgress = { user_id: 'u1', novel_id: 'n', chapter_id: 'c1', paragraph_index: 1, scroll_percent: 1, seq: 1, client_ts: 1 };
      Sync.flushPendingSync();
      await tick(5);
      const fired = fire();
      await tick(10);
      result = { fired, keepalive: !!(progressOpts && progressOpts.keepalive), queued: S.getOfflineProgressQueue().length };
    } else if (mode === 'queue') {
      S.setOfflineProgressQueue([{ user_id: 'u1', novel_id: 'n', chapter_id: 'c1', paragraph_index: 1, scroll_percent: 1, client_ts: 1, queued_at: 1 }]);
      const p = Sync.flushOfflineQueue();
      await tick(5);
      const fired = fire();
      await p;
      result = { fired, queued: S.getOfflineProgressQueue().length, tries: (S.getOfflineProgressQueue()[0] || {}).tries || 0, flagAfter: !!Sync._flushingQueue };
    } else {
      S.saveLocalProgress('n', { volumeId: 'v', chapterId: 'mine', paragraphIndex: 1, scrollPercent: 1, savedAt: 9000000 }, 'u1');
      const p = Sync.reconcileProgress([{ id: 'n' }]);
      await tick(5);
      const fired = fire();
      const r = await p;
      result = { fired, pushed: r.pushed, localSavedAt: S.getLocalProgress('n', 'u1').savedAt };
    }
    result.signalPassed = signals.length > 0 && signals.every(sg => sg && typeof sg.aborted === 'boolean');
    result.aborted = signals.length > 0 && signals.every(sg => sg && sg.aborted === true);
    return result;
  },

  // A queued save the server answers with an error is dropped after 8 strikes; network errors never count.
  async 'queue-strikes'() {
    const mode = process.argv[3]; // error | network | missing
    const warns = [];
    const ctx = makeContext([['storage.js', 'Storage'], ['sync.js', 'SyncService']]);
    ctx.console = { log() {}, warn: (...a) => warns.push(a.map(String).join(' ')), error() {} };
    ctx.fetch = async () => {
      if (mode === 'network') throw new TypeError('Failed to fetch');
      if (mode.startsWith('missing')) return { ok: false, status: 404, json: async () => ({ missing: true }) };
      // 'error': a real refusal (4xx with a body). A 5xx is an outage and never strikes, however old the save.
      return { ok: false, status: 400, json: async () => ({ error: 'nope' }) };
    };
    const S = ctx.Storage;
    const Sync = ctx.SyncService;
    // queued now, or 46 days ago for '-ancient' modes (past the 45-day cap)
    const queuedAt = mode.endsWith('-ancient') ? Date.now() - 46 * 24 * 3600 * 1000 : Date.now();
    S.setOfflineProgressQueue([{ user_id: 'u1', novel_id: 'n', chapter_id: 'c1', paragraph_index: 1, scroll_percent: 1, client_ts: 1, queued_at: queuedAt }]);
    const left = [];
    const tries = [];
    for (let i = 0; i < 10; i++) {
      await Sync.flushOfflineQueue();
      const q = S.getOfflineProgressQueue();
      left.push(q.length);
      tries.push(q.length ? (q[0].tries || 0) : null);
    }
    return { left, tries, warned: warns.some(w => w.includes('n') && w.includes('400')) };
  },

  // The pause timeout must not resume the loop while the chapter-end handler is still waiting.
  async 'autoscroll-advance'() {
    let callbackCalls = 0;
    const release = deferred();
    const timers = [];
    const ctx = makeContext([['autoscroll.js', 'AutoScroll']], {
      setTimeout: (fn, ms) => { timers.push({ fn, ms }); return timers.length; },
      clearTimeout() {},
      innerHeight: 100, scrollY: 1000,
    });
    ctx.document.documentElement = { scrollHeight: 1000 };
    ctx.scrollBy = () => {};
    const A = ctx.AutoScroll;
    A.onChapterEndCallback = async () => { callbackCalls++; await release.promise; return { id: 'next' }; };
    A.isActive = true; A.isPaused = false; A.speed = 30;
    A.hidePill = () => {}; A.updatePillUI = () => {};
    const listeners = {};
    ctx.addEventListener = (ev, fn) => { listeners[ev] = fn; };
    A.bindEvents();
    listeners.wheel({});                        // user scroll: pauses and arms the 2.2s resume timer
    A.isPaused = false;                         // (e.g. a menu closed) the loop runs again and hits the bottom
    A.loop();
    timers.find(t => t.ms === 800).fn();        // chapter-end handler now waits on the callback
    await tick(0);
    timers.find(t => t.ms === 2200).fn();       // the pause timer fires while the handler is still waiting
    const callsDuringWait = callbackCalls;
    const scheduledAfterResume = timers.filter(t => t.ms === 800).length;
    const pausedDuring = A.isPaused;
    release.resolve();
    await tick(5);
    return { callsDuringWait, scheduledAfterResume, pausedDuring, callsAfter: callbackCalls, advancingAfter: !!A._advancing };
  },

  // 401 handling (progress writes need the device token). mode:
  //   queue-401      a queued save answered 401 ten flushes in a row: kept, tries 0, relink at most once per 60 s
  //   relink-ok      401 until the device is re-registered, then the retry in the same flush sends the save
  //   live-401       a live save answered 401 is queued and a relink is attempted
  //   relink-other   the register answer is for another account: nothing adopted
  //   relink-nokey   no real sync key stored: no register call at all
  // A save queued while a flush is already running (its trigger got the running flush back) goes out in a
  // follow-up pass right after it, not at some later trigger. mode: followup | offline (follow-up fails: kept)
  async 'flush-followup'() {
    const mode = process.argv[3] || 'followup';
    const ctx = makeContext([['storage.js', 'Storage'], ['sync.js', 'SyncService']]);
    const S = ctx.Storage;
    const Sync = ctx.SyncService;
    Sync.currentUserId = 'u1';
    const gate = deferred();
    const sent = [];
    let first = true;
    ctx.fetch = async (url, opts) => {
      const b = JSON.parse(opts.body);
      if (first) { first = false; await gate.promise; }
      else if (mode === 'offline') throw new TypeError('Failed to fetch');
      sent.push(b.novel_id);
      return jsonRes({ success: true, applied: true, updated_at: 5000 });
    };
    S.setOfflineProgressQueue([{ user_id: 'u1', novel_id: 'a', chapter_id: 'c1', paragraph_index: 1, scroll_percent: 1, client_ts: 1, queued_at: 1 }]);
    const running = Sync.flushOfflineQueue();
    await tick(5);
    S.queueOfflineProgress({ user_id: 'u1', novel_id: 'b', chapter_id: 'c2', paragraph_index: 2, scroll_percent: 2, client_ts: 2 });
    const second = Sync.flushOfflineQueue();
    const third = Sync.flushOfflineQueue();
    gate.resolve();
    await running;
    await second;
    await third;
    return { sent, sameFollowUp: second === third, queued: S.getOfflineProgressQueue().map(r => r.novel_id),
      flushPending: !!Sync._flushPromise, followUpPending: !!Sync._flushFollowUp };
  },

  // Library open while the server does not know this device (401 on /api/sync/state): relink once, read again.
  async 'state-401-relink'() {
    const mode = process.argv[3] || 'ok';
    const ctx = makeContext([['storage.js', 'Storage'], ['sync.js', 'SyncService']]);
    const S = ctx.Storage;
    const Sync = ctx.SyncService;
    S.setUserId('u1');
    S.setSyncKey('KEY-AAAA-BBBB');
    Sync.currentUserId = 'u1';
    let linked = false, registerCalls = 0, stateCalls = 0;
    ctx.fetch = async (url) => {
      const u = String(url);
      if (u.includes('/api/auth/register-device')) {
        registerCalls++;
        if (mode === 'ok') { linked = true; return jsonRes({ success: true, user_id: 'u1', sync_key: 'KEY-AAAA-BBBB' }); }
        return { ok: false, status: 500, json: async () => ({}) };
      }
      if (u.includes('/api/sync/state')) {
        stateCalls++;
        if (!linked) return { ok: false, status: 401, json: async () => ({ error: 'not linked' }) };
        return jsonRes({ progress: [{ novel_id: 'n', volume_id: 'v', chapter_id: 'theirs', paragraph_index: 4, scroll_percent: 40, updated_at: 5000 }], novels: [{ id: 'n' }] });
      }
      return jsonRes({});
    };
    S.saveLocalProgress('n', { volumeId: 'v', chapterId: 'mine', paragraphIndex: 1, scrollPercent: 1, savedAt: 1000 }, 'u1');
    const result = await Sync.reconcileProgress([{ id: 'n' }]);
    return { result, registerCalls, stateCalls, chapterId: S.getLocalProgress('n', 'u1').chapterId };
  },

  async 'relink'() {
    const mode = process.argv[3];
    const ctx = makeContext([['storage.js', 'Storage'], ['sync.js', 'SyncService']]);
    const S = ctx.Storage;
    const Sync = ctx.SyncService;
    S.setUserId('u1');
    if (mode !== 'relink-nokey') S.setSyncKey('KEY-AAAA-BBBB');
    Sync.currentUserId = 'u1';
    Sync.currentSyncKey = 'KEY-AAAA-BBBB';
    let registerCalls = 0, progressPosts = 0, linked = false;
    ctx.fetch = async (url) => {
      const u = String(url);
      if (u.includes('/api/auth/register-device')) {
        registerCalls++;
        if (mode === 'relink-ok' || mode === 'live-401') { linked = true; return jsonRes({ success: true, user_id: 'u1', sync_key: 'KEY-AAAA-BBBB' }); }
        if (mode === 'relink-other') return jsonRes({ success: true, user_id: 'u2', sync_key: 'KEY-OTHER-0000' });
        return { ok: false, status: 500, json: async () => ({ error: 'no' }) };
      }
      if (u.includes('/api/progress')) {
        progressPosts++;
        if (linked) return jsonRes({ success: true, applied: true, updated_at: 5000 });
        return { ok: false, status: 401, json: async () => ({ error: 'not linked' }) };
      }
      return jsonRes({});
    };
    const rec = { user_id: 'u1', novel_id: 'n', volume_id: 'v', chapter_id: 'c1', paragraph_index: 3, scroll_percent: 30, seq: 1, client_ts: 1000, queued_at: 1 };
    if (mode === 'queue-401') {
      S.setOfflineProgressQueue([rec]);
      for (let i = 0; i < 10; i++) await Sync.flushOfflineQueue();
      const q = S.getOfflineProgressQueue();
      return { queueLen: q.length, tries: q[0] && (q[0].tries || 0), registerCalls, progressPosts };
    }
    if (mode === 'relink-ok') {
      S.setOfflineProgressQueue([rec]);
      await Sync.flushOfflineQueue();
      return { queueLen: S.getOfflineProgressQueue().length, registerCalls, progressPosts };
    }
    if (mode === 'live-401') {
      Sync._syncSeq = 1;
      Sync.lastPendingProgress = { ...rec };
      Sync.flushPendingSync();
      await tick(50);
      return { queueLen: S.getOfflineProgressQueue().length, registerCalls, progressPosts };
    }
    if (mode === 'relink-other') {
      const ok = await Sync.relinkDevice();
      return { ok, registerCalls, storedKey: S.getSyncKey(), currentSyncKey: Sync.currentSyncKey, userId: S.getUserId() };
    }
    if (mode === 'relink-nokey') {
      const ok = await Sync.relinkDevice();
      return { ok, registerCalls };
    }
    throw new Error('unknown mode ' + mode);
  },
  // ---- Added 2026-12-15 (test-gap burn): settings 401, live 401 badge, reconcile push 401, relink edges, queue of 2.

  // Settings POST answers 401 until the device is linked again. mode: ok | fail
  async 'settings-401'() {
    const mode = process.argv[3] || 'ok';
    const ctx = makeContext([['storage.js', 'Storage'], ['sync.js', 'SyncService']]);
    const S = ctx.Storage;
    const Sync = ctx.SyncService;
    S.setUserId('u1');
    S.setSyncKey('KEY-AAAA-BBBB');
    Sync.currentUserId = 'u1';
    let adopted = false, registerCalls = 0, settingsPosts = 0, linked = false;
    ctx.App = { adoptServerSettings() { adopted = true; } };
    ctx.fetch = async (url) => {
      const u = String(url);
      if (u.includes('/api/auth/register-device')) {
        registerCalls++;
        if (mode === 'ok') { linked = true; return jsonRes({ success: true, user_id: 'u1', sync_key: 'KEY-AAAA-BBBB' }); }
        return { ok: false, status: 500, json: async () => ({}) };
      }
      if (u.includes('/api/settings')) {
        settingsPosts++;
        if (linked) return jsonRes({ success: true, applied: true });
        return { ok: false, status: 401, json: async () => ({ applied: false, settings: { theme: 'server-theme', updated_at: 9999 }, updated_at: 9999 }) };
      }
      return jsonRes({});
    };
    await Sync.syncSettings({ theme: 'mine-theme' });
    await tick(900);
    const local = S.getLocalSettings();
    return { registerCalls, settingsPosts, adopted, localTheme: local && local.theme };
  },

  // A live save (flushPendingSync, not the queue path) answered 401. mode: fail (register 500) | ok
  async 'live-401'() {
    const mode = process.argv[3] || 'fail';
    const ctx = makeContext([['storage.js', 'Storage'], ['sync.js', 'SyncService']]);
    const badge = makeBadge(ctx);
    const S = ctx.Storage;
    const Sync = ctx.SyncService;
    S.setUserId('u1');
    S.setSyncKey('KEY-AAAA-BBBB');
    Sync.currentUserId = 'u1';
    let registerCalls = 0, progressPosts = 0, linked = false;
    ctx.fetch = async (url) => {
      const u = String(url);
      if (u.includes('/api/auth/register-device')) {
        registerCalls++;
        if (mode === 'ok') { linked = true; return jsonRes({ success: true, user_id: 'u1', sync_key: 'KEY-AAAA-BBBB' }); }
        return { ok: false, status: 500, json: async () => ({}) };
      }
      if (u.includes('/api/progress')) {
        progressPosts++;
        if (linked) return jsonRes({ success: true, applied: true, updated_at: 5000 });
        return { ok: false, status: 401, json: async () => ({ error: 'not linked' }) };
      }
      return jsonRes({});
    };
    Sync._syncSeq = 1;
    Sync.lastPendingProgress = { user_id: 'u1', novel_id: 'n', volume_id: 'v', chapter_id: 'c1', paragraph_index: 3, scroll_percent: 30, seq: 1, client_ts: 1000, queued_at: 1 };
    Sync.flushPendingSync();
    await tick(80);
    return { queueLen: S.getOfflineProgressQueue().length, registerCalls, progressPosts, label: badge.label.textContent };
  },

  // Library-open reconcile: the push of a newer local spot answers 401. mode: ok | fail
  async 'reconcile-push-401'() {
    const mode = process.argv[3] || 'ok';
    const ctx = makeContext([['storage.js', 'Storage'], ['sync.js', 'SyncService']]);
    const S = ctx.Storage;
    const Sync = ctx.SyncService;
    S.setUserId('u1');
    S.setSyncKey('KEY-AAAA-BBBB');
    Sync.currentUserId = 'u1';
    let registerCalls = 0, progressPosts = 0, linked = false;
    ctx.fetch = async (url) => {
      const u = String(url);
      if (u.includes('/api/auth/register-device')) {
        registerCalls++;
        if (mode === 'ok') { linked = true; return jsonRes({ success: true, user_id: 'u1', sync_key: 'KEY-AAAA-BBBB' }); }
        return { ok: false, status: 500, json: async () => ({}) };
      }
      if (u.includes('/api/sync/state')) {
        return jsonRes({ progress: [{ novel_id: 'n', volume_id: 'v', chapter_id: 'theirs', paragraph_index: 7, scroll_percent: 70, updated_at: 2000 }], novels: [{ id: 'n' }] });
      }
      if (u.includes('/api/progress')) {
        progressPosts++;
        if (linked) return jsonRes({ success: true, applied: true, updated_at: 3000 });
        return { ok: false, status: 401, json: async () => ({ error: 'not linked' }) };
      }
      return jsonRes({});
    };
    S.saveLocalProgress('n', { volumeId: 'v', chapterId: 'mine', paragraphIndex: 3, scrollPercent: 30, savedAt: 9000000 }, 'u1');
    const result = await Sync.reconcileProgress([{ id: 'n' }]);
    const local = S.getLocalProgress('n', 'u1');
    return { result, registerCalls, progressPosts, chapterId: local.chapterId, savedAt: local.savedAt };
  },

  // relinkDevice edge cases. mode: simultaneous | success-false | bad-json | throws
  async 'relink-edges'() {
    const mode = process.argv[3];
    const ctx = makeContext([['storage.js', 'Storage'], ['sync.js', 'SyncService']]);
    const S = ctx.Storage;
    const Sync = ctx.SyncService;
    S.setUserId('u1');
    S.setSyncKey('KEY-AAAA-BBBB');
    Sync.currentUserId = 'u1';
    Sync.currentSyncKey = 'KEY-AAAA-BBBB';
    let registerCalls = 0, linked = false;
    const gate = deferred();
    ctx.fetch = async (url) => {
      const u = String(url);
      if (u.includes('/api/auth/register-device')) {
        registerCalls++;
        if (mode === 'success-false') return jsonRes({ success: false, user_id: 'u1', sync_key: 'KEY-NEW-0000' });
        if (mode === 'bad-json') return { ok: true, status: 200, json: async () => { throw new SyntaxError('Unexpected token <'); } };
        if (mode === 'throws') throw new TypeError('Failed to fetch');
        await gate.promise;
        linked = true;
        return jsonRes({ success: true, user_id: 'u1', sync_key: 'KEY-AAAA-BBBB' });
      }
      if (u.includes('/api/progress')) {
        if (linked) return jsonRes({ success: true, applied: true, updated_at: 5000 });
        return { ok: false, status: 401, json: async () => ({ error: 'not linked' }) };
      }
      return jsonRes({});
    };
    if (mode === 'simultaneous') {
      const rec = (id) => ({ user_id: 'u1', novel_id: id, volume_id: 'v', chapter_id: 'c1', paragraph_index: 1, scroll_percent: 1, seq: 1, client_ts: 1000, queued_at: 1 });
      S.setOfflineProgressQueue([rec('q')]);
      const flush = Sync.flushOfflineQueue();
      Sync._syncSeq = 1;
      for (const id of ['l1', 'l2']) { Sync.lastPendingProgress = rec(id); Sync.flushPendingSync(); }
      await tick(30);
      const direct = Sync.relinkDevice();
      gate.resolve();
      await flush; await direct;
      await tick(50);
      return { registerCalls };
    }
    const ok = await Sync.relinkDevice();
    return { ok, registerCalls, storedKey: S.getSyncKey(), currentSyncKey: Sync.currentSyncKey };
  },

  // Queue of two records (two books), both answer 401 until the device is linked. mode: ok | fail
  async 'queue2-401'() {
    const mode = process.argv[3] || 'ok';
    const ctx = makeContext([['storage.js', 'Storage'], ['sync.js', 'SyncService']]);
    const S = ctx.Storage;
    const Sync = ctx.SyncService;
    S.setUserId('u1');
    S.setSyncKey('KEY-AAAA-BBBB');
    Sync.currentUserId = 'u1';
    let registerCalls = 0, linked = false;
    const sent = [];
    ctx.fetch = async (url, opts) => {
      const u = String(url);
      if (u.includes('/api/auth/register-device')) {
        registerCalls++;
        if (mode === 'ok') { linked = true; return jsonRes({ success: true, user_id: 'u1', sync_key: 'KEY-AAAA-BBBB' }); }
        return { ok: false, status: 500, json: async () => ({}) };
      }
      if (u.includes('/api/progress')) {
        if (linked) { sent.push(JSON.parse(opts.body).novel_id); return jsonRes({ success: true, applied: true, updated_at: 5000 }); }
        return { ok: false, status: 401, json: async () => ({ error: 'not linked' }) };
      }
      return jsonRes({});
    };
    S.setOfflineProgressQueue([
      { user_id: 'u1', novel_id: 'a', volume_id: 'v', chapter_id: 'c1', paragraph_index: 1, scroll_percent: 1, client_ts: 1000, queued_at: 1 },
      { user_id: 'u1', novel_id: 'b', volume_id: 'v', chapter_id: 'c2', paragraph_index: 2, scroll_percent: 2, client_ts: 1001, queued_at: 2 },
    ]);
    await Sync.flushOfflineQueue();
    const q = S.getOfflineProgressQueue();
    return { sent: sent.sort(), queued: q.map(r => r.novel_id).sort(), tries: q.map(r => r.tries || 0), registerCalls };
  },

  // First flush rejects (Storage.getUserId throws once); the follow-up pass must still run.
  async 'flush-followup-throws'() {
    const ctx = makeContext([['storage.js', 'Storage'], ['sync.js', 'SyncService']]);
    const S = ctx.Storage;
    const Sync = ctx.SyncService;
    const sent = [];
    ctx.fetch = async (url, opts) => { sent.push(JSON.parse(opts.body).novel_id); return jsonRes({ success: true, applied: true, updated_at: 5 }); };
    S.queueOfflineProgress({ novel_id: 'n', chapter_id: 'c', client_ts: 1 });
    const realGetUserId = S.getUserId;
    let thrown = false;
    S.getUserId = () => { if (!thrown) { thrown = true; throw new Error('storage blocked'); } return realGetUserId.call(S); };
    const first = Sync.flushOfflineQueue();
    const second = Sync.flushOfflineQueue(); // arrives while the first is pending: becomes the follow-up
    let firstRejected = false;
    try { await first; } catch (e) { firstRejected = true; }
    let followUpRejected = false;
    try { await second; } catch (e) { followUpRejected = true; }
    await tick(5);
    return { firstRejected, followUpRejected, sent, queued: S.getOfflineProgressQueue().length,
      flushPromise: Sync._flushPromise === null || Sync._flushPromise === undefined ? null : 'set',
      flushFollowUp: Sync._flushFollowUp === null || Sync._flushFollowUp === undefined ? null : 'set' };
  },

  // Reconcile when the queue flush throws: it must still read the state and must not pull over the queued book.
  async 'reconcile-flush-throws'() {
    const ctx = makeContext([['storage.js', 'Storage'], ['sync.js', 'SyncService']]);
    const S = ctx.Storage;
    const Sync = ctx.SyncService;
    Sync.currentUserId = 'u1';
    let stateCalls = 0, posts = 0;
    ctx.fetch = async (url) => {
      if (String(url).includes('/api/sync/state')) {
        stateCalls++;
        return jsonRes({ progress: [{ novel_id: 'n', volume_id: 'v', chapter_id: 'theirs', paragraph_index: 7, scroll_percent: 70, updated_at: 9000 }], novels: [{ id: 'n' }] });
      }
      posts++;
      return jsonRes({ success: true, applied: true, updated_at: 9500 });
    };
    S.saveLocalProgress('n', { volumeId: 'v', chapterId: 'mine', paragraphIndex: 3, scrollPercent: 30, savedAt: 1000 }, 'u1');
    S.setOfflineProgressQueue([{ user_id: 'u1', novel_id: 'n', volume_id: 'v', chapter_id: 'mine', paragraph_index: 3, scroll_percent: 30, client_ts: 1000, queued_at: 1 }]);
    Sync.flushOfflineQueue = () => { throw new Error('flush blew up'); };
    const result = await Sync.reconcileProgress([{ id: 'n' }]);
    return { result, stateCalls, posts, chapterId: S.getLocalProgress('n', 'u1').chapterId, queued: S.getOfflineProgressQueue().length };
  },

  // ---- Round 2 (offline queue strikes, stalled body, settings pending, reconcile, 401 retry wrapper) ----

  // Offline queue strike rule. mode: 503html | 500json | 429json | 400json | 200nosuccess | old503
  async 'r2-queue-strike'() {
    const mode = process.argv[3];
    const ctx = makeContext([['storage.js', 'Storage'], ['sync.js', 'SyncService']]);
    const Sync = ctx.SyncService;
    const S = ctx.Storage;
    Sync.currentUserId = 'u1';
    const answers = {
      '503html': { ok: false, status: 503, json: async () => { throw new SyntaxError('Unexpected token <'); } },
      '500json': { ok: false, status: 500, json: async () => ({ error: 'boom' }) },
      '429json': { ok: false, status: 429, json: async () => ({ error: 'slow down' }) },
      '400json': { ok: false, status: 400, json: async () => ({ error: 'bad' }) },
      '200nosuccess': { ok: true, status: 200, json: async () => ({ success: false }) },
      'old503': { ok: false, status: 503, json: async () => { throw new SyntaxError('Unexpected token <'); } },
      'ancient503': { ok: false, status: 503, json: async () => { throw new SyntaxError('Unexpected token <'); } },
    };
    ctx.fetch = async () => Object.assign({}, answers[mode]);
    const queuedAt = mode === 'old503' ? Date.now() - 4 * 24 * 3600 * 1000
      : mode === 'ancient503' ? Date.now() - 46 * 24 * 3600 * 1000 : Date.now();
    S.setOfflineProgressQueue([{ user_id: 'u1', novel_id: 'n', volume_id: 'v', chapter_id: 'c', paragraph_index: 1, scroll_percent: 5, client_ts: 1000, queued_at: queuedAt }]);
    const history = [];
    for (let i = 0; i < 10; i++) {
      await Sync.flushOfflineQueue();
      const q = S.getOfflineProgressQueue();
      history.push(q.length ? (q[0].tries || 0) : 'dropped');
    }
    return { history };
  },

  // A 401 for a save queued under another account (or his own, with the relink failing). mode: foreign | own
  async 'r2-foreign-401'() {
    const mode = process.argv[3];
    const ctx = makeContext([['storage.js', 'Storage'], ['sync.js', 'SyncService']]);
    const Sync = ctx.SyncService;
    const S = ctx.Storage;
    Sync.currentUserId = 'u1';
    S.setUserId('u1');
    S.setSyncKey('KEY-A');
    let registers = 0;
    ctx.fetch = async (url) => {
      if (String(url).includes('register-device')) { registers++; return { ok: false, status: 500, json: async () => ({ error: 'down' }) }; }
      return { ok: false, status: 401, json: async () => ({ error: 'not linked' }) };
    };
    S.setOfflineProgressQueue([{ user_id: mode === 'foreign' ? 'someone_else' : 'u1', novel_id: 'n', volume_id: 'v', chapter_id: 'c', paragraph_index: 1, scroll_percent: 5, client_ts: 1000, queued_at: Date.now() }]);
    const history = [];
    for (let i = 0; i < 10; i++) {
      await Sync.flushOfflineQueue();
      const q = S.getOfflineProgressQueue();
      history.push(q.length ? (q[0].tries || 0) : 'dropped');
    }
    return { history, registers };
  },

  // Headers arrive, the body never does: the 15 s timer must abort the read so the flush settles.
  async 'r2-stalled-body'() {
    const timers = [];
    let nextId = 1;
    const fakeSetTimeout = (fn, ms) => { const t = { id: nextId++, fn, ms, cleared: false }; timers.push(t); return t.id; };
    const fakeClearTimeout = (id) => { const t = timers.find(x => x.id === id); if (t) t.cleared = true; };
    const ctx = makeContext([['storage.js', 'Storage'], ['sync.js', 'SyncService']], {
      setTimeout: fakeSetTimeout, clearTimeout: fakeClearTimeout, AbortController,
      fetch: async (url, opts) => ({
        ok: true, status: 200,
        json: () => new Promise((res, rej) => opts.signal.addEventListener('abort', () => rej(new Error('aborted')))),
      }),
    });
    const Sync = ctx.SyncService;
    const S = ctx.Storage;
    Sync.currentUserId = 'u1';
    S.setOfflineProgressQueue([{ user_id: 'u1', novel_id: 'n', volume_id: 'v', chapter_id: 'c', paragraph_index: 1, scroll_percent: 5, client_ts: 1000, queued_at: Date.now() }]);
    const p = Sync.flushOfflineQueue();
    await tick(30);
    const live = timers.filter(t => t.ms === 15000 && !t.cleared);
    for (const t of live) t.fn();
    let settled = false;
    await Promise.race([p.then(() => { settled = true; }, () => { settled = true; }), tick(2000)]);
    await tick(20);
    return { liveTimersFired: live.length, settled, queued: S.getOfflineProgressQueue().length, flushPromiseNull: Sync._flushPromise === null };
  },

  // Settings POST refused. mode: pending-resend | tapped-resend
  async 'r2-settings'() {
    const mode = process.argv[3];
    const ctx = makeContext([['storage.js', 'Storage'], ['sync.js', 'SyncService']]);
    const Sync = ctx.SyncService;
    const S = ctx.Storage;
    Sync.currentUserId = 'u1';
    const posts = [];
    const adopted = [];
    ctx.App = { adoptServerSettings: s => adopted.push(s), showToast() {} };
    const serverAt = Date.now() / 1000 + 100;
    ctx.fetch = async (url, opts) => {
      posts.push(JSON.parse(opts.body));
      const n = posts.length;
      if (mode === 'pending-resend') {
        if (n === 1) return { ok: false, status: 503, json: async () => { throw new SyntaxError('html'); } };
        return { ok: true, status: 200, json: async () => ({ success: true, applied: true }) };
      }
      if (n === 1) return { ok: true, status: 200, json: async () => ({ success: true, applied: false, updated_at: serverAt, settings: { font_size: 10, updated_at: serverAt } }) };
      return { ok: false, status: 500, json: async () => ({ error: 'boom' }) };
    };
    const out = { hasResend: typeof Sync.resendPendingSettings === 'function' };
    await Sync.syncSettings({ font_size: 20 });
    await tick(900);
    out.pendingAfterFirst = !!Sync._settingsPending;
    out.localFontSize = (S.getLocalSettings() || {}).font_size;
    out.postsAfterFirst = posts.length;
    out.adopted = adopted.length;
    if (mode === 'pending-resend') {
      if (out.hasResend) { Sync.resendPendingSettings(); await tick(900); }
      out.pendingAfterResend = !!Sync._settingsPending;
      out.posts = posts.length;
      out.sameStamp = posts.length >= 2 && posts[0].client_updated_at === posts[1].client_updated_at;
      out.localFontSizeAfter = (S.getLocalSettings() || {}).font_size;
    }
    return out;
  },

  // Reconcile push answered 200 {success:false}: not counted as pushed, local spot untouched.
  async 'r2-reconcile-refused'() {
    const ctx = makeContext([['storage.js', 'Storage'], ['sync.js', 'SyncService']]);
    const S = ctx.Storage;
    const Sync = ctx.SyncService;
    Sync.currentUserId = 'u1';
    let posts = 0;
    ctx.fetch = async (url) => {
      if (String(url).includes('/api/sync/state')) return jsonRes({ progress: [{ novel_id: 'n', volume_id: 'v', chapter_id: 'theirs', paragraph_index: 7, scroll_percent: 70, updated_at: 2000 }], novels: [{ id: 'n' }] });
      posts++;
      return { ok: true, status: 200, json: async () => ({ success: false, error: 'nope' }) };
    };
    S.saveLocalProgress('n', { volumeId: 'v', chapterId: 'mine', paragraphIndex: 1, scrollPercent: 1, savedAt: 9000000 }, 'u1');
    const result = await Sync.reconcileProgress([{ id: 'n' }]);
    const local = S.getLocalProgress('n', 'u1');
    return { result, posts, chapterId: local.chapterId, savedAt: local.savedAt };
  },

  // storage.js fetch wrapper (token header + one relink-and-retry for a 401 on a same-origin GET).
  // mode: get-401-relink | get-401-relink-fails | post-401 | device-session | cross-origin
  async 'r2-wrapper'() {
    const mode = process.argv[3];
    const calls = [];
    let registered = false;
    let registers = 0;
    const res = (status, body) => ({ ok: status >= 200 && status < 300, status, json: async () => body });
    const nativeFetch = async (input, init) => {
      const url = String(typeof input === 'string' ? input : input.url);
      const method = String((init && init.method) || 'GET').toUpperCase();
      const token = init && init.headers && typeof init.headers.get === 'function' ? init.headers.get('X-Device-Token') : null;
      calls.push({ url, method, token });
      if (url.includes('/api/auth/register-device')) {
        registers++;
        if (mode === 'get-401-relink') { registered = true; return res(200, { success: true, user_id: 'u1', sync_key: 'KEY-A' }); }
        if (mode === 'get-401-relink-fails') return res(500, { error: 'down' });
        registered = true;
        return res(200, { success: true, user_id: 'u1', sync_key: 'KEY-A' });
      }
      if (method === 'GET' && url.includes('/api/novels') && mode === 'get-401-relink') return registered ? res(200, { novels: [] }) : res(401, { error: 'no' });
      return res(401, { error: 'no' });
    };
    const ctx = makeContext([['storage.js', 'Storage'], ['sync.js', 'SyncService']], { fetch: nativeFetch, URL, Headers });
    ctx.Storage.setSyncKey('KEY-A');
    ctx.Storage.setUserId('u1');
    ctx.SyncService.currentUserId = 'u1';
    let r = null, threw = null;
    try {
      if (mode === 'post-401') r = await ctx.window.fetch('/api/progress', { method: 'POST', body: '{}' });
      else if (mode === 'device-session') r = await ctx.window.fetch('/api/auth/device-session');
      else if (mode === 'cross-origin') r = await ctx.window.fetch('https://other.example/api/novels?user_id=u1');
      else r = await ctx.window.fetch('/api/novels?user_id=u1');
    } catch (e) { threw = String(e); }
    const target = calls.filter(c => !c.url.includes('register-device'));
    return { status: r && r.status, threw, registers, sent: target.length, tokens: target.map(c => c.token) };
  },

  // ---- round 3 ----

  // Reader.openNovel with the server refusing/stalling. mode: 401-in-idb | 401-no-copy | 404-in-idb | stall-in-idb
  // The 15000 ms timer is fake (fired by this scenario); a real 2 s race reports hung:true instead of hanging.
  // The sync dot is painted red for offline; coming back (ONLINE, SYNCED, SYNCING) must clear it.
  async 'r3-dot'() {
    const ctx = makeContext([['storage.js', 'Storage'], ['sync.js', 'SyncService']]);
    const { label, dot } = makeBadge(ctx);
    const Sync = ctx.SyncService;
    Sync.updateStatus('offline', 'OFFLINE');
    const red = dot.style.background;
    Sync.updateStatus('synced', 'ONLINE');
    const afterOnline = dot.style.background;
    Sync.updateStatus('offline', 'SAVED COPY');
    Sync.updateStatus('syncing', 'SYNCING...');
    return { red, afterOnline, afterSyncing: dot.style.background, label: label.textContent };
  },

  async 'r3-open-novel'() {
    const mode = process.argv[3];
    const timers = [];
    const noted = [];
    const alerts = [];
    const opened = [];
    let cleared = 0;
    const fakeSetTimeout = (fn, ms, ...a) => {
      if (!(ms >= 15000)) return setTimeout(fn, ms, ...a);
      const t = { fn, ms, cleared: false };
      timers.push(t);
      return t;
    };
    const fakeClearTimeout = (t) => { if (t && typeof t === 'object' && 'cleared' in t) t.cleared = true; else clearTimeout(t); };
    const inIdb = mode.endsWith('-in-idb');
    const ctx = makeContext([['reader.js', 'Reader']], {
      setTimeout: fakeSetTimeout, clearTimeout: fakeClearTimeout,
      alert: m => alerts.push(String(m)),
      App: { showLoading() {}, hideLoading() {}, showToast() {}, switchView() {}, noteOfflineCopy: (r, c) => noted.push([r, c]),
        clearOfflineCopy: () => { cleared++; } },
      Storage: { getUserId: () => 'u1', getLocalProgress: () => null, saveLocalProgress() {} },
      SyncService: { currentUserId: 'u1', syncReadingProgress() {} },
      TTSEngine: { refreshParagraphs() {} },
      IDB: { getNovelData: async () => (inIdb ? { novel: { id: 'n1', title: 'N' }, volumes: [], chapters: [{ id: 'c1' }], progress: null } : null) },
      fetch: (url, opts) => {
        if (mode.startsWith('401')) return Promise.resolve({ ok: false, status: 401, json: async () => ({ error: 'x' }) });
        if (mode.startsWith('404')) return Promise.resolve({ ok: false, status: 404, json: async () => ({ error: 'Novel not found' }) });
        if (mode === 'live') return Promise.resolve({ ok: true, status: 200, json: async () => ({ novel: { id: 'n1', title: 'N' }, volumes: [], chapters: [{ id: 'c1' }], progress: null }) });
        return Promise.resolve({ ok: true, status: 200, json: () => new Promise((_, rej) => { opts.signal.addEventListener('abort', () => rej(new Error('aborted'))); }) });
      },
    });
    const R = ctx.Reader;
    R.loadChapter = async (id) => { opened.push(id); return { id }; };
    const run = R.openNovel('n1', true);
    let hung = false;
    if (mode.startsWith('stall')) {
      await tick(50);
      for (const t of timers) if (t.ms === 15000 && !t.cleared) t.fn();
      hung = await Promise.race([run.then(() => false), tick(2000).then(() => true)]);
    } else {
      await run;
    }
    return { hung, noted, alerts, opened, cleared, currentNovel: R.currentNovel && R.currentNovel.id };
  },

  // relinkDevice cooldown. mode: 503 | throws | 400 | success-false. Register answers per mode, never links.
  // Relinks at t0, t0+15 s and t0+61 s (fake Date.now); reports how many register calls had been sent after each.
  async 'r3-cooldown'() {
    const mode = process.argv[3];
    let clock = 1000000000000;
    class FakeDate extends Date { static now() { return clock; } }
    const ctx = makeContext([['storage.js', 'Storage'], ['sync.js', 'SyncService']], { Date: FakeDate });
    const S = ctx.Storage;
    const Sync = ctx.SyncService;
    S.setUserId('u1');
    S.setSyncKey('KEY-AAAA-BBBB');
    Sync.currentUserId = 'u1';
    let registers = 0;
    ctx.fetch = async (url) => {
      if (!String(url).includes('/api/auth/register-device')) return jsonRes({});
      registers++;
      if (mode === 'throws') throw new TypeError('Failed to fetch');
      if (mode === '503') return { ok: false, status: 503, json: async () => { throw new SyntaxError('html'); } };
      if (mode === '400') return { ok: false, status: 400, json: async () => ({ error: 'bad key' }) };
      return jsonRes({ success: false, user_id: 'u1' });
    };
    const out = {};
    out.first = await Sync.relinkDevice();
    out.afterFirst = registers;
    clock += 15000;
    await Sync.relinkDevice();
    out.after15s = registers;
    clock += 46000;
    await Sync.relinkDevice();
    out.after61s = registers;
    return out;
  },

  // IDB.getLibraryMirror legacy path with saveLibraryMirror throwing: the legacy copy must still come back.
  async 'r3-legacy-mirror'() {
    const ctx = makeContext([['storage.js', 'Storage']]);
    const I = ctx.IDB;
    const legacy = { novels: [{ id: 'a' }], volumes: [], chapters: [], progress: [] };
    let saveCalls = 0;
    I.open = async () => ({
      close() {},
      transaction: () => ({ objectStore: () => ({ get: () => { const req = {}; setTimeout(() => { req.result = undefined; req.onsuccess(); }, 0); return req; } }) }),
    });
    I.getLegacyMirror = async () => legacy;
    I.saveLibraryMirror = async () => { saveCalls++; throw new Error('QuotaExceededError'); };
    const got = await I.getLibraryMirror('u1');
    return { got: got ? got.novels.map(n => n.id) : null, saveCalls };
  },

  // storage.js fetch wrapper. mode: shared (two GETs together share one relink; a third 30 s later is not relinked)
  //                              | always-401 (a retry that still answers 401 is returned once, no loop)
  async 'r3-wrapper'() {
    const mode = process.argv[3];
    let clock = 1000000000000;
    class FakeDate extends Date { static now() { return clock; } }
    const calls = [];
    let registered = false;
    let registers = 0;
    const res = (status, body) => ({ ok: status >= 200 && status < 300, status, json: async () => body });
    const nativeFetch = async (input, init) => {
      const url = String(typeof input === 'string' ? input : input.url);
      const method = String((init && init.method) || 'GET').toUpperCase();
      calls.push({ url, method });
      if (url.includes('/api/auth/register-device')) { registers++; registered = true; return res(200, { success: true, user_id: 'u1', sync_key: 'KEY-A' }); }
      if (mode === 'always-401') return res(401, { error: 'no' });
      return registered ? res(200, { novels: [] }) : res(401, { error: 'no' });
    };
    const ctx = makeContext([['storage.js', 'Storage'], ['sync.js', 'SyncService']], { fetch: nativeFetch, URL, Headers, Date: FakeDate });
    ctx.Storage.setSyncKey('KEY-A');
    ctx.Storage.setUserId('u1');
    ctx.SyncService.currentUserId = 'u1';
    const getCount = () => calls.filter(c => c.method === 'GET' && c.url.includes('/api/novels')).length;
    const out = {};
    if (mode === 'always-401') {
      const r = await ctx.window.fetch('/api/novels?user_id=u1');
      out.status = r.status; out.registers = registers; out.gets = getCount();
      return out;
    }
    const [a, b] = await Promise.all([ctx.window.fetch('/api/novels?user_id=u1'), ctx.window.fetch('/api/novels?user_id=u1')]);
    out.statusA = a.status; out.statusB = b.status; out.registersAfterTwo = registers;
    registered = false; // the server forgets the device again
    clock += 30000;
    const c = await ctx.window.fetch('/api/novels?user_id=u1');
    out.statusC = c.status; out.registersAfterThird = registers; out.getsTotal = getCount();
    return out;
  },

  // Next round (cold review): the queue write on a phone whose storage is full of cached covers.
  async 'r5-queue-quota'() {
    const ctx = makeContext([['storage.js', 'Storage']]);
    const S = ctx.Storage;
    const ls = ctx.localStorage;
    ls.setItem(S.COVER_PREFIX + 'book1', 'x'.repeat(100));
    const realSet = ls.setItem.bind(ls);
    const hasCover = () => { for (let i = 0; i < ls.length; i++) { if (String(ls.key(i)).startsWith(S.COVER_PREFIX)) return true; } return false; };
    ls.setItem = (k, v) => {
      if (k === S.OFFLINE_QUEUE_KEY && hasCover()) { const e = new Error('quota'); e.name = 'QuotaExceededError'; throw e; }
      return realSet(k, v);
    };
    const ok = S.queueOfflineProgress({ user_id: 'u1', novel_id: 'n', chapter_id: 'c1', paragraph_index: 1, scroll_percent: 1, client_ts: 5 });
    return { ok, queued: S.getOfflineProgressQueue().length, coverLeft: hasCover() };
  },

  // Next round (cold review): a reconcile push refused because another device saved after the state was read.
  async 'r5-reconcile-refused'() {
    const ctx = makeContext([['storage.js', 'Storage'], ['sync.js', 'SyncService']]);
    const S = ctx.Storage;
    const Sync = ctx.SyncService;
    S.setUserId('u1');
    Sync.currentUserId = 'u1';
    const localTs = 1_700_000_100_000;
    S.saveLocalProgress('n', { volumeId: 'v', chapterId: 'c-local', paragraphIndex: 4, scrollPercent: 10, savedAt: localTs }, 'u1');
    let pushes = 0;
    ctx.fetch = async (url) => {
      const u = String(url);
      if (u.includes('/api/sync/state')) {
        return jsonRes({ novels: [{ id: 'n' }], progress: [{ novel_id: 'n', chapter_id: 'c-old', updated_at: 1_700_000_000 }] });
      }
      if (u.includes('/api/progress')) { pushes++; return jsonRes({ success: true, applied: false, updated_at: 1_700_000_200 }); }
      return jsonRes({});
    };
    const res = await Sync.reconcileProgress([{ id: 'n' }]);
    const after = S.getLocalProgress('n', 'u1');
    return { pushed: res.pushed, pulled: res.pulled, pushes, savedAt: after && after.savedAt, chapter: after && after.chapterId };
  },

  // Next round: what a settings answer leaves pending. mode: 400 | 503 | 429
  async 'r5-settings-answer'() {
    const mode = process.argv[3];
    const ctx = makeContext([['storage.js', 'Storage'], ['sync.js', 'SyncService']]);
    const Sync = ctx.SyncService;
    ctx.Storage.setUserId('u1');
    Sync.currentUserId = 'u1';
    ctx.App = { adoptServerSettings() {}, showToast() {} };
    let posts = 0;
    ctx.fetch = async (url) => {
      if (String(url).includes('/api/settings')) { posts++; return { ok: false, status: Number(mode), json: async () => ({ error: 'font_size must be a number' }) }; }
      return jsonRes({});
    };
    await Sync.syncSettings({ font_size: 'big' });
    await tick(900);
    return { posts, pending: !!Sync._settingsPending, kept: (ctx.Storage.getLocalSettings() || {}).font_size };
  },

  // Next round: two accounts on one device (guest and his own) each waiting to save the same book.
  async 'r5-two-accounts'() {
    const ctx = makeContext([['storage.js', 'Storage'], ['sync.js', 'SyncService']]);
    const S = ctx.Storage;
    const Sync = ctx.SyncService;
    Sync.currentUserId = 'u1';
    const rec = (user_id, ts) => ({ user_id, novel_id: 'n', volume_id: 'v', chapter_id: 'c' + ts, paragraph_index: 1, scroll_percent: 5, client_ts: ts });
    S.queueOfflineProgress(rec('u1', 2));
    S.queueOfflineProgress(rec('guest', 1));
    const queuedBoth = S.getOfflineProgressQueue().map(r => r.user_id).sort();
    S.queueOfflineProgress(rec('u1', 3)); // his own newer save still replaces his older one
    const afterNewer = S.getOfflineProgressQueue().map(r => r.user_id + ':' + r.client_ts).sort();
    ctx.fetch = async () => ({ ok: false, status: 503, json: async () => { throw new SyntaxError('html'); } });
    await Sync.flushOfflineQueue();
    const afterOutage = S.getOfflineProgressQueue().map(r => r.user_id + ':' + r.client_ts).sort();
    return { queuedBoth, afterNewer, afterOutage };
  },

  // Settings and relink. mode: fail-relink | resend-after-relink | none-pending | online-event
  async 'r3-settings'() {
    const mode = process.argv[3];
    const ctx = makeContext([['storage.js', 'Storage'], ['sync.js', 'SyncService']]);
    const S = ctx.Storage;
    const Sync = ctx.SyncService;
    S.setUserId('u1');
    S.setSyncKey('KEY-AAAA-BBBB');
    Sync.currentUserId = 'u1';
    let settingsPosts = 0, registers = 0, linked = false;
    ctx.App = { adoptServerSettings() {}, showToast() {} };
    ctx.fetch = async (url) => {
      const u = String(url);
      if (u.includes('/api/auth/register-device')) {
        registers++;
        if (mode === 'fail-relink') return { ok: false, status: 500, json: async () => ({}) };
        linked = true;
        return jsonRes({ success: true, user_id: 'u1', sync_key: 'KEY-AAAA-BBBB' });
      }
      if (u.includes('/api/settings')) {
        settingsPosts++;
        if (mode === 'fail-relink' || !linked && mode !== 'online-event') return { ok: false, status: 401, json: async () => ({ applied: false, settings: { font_size: 10, updated_at: 9999 }, updated_at: 9999 }) };
        return jsonRes({ success: true, applied: true });
      }
      return jsonRes({});
    };
    const out = {};
    if (mode === 'fail-relink') {
      await Sync.syncSettings({ font_size: 20 });
      await tick(900);
      out.pending = !!Sync._settingsPending;
      out.localFontSize = (S.getLocalSettings() || {}).font_size;
      out.registers = registers; out.settingsPosts = settingsPosts;
      return out;
    }
    S.setLocalSettings({ font_size: 20, changed_at: 5 });
    if (mode === 'resend-after-relink' || mode === 'none-pending') {
      Sync._settingsPending = mode === 'resend-after-relink';
      out.ok = await Sync.relinkDevice();
      await tick(900);
      out.settingsPosts = settingsPosts;
      out.pendingAfter = !!Sync._settingsPending;
      return out;
    }
    // online-event: capture the handlers sync.js binds, then fire 'online'
    const handlers = {};
    ctx.addEventListener = (name, fn) => { handlers[name] = fn; };
    ctx.navigator.onLine = false;
    await Sync.init();
    out.bound = Object.keys(handlers).sort();
    ctx.navigator.onLine = true;
    let resendCalls = 0;
    const realResend = Sync.resendPendingSettings.bind(Sync);
    Sync.resendPendingSettings = () => { resendCalls++; return realResend(); };
    Sync._settingsPending = true;
    handlers.online();
    await tick(900);
    out.resendCalls = resendCalls;
    out.settingsPosts = settingsPosts;
    return out;
  },

  // reconcileProgress error field. mode: read-throws | read-401-relink-fails | push-401-relink-fails
  async 'r3-reconcile-error'() {
    const mode = process.argv[3];
    const ctx = makeContext([['storage.js', 'Storage'], ['sync.js', 'SyncService']]);
    const S = ctx.Storage;
    const Sync = ctx.SyncService;
    S.setUserId('u1');
    S.setSyncKey('KEY-AAAA-BBBB');
    Sync.currentUserId = 'u1';
    let registers = 0, progressPosts = 0;
    ctx.fetch = async (url) => {
      const u = String(url);
      if (u.includes('/api/auth/register-device')) { registers++; return { ok: false, status: 500, json: async () => ({}) }; }
      if (u.includes('/api/sync/state')) {
        if (mode === 'read-throws') throw new TypeError('Failed to fetch');
        if (mode === 'read-401-relink-fails') return { ok: false, status: 401, json: async () => ({ error: 'no' }) };
        return jsonRes({ progress: [{ novel_id: 'n', volume_id: 'v', chapter_id: 'theirs', paragraph_index: 7, scroll_percent: 70, updated_at: 2000 }], novels: [{ id: 'n' }] });
      }
      if (u.includes('/api/progress')) { progressPosts++; return { ok: false, status: 401, json: async () => ({ error: 'no' }) }; }
      return jsonRes({});
    };
    S.saveLocalProgress('n', { volumeId: 'v', chapterId: 'mine', paragraphIndex: 1, scrollPercent: 1, savedAt: 9000000 }, 'u1');
    const result = await Sync.reconcileProgress([{ id: 'n' }]);
    return { result, registers, progressPosts };
  },
};

(async () => {
  if (!scenarios[scenario]) { console.error('unknown scenario ' + scenario); process.exit(2); }
  const out = await scenarios[scenario]();
  process.stdout.write(JSON.stringify(out) + '\n');
  process.exit(0);
})().catch(e => { console.error(e && e.stack || e); process.exit(1); });
