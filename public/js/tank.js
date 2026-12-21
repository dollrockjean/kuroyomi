// Phone audio tank: read-aloud audio kept on the phone (IndexedDB), so a drive through a dead zone,
// a PC that is switched off or a server that is asleep still has hours of voice ready.
//
// - Every clip that arrives (real Kokoro or real Edge, under its own key) is saved.
// - The tank's size follows how much he listens: about 2 days of his last 2 weeks' average, never
//   less than 30 minutes, never more than 12 hours. A quiet week shrinks it and old audio is cleared.
// - Filling past the normal look-ahead happens on Wi-Fi only, unless "Use mobile data" is on. iPhone
//   Safari cannot tell Wi-Fi from mobile data, so there an unknown connection counts as mobile data.
// - Speed is applied on the phone, so one clip serves every speed. About 20 MB per hour of audio.
'use strict';
(function (root) {
  const DB_NAME = 'byob-audio-tank';
  const STORE = 'clips';
  const DAY_MS = 86400000;

  const AudioTank = {
    LISTEN_KEY: 'byob_tank_listen',       // { 'YYYY-MM-DD': seconds of audio played }
    CELLULAR_KEY: 'byob_tank_cellular',   // '1' = fill on mobile data too (off unless he turns it on)
    ALERTS_KEY: 'byob_tank_alerts',       // '1' = also send a phone notification, not just the in-app message
    LOW_SECONDS: 10 * 60,                 // warn when less than this much listening is left with no signal
    HISTORY_DAYS: 14,
    TARGET_DAYS: 2,
    MIN_SECONDS: 30 * 60,
    MAX_SECONDS: 12 * 3600,
    STALE_DAYS: 14,                       // a clip nobody played or saved for this long goes
    BYTES_PER_SECOND: 20 * 1024 * 1024 / 3600,  // about 20 MB per hour when nothing is measured yet

    _db: null,
    _dbPromise: null,
    _meta: new Map(),                     // key -> { bytes, seconds, savedAt, playedAt }; blobs stay on disk
    _ready: null,
    _pendingListen: 0,
    _listenFlushAt: 0,
    disabled: false,

    // ---- pure parts (tested in Node) ------------------------------------------------------------

    dayKey(ms) {
      const d = new Date(ms);
      const p = (n) => (n < 10 ? '0' : '') + n;
      return d.getFullYear() + '-' + p(d.getMonth() + 1) + '-' + p(d.getDate());
    },

    // Keeps only the last HISTORY_DAYS days of a listening log.
    pruneLog(log, now) {
      const out = {};
      const oldest = this.dayKey(now - (this.HISTORY_DAYS - 1) * DAY_MS);
      for (const day of Object.keys(log || {})) {
        const v = Number(log[day]);
        if (day >= oldest && isFinite(v) && v > 0) out[day] = v;
      }
      return out;
    },

    // Seconds of audio the tank aims to hold: 2 days of the 14-day daily average, at least 30 minutes.
    targetSeconds(log, now) {
      const kept = this.pruneLog(log, now);
      let total = 0;
      for (const day of Object.keys(kept)) total += kept[day];
      const want = (total / this.HISTORY_DAYS) * this.TARGET_DAYS;
      return Math.round(Math.min(this.MAX_SECONDS, Math.max(this.MIN_SECONDS, want)));
    },

    // Measured bytes per second of the clips held, or the 20 MB/hour guess.
    bytesPerSecond(entries) {
      let b = 0, s = 0;
      for (const e of entries) { if (e.seconds > 0 && e.bytes > 0) { b += e.bytes; s += e.seconds; } }
      return s > 60 ? b / s : this.BYTES_PER_SECOND;
    },

    // Which clips to delete: anything stale, then the longest-unplayed first until the tank fits.
    // `protect` holds keys that go last (the audio just ahead of where he is); they are never dropped as stale.
    evictionPlan(entries, budgetBytes, now, protect) {
      const keep = protect || new Set();
      const drop = [];
      const staleBefore = now - this.STALE_DAYS * DAY_MS;
      let used = 0;
      const live = [];
      for (const e of entries) {
        const last = Math.max(e.playedAt || 0, e.savedAt || 0);
        if (!keep.has(e.key) && last < staleBefore) drop.push(e.key);
        else { live.push(e); used += e.bytes || 0; }
      }
      if (used <= budgetBytes) return drop;
      // Order of loss: played clips (oldest first), then unplayed clips that are not in `protect` (leftovers from
      // another book, an old voice or an Edge copy: oldest saved first), and only if the tank is still over, the
      // protected clips farthest ahead first, so the lines he is about to hear are the last to go.
      const tier = (e) => (e.playedAt ? 0 : (keep.has(e.key) ? 2 : 1));
      const order = live.slice().sort((a, b) => {
        const ta = tier(a), tb = tier(b);
        if (ta !== tb) return ta - tb;
        if (ta === 0) return (a.playedAt || a.savedAt || 0) - (b.playedAt || b.savedAt || 0);
        if (ta === 1) return (a.savedAt || 0) - (b.savedAt || 0);
        return (b.savedAt || 0) - (a.savedAt || 0);
      });
      for (const e of order) {
        if (used <= budgetBytes) break;
        drop.push(e.key);
        used -= e.bytes || 0;
      }
      return drop;
    },

    // 'full' = fill up to the target; 'lookahead' = only what the normal look-ahead already fetches.
    fillMode(connection, cellularAllowed) {
      if (connection && connection.saveData) return 'lookahead';
      const type = connection && connection.type;
      if (type === 'wifi' || type === 'ethernet') return 'full';
      if (type === 'none') return 'lookahead';
      // Mobile data, or a phone that will not say (iPhone): only when he allowed mobile data.
      return cellularAllowed ? 'full' : 'lookahead';
    },

    // ---- settings and listening log -------------------------------------------------------------

    readLog() {
      try { return JSON.parse(localStorage.getItem(this.LISTEN_KEY) || '{}') || {}; } catch (e) { return {}; }
    },

    cellularAllowed() {
      try { return localStorage.getItem(this.CELLULAR_KEY) === '1'; } catch (e) { return false; }
    },

    setCellularAllowed(on) {
      try { localStorage.setItem(this.CELLULAR_KEY, on ? '1' : '0'); } catch (e) {}
      this.updateUI();
    },

    alertsOn() {
      try { return localStorage.getItem(this.ALERTS_KEY) === '1'; } catch (e) { return false; }
    },

    // Turning phone notifications on asks iOS for permission (it only asks from a tap).
    async setAlertsOn(on) {
      let ok = !!on;
      if (ok && typeof Notification !== 'undefined' && Notification.permission !== 'granted') {
        try { ok = (await Notification.requestPermission()) === 'granted'; } catch (e) { ok = false; }
        if (!ok && root.App && typeof root.App.showToast === 'function') {
          root.App.showToast('Notifications are blocked. Allow them for BYoB in iPhone Settings, Notifications.');
        }
      }
      if (ok && typeof Notification === 'undefined') ok = false;
      try { localStorage.setItem(this.ALERTS_KEY, ok ? '1' : '0'); } catch (e) {}
      this.updateUI();
      return ok;
    },

    // One message, two places: always the in-app banner, and a phone notification when he turned it on
    // (it is what reaches him with the screen off or the app in the background).
    notify(title, body) {
      if (root.App && typeof root.App.showToast === 'function') {
        try { root.App.showToast(title + '. ' + body); } catch (e) {}
      }
      if (!this.alertsOn() || typeof Notification === 'undefined' || Notification.permission !== 'granted') return;
      const opts = { body, tag: 'byob-read-aloud', renotify: true, icon: '/icons/icon-192.png' };
      try {
        // iPhone home-screen apps can only notify through the service worker
        if (typeof navigator !== 'undefined' && navigator.serviceWorker && navigator.serviceWorker.ready) {
          navigator.serviceWorker.ready.then((reg) => reg.showNotification(title, opts)).catch(() => {
            try { new Notification(title, opts); } catch (e) {}
          });
        } else {
          new Notification(title, opts);
        }
      } catch (e) {}
    },

    currentFillMode() {
      const c = (typeof navigator !== 'undefined' && navigator.connection) || null;
      return this.fillMode(c, this.cellularAllowed());
    },

    // Seconds of audio played (already multiplied by speed, so it is audio, not wall time).
    recordListen(audioSeconds, now) {
      if (!(audioSeconds > 0) || audioSeconds > 30) return;
      this._pendingListen += audioSeconds;
      const t = now || Date.now();
      if (t - this._listenFlushAt < 30000 && this._pendingListen < 60) return;
      this.flushListen(t);
    },

    flushListen(now) {
      const t = now || Date.now();
      if (this._pendingListen <= 0) return;
      const log = this.pruneLog(this.readLog(), t);
      const day = this.dayKey(t);
      log[day] = Math.round(((log[day] || 0) + this._pendingListen) * 10) / 10;
      this._pendingListen = 0;
      this._listenFlushAt = t;
      try { localStorage.setItem(this.LISTEN_KEY, JSON.stringify(log)); } catch (e) {}
    },

    target() { return this.targetSeconds(this.readLog(), Date.now()); },

    // ---- storage --------------------------------------------------------------------------------

    // Drops a connection that stopped answering (iPhone IndexedDB after a lock can fire neither success nor error),
    // so the next read opens a fresh one instead of waiting on the hung one for good. The list of clips stays.
    resetDb() {
      const old = this._db;
      this._dbGen = (this._dbGen || 0) + 1;
      this._db = null;
      this._dbPromise = null;
      this._ready = null;
      if (old) { try { old.close(); } catch (e) {} }
    },

    openDb() {
      if (this._dbPromise) return this._dbPromise;
      const gen = this._dbGen || 0;
      let failed = false;
      let p = null;
      // A failed open is not remembered: the next save or read tries again. Only three in a row mean this
      // browser really does not allow stored audio.
      const fail = (resolve, hard) => {
        failed = true;
        if (hard) { this._dbFails = (this._dbFails || 0) + 1; if (this._dbFails >= 3) this.disabled = true; }
        if (this._dbPromise === p) this._dbPromise = null;
        resolve(null);
      };
      p = new Promise((resolve) => {
        try {
          if (typeof indexedDB === 'undefined' || !indexedDB) { this.disabled = true; resolve(null); return; }
          const req = indexedDB.open(DB_NAME, 1);
          req.onupgradeneeded = () => {
            const db = req.result;
            if (!db.objectStoreNames.contains(STORE)) db.createObjectStore(STORE, { keyPath: 'key' });
          };
          req.onsuccess = () => {
            const db = req.result;
            // An open that was given up on (resetDb, or blocked) and answers late must not replace the newer connection
            if (failed || gen !== (this._dbGen || 0)) { try { db.close(); } catch (e) {} resolve(null); return; }
            this._dbFails = 0;
            this._db = db;
            // iPhone Safari can drop the connection while the phone is locked ("Connection to Indexed
            // Database server lost"). Forget it so the next use opens a fresh one.
            try { db.onclose = () => { if (this._db === db) { this._db = null; this._dbPromise = null; } }; } catch (e) {}
            resolve(db);
          };
          req.onerror = () => fail(resolve, true);
          req.onblocked = () => fail(resolve, false);
        } catch (e) { fail(resolve, true); }
      });
      if (!failed) this._dbPromise = p;
      return p;
    },

    // Runs one transaction. Resolves { ok, out }: ok is false when the transaction failed (disk full,
    // connection lost), so a failure is never mistaken for "not stored". A connection that was dropped
    // (InvalidStateError when starting a transaction) is reopened once.
    _txr(mode, fn, retried) {
      return this.openDb().then((db) => new Promise((resolve) => {
        if (!db) { resolve({ ok: false, out: null, noDb: true }); return; }
        let tx;
        try {
          tx = db.transaction(STORE, mode);
        } catch (e) {
          if (!retried && this._db === db) {
            this._db = null; this._dbPromise = null;
            resolve(this._txr(mode, fn, true));
          } else resolve({ ok: false, out: null });
          return;
        }
        try {
          const store = tx.objectStore(STORE);
          let out;
          const r = fn(store);
          if (r) r.onsuccess = () => { out = r.result; };
          tx.oncomplete = () => resolve({ ok: true, out });
          // quota: the phone's storage is full (as opposed to a lost connection after a lock, which is not)
          const quotaOf = (err) => !!err && (err.name === 'QuotaExceededError' || err.code === 22);
          tx.onerror = (ev) => resolve({ ok: false, out: null, quota: quotaOf(ev && ev.target && ev.target.error) || quotaOf(tx.error) });
          tx.onabort = () => resolve({ ok: false, out: null, quota: quotaOf(tx.error) });
        } catch (e) { resolve({ ok: false, out: null }); }
      }));
    },

    _tx(mode, fn) {
      return this._txr(mode, fn).then((r) => (r.ok && r.out !== undefined ? r.out : null));
    },

    // Loads the list of clips (not their audio) once, and trims to the current target.
    init() {
      if (this._ready) return this._ready;
      this._ready = this.openDb().then((db) => new Promise((resolve) => {
        if (!db) { resolve(); return; }
        try {
          const tx = db.transaction(STORE, 'readonly');
          const req = tx.objectStore(STORE).openCursor();
          req.onsuccess = () => {
            const cur = req.result;
            if (!cur) return;
            const v = cur.value;
            this._meta.set(v.key, { bytes: v.bytes || 0, seconds: v.seconds || 0, savedAt: v.savedAt || 0, playedAt: v.playedAt || 0 });
            cur.continue();
          };
          tx.oncomplete = () => resolve();
          tx.onerror = () => resolve();
          tx.onabort = () => resolve();      // an aborted read fires neither of the above
        } catch (e) { resolve(); }
      })).then(() => this.reconcile()).then(() => this.trim()).then(() => this.updateUI());
      return this._ready;
    },

    // Makes the list of clips match the disk, by keys only (cheap): the list read at start can be partial (the read
    // errored midway), and Safari can clear stored data behind our back, which would leave has() true for audio
    // that is gone and make the low-audio warning late. Clips saved while this ran are left alone.
    async reconcile() {
      const startedAt = Date.now();
      let r;
      try { r = await this._txr('readonly', (s) => s.getAllKeys()); } catch (e) { return; }
      if (!r || !r.ok || !Array.isArray(r.out)) return;
      const onDisk = new Set(r.out);
      for (const [k, m] of Array.from(this._meta)) {
        if (!onDisk.has(k) && !((m.savedAt || 0) >= startedAt)) this._meta.delete(k);
      }
      // Sizes are unknown without reading the clip, so a clip found only on disk gets an estimate: the average of
      // the clips already listed with a measured size, else a 6 second clip at the 20 MB/hour guess. Counting it as
      // nothing would let it escape the storage cap and make the minutes stored read low. It ages from now.
      let nb = 0, ns = 0, n = 0;
      for (const m of this._meta.values()) { if (m.bytes > 0 && m.seconds > 0) { nb += m.bytes; ns += m.seconds; n++; } }
      const estSeconds = n ? ns / n : 6;
      const estBytes = n ? Math.round(nb / n) : Math.round(6 * this.BYTES_PER_SECOND);
      for (const k of onDisk) {
        if (!this._meta.has(k)) this._meta.set(k, { bytes: estBytes, seconds: estSeconds, savedAt: startedAt, playedAt: 0, estimated: true });
      }
    },

    has(key) { return this._meta.has(key); },

    // The stored clip as a Blob, or null. Marks it played-recently so it is the last to go.
    async get(key) {
      if (!key || !this._meta.has(key)) return null;
      const r = await this._txr('readonly', (s) => s.get(key));
      // Only a clip that is really gone leaves the list; a failed read (connection lost) keeps it.
      if (!r.ok) return null;
      const rec = r.out;
      if (!rec || !rec.blob) { this._meta.delete(key); return null; }
      return rec.blob;
    },

    markPlayed(key) {
      const m = this._meta.get(key);
      if (!m) return;
      m.playedAt = Date.now();
      this._tx('readwrite', (s) => {
        const r = s.get(key);
        r.onsuccess = () => { const v = r.result; if (v) { v.playedAt = m.playedAt; s.put(v); } };
        return null;
      });
    },

    async put(key, blob, seconds) {
      if (!key || !blob || blob.size < 200 || this.disabled) return false;
      const now = Date.now();
      const rec = { key, blob, bytes: blob.size, seconds: seconds || 0, savedAt: now, playedAt: 0 };
      const r = await this._txr('readwrite', (s) => s.put(rec));
      // A failed save (phone storage full) must not be counted as stored, or the fill skips this clip
      // and the minutes-left count promises audio that is not there. Make room for the next one.
      if (!r.ok) {
        this._putFailures = (this._putFailures || 0) + 1;
        // Saves that keep failing with QuotaExceededError mean the phone's storage is full: say so once, and show it
        // in the settings row until a save works again. Other failures (a connection lost after a lock) do not count.
        if (r.quota) {
          this._putFailStreak = (this._putFailStreak || 0) + 1;
          if (this._putFailStreak >= 3 && !this._fullNotified) {
            this._fullNotified = true;
            this.notify('Phone storage full', 'Free up space to keep read aloud audio for dead zones.');
            this.updateUI();
          }
        }
        if (!this._trimTimer) {
          this._trimTimer = setTimeout(() => { this._trimTimer = null; this.trim(); this.updateUI(); }, 5000);
        }
        return false;
      }
      if (this._putFailStreak) { this._putFailStreak = 0; this._fullNotified = false; this.updateUI(); }
      this._meta.set(key, { bytes: rec.bytes, seconds: rec.seconds, savedAt: now, playedAt: 0 });
      if (!this._trimTimer) {
        this._trimTimer = setTimeout(() => { this._trimTimer = null; this.trim(); this.updateUI(); }, 5000);
      }
      return true;
    },

    entries() {
      const out = [];
      for (const [key, m] of this._meta) out.push(Object.assign({ key }, m));
      return out;
    },

    stats() {
      let bytes = 0, seconds = 0;
      for (const m of this._meta.values()) { bytes += m.bytes || 0; seconds += m.seconds || 0; }
      return { clips: this._meta.size, bytes, seconds, target: this.target() };
    },

    budgetBytes() {
      return this.target() * this.bytesPerSecond(this.entries());
    },

    // `_protect` is the running fill's set of upcoming keys (set by fillTank), so the timed trim after a save
    // protects them too
    async trim(protect) {
      const plan = this.evictionPlan(this.entries(), this.budgetBytes(), Date.now(), protect || this._protect);
      if (!plan.length) return 0;
      const r = await this._txr('readwrite', (s) => { for (const k of plan) s.delete(k); return null; });
      if (!r.ok) return 0;
      for (const k of plan) this._meta.delete(k);
      return plan.length;
    },

    // Removes one clip (it would not play), so it is fetched again next time.
    async drop(key) {
      if (!key || !this._meta.has(key)) return false;
      this._meta.delete(key);
      const r = await this._txr('readwrite', (s) => s.delete(key));
      return r.ok;
    },

    async clear() {
      await this._tx('readwrite', (s) => s.clear());
      this._meta.clear();
      this.updateUI();
    },

    // ---- settings row ---------------------------------------------------------------------------

    formatMinutes(sec) {
      const m = Math.round(sec / 60);
      if (m < 60) return m + ' min';
      const h = Math.floor(m / 60), r = m % 60;
      return h + ' h' + (r ? ' ' + r + ' min' : '');
    },

    statusText() {
      if (this.disabled) return 'This browser does not allow stored audio.';
      if ((this._putFailStreak || 0) >= 3) return 'Phone storage full. Free up space.';
      const s = this.stats();
      const mb = Math.round(s.bytes / 1048576);
      const mode = this.currentFillMode();
      const fill = mode === 'full'
        ? 'Filling to the goal while read aloud plays.'
        : (this.cellularAllowed() ? 'Not filling: no connection or Low Data Mode.'
          : 'Fills on Wi-Fi only. iPhone cannot tell Wi-Fi from mobile data, so turn on mobile data below to fill past the next few minutes.');
      return this.formatMinutes(s.seconds) + ' stored (' + mb + ' MB). Goal: '
        + this.formatMinutes(s.target) + ', about 2 days of your listening. ' + fill;
    },

    updateUI() {
      if (typeof document === 'undefined') return;
      const text = this.statusText();
      document.querySelectorAll('[data-tank-status]').forEach((el) => { if (el.textContent !== text) el.textContent = text; });
      document.querySelectorAll('[data-tank-cellular]').forEach((el) => { el.checked = this.cellularAllowed(); });
      document.querySelectorAll('[data-tank-alerts]').forEach((el) => { el.checked = this.alertsOn(); });
    },

    bindUI() {
      if (typeof document === 'undefined') return;
      document.querySelectorAll('[data-tank-cellular]').forEach((el) => {
        el.addEventListener('change', () => this.setCellularAllowed(!!el.checked));
      });
      document.querySelectorAll('[data-tank-alerts]').forEach((el) => {
        el.addEventListener('change', async () => { el.checked = await this.setAlertsOn(!!el.checked); });
      });
      document.querySelectorAll('[data-tank-clear]').forEach((el) => {
        el.addEventListener('click', async () => {
          await this.clear();
          if (root.App && typeof root.App.showToast === 'function') root.App.showToast('Stored audio cleared.');
        });
      });
      const c = typeof navigator !== 'undefined' && navigator.connection;
      if (c && c.addEventListener) c.addEventListener('change', () => this.updateUI());
      if (root.addEventListener) {
        root.addEventListener('pagehide', () => this.flushListen());
        document.addEventListener('visibilitychange', () => {
          if (document.hidden) { this.flushListen(); return; }
          // Back on screen: Safari may have cleared stored data meanwhile (at most once every 30 s)
          if (Date.now() - (this._reconcileAt || 0) < 30000) return;
          this._reconcileAt = Date.now();
          this.reconcile().then(() => this.updateUI());
        });
      }
      this.updateUI();
    },
  };

  root.AudioTank = AudioTank;
  if (typeof module !== 'undefined' && module.exports) module.exports = AudioTank;
  if (typeof document !== 'undefined') {
    const start = () => { AudioTank.bindUI(); AudioTank.init(); };
    if (document.readyState === 'loading') document.addEventListener('DOMContentLoaded', start);
    else start();
  }
})(typeof window !== 'undefined' ? window : globalThis);
