async function fetchWithTimeout(url, options = {}, timeoutMs = 15000) {
  const controller = new AbortController();
  const timer = setTimeout(() => controller.abort(), timeoutMs);
  try {
    const res = await fetch(url, { ...options, signal: controller.signal });
    // The timer keeps running until the body is read: a server that sends its headers and then stalls must not hang
    // the caller's res.json() (and with it every later queue flush and reconcile) forever.
    const done = () => clearTimeout(timer);
    let wrapped = false;
    for (const m of ['json', 'text']) {
      if (res && typeof res[m] === 'function') {
        const orig = res[m].bind(res);
        try { res[m] = () => Promise.resolve().then(orig).finally(done); wrapped = true; } catch (e) { /* read-only: fall through */ }
      }
    }
    if (!wrapped) done();
    return res;
  } catch (err) {
    clearTimeout(timer);
    throw err;
  }
}

// Cloud Sync & Device Management Service
const SyncService = {
  currentUserId: null,
  currentSyncKey: null,
  syncTimeout: null,
  isOnline: true,
  cloudServerUrl: 'https://byob-webnovel-reader.onrender.com',

  // The device has signal again. A saved copy (or a not-linked device) still on screen is reloaded instead of being
  // labelled ONLINE; loadLibrary clears the mark itself when the server answers. Returns the reload, if any.
  handleOnline() {
    this.isOnline = true;
    const label = document.getElementById('syncStatusText');
    const stale = label && ['NOT LINKED', 'SAVED COPY'].includes(label.textContent);
    let reload = null;
    if (stale && window.App && typeof App.loadLibrary === 'function') {
      reload = Promise.resolve(App.loadLibrary(false)).catch(e => console.warn('Library reload after reconnect failed:', e));
    } else if (this.hasOwnQueuedSaves()) {
      // Reading spots saved offline are still only on this device: keep saying so until the flush below sends them
      // (it says SYNCED then). ONLINE here hid the pill while they were still waiting.
      this.updateStatus('offline', 'LOCAL ONLY');
    } else {
      this.updateStatus('synced', 'ONLINE');
    }
    Promise.resolve(this.flushOfflineQueue()).catch(e => console.warn('Sending saved reading spots after reconnect failed:', e));
    this.resendPendingSettings();
    return reload;
  },

  // True when the offline queue holds a reading spot of this account (not one left over from another account).
  hasOwnQueuedSaves() {
    try {
      const uid = this.currentUserId || Storage.getUserId();
      return (Storage.getOfflineProgressQueue() || []).some(r => r && (!r.user_id || r.user_id === uid));
    } catch (e) {
      return false;
    }
  },

  async init() {
    // Register online/offline status listeners once
    if (!this._listenersBound) {
      this._listenersBound = true;
      window.addEventListener('online', () => this.handleOnline());
      window.addEventListener('offline', () => {
        this.isOnline = false;
        this.updateStatus('offline', 'OFFLINE');
      });
    }

    // 0. If browser is offline, exit IMMEDIATELY with local credentials (0ms delay)
    if (!navigator.onLine) {
      this.isOnline = false;
      this.updateStatus('offline', 'OFFLINE');
      this.currentUserId = Storage.getUserId() || 'universal_device_mirror';
      this.currentSyncKey = Storage.getSyncKey() || 'READER-PRIMARY';
      return {
        userId: this.currentUserId,
        syncKey: this.currentSyncKey,
        settings: Storage.getLocalSettings() || {}
      };
    }

    this.updateStatus('syncing', 'CONNECTING...');

    // If loaded from a local private IP (e.g. 10.0.0.149 when Mac is closed in car)
    const host = window.location.hostname;
    const isPrivateLocal = host.endsWith('.local') ||
                           /^10\.\d+\.\d+\.\d+$/.test(host) ||
                           /^192\.168\.\d+\.\d+$/.test(host) ||
                           /^172\.(1[6-9]|2\d|3[01])\.\d+\.\d+$/.test(host);

    if (isPrivateLocal) {
      try {
        const healthRes = await fetchWithTimeout('/api/health', { cache: 'no-store' }, 1500);
        if (!healthRes.ok) throw new Error('Local server offline');
      } catch (localErr) {
        if (navigator.onLine) {
          console.warn('Local Mac server unreachable while online. Auto-redirecting to cloud:', localErr);
          const params = new URLSearchParams(window.location.search);
          const key = Storage.getSyncKey();
          const uid = Storage.getUserId();
          if (key && key !== 'OFFLINE' && key !== 'READER-PRIMARY') params.set('pair', key);
          if (uid && uid !== 'universal_device_mirror') params.set('uid', uid);
          const qs = params.toString() ? '?' + params.toString() : '';
          window.location.replace(this.cloudServerUrl + window.location.pathname + qs + window.location.hash);
          return { userId: uid, syncKey: key, settings: {} };
        }
      }
    }

    // 1. Detect 1-Click Pairing Link (?pair=READER-XXXXX or ?uid=usr_XXXX)
    let pairKeyDetected = null;
    try {
      const urlParams = new URLSearchParams(window.location.search);
      const pairParam = urlParams.get('pair') || urlParams.get('key');
      const uidParam = urlParams.get('uid');
      if (pairParam) {
        pairKeyDetected = pairParam.trim().toUpperCase();
        Storage.setSyncKey(pairKeyDetected);
      }
      if (uidParam && uidParam.startsWith('usr_')) {
        Storage.setUserId(uidParam.trim());
      }
    } catch (e) {}

    const deviceToken = Storage.getDeviceToken();
    const isRemembered = Storage.isRemembered();

    try {
      // 2. If explicit pairing link was opened, pair immediately with it!
      if (pairKeyDetected) {
        console.log('Pairing device via 1-Click link:', pairKeyDetected);
        const pairData = await this.pairDeviceWithKey(pairKeyDetected, isRemembered);
        try {
          window.history.replaceState({}, document.title, window.location.pathname);
        } catch (e) {}
        return { userId: pairData.user_id, syncKey: pairData.sync_key, settings: pairData.settings };
      }

      // 3. Try to restore session via device token ("Remember This Device")
      if (isRemembered && deviceToken) {
        try {
          const res = await fetchWithTimeout(`/api/auth/device-session?device_token=${encodeURIComponent(deviceToken)}`, {}, 12000);
          if (res.ok) {
            const data = await res.json();
            if (data.authenticated) {
              this.currentUserId = data.user_id;
              this.currentSyncKey = data.sync_key;
              Storage.setUserId(data.user_id);
              Storage.setSyncKey(data.sync_key);
              this.updateStatus('synced', 'SYNCED');
              return { userId: data.user_id, syncKey: data.sync_key, settings: data.settings };
            }
          }
        } catch (netErr) {
          console.warn('Device session restore network timeout, proceeding to register/offline:', netErr);
        }
      }

      // 4. Connect with existing local sync key (or empty to generate isolated visitor profile)
      let syncKey = Storage.getSyncKey();
      if (!syncKey || syncKey === 'OFFLINE' || syncKey === 'DEFAULT_READER') {
        syncKey = '';
      }
      const deviceName = Storage.getDeviceName();
      const existingUserId = Storage.getUserId();

      const regRes = await fetchWithTimeout('/api/auth/register-device', {
        method: 'POST',
        headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify({
          sync_key: syncKey,
          user_id: existingUserId,
          device_token: deviceToken,
          device_name: deviceName,
          remember: isRemembered
        })
      }, 15000);

      if (regRes.ok) {
        const regData = await regRes.json();
        if (regData.success) {
          this.currentUserId = regData.user_id;
          this.currentSyncKey = regData.sync_key;
          Storage.setUserId(regData.user_id);
          Storage.setSyncKey(regData.sync_key);
          this.updateStatus('synced', 'SYNCED');
          return { userId: regData.user_id, syncKey: regData.sync_key, settings: regData.settings };
        }
      }

      throw new Error('Registration failed or offline');
    } catch (e) {
      console.warn('Sync connection error, operating in offline fallback:', e);
      this.isOnline = false;
      this.updateStatus('offline', 'OFFLINE');
      this.currentUserId = Storage.getUserId() || 'offline_user';
      this.currentSyncKey = Storage.getSyncKey() || 'OFFLINE';
      return { userId: this.currentUserId, syncKey: this.currentSyncKey, settings: Storage.getLocalSettings() || {} };
    }
  },

  updateStatus(state, text) {
    const badge = document.getElementById('syncStatusBadge');
    const dot = document.getElementById('syncDot');
    const label = document.getElementById('syncStatusText');
    if (!badge || !dot || !label) return;

    dot.className = 'sync-dot';
    // Only the offline state paints the dot red; every other state clears it, or it stayed red after coming back.
    if (state !== 'offline') dot.style.background = '';
    if (state === 'syncing') {
      dot.classList.add('syncing');
      label.textContent = text || 'SYNCING...';
    } else if (state === 'synced') {
      label.textContent = text || 'SYNCED';
    } else {
      dot.style.background = '#ef4444';
      label.textContent = text || 'OFFLINE';
    }
    // The pill only shows when something needs his attention; all-good states keep the library header clean.
    badge.hidden = state !== 'offline';
  },

  async pairDeviceWithKey(syncKey, remember = true) {
    this.updateStatus('syncing', 'PAIRING...');
    const deviceToken = Storage.getDeviceToken();
    const deviceName = Storage.getDeviceName();

    try {
      // Clear any temporary pre-pairing visitor data from local storage
      if (typeof Storage !== 'undefined' && Storage.clearLocalProgress) {
        Storage.clearLocalProgress();
      }
      if (typeof IDB !== 'undefined' && IDB.clearLibraryMirror) {
        await IDB.clearLibraryMirror();
      }

      const res = await fetchWithTimeout('/api/auth/register-device', {
        method: 'POST',
        headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify({
          sync_key: syncKey.trim().toUpperCase(),
          device_token: deviceToken,
          device_name: deviceName,
          remember: remember
        })
      }, 45000);

      const contentType = res.headers.get('content-type') || '';
      let data = null;
      if (contentType.includes('application/json')) {
        data = await res.json();
      } else {
        const txt = await res.text().catch(() => '');
        throw new Error(res.status === 502 || res.status === 503 ? 'Cloud server is waking up, please retry in a few seconds' : `Server returned HTTP ${res.status}`);
      }

      if (data && data.success) {
        // Joining another account: that account's settings win over this device's (the phone's font shows up here)
        if (data.user_id && data.user_id !== Storage.getUserId()) {
          const local = Storage.getLocalSettings();
          if (local) {
            local.changed_at = 0;
            delete local.user_id;
            Storage.setLocalSettings(local);
          }
        }
        this.currentUserId = data.user_id;
        this.currentSyncKey = data.sync_key;
        Storage.setUserId(data.user_id);
        Storage.setSyncKey(data.sync_key);
        Storage.setRemembered(remember);
        this.updateStatus('synced', 'SYNCED');
        return data;
      } else {
        throw new Error((data && data.error) || 'Pairing failed');
      }
    } catch (e) {
      this.updateStatus('offline', 'PAIR FAILED');
      throw e;
    }
  },

  async getPairedDevices() {
    if (!this.currentUserId) return [];
    try {
      const res = await fetch(`/api/devices?user_id=${encodeURIComponent(this.currentUserId)}`);
      const data = await res.json();
      return data.devices || [];
    } catch {
      return [];
    }
  },

  async unlinkDevice(deviceToken) {
    try {
      await fetch('/api/devices/unlink', {
        method: 'POST',
        headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify({
          user_id: this.currentUserId,
          device_token: deviceToken,
          sync_key: Storage.getSyncKey() || '' // proves the account while the server holds it unclaimed after a restart
        })
      });
      return true;
    } catch {
      return false;
    }
  },

  syncReadingProgress(novelId, volumeId, chapterId, paragraphIndex, scrollPercent, extraMeta = {}, immediate = false) {
    if (!novelId || !chapterId) return;

    const activeUserId = this.currentUserId || (window.Storage && Storage.getUserId()) || 'guest';
    const activeVolumeId = volumeId || 'vol_default';

    this._syncSeq = (this._syncSeq || 0) + 1;
    const currentSeq = this._syncSeq;
    // Strictly increasing stamp: lets the server discard a save that arrives after a newer one
    this._lastClientTs = Math.max(Date.now(), (this._lastClientTs || 0) + 1);

    // 1. Immediately cache locally scoped to this user
    Storage.saveLocalProgress(novelId, {
      volumeId: activeVolumeId,
      chapterId,
      paragraphIndex,
      scrollPercent,
      ...extraMeta
    }, activeUserId);

    const progressRecord = {
      seq: currentSeq,
      client_id: Storage.getClientId(),
      client_ts: this._lastClientTs,
      user_id: activeUserId,
      novel_id: novelId,
      volume_id: activeVolumeId,
      chapter_id: chapterId,
      paragraph_index: paragraphIndex,
      scroll_percent: scrollPercent,
      extraMeta: { ...extraMeta }
    };

    // 2. If offline, queue for later sync
    if (!navigator.onLine) {
      Storage.queueOfflineProgress(progressRecord);
      this.updateStatus('offline', 'LOCAL ONLY');
      return;
    }

    if (this.syncTimeout) clearTimeout(this.syncTimeout);
    this.updateStatus('syncing', 'SAVING...');
    this.lastPendingProgress = progressRecord;

    if (immediate) {
      this.flushPendingSync();
    } else {
      this.syncTimeout = setTimeout(() => {
        this.flushPendingSync();
      }, 400);
    }
  },

  // The server answered 401: it does not know this device's token for this account (a server reset, or a token
  // that never registered). Register it again with the stored sync key, at most once a minute, so a reading spot
  // is never lost to a missing link. Resolves true when linked.
  relinkDevice() {
    if (this._relinkPromise) return this._relinkPromise;
    const now = Date.now();
    if (this._relinkAt && now - this._relinkAt < 60000) return Promise.resolve(false);
    const syncKey = Storage.getSyncKey();
    if (!syncKey || syncKey === 'OFFLINE' || syncKey === 'DEFAULT_READER') return Promise.resolve(false);
    this._relinkAt = now;
    const p = (async () => {
      try {
        const expectedUid = this.currentUserId || Storage.getUserId();
        const regRes = await fetchWithTimeout('/api/auth/register-device', {
          method: 'POST',
          headers: { 'Content-Type': 'application/json' },
          body: JSON.stringify({
            sync_key: syncKey,
            user_id: Storage.getUserId(),
            device_token: Storage.getDeviceToken(),
            device_name: Storage.getDeviceName(),
            remember: Storage.isRemembered ? Storage.isRemembered() : false
          })
        }, 15000);
        if (!regRes.ok) {
          // A waking or failing server (5xx) is an outage, not a refusal: allow the next try after 10 s, not 60.
          if (regRes.status >= 500) this._relinkAt = Date.now() - 50000;
          return false;
        }
        const data = await regRes.json().catch(() => null);
        if (!data || !data.success) return false;
        if (!expectedUid || data.user_id !== expectedUid) {
          console.warn('Relink answered for a different account; ignoring it:', data.user_id);
          return false;
        }
        if (data.sync_key) {
          this.currentSyncKey = data.sync_key;
          Storage.setSyncKey(data.sync_key);
        }
        setTimeout(() => this.resendPendingSettings(), 0);
        return true;
      } catch (e) {
        console.warn('Relink failed:', e);
        this._relinkAt = Date.now() - 50000; // network error or timeout: an outage, so the next try may come in 10 s
        return false;
      }
    })();
    this._relinkPromise = p;
    const clear = () => { if (this._relinkPromise === p) this._relinkPromise = null; };
    p.then(clear, clear);
    return p;
  },

  flushPendingSync() {
    if (this.syncTimeout) {
      clearTimeout(this.syncTimeout);
      this.syncTimeout = null;
    }
    const record = this.lastPendingProgress;
    if (!record) return;
    const uid = record.user_id || this.currentUserId || (window.Storage && Storage.getUserId()) || 'guest';
    record.user_id = uid;
    this.lastPendingProgress = null;
    const reqSeq = record.seq || 0;

    try {
      fetchWithTimeout('/api/progress', {
        method: 'POST',
        headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify({
          user_id: record.user_id,
          novel_id: record.novel_id,
          volume_id: record.volume_id || 'vol_default',
          chapter_id: record.chapter_id,
          paragraph_index: record.paragraph_index,
          scroll_percent: record.scroll_percent,
          client_id: record.client_id,
          client_ts: record.client_ts,
          client_now: Date.now()
        }),
        keepalive: true
      }, 15000).then(res => res.json().then(data => ({ res, data }), () => ({ res, data: null }))).then(({ res, data }) => {
        if (data && data.missing) {
          Storage.queueOfflineProgress(record);
          this.updateStatus('offline', 'RESTORING');
          if (!this._healing && window.App && App.loadLibrary) {
            this._healing = true;
            setTimeout(() => { this._healing = false; }, 60000);
            App.loadLibrary(true, { background: true }).catch(() => {});
          }
          return;
        }
        if (res.status === 401) {
          // Not linked to this account (yet): keep the save and try to link, then send the queue.
          Storage.queueOfflineProgress(record);
          this.updateStatus('offline', 'LOCAL ONLY');
          this.relinkDevice().then(linked => { if (linked) this.flushOfflineQueue(); }, () => {});
          return;
        }
        if (!res.ok || !data || !data.success) {
          // The server answered but did not take the save (error page, 500, JSON without success): keep it, like a network error
          console.warn('Progress save not accepted, queuing offline:', record.novel_id, 'HTTP', res.status);
          Storage.queueOfflineProgress(record);
          this.updateStatus('offline', 'LOCAL ONLY');
          return;
        }
        if (data && data.success) {
          // Anything parked while the connection was bad can go now (the server drops it if it is stale). That flush
          // sets the badge when it ends, so SAVED is not shown over saves still waiting (it hid the pill).
          if (Storage.getOfflineProgressQueue().length > 0) {
            Promise.resolve(this.flushOfflineQueue()).catch(e => console.warn('Sending waiting reading spots failed:', e));
          } else {
            // applied:false = refused as stale: it was not saved, so do not say SAVED
            this.updateStatus('synced', data.applied === false ? 'ONLINE' : 'SAVED');
          }
          // applied:false = the server refused this save as stale and returned the winner's time: leave local alone
          if (data.updated_at && data.applied !== false) {
            // A response for an older save must not roll back local progress the reader has since moved past
            const currentLocal = Storage.getLocalProgress(record.novel_id, record.user_id);
            if (!currentLocal || (this._syncSeq && reqSeq >= this._syncSeq)) {
              Storage.saveLocalProgress(record.novel_id, {
                volumeId: record.volume_id || 'vol_default',
                chapterId: record.chapter_id,
                paragraphIndex: record.paragraph_index,
                scrollPercent: record.scroll_percent,
                ...(record.extraMeta || {}),
                savedAt: Math.round(data.updated_at * 1000)
              }, record.user_id);
            }
          } else if (data.updated_at && data.applied === false) {
            this.demoteRefusedLocal(record, record.user_id, data.updated_at);
          }
        }
      }).catch(e => {
        console.warn('Progress cloud sync error, queuing offline:', e);
        Storage.queueOfflineProgress(record);
        this.updateStatus('offline', 'LOCAL ONLY');
      });
    } catch (e) {
      Storage.queueOfflineProgress(record);
    }
  },

  // A save the server refused as stale: the server holds a newer spot. Local still carries this device's own clock
  // stamp, which can look newer than the winner (a fast phone clock) and would then be pushed over it at the next
  // library or book open. Re-stamp it in server time, just older than the winner, so the newer spot is pulled.
  demoteRefusedLocal(record, uid, updatedAt) {
    try {
      if (!record || !updatedAt) return;
      const cur = Storage.getLocalProgress(record.novel_id, uid);
      // Only the spot that was refused: if the reader has moved on since, that newer local save stands.
      if (!cur || cur.chapterId !== record.chapter_id
        || (cur.paragraphIndex || 0) !== (record.paragraph_index || 0)) return;
      const olderThanWinner = Math.round(updatedAt * 1000) - 2000;
      if ((cur.savedAt || 0) <= olderThanWinner) return;
      Storage.saveLocalProgress(record.novel_id, { ...cur, savedAt: olderThanWinner }, uid);
    } catch (e) { console.warn('Could not re-stamp a refused progress save:', e); }
  },

  // Count one refusal against a queued save; after 8 it is dropped (with a warning) instead of kept in `keep`.
  strikeQueued(record, keep, status) {
    record.tries = (record.tries || 0) + 1;
    if (record.tries >= 8) {
      console.warn('Dropping a queued progress save the server keeps refusing:', record.novel_id, 'HTTP', status);
    } else {
      keep.push(record);
    }
  },

  // One flush at a time. A caller that arrives while one runs gets a promise that settles after that flush and one
  // follow-up pass, so it can wait for its own save to go out (reconcile does, before it reads the server state).
  flushOfflineQueue() {
    if (this._flushPromise) {
      // A save queued while this flush runs is not in its snapshot. Run one more pass right after it (one shared
      // follow-up however many callers arrive), so that save goes out now instead of waiting for the next trigger.
      if (!this._flushFollowUp) {
        this._flushFollowUp = this._flushPromise.catch(() => {}).then(() => {
          this._flushFollowUp = null;
          return this.flushOfflineQueue();
        });
      }
      return this._flushFollowUp;
    }
    const p = this._flushOfflineQueueNow();
    this._flushPromise = p;
    const clear = () => { if (this._flushPromise === p) this._flushPromise = null; };
    p.then(clear, clear);
    return p;
  },

  async _flushOfflineQueueNow() {
    const queue = Storage.getOfflineProgressQueue();
    if (!queue || queue.length === 0) return;

    if (this._flushingQueue) return;
    this._flushingQueue = true;
    let syncedCount = 0;
    const failed = [];
    let relinkTried = false, relinked = false, retried401 = false;
    let activeUid = 'guest';
    try {
      // Inside the try: a throw here must still reset _flushingQueue (finally), or every later flush stops.
      activeUid = this.currentUserId || (window.Storage && Storage.getUserId()) || 'guest';
      for (const record of queue) {
        try {
          const uid = record.user_id || activeUid;
          const send = () => fetchWithTimeout('/api/progress', {
            method: 'POST',
            headers: { 'Content-Type': 'application/json' },
            body: JSON.stringify({
              user_id: uid,
              novel_id: record.novel_id,
              volume_id: record.volume_id || 'vol_default',
              chapter_id: record.chapter_id,
              paragraph_index: record.paragraph_index,
              scroll_percent: record.scroll_percent,
              client_id: record.client_id,
              client_ts: record.client_ts,
              client_now: Date.now()
            })
          }, 15000);
          let res = await send();
          if (res.status === 401) {
            // Not linked to this account: never a strike, never a dropped save. Relink once per flush and retry once.
            if (!relinkTried) {
              relinkTried = true;
              relinked = await this.relinkDevice();
            }
            if (relinked && !retried401) {
              retried401 = true;
              res = await send();
            }
            if (res.status === 401) {
              // A save under another account (queued before this device joined his library) can never be linked
              // here, and one still refused after a successful relink is a real refusal: both count strikes so they
              // cannot loop forever. His own save waiting for a relink never does.
              if (uid !== activeUid || relinked) this.strikeQueued(record, failed, res.status);
              else failed.push(record);
              continue;
            }
          }
          const data = await res.json().catch(() => null);
          if (data && data.missing) {
            failed.push(record); // the server does not have this book yet: keep, no strike
            continue;
          }
          if (!(data && data.success)) {
            // A real refusal (an answer with a body: 200 without success, or a 4xx other than 408/429) counts a strike,
            // so a record the server never takes cannot wait forever. A waking or redeploying free server answers 5xx
            // or an HTML page: that is an outage, so the save is kept with no strike, unless it is over 3 days old.
            const refusal = data !== null && (res.ok || (res.status >= 400 && res.status < 500 && res.status !== 408 && res.status !== 429));
            const stale = record.queued_at && (Date.now() - record.queued_at) > 3 * 24 * 3600 * 1000;
            if (refusal || stale) this.strikeQueued(record, failed, res.status);
            else failed.push(record);
            continue;
          }
          {
            // applied:false = refused as stale: handled (leaves the queue) but not a saved position
            if (data.applied !== false) syncedCount++;
            // A replayed save only refreshes local state if the server took it and nothing newer was saved since
            if (data.updated_at && data.applied !== false && (record.client_ts || 0) >= (this._lastClientTs || 0)) {
              Storage.saveLocalProgress(record.novel_id, {
                volumeId: record.volume_id || 'vol_default',
                chapterId: record.chapter_id,
                paragraphIndex: record.paragraph_index,
                scrollPercent: record.scroll_percent,
                ...(record.extraMeta || {}),
                savedAt: Math.round(data.updated_at * 1000)
              }, uid);
            } else if (data.updated_at && data.applied === false) {
              this.demoteRefusedLocal(record, uid, data.updated_at);
            }
          }
        } catch (e) {
          console.warn('Error syncing queued offline progress:', e);
          failed.push(record);
        }
      }
    } finally {
      this._flushingQueue = false; // always reset, or one throw stops every later flush
    }

    // Only drop what actually reached the server; the rest waits for the next attempt. Saves queued while this
    // flush was running are kept too, newest per novel winning.
    const handled = new Set(queue.map(r => `${r.novel_id}:${r.queued_at}`));
    const arrivedMeanwhile = Storage.getOfflineProgressQueue().filter(r => !handled.has(`${r.novel_id}:${r.queued_at}`));
    const keep = new Map();
    for (const r of [...failed, ...arrivedMeanwhile]) {
      const prev = keep.get(r.novel_id);
      if (!prev || (r.client_ts || 0) >= (prev.client_ts || 0)) keep.set(r.novel_id, r);
    }
    if (keep.size > 0) {
      Storage.setOfflineProgressQueue([...keep.values()]);
    } else {
      Storage.clearOfflineProgressQueue();
    }

    // The badge says what is still waiting: a reading spot of his that did not go out keeps LOCAL ONLY up. It used to
    // say SYNCED as soon as one save went out (pill hidden with others still queued), and a flush that sent nothing
    // left whatever ONLINE or SAVED was there before.
    const mineWaiting = [...keep.values()].some(r => !r.user_id || r.user_id === activeUid);
    const labelEl = typeof document !== 'undefined' && document.getElementById ? document.getElementById('syncStatusText') : null;
    const shown = labelEl ? labelEl.textContent : '';
    if (mineWaiting) {
      // NOT LINKED and SAVED COPY say more (the library on screen is not the live one): leave them up.
      if (!['NOT LINKED', 'SAVED COPY'].includes(shown)) this.updateStatus('offline', 'LOCAL ONLY');
    } else if (syncedCount > 0 || shown === 'LOCAL ONLY') {
      this.updateStatus('synced', 'SYNCED');
    }
    if (syncedCount > 0) {
      if (window.App && typeof window.App.showToast === 'function') {
        window.App.showToast(`Online: Synced ${syncedCount} reading position(s)`);
      }
    }
  },

  // Server rows keep extra settings (letter spacing, margins...) in extra_json; spread them back out.
  expandSettings(s) {
    if (!s || typeof s !== 'object') return {};
    const out = { ...s };
    if (typeof out.extra_json === 'string') {
      try { Object.assign(out, JSON.parse(out.extra_json) || {}); } catch (e) {}
    }
    delete out.extra_json;
    return out;
  },

  // keepStamp: push as-is (startup merge). Otherwise this is a fresh change, stamped now so it wins on every device.
  async syncSettings(settings, keepStamp = false) {
    if (!settings) return;
    // Settings never changed on this device keep stamp 0, so untouched defaults never beat a real change elsewhere
    if (!keepStamp) settings.changed_at = Date.now();
    else if (!settings.changed_at) settings.changed_at = 0;
    Storage.setLocalSettings(settings);
    if (!this.currentUserId) return;
    clearTimeout(this._settingsTimer);
    // Sliders fire many changes a second: send the last one
    this._settingsTimer = setTimeout(async () => {
      try {
        const { user_id, updated_at, sync_key, ...rest } = settings;
        const sendSettings = () => fetchWithTimeout('/api/settings', {
          method: 'POST',
          headers: { 'Content-Type': 'application/json' },
          body: JSON.stringify({
            ...rest,
            user_id: this.currentUserId,
            client_updated_at: (settings.changed_at || 0) / 1000
          })
        }, 15000);
        let res = await sendSettings();
        if (res.status === 401) {
          // Not linked to this account: link again and send once more. Nothing in a 401 body is adopted.
          if (await this.relinkDevice()) res = await sendSettings();
          if (res.status === 401) {
            // Kept on this device and sent again after the next relink or reconnect, never silently dropped.
            this._settingsPending = true;
            console.warn('Settings kept on this device: it is not linked to the account yet; sending again after relink.');
            return;
          }
        }
        if (!res.ok) {
          this._settingsPending = true;
          console.warn('Settings save not accepted (HTTP ' + res.status + '); kept on this device and sent again later.');
          return;
        }
        this._settingsPending = false;
        const data = await res.json().catch(() => null);
        if (data && data.applied === false && data.settings) {
          const serverAt = Number(data.updated_at || data.settings.updated_at || 0);
          const tappedJustNow = !keepStamp && settings.changed_at && (Date.now() - settings.changed_at) < 15000;
          if (tappedJustNow && serverAt > 0 && !this._settingsRetry) {
            // He changed this a moment ago, so it is the newest change whatever the clocks say. The server
            // refused it only because another device's clock runs ahead; adopting the server copy flipped
            // his tap straight back (the engine switch "did nothing", 2026-11-25). Send it again, stamped
            // just after the server's copy.
            this._settingsRetry = true;
            try {
              settings.changed_at = Math.round(serverAt * 1000) + 10;
              Storage.setLocalSettings(settings);
              const { user_id: _u, updated_at: _a, sync_key: _k, ...again } = settings;
              const sendAgain = () => fetchWithTimeout('/api/settings', {
                method: 'POST',
                headers: { 'Content-Type': 'application/json' },
                body: JSON.stringify({ ...again, user_id: this.currentUserId, client_updated_at: serverAt + 0.01 })
              }, 15000);
              let againRes = await sendAgain();
              if (againRes && againRes.status === 401 && await this.relinkDevice()) againRes = await sendAgain();
              const againData = againRes && againRes.ok ? await againRes.json().catch(() => null) : null;
              if (!(againData && againData.success && againData.applied !== false)) {
                // His tap is still the newest change: keep it here and send it again later rather than adopt the old copy.
                this._settingsPending = true;
                console.warn('Settings re-send not accepted (HTTP ' + (againRes ? againRes.status : '?') + '); kept on this device.');
              }
            } finally {
              this._settingsRetry = false;
            }
          } else if (window.App && App.adoptServerSettings) {
            App.adoptServerSettings(data.settings);
          }
        }
      } catch (e) {
        this._settingsPending = true;
        console.warn('Settings cloud sync error (kept on this device, sent again later):', e);
      }
    }, 600);
  },

  // A settings change the server did not take yet (no link, outage) goes again once the server is reachable.
  resendPendingSettings() {
    if (!this._settingsPending || !this.currentUserId) return;
    this._settingsPending = false;
    const s = Storage.getLocalSettings();
    if (s) this.syncSettings(s, true); // keep its own stamp: the server's newest-wins rule still decides
  },

  // Library open: push this device's newer reading spots (made offline or while the server was asleep) and adopt
  // newer spots from other devices, so the phone and the computer always open at the latest place.
  async reconcileProgress(novels) {
    const uid = this.currentUserId || Storage.getUserId();
    if (!uid || !navigator.onLine) return { pushed: 0, pulled: 0 };
    // Saves still waiting in the offline queue go first, and reconcile waits for them before it reads the server
    // state: the queue sends client_now (the server corrects a fast or slow phone clock), and the state read after
    // it already holds those saves, so one time base decides every push and pull below.
    const mineQueued = () => new Set((Storage.getOfflineProgressQueue() || [])
      .filter(r => r && (!r.user_id || r.user_id === uid)).map(r => r.novel_id));
    if (mineQueued().size) {
      try { await this.flushOfflineQueue(); } catch (e) { console.warn('Offline queue flush before reconcile failed:', e); }
    }
    let state = null;
    try {
      const readState = () => fetchWithTimeout(`/api/sync/state?user_id=${encodeURIComponent(uid)}`, {
        headers: { 'X-Device-Token': Storage.getDeviceToken() || '' }, cache: 'no-store'
      }, 10000);
      let res = await readState();
      // 401: the server does not know this device for the account (it started offline, or was unlinked): link it
      // again with the stored sync key and read once more, instead of silently skipping every reconcile.
      if (res.status === 401 && await this.relinkDevice()) res = await readState();
      if (!res.ok) {
        console.warn('Reconcile could not read the server state: HTTP', res.status);
        return { pushed: 0, pulled: 0, error: res.status === 401 ? 'unauthorized' : 'unreachable' };
      }
      state = await res.json();
    } catch (e) {
      console.warn('Reconcile could not reach the server:', e);
      return { pushed: 0, pulled: 0, error: 'unreachable' };
    }
    // The server made this account on the fly after a restart and no sync key has claimed it: it answers anyone who
    // knows the id until then. Linking with the stored sync key claims it (at most once a minute).
    if (state && state.unclaimed) {
      Promise.resolve(this.relinkDevice()).catch(e => console.warn('Claiming the account again failed:', e));
    }
    this.lastState = state;
    const serverProg = new Map((state.progress || []).map(p => [p.novel_id, p]));
    const serverNovels = new Set((state.novels || []).map(n => n.id));
    let pushed = 0, pulled = 0;
    // A save the queue could not send yet (no signal, server error) still carries this device's own clock: leave
    // that book to the queue instead of pushing it here uncorrected, and do not pull over it.
    const queued = mineQueued();
    for (const n of (novels || [])) {
      if (!serverNovels.has(n.id)) continue;
      const local = Storage.getLocalProgress(n.id, uid);
      const remote = serverProg.get(n.id);
      const localTs = (local && local.savedAt) || 0;
      const remoteTs = remote ? (remote.updated_at || 0) * 1000 : 0;
      if (local && local.chapterId && localTs > remoteTs + 1500 && !queued.has(n.id)) {
        try {
          // No client_now here: localTs is in server time once a save was accepted or pulled (saves still on device
          // time sit in the offline queue, skipped above); shifting it again would let an older spot beat a newer one.
          const pushOne = () => fetchWithTimeout('/api/progress', {
            method: 'POST', headers: { 'Content-Type': 'application/json' },
            body: JSON.stringify({
              user_id: uid, novel_id: n.id, volume_id: local.volumeId || 'vol_default', chapter_id: local.chapterId,
              paragraph_index: local.paragraphIndex || 0, scroll_percent: local.scrollPercent || 0,
              client_id: Storage.getClientId(), client_ts: localTs, saved_at: localTs / 1000
            })
          }, 15000);
          let r = await pushOne();
          if (r.status === 401 && await this.relinkDevice()) r = await pushOne();
          if (!r.ok) console.warn('Reconcile push refused for', n.id, 'HTTP', r.status);
          if (r.ok) {
            const data = await r.json().catch(() => null);
            if (!(data && data.success)) {
              console.warn('Reconcile push not accepted for', n.id, 'HTTP', r.status);
              continue;
            }
            pushed++;
            const serverTs = data && data.updated_at ? Math.round(data.updated_at * 1000) : 0;
            // Only touch local state if the reader has not saved something newer while this was in flight
            const nowLocal = Storage.getLocalProgress(n.id, uid);
            if (serverTs && (!nowLocal || (nowLocal.savedAt || 0) === localTs)) {
              if (data.applied === false) {
                // Refused: the server holds a spot it prefers. Take it (when the state we read still matches it)
                // and its server-time stamp, so this book is not pushed again at every library open.
                if (remote && Math.abs(serverTs - remoteTs) <= 1500) {
                  Storage.saveLocalProgress(n.id, {
                    ...(local || {}),
                    volumeId: remote.volume_id, chapterId: remote.chapter_id,
                    paragraphIndex: remote.paragraph_index || 0, scrollPercent: remote.scroll_percent || 0,
                    savedAt: serverTs
                  }, uid);
                  pulled++; pushed--;
                }
              } else {
                Storage.saveLocalProgress(n.id, { ...(local || {}), savedAt: serverTs }, uid);
              }
            }
          }
        } catch (e) { console.warn('Reconcile push failed for', n.id, e); }
      } else if (remote && remoteTs > localTs + 1500 && !queued.has(n.id)) {
        Storage.saveLocalProgress(n.id, {
          ...(local || {}),
          volumeId: remote.volume_id, chapterId: remote.chapter_id,
          paragraphIndex: remote.paragraph_index || 0, scrollPercent: remote.scroll_percent || 0,
          savedAt: remoteTs
        }, uid);
        pulled++;
      }
    }
    return { pushed, pulled };
  },

  async pushLibraryToCloud(targetRemoteUrl = null) {
    const cloudUrl = (targetRemoteUrl || this.cloudServerUrl).replace(/\/+$/, '');
    const userId = this.currentUserId || Storage.getUserId();
    const syncKey = this.currentSyncKey || Storage.getSyncKey();

    if (!userId) return { success: false, error: 'No user ID' };

    // 1. Fetch current full local backup from local server or IDB mirror
    let backupData = null;
    try {
      const res = await fetch(`/api/backup?user_id=${encodeURIComponent(userId)}`);
      if (res.ok) {
        backupData = await res.json();
      }
    } catch (e) {
      console.warn('Could not fetch from local /api/backup with user_id:', e);
    }

    if ((!backupData || !backupData.novels || backupData.novels.length === 0) && typeof IDB !== 'undefined') {
      backupData = await IDB.getLibraryMirror(userId);
    }

    if (!backupData || !backupData.novels || backupData.novels.length === 0) {
      throw new Error('No local novels found to push to cloud.');
    }

    // 2. Transmit to remote Cloud Server (/api/restore) with 60s timeout for large books
    const restoreRes = await fetchWithTimeout(`${cloudUrl}/api/restore`, {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({
        user_id: userId,
        sync_key: syncKey,
        backup_data: backupData
      })
    }, 60000);

    if (!restoreRes.ok) {
      const errText = await restoreRes.text();
      throw new Error(`Cloud server responded with status ${restoreRes.status}: ${errText}`);
    }

    const resJson = await restoreRes.json();
    return {
      success: true,
      novelsCount: backupData.novels.length,
      serverResult: resJson
    };
  }
};

window.SyncService = SyncService;
