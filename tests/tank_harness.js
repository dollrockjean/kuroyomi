// Runs the real public/js/tank.js and public/js/tts.js in Node with an in-memory IndexedDB and a fake
// server, and prints what the phone tank did as JSON.
//
// Usage: node tank_harness.js <scenario>
//   sizing        target size from the listening log, eviction order, Wi-Fi rule
//   storage       put / get / init reload / trim / clear against the fake IndexedDB
//   tts-hit       a clip already on the phone plays without any network request
//   tts-save      fetched audio is saved under the engine that really made it
//   tts-offline   the PC dropped (keys turned to Edge) but the PC's stored copy still plays
//   tts-fill      on Wi-Fi the tank fills past the look-ahead to the goal without using memory
//   tts-nofill    on an iPhone (no connection type) it does not fill unless mobile data is allowed
'use strict';
const fs = require('fs');
const path = require('path');
const vm = require('vm');

const scenario = process.argv[2];
const noop = () => {};
const sleep = (ms) => new Promise((r) => setTimeout(r, ms));
const root = path.join(__dirname, '..', 'public', 'js');

// ---- a small IndexedDB: one database, object stores keyed by keyPath -------------------------------
function fakeIndexedDB() {
  const dbs = new Map();
  const later = (fn) => setTimeout(fn, 0);
  function makeTx(data) {
    let pending = 0;
    const tx = { oncomplete: null, onerror: null, onabort: null };
    const done = () => { if (--pending === 0) later(() => tx.oncomplete && tx.oncomplete()); };
    const op = (fn) => {
      const req = { result: undefined, onsuccess: null, onerror: null };
      pending++;
      later(() => { req.result = fn(); if (req.onsuccess) req.onsuccess(); done(); });
      return req;
    };
    const store = {
      get: (k) => op(() => (data.has(k) ? Object.assign({}, data.get(k)) : undefined)),
      put: (v) => op(() => { data.set(v.key, Object.assign({}, v)); return v.key; }),
      delete: (k) => op(() => { data.delete(k); }),
      clear: () => op(() => { data.clear(); }),
      getAllKeys: () => op(() => Array.from(data.keys())),
      openCursor: () => {
        const req = { result: null, onsuccess: null };
        const vals = Array.from(data.values());
        let i = 0;
        pending++;
        const step = () => later(() => {
          if (i < vals.length) {
            const v = vals[i++];
            req.result = { value: Object.assign({}, v), continue: step };
            if (req.onsuccess) req.onsuccess();
          } else {
            req.result = null;
            if (req.onsuccess) req.onsuccess();
            done();
          }
        });
        step();
        return req;
      },
    };
    tx.objectStore = () => store;
    // A transaction with no requests still completes
    later(() => { if (pending === 0) { pending = 1; done(); } });
    return tx;
  }
  return {
    _dbs: dbs,
    open(name) {
      const req = { result: null };
      later(() => {
        let entry = dbs.get(name);
        const fresh = !entry;
        if (!entry) { entry = { stores: new Map() }; dbs.set(name, entry); }
        const db = {
          objectStoreNames: { contains: (n) => entry.stores.has(n) },
          createObjectStore: (n) => { entry.stores.set(n, new Map()); },
          transaction: (n) => makeTx(entry.stores.get(n)),
        };
        req.result = db;
        if (fresh && req.onupgradeneeded) req.onupgradeneeded();
        if (req.onsuccess) req.onsuccess();
      });
      return req;
    },
  };
}

// ---- a sandbox with window, storage, a fake server ------------------------------------------------
const fetched = [];
let relayEngine = 'kokoro';
function fakeFetch(url) {
  const u = new URL(url, 'https://byob.test');
  if (u.pathname !== '/api/tts/speak') return Promise.resolve({ ok: true, status: 200, json: async () => ({}), headers: { get: () => null } });
  fetched.push((u.searchParams.get('engine') || 'edge') + ':' + u.searchParams.get('text'));
  const isRelay = u.searchParams.get('engine') === 'kokoro';
  const eng = isRelay ? relayEngine : 'edge';
  const bytes = new Uint8Array(4000).fill(eng === 'kokoro' ? 3 : 7);
  return Promise.resolve({ ok: true, status: 200, headers: { get: (h) => (h === 'X-BYoB-Engine' ? eng : null) }, blob: async () => new Blob([bytes]) });
}

function makeSandbox(connection) {
  const store = new Map();
  const win = { ReaderSettings: {}, addEventListener: noop, location: { href: 'https://byob.test/' }, speechSynthesis: null };
  const sandbox = {
    window: win,
    document: { querySelectorAll: () => [], querySelector: () => null, getElementById: () => null, addEventListener: noop,
      createElement: () => ({ style: {}, appendChild: noop, setAttribute: noop }), body: { appendChild: noop }, hidden: false,
      readyState: 'complete', documentElement: { scrollHeight: 1000 } },
    navigator: { onLine: true, userAgent: 'node', mediaSession: null, connection },
    localStorage: { getItem: (k) => (store.has(k) ? store.get(k) : null), setItem: (k, v) => store.set(k, String(v)), removeItem: (k) => store.delete(k) },
    Storage: { getUserId: () => 'usr_test', getLocalSettings: () => ({}), setLocalSettings: noop },
    indexedDB: fakeIndexedDB(),
    fetch: fakeFetch,
    AbortController, setTimeout, clearTimeout, setInterval, clearInterval,
    console: { log: noop, warn: noop, error: noop }, URL, Blob, Date, Math, JSON, Promise, Set, Map, Uint8Array, Object, Array,
    performance: { now: () => Date.now() },
    Audio: function () { return { paused: true, currentTime: 0, addEventListener: noop, removeEventListener: noop, load: noop, pause: noop, play: () => Promise.resolve() }; },
  };
  sandbox.globalThis = sandbox;
  win.indexedDB = sandbox.indexedDB;
  vm.createContext(sandbox);
  return { sandbox, win, store };
}

function loadTank(env) {
  // tank.js hangs itself on window (the sandbox's `window`)
  vm.runInContext(fs.readFileSync(path.join(root, 'tank.js'), 'utf8'), env.sandbox, { filename: 'tank.js' });
  return env.win.AudioTank;
}

function loadTTS(env, paragraphs) {
  vm.runInContext(fs.readFileSync(path.join(root, 'tts.js'), 'utf8'), env.sandbox, { filename: 'tts.js' });
  const T = env.win.TTSEngine;
  for (const k of ['updateAudioUI', 'showBadge', 'updateEngineUI', 'preloadNextChapter', 'kokoroPrefetch', 'probeEngines']) T[k] = noop;
  T.logEvent = noop;
  T.stopWatchdog && T.stopWatchdog();
  T.paragraphs = (paragraphs || []).map((t) => ({ innerText: t, textContent: t }));
  return T;
}

// Every write transaction on this connection aborts the way a failed save does; errName is what tx.error says
function breakWrites(db, errName) {
  const real = db.transaction;
  db.transaction = (n, mode) => {
    const tx = real(n, mode);
    if (mode === 'readwrite') setTimeout(() => { tx.oncomplete = null; tx.error = { name: errName }; if (tx.onabort) tx.onabort(); }, 0);
    return tx;
  };
  return () => { db.transaction = real; };
}

const out = { scenario };
const DAY = 86400000;

(async () => {
  if (scenario === 'sizing') {
    const env = makeSandbox(null);
    const A = loadTank(env);
    const now = new Date(2026, 10, 26, 12).getTime();
    const log = {};
    // 14 days at 1 hour a day -> 2 hours
    for (let i = 0; i < 14; i++) log[A.dayKey(now - i * DAY)] = 3600;
    out.heavy = A.targetSeconds(log, now);
    out.empty = A.targetSeconds({}, now);
    out.light = A.targetSeconds({ [A.dayKey(now)]: 600 }, now);
    out.huge = A.targetSeconds(Object.fromEntries(Object.keys(log).map((d) => [d, 86400])), now);
    // a month-old binge does not count any more
    out.oldOnly = A.targetSeconds({ [A.dayKey(now - 20 * DAY)]: 100000 }, now);
    out.pruned = Object.keys(A.pruneLog({ [A.dayKey(now - 20 * DAY)]: 5, [A.dayKey(now)]: 5 }, now)).length;
    const e = [
      { key: 'played-old', bytes: 100, seconds: 10, savedAt: now - 5 * DAY, playedAt: now - 4 * DAY },
      { key: 'played-new', bytes: 100, seconds: 10, savedAt: now - 3 * DAY, playedAt: now - DAY },
      { key: 'ahead', bytes: 100, seconds: 10, savedAt: now - 2 * DAY, playedAt: 0 },
      { key: 'stale', bytes: 100, seconds: 10, savedAt: now - 30 * DAY, playedAt: 0 },
      { key: 'protected', bytes: 100, seconds: 10, savedAt: now - 40 * DAY, playedAt: 0 },
    ];
    out.evictFits = A.evictionPlan(e, 10000, now, new Set(['protected']));
    out.evictTight = A.evictionPlan(e, 250, now, new Set(['protected']));
    out.wifi = A.fillMode({ type: 'wifi' }, false);
    out.cell = A.fillMode({ type: 'cellular' }, false);
    out.cellAllowed = A.fillMode({ type: 'cellular' }, true);
    out.iphone = A.fillMode(null, false);
    out.iphoneAllowed = A.fillMode(null, true);
    out.saveData = A.fillMode({ type: 'wifi', saveData: true }, true);
    A.recordListen(10, now); A.recordListen(55, now + 1000);  // passes 60 s, so it is written
    out.logged = JSON.parse(env.store.get(A.LISTEN_KEY) || '{}')[A.dayKey(now + 1000)];
    out.ignoredJump = (A.recordListen(500, now + 2000), A._pendingListen);
  } else if (scenario === 'storage') {
    const env = makeSandbox(null);
    const A = loadTank(env);
    await A.init();
    const blob = new Blob([new Uint8Array(5000).fill(1)]);
    out.put = await A.put('k1', blob, 3);
    out.tiny = await A.put('k2', new Blob([new Uint8Array(10)]), 1);
    const got = await A.get('k1');
    out.gotSize = got ? got.size : 0;
    out.stats = A.stats();
    // A new page load reads the list back from disk
    A._meta = new Map(); A._ready = null;
    await A.init();
    out.reloaded = A.has('k1');
    A.markPlayed('k1');
    await sleep(20);
    // Force over budget: target 30 min at a tiny measured rate -> budget below one clip
    A.target = () => 1;
    A.bytesPerSecond = () => 1;
    out.trimmed = await A.trim();
    out.afterTrim = A.has('k1');
    await A.put('k3', blob, 3);
    await A.clear();
    out.afterClear = A.stats().clips;
  } else if (scenario === 'storage-faults') {
    // A failed save is not counted as stored, and a dropped connection (iPhone after a long lock) is
    // reopened instead of making every stored clip look missing.
    const env = makeSandbox(null);
    const A = loadTank(env);
    await A.init();
    const blob = new Blob([new Uint8Array(5000).fill(1)]);
    out.put1 = await A.put('k1', blob, 3);
    // Disk full: every write transaction errors out
    const realOpen = A._db.transaction;
    const db = A._db;
    db.transaction = (n, mode) => {
      const tx = realOpen(n, mode);
      if (mode === 'readwrite') setTimeout(() => { tx.oncomplete = null; if (tx.onerror) tx.onerror(); }, 0);
      return tx;
    };
    out.putFull = await A.put('k2', blob, 3);
    out.hasAfterFull = A.has('k2');
    out.putFailures = A._putFailures || 0;
    db.transaction = realOpen;
    // Connection lost: the old connection throws when a transaction starts, a fresh open works
    db.transaction = () => { const e = new Error('Connection to Indexed Database server lost'); e.name = 'InvalidStateError'; throw e; };
    const got = await A.get('k1');
    out.gotAfterLost = got ? got.size : 0;
    out.hasAfterLost = A.has('k1');
    out.reopened = A._db !== null && A._db !== db;
    // A read that fails outright keeps the clip on the list (it may be readable again later)
    const db2 = A._db;
    const real2 = db2.transaction;
    let throwsLeft = 1;
    db2.transaction = (n, mode) => {
      const tx = real2(n, mode);
      if (throwsLeft-- > 0) setTimeout(() => { tx.oncomplete = null; if (tx.onerror) tx.onerror(); }, 0);
      return tx;
    };
    out.gotFailed = await A.get('k1');
    out.keptAfterFailedRead = A.has('k1');
    db2.transaction = real2;
    // A clip that is really gone leaves the list
    A._meta.set('ghost', { bytes: 1, seconds: 1, savedAt: Date.now(), playedAt: 0 });
    out.ghost = await A.get('ghost');
    out.ghostListed = A.has('ghost');
    clearTimeout(A._trimTimer);
  } else if (scenario === 'gap-evict-ahead') {
    // Four leftovers (another book) saved long ago and six lines of this book about to play; the fill protects its lines
    const env = makeSandbox(null);
    const A = loadTank(env);
    const now = Date.now();
    const e = [];
    for (let i = 0; i < 4; i++) e.push({ key: 'other' + i, bytes: 100, seconds: 10, savedAt: now - 100000 + i * 1000, playedAt: 0 });
    for (let i = 0; i < 6; i++) e.push({ key: 'mine' + i, bytes: 100, seconds: 10, savedAt: now - 10000 + i * 1000, playedAt: 0 });
    const mine = new Set(['mine0', 'mine1', 'mine2', 'mine3', 'mine4', 'mine5']);
    out.leftoversFirst = A.evictionPlan(e, 600, now, mine);
    // Still over after the leftovers: the protected lines go farthest-ahead first
    out.thenFarthest = A.evictionPlan(e, 400, now, mine);
    // Nothing protected: oldest saved leftovers still go before newer clips
    out.noProtect = A.evictionPlan(e, 600, now, new Set());
  } else if (scenario === 'gap-trim-protect') {
    // put()'s timed trim has no argument: it must still keep the lines the running fill protects
    const env = makeSandbox(null);
    const A = loadTank(env);
    await A.init();
    const blob = new Blob([new Uint8Array(5000).fill(1)]);
    for (let i = 0; i < 4; i++) { await A.put('other' + i, blob, 3); await sleep(3); }
    for (let i = 0; i < 6; i++) { await A.put('mine' + i, blob, 3); await sleep(3); }
    clearTimeout(A._trimTimer); A._trimTimer = null;
    A._protect = new Set(['mine0', 'mine1', 'mine2', 'mine3', 'mine4', 'mine5']);
    A.target = () => 1;
    A.bytesPerSecond = () => 5000 * 6;         // room for six clips
    out.trimmed = await A.trim();
    out.left = A.entries().map((x) => x.key).sort();
  } else if (scenario === 'gap-storage-full' || scenario === 'gap-storage-lost') {
    // gap-storage-full: saves keep failing with QuotaExceededError: the settings row says so, one message, and it
    // clears when a save works. gap-storage-lost: saves fail because the connection was lost: not "storage full".
    const env = makeSandbox(null);
    const A = loadTank(env);
    const toasts = [];
    env.win.App = { showToast: (m) => toasts.push(m) };
    await A.init();
    const blob = new Blob([new Uint8Array(5000).fill(1)]);
    const restore = breakWrites(A._db, scenario === 'gap-storage-full' ? 'QuotaExceededError' : 'UnknownError');
    out.statusBefore = A.statusText();
    for (let i = 0; i < 4; i++) await A.put('full' + i, blob, 3);
    out.statusFull = A.statusText();
    out.toastsFull = toasts.length;
    restore();
    out.putOk = await A.put('fits', blob, 3);
    out.statusAfter = A.statusText();
    clearTimeout(A._trimTimer);
  } else if (scenario === 'gap-reconcile') {
    // The list of clips is made to match the disk: clips Safari cleared leave it, clips it never read in come back
    const env = makeSandbox(null);
    const A = loadTank(env);
    await A.init();
    const blob = new Blob([new Uint8Array(5000).fill(1)]);
    for (const k of ['k1', 'k2', 'k3']) await A.put(k, blob, 3);
    await A._tx('readwrite', (s) => s.delete('k1'));       // Safari cleared it
    A._meta.delete('k3');                                   // the start-up read never saw it
    out.beforeGhost = A.has('k1');
    out.beforeMissing = A.has('k3');
    await A.reconcile();
    out.ghostGone = !A.has('k1');
    out.missingAdded = A.has('k3');
    out.keptK2 = A.has('k2');
    // the clip found only on disk is counted by an estimate (the average of the listed clips), so it counts against the cap
    const k3 = A.entries().find((e) => e.key === 'k3');
    out.k3Bytes = k3 ? k3.bytes : 0;
    out.k3Seconds = k3 ? k3.seconds : 0;
    out.statsSeconds = A.stats().seconds;
    out.statsBytes = A.stats().bytes;
    out.listedBytes = A.entries().find((e) => e.key === 'k2').bytes;
    // with nothing measured to average, a constant guess is used
    const B = loadTank(makeSandbox(null));
    await B.init();
    await B._tx('readwrite', (s) => s.put({ key: 'raw', blob: blob, bytes: 5000, seconds: 3, savedAt: 1, playedAt: 0 }));
    await B.reconcile();
    const raw = B.entries().find((e) => e.key === 'raw');
    out.rawBytes = raw ? raw.bytes : 0;
    out.rawSeconds = raw ? raw.seconds : 0;
    clearTimeout(B._trimTimer);
    // init itself: its read of the list aborts, and the keys still bring the clips back
    A._meta = new Map(); A._ready = null;
    const real = A._db.transaction;
    let first = true;
    A._db.transaction = (n, mode) => {
      const tx = real(n, mode);
      if (first && mode === 'readonly') { first = false; setTimeout(() => { tx.oncomplete = null; tx.error = { name: 'UnknownError' }; if (tx.onabort) tx.onabort(); }, 0); }
      return tx;
    };
    await A.init();
    A._db.transaction = real;
    out.afterAbortedInit = [A.has('k2'), A.has('k3'), A.has('k1')];
    clearTimeout(A._trimTimer);
  } else if (scenario === 'gap-open-retry') {
    // The first open of the database fails: the next save tries again instead of the tank staying dead
    const env = makeSandbox(null);
    const A = loadTank(env);
    await sleep(30);          // tank.js opens the database by itself when it loads: let that finish, then start over
    A.resetDb();
    const realOpen = env.sandbox.indexedDB.open.bind(env.sandbox.indexedDB);
    let opens = 0;
    env.sandbox.indexedDB.open = (name) => {
      opens++;
      if (opens === 1) { const req = { result: null }; setTimeout(() => { if (req.onerror) req.onerror(); }, 0); return req; }
      return realOpen(name);
    };
    const blob = new Blob([new Uint8Array(5000).fill(1)]);
    out.first = await A.put('k1', blob, 3);
    out.disabledAfterFirst = A.disabled;
    out.second = await A.put('k2', blob, 3);
    out.opens = opens;
    clearTimeout(A._trimTimer);
  } else if (scenario === 'gap-init-abort') {
    // The read of the clip list aborts: init() must still finish (it fires onabort, not oncomplete)
    const env = makeSandbox(null);
    const A = loadTank(env);
    await A.openDb();
    const real = A._db.transaction;
    A._db.transaction = (n, mode) => {
      const tx = real(n, mode);
      setTimeout(() => { tx.oncomplete = null; if (tx.onabort) tx.onabort(); }, 0);
      return tx;
    };
    out.result = await Promise.race([A.init().then(() => 'done'), sleep(800).then(() => 'hung')]);
  } else if (scenario.indexOf('tts-') === 0) {
    const conn = scenario === 'tts-nofill' ? undefined : { type: 'wifi' };
    const env = makeSandbox(conn);
    const A = loadTank(env);
    await A.init();
    const paras = [];
    for (let i = 0; i < 30; i++) paras.push('Line number ' + i + ' of the chapter.');
    const T = loadTTS(env, paras);
    T.kokoroUsable = () => scenario !== 'tts-offline-down';
    T.kokoroVoiceFor = () => 'am_michael';

    if (scenario === 'tts-hit') {
      T.engineMode = 'edge';
      const key = T.cacheKeyFor('Stored line.', T.selectedVoice, 0, 'edge');
      await A.put(key, new Blob([new Uint8Array(3000).fill(9)]), 2);
      const url = await T.getAudioBlobUrl('Stored line.', T.selectedVoice, 1.0, 0);
      out.url = !!url;
      out.fetched = fetched.slice();
    } else if (scenario === 'tts-shared') {
      // A tank fill of a line is in flight when playback asks for the same line: playback gets audio.
      T.engineMode = 'edge';
      const realFetch = env.sandbox.fetch;
      env.sandbox.fetch = (url, o) => sleep(60).then(() => realFetch(url, o));
      const fill = T.getAudioBlobUrl('Shared line.', T.selectedVoice, 1.0, 0, 1, { tankOnly: true });
      await sleep(5);
      const play = await T.getAudioBlobUrl('Shared line.', T.selectedVoice, 1.0, 0);
      out.fill = await fill;
      out.playUrl = !!play;
      env.sandbox.fetch = realFetch;
    } else if (scenario === 'tts-memory') {
      // In-memory audio stays capped and the clip playing is never freed.
      T.engineMode = 'edge';
      T.BLOB_CACHE_KEEP = 3;
      const first = await T.getAudioBlobUrl('Memory line 0.', T.selectedVoice, 1.0, 0);
      T.audioElement.src = first;
      for (let i = 1; i < 8; i++) await T.getAudioBlobUrl('Memory line ' + i + '.', T.selectedVoice, 1.0, 0);
      out.size = T.blobCache.size;
      out.playingKept = Array.from(T.blobCache.values()).indexOf(first) >= 0;
    } else if (scenario === 'tts-offline-sw') {
      // The service worker's offline answer is not a busy server: no waiting it out.
      T.engineMode = 'kokoro';
      let relayAsks = 0;
      env.sandbox.fetch = (url) => {
        if (String(url).indexOf('engine=kokoro') >= 0) relayAsks++;
        return Promise.resolve({ ok: false, status: 503, headers: { get: (h) => (h === 'X-BYoB-Offline' ? '1' : null) },
          blob: async () => new Blob([]) });
      };
      T.markKokoroDown = (why) => { out.markedDown = why; };
      const t0 = Date.now();
      try { await T.getAudioBlobUrl('Offline line.', T.selectedVoice, 1.0, 0, 0); out.threw = false; } catch (e) { out.threw = true; }
      out.ms = Date.now() - t0;
      out.relayAsks = relayAsks;
    } else if (scenario === 'tts-stalled-body') {
      // Headers arrive, then the body never does: the paragraph gives up at the timeout.
      T.engineMode = 'edge';
      env.sandbox.fetch = (url, o) => Promise.resolve({ ok: true, status: 200, headers: { get: () => null },
        blob: () => new Promise((resolve, reject) => {
          if (o && o.signal) o.signal.addEventListener('abort', () => { const e = new Error('aborted'); e.name = 'AbortError'; reject(e); });
        }) });
      const realSet = env.sandbox.setTimeout;
      // run the 35 s Edge timer in 30 ms
      env.sandbox.setTimeout = (fn, ms) => realSet(fn, ms >= 30000 ? 30 : ms);
      try { await T.getAudioBlobUrl('Stalled line.', T.selectedVoice, 1.0, 0, 0); out.result = 'resolved'; } catch (e) { out.result = e.name; }
      env.sandbox.setTimeout = realSet;
      out.pendingLeft = T.pendingFetches.size;
    } else if (scenario === 'tts-novoice') {
      // The cloud failed and the phone has no voice of its own: pause and say so, never walk on silently.
      let walked = 0;
      T.isPlaying = true; T.isPaused = false;
      T.speakParagraph = () => { walked++; };
      T.releaseAudioSession = noop; T.cancelDeviceSpeech = noop; T.updateAudioUI = noop;
      T.speakWithDeviceVoice('Hello there, friend.', 3);
      await sleep(1300);
      out.walked = walked;
      out.paused = T.isPaused;
    } else if (scenario === 'tts-save') {
      T.engineMode = 'kokoro';
      relayEngine = 'kokoro';
      await T.getAudioBlobUrl('Made by the PC.', T.selectedVoice, 1.0, 0);
      relayEngine = 'edge';   // the server fell back to Edge for this one
      await T.getAudioBlobUrl('Made by Edge really.', T.selectedVoice, 1.0, 0);
      await sleep(20);
      out.kokoroKeySaved = A.has(T.cacheKeyFor('Made by the PC.', T.selectedVoice, 0, 'kokoro'));
      out.fallbackUnderKokoro = A.has(T.cacheKeyFor('Made by Edge really.', T.selectedVoice, 0, 'kokoro'));
      out.fallbackUnderEdge = A.has(T.cacheKeyFor('Made by Edge really.', T.selectedVoice, 0, 'edge'));
    } else if (scenario === 'tts-offline') {
      T.engineMode = 'auto';
      const kkey = T.cacheKeyFor('Saved by the PC.', T.selectedVoice, 0, 'kokoro');
      await A.put(kkey, new Blob([new Uint8Array(3000).fill(3)]), 2);
      T.kokoroUsable = () => false;     // the dead zone knocked the PC out: next keys are Edge keys
      const url = await T.getAudioBlobUrl('Saved by the PC.', T.selectedVoice, 1.0, 0);
      out.url = !!url;
      out.fetched = fetched.slice();
      out.engineActive = T.engineActive;
    } else if (scenario === 'tts-low') {
      const toasts = [];
      env.win.App = { showToast: (m) => toasts.push(m) };
      T.engineMode = 'edge';
      T.isPlaying = true; T.isPaused = false; T.currentIndex = 0;
      // Lines 1-3 are stored (a few seconds), the rest are not, and the phone has no signal
      for (let i = 1; i <= 3; i++) await A.put(T.cacheKeyFor(paras[i]), new Blob([new Uint8Array(3000)]), 2);
      env.sandbox.navigator.onLine = true;
      T.checkAudioLow(true);
      out.onlineToasts = toasts.length;
      env.sandbox.navigator.onLine = false;
      T.checkAudioLow(true);
      T.checkAudioLow(true);
      out.lowToasts = toasts.slice();
      T.warnRanOut(false);
      T.warnRanOut(false);
      out.allToasts = toasts.slice();
      T.noteNetworkBack();
      out.resetLow = T._lowWarned;               // little is stored: a flicker of signal must not re-arm the warning
      T.readyAheadSeconds = () => A.LOW_SECONDS + 60;
      T.noteNetworkBack();
      out.resetAfterRefill = T._lowWarned;       // the tank is built up again: now it does
    } else if (scenario === 'tts-low-kokoro') {
      // After a dead zone, the PC voice answering again must re-arm the low and ran-out warnings
      const toasts = [];
      env.win.App = { showToast: (m) => toasts.push(m) };
      T.engineMode = 'edge';
      T.isPlaying = true; T.isPaused = false; T.currentIndex = 0;
      for (let i = 1; i <= 3; i++) await A.put(T.cacheKeyFor(paras[i]), new Blob([new Uint8Array(3000)]), 2);
      env.sandbox.navigator.onLine = false;
      T.checkAudioLow(true);
      out.firstLow = toasts.length;
      T.warnRanOut(false);
      out.warnedBefore = [T._lowWarned, T._ranOutWarned];
      env.sandbox.navigator.onLine = true;
      T.engineMode = 'kokoro';
      relayEngine = 'kokoro';
      await T.getAudioBlobUrl('Made by the PC.', T.selectedVoice, 1.0, 0);
      out.afterRelay = [T._lowWarned, T._ranOutWarned];      // signal flickered back, but little is stored: stay armed
      // Later the tank really is built up again (more than the low threshold ready ahead): now the warnings re-arm
      const realReady = T.readyAheadSeconds;
      T.readyAheadSeconds = () => A.LOW_SECONDS + 60;
      await T.getAudioBlobUrl('Made by the PC again.', T.selectedVoice, 1.0, 0);
      out.afterRefill = [T._lowWarned, T._ranOutWarned];
      T.readyAheadSeconds = realReady;
      T.engineMode = 'edge';
      env.sandbox.navigator.onLine = false;
      const before = toasts.length;
      T.checkAudioLow(true);
      out.secondLow = toasts.length - before;
    } else if (scenario === 'tts-fill-backoff') {
      // Storage full: each fill gives up after three failed saves, and the rest before the next one doubles up to 30 min
      T.engineMode = 'edge';
      T.isPlaying = true; T.isPaused = false;
      A.target = () => 30 * 60;
      breakWrites(A._db, 'QuotaExceededError');
      // The first clip's save is not awaited (as with a playback fetch of the same line): it counts as stored and fails later
      const realGet = T.getAudioBlobUrl.bind(T);
      let asked = 0;
      T.getAudioBlobUrl = async (text, voice, rate, pitch, retries, opts) => {
        if (++asked === 1) { A.put(T.cacheKeyFor(text, voice, pitch), new Blob([new Uint8Array(4000).fill(5)]), 2); return ''; }
        return realGet(text, voice, rate, pitch, retries, opts);
      };
      const rests = [];
      for (let i = 0; i < 6; i++) {
        T._tankFillRestUntil = 0;
        const t = Date.now();
        await T.fillTank(0);
        rests.push(Math.round((T._tankFillRestUntil - t) / 1000));
      }
      out.rests = rests;
      clearTimeout(A._trimTimer);
    } else if (scenario === 'tts-fill-fallback-key') {
      // Every line is already stored, under the Edge key (the PC fell back when they were made); the PC is the voice now:
      // the fill must see them as stored, not fetch them all again
      T.engineMode = 'kokoro';
      T.isPlaying = true; T.isPaused = false;
      A.target = () => 30 * 60;
      for (let i = 0; i < paras.length; i++) {
        await A.put(T.cacheKeyFor(paras[i], T.selectedVoice, T.pitch, 'edge'), new Blob([new Uint8Array(3000).fill(9)]), 2);
      }
      out.keysDiffer = T.cacheKeyFor(paras[1], T.selectedVoice, T.pitch, 'edge') !== T.cacheKeyFor(paras[1], T.selectedVoice, T.pitch);
      await T.fillTank(0);
      out.fetched = fetched.length;
    } else if (scenario === 'tts-fill-net-rest') {
      // The network fails (not the storage): the rest stays 2 minutes, and the 'online' event is what ends it
      T.engineMode = 'edge';
      T.isPlaying = true; T.isPaused = false;
      A.target = () => 30 * 60;
      env.sandbox.fetch = () => Promise.reject(new Error('network down'));
      const rests = [];
      for (let i = 0; i < 2; i++) {
        T._tankFillRestUntil = 0;
        await T.fillTank(0);
        rests.push(Math.round((T._tankFillRestUntil - Date.now()) / 1000));      // what is left of the rest just taken
      }
      out.rests = rests;
      out.restIsNet = T._tankRestIsNet;
    } else if (scenario === 'tts-fill-ready-hang') {
      // The tank never says it is ready: the fill gives up waiting and carries on, and is not stuck "filling" for good
      T.engineMode = 'edge';
      T.isPlaying = true; T.isPaused = false;
      A.target = () => 60;
      T.TANK_READY_TIMEOUT_MS = 300;
      A._ready = new Promise(noop);
      out.settled = await Promise.race([T.fillTank(0).then(() => 'done'), sleep(2500).then(() => 'hung')]);
      out.filling = !!T._tankFilling;
      out.stored = A.stats().clips;
    } else if (scenario === 'tts-fill' || scenario === 'tts-nofill') {
      T.engineMode = 'edge';
      T.isPlaying = true; T.isPaused = false;
      A.target = () => 30 * 60;
      // Each line is about 2.3 s of speech, so 30 lines are not enough for the goal: the fill takes all of them
      await T.fillTank(0);
      out.stored = A.stats().clips;
      out.blobCache = T.blobCache.size;
      out.fetched = fetched.length;
      if (scenario === 'tts-nofill') {
        A.setCellularAllowed(true);
        await T.fillTank(0);
        out.storedAllowed = A.stats().clips;
      }
    }
  }
  console.log(JSON.stringify(out));
  process.exit(0);
})().catch((e) => { console.error(e && e.stack || e); process.exit(1); });
