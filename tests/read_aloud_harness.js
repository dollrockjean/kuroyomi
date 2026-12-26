// Runs the real public/js/tts.js in Node with a fake audio element, a fake server and a fake
// speechSynthesis shaped like iOS Safari's, and prints what read aloud did as JSON.
//
// Usage: node read_aloud_harness.js <scenario>
//   ellipsis-edge       a line that is only "…" between two real lines, cloud voice
//   ellipsis-device     the same chapter read by the phone's own voice (offline)
//   device-never-ends   iOS leaves speaking=true and never fires onend
//   fetch-hangs         the server never answers for one line
//   play-hangs          play() never settles and the element never moves
//   long-line-plays     audio that is really moving must never be cut off by the line timeout
//   bad-line-keeps-voice  the PC voice cannot read one line: only that line uses Edge, the book stays on the PC voice
//   cloud-down-asks-again  the voice cannot be reached and Device voice backup is off: ask again, never speak with the phone's voice
//   server-away(-hidden)  the whole server is gone for 40 s (a restart), page showing or hidden: keep the line, then carry on.
//                       Waits run 20 times faster here.
//   device-ios          the phone's voice: late voice list, tap unlock, cancel-then-speak, not-allowed
//   lockscreen-*        the real media-session handlers (car / lock screen) and the audio element's own events:
//                       skip-offline, interrupted, route-delay, route-stuck, dead-element, nothing
'use strict';
const fs = require('fs');
const path = require('path');
const vm = require('vm');

const scenario = process.argv[2];
// TTS_JS_PATH loads another copy of tts.js (for example `git show HEAD:public/js/tts.js > somewhere`) to check a fix fails before it
const ttsPath = process.env.TTS_JS_PATH ? path.resolve(process.env.TTS_JS_PATH) : path.join(__dirname, '..', 'public', 'js', 'tts.js');
const noop = () => {};
const sleep = (ms) => new Promise((r) => setTimeout(r, ms));

const AWAY = /^server-away/.test(scenario);
const awayUntil = Date.now() + 2000;
const fetched = [];
const relayCalls = [];     // relay-out-of-time: the lines asked of the PC voice
function fakeFetch(url, opts) {
  const u = new URL(url, 'https://byob.test');
  if (AWAY && Date.now() < awayUntil) {
    if (u.pathname === '/api/tts/speak') fetched.push(u.searchParams.get('text'));
    return Promise.resolve({ ok: false, status: 503, headers: { get: () => null }, json: async () => ({}), blob: async () => new Blob([]) });
  }
  if (u.pathname !== '/api/tts/speak') return Promise.resolve({ ok: true, status: 200, json: async () => ({}) });
  const text = u.searchParams.get('text');
  fetched.push(text);
  if (scenario === 'cloud-down-asks-again') return Promise.resolve({ ok: false, status: 502, headers: { get: () => null }, blob: async () => new Blob([]) });
  if ((scenario === 'fetch-hangs' || /^stall-(throttled|timeupdate|thaw)$/.test(scenario)) && text.indexOf('Stuck') === 0) {
    return new Promise((_res, rej) => {
      // Only our own abort can end it, and the line timeout must not wait for that
      if (opts && opts.signal) opts.signal.addEventListener('abort', () => { const e = new Error('aborted'); e.name = 'AbortError'; rej(e); });
    });
  }
  const bytes = new Uint8Array(400).fill(7);
  if (scenario === 'refused-line-skips') {
    if (/Refused/.test(text)) return Promise.resolve({ ok: false, status: 503, headers: { get: () => null }, blob: async () => new Blob([]) });
  }
  if (scenario === 'slow-pc-line') {
    const viaPc = u.searchParams.get('engine') === 'kokoro';
    if (viaPc && /Slow/.test(text)) { const e = new Error('aborted'); e.name = 'AbortError'; return Promise.reject(e); }
    return Promise.resolve({ ok: true, status: 200, headers: { get: (k) => (k === 'X-BYoB-Engine' ? (viaPc ? 'kokoro' : 'edge') : null) }, blob: async () => new Blob([bytes]) });
  }
  if (scenario === 'bad-line-keeps-voice') {
    const viaPc = u.searchParams.get('engine') === 'kokoro';
    if (viaPc && /Bad/.test(text)) {
      return Promise.resolve({ ok: false, status: 500, headers: { get: () => null }, blob: async () => new Blob([]) });
    }
    return Promise.resolve({ ok: true, status: 200, headers: { get: (h) => (h === 'X-BYoB-Engine' ? (viaPc ? 'kokoro' : 'edge') : null) }, blob: async () => new Blob([bytes]) });
  }
  if (scenario === 'relay-out-of-time') {
    const viaPc = u.searchParams.get('engine') === 'kokoro';
    if (viaPc) relayCalls.push(text);
    if (viaPc && /Slow/.test(text)) {
      // The server's Studio line ran out of its time budget
      return Promise.resolve({ ok: false, status: 503, headers: { get: (h) => (h === 'X-BYoB-Out-Of-Time' ? '1' : (h === 'Retry-After' ? '1' : null)) }, blob: async () => new Blob([]) });
    }
    return Promise.resolve({ ok: true, status: 200, headers: { get: (h) => (h === 'X-BYoB-Engine' ? (viaPc ? 'kokoro' : 'edge') : null) }, blob: async () => new Blob([bytes]) });
  }
  return Promise.resolve({ ok: true, status: 200, headers: { get: () => 'edge' }, blob: async () => new Blob([bytes]) });
}

// lockscreen-* scenarios: the audio element fires its events and can be told to behave like a car or a dead element
const LOCK = /^(lockscreen|stall)/.test(scenario);
const lock = { routeDelayMs: 0, refusePlay: false, dead: false };

// <audio>: play() resolves at once unless the scenario hangs it
function fakeAudio() {
  let startedAt = 0;
  let base = 0;
  const listeners = {};
  // Fires like the real element: a moment after the call, never inside it
  const emit = (type, delay) => {
    if (!LOCK) return;
    setTimeout(() => (listeners[type] || []).slice().forEach((fn) => { try { fn({ type }); } catch (e) { console.error(e); } }), delay || 0);
  };
  const a = {
    paused: true, ended: false, loop: false, duration: NaN, src: '',
    // Real audio moves while it plays; a hung play() never does; routing to a car can hold it still for a while
    get currentTime() {
      if (a.paused || !startedAt || Date.now() < startedAt || (scenario === 'play-hangs' && String(a.src).indexOf('blob:') === 0)) return base;
      return base + (Date.now() - startedAt) / 1000;
    },
    set currentTime(v) { base = v; if (!a.paused) startedAt = Date.now(); },
    playbackRate: 1, defaultPlaybackRate: 1, playsInline: false,
    addEventListener: (t, fn) => { (listeners[t] = listeners[t] || []).push(fn); },
    removeEventListener: (t, fn) => { listeners[t] = (listeners[t] || []).filter((f) => f !== fn); },
    load: noop,
    pause() { const was = a.paused; base = a.currentTime; a.paused = true; if (!was) emit('pause'); },
    play() {
      if (LOCK && lock.refusePlay) { const e = new Error('refused'); e.name = 'NotAllowedError'; return Promise.reject(e); }
      if (LOCK && lock.dead) return Promise.resolve();      // resolves, but nothing ever plays
      const wasPaused = a.paused;
      if (a.paused) startedAt = Date.now() + (LOCK ? lock.routeDelayMs : 0);
      a.paused = false;
      if (wasPaused) { emit('play'); emit('playing', LOCK ? lock.routeDelayMs : 0); }
      a.plays = (a.plays || 0) + 1;
      if (scenario === 'play-hangs' && String(a.src).indexOf('blob:') === 0) return new Promise(noop);
      return Promise.resolve();
    },
  };
  return a;
}

// speechSynthesis the way iOS behaves
const spoken = [];
const synthLog = [];
let voices = [];
const synthListeners = {};
let allowed = scenario !== 'device-ios';   // iOS: not allowed until speak() runs inside a tap
let inTap = false;
const synth = {
  speaking: false, pending: false, paused: scenario === 'device-ios',
  getVoices: () => voices,
  addEventListener: (k, fn) => { synthListeners[k] = fn; },
  resume() { synthLog.push('resume'); synth.paused = false; },
  cancel() { synthLog.push('cancel'); synth.lastCancel = Date.now(); synth.speaking = false; },
  speak(u) {
    const sameTickAsCancel = synth.lastCancel && Date.now() - synth.lastCancel < 5;
    synthLog.push(`speak:${JSON.stringify(u.text)}${sameTickAsCancel ? ':dropped' : ''}${synth.paused ? ':paused' : ''}`);
    if (inTap) allowed = true;
    if (!allowed) { setTimeout(() => u.onerror && u.onerror({ error: 'not-allowed' }), 5); return; }
    if (sameTickAsCancel || synth.paused) { synth.speaking = true; return; }  // silently swallowed, like iOS
    spoken.push({ text: u.text, voice: u.voice ? u.voice.name : null, lang: u.lang, volume: u.volume });
    if (u.volume === 0) return;
    synth.speaking = true;
    if (scenario === 'device-never-ends') return;     // speaking stays true, onend never comes
    setTimeout(() => { synth.speaking = false; if (u.onend) u.onend({}); }, 20);
  },
};
function Utterance(text) { this.text = text; this.volume = 1; }

const paragraphs = {
  'ellipsis-edge': ['Hello there.', '…', 'Next line.'],
  'ellipsis-device': ['Hello there.', '…', ' — ', 'Next line.'],
  'device-never-ends': ['First line here.', 'Second line here.'],
  'fetch-hangs': ['Stuck line here.', 'After the stuck line.'],
  'play-hangs': ['Stuck line here.', 'After the stuck line.'],
  'long-line-plays': ['A long line that really is playing.', 'The next line.'],
  'device-ios': ['Phone voice line one.', 'Phone voice line two.'],
  'bad-line-keeps-voice': ['Placeholder line.'],
  'cloud-down-asks-again': ['The voice is down.', 'Second line.'],
  'lockscreen-skip-offline': ['Line zero here.', 'Line one here.', 'Line two here.'],
  'lockscreen-interrupted': ['Line zero here.', 'Line one here.'],
  'lockscreen-route-delay': ['Line zero here.', 'Line one here.'],
  'lockscreen-route-stuck': ['Line zero here.', 'Line one here.'],
  'lockscreen-dead-element': ['Line zero here.', 'Line one here.'],
  'lockscreen-nothing': [],
  'relay-out-of-time': ['Placeholder line.'],
  'lockscreen-play-event-reload': ['Line zero here.', 'Line one here.', 'Line two here.'],
  'lockscreen-skip-in-window': ['Line zero here.', 'Line one here.', 'Line two here.'],
  'stall-hold-offline': ['Line zero here.', 'Line one here.'],
  'stall-tank-hangs': ['Line zero here.', 'Line one here.'],
  'stall-throttled': ['Stuck line here.', 'After the stuck line.'],
  'stall-timeupdate': ['Stuck line here.', 'After the stuck line.'],
  'stall-loading-pause': ['Line zero here.', 'Line one here.'],
  'stall-giveup': ['Line zero here.', 'Line one here.'],
  'stall-giveup-visible': ['Line zero here.', 'Line one here.'],
  'stall-giveup-aborted': ['Line zero here.', 'Line one here.'],
  'stall-tank-reset': ['Line zero here.', 'Line one here.'],
  'stall-tank-ready-slow': ['Line zero here.', 'Line one here.'],
  'stall-thaw': ['Stuck line here.', 'After the stuck line.'],
  'stall-moving': ['Line zero here.', 'Line one here.'],
  'refused-line-skips': ['Refused line here.', 'The line after it.'],
  'slow-pc-line': ['Placeholder line.'],
  'server-away': ['Line zero here.', 'Line one here.', 'Line two here.', 'Line three here.', 'Line four here.'],
  'server-away-hidden': ['Line zero here.', 'Line one here.', 'Line two here.', 'Line three here.', 'Line four here.'],
}[scenario];
const els = paragraphs.map((t) => ({
  innerText: t, textContent: t,
  classList: { add: noop, remove: noop, toggle: noop, contains: () => false },
  scrollIntoView: noop, getAttribute: () => null, dataset: {},
}));

// navigator.mediaSession: remembers the handlers the app registers and the state it reports
const mediaSession = {
  handlers: {}, playbackState: 'none',
  setActionHandler(action, fn) { mediaSession.handlers[action] = fn; },
};

const store = new Map();
if (/device|ellipsis-device|fetch-hangs|play-hangs/.test(scenario)) store.set('byob_device_backup', '1');   // these scenarios are about the phone's own voice
const win = {
  ReaderSettings: {}, addEventListener: noop, innerWidth: 440, innerHeight: 956,
  location: { href: 'https://byob.test/' }, scrollY: 0,
  speechSynthesis: synth,
};
// stall-* scenarios: a clock that can be pushed forward (a throttled, frozen or thawed page) and a fake phone tank
const skew = { ms: 0 };
class SkewDate extends Date { static now() { return super.now() + skew.ms; } }
const toasts = [];
const tankNotes = [];
if (AWAY || scenario === 'refused-line-skips' || scenario === 'slow-pc-line') win.App = { showToast: (m) => toasts.push(m) };
if (/^stall-/.test(scenario)) {
  win.App = { showToast: (m) => toasts.push(m) };
  const clip = () => new Blob([new Uint8Array(400).fill(7)]);
  win.AudioTank = {
    disabled: false, _putFailures: 0, LOW_SECONDS: 60, resets: 0,
    // stall-tank-ready-slow: _ready (trim and screen update too) takes a while but the reads are fine
    _ready: scenario === 'stall-tank-ready-slow' ? new Promise((r) => setTimeout(r, 600)) : Promise.resolve(),
    has: () => scenario === 'stall-hold-offline' || /^stall-tank-/.test(scenario),
    get() {
      if (scenario === 'stall-tank-ready-slow') return Promise.resolve(clip());
      if (scenario === 'stall-tank-reset' && this.resets > 0) return Promise.resolve(clip());   // a fresh connection answers
      return new Promise(noop);            // IndexedDB after a lock: never answers, never errors
    },
    resetDb() { this.resets++; },
    put: () => Promise.resolve(), markPlayed: noop, recordListen: noop,
    currentFillMode: () => 'off', target: () => 0,
    notify: (title, body) => tankNotes.push(title),
  };
}
const sandbox = {
  window: win,
  document: {
    querySelectorAll: () => [], querySelector: () => null, getElementById: () => null,
    addEventListener: noop, createElement: () => ({ style: {}, appendChild: noop, setAttribute: noop }),
    body: { appendChild: noop }, hidden: scenario === 'server-away-hidden',
    documentElement: { scrollHeight: 1000 },
  },
  navigator: { onLine: scenario !== 'ellipsis-device', userAgent: 'node', mediaSession },
  localStorage: { getItem: (k) => (store.has(k) ? store.get(k) : null), setItem: (k, v) => store.set(k, String(v)), removeItem: (k) => store.delete(k) },
  Storage: { getUserId: () => 'usr_test', getLocalSettings: () => ({}), setLocalSettings: noop },
  fetch: fakeFetch,
  AbortController, setTimeout: AWAY ? (fn, ms) => setTimeout(fn, (ms || 0) / 20) : setTimeout, clearTimeout, setInterval, clearInterval,
  console: { log: noop, warn: noop, error: noop }, URL, Blob, Date: /^stall-/.test(scenario) ? SkewDate : Date, Math, JSON, Promise, Set, Map, Uint8Array,
  performance: { now: () => Date.now() },
  Audio: fakeAudio,
  SpeechSynthesisUtterance: Utterance,
};
// tts.js tests `'speechSynthesis' in window`
sandbox.globalThis = sandbox;
vm.createContext(sandbox);
vm.runInContext(fs.readFileSync(ttsPath, 'utf8'), sandbox, { filename: 'tts.js' });

const T = win.TTSEngine;
// lockscreen-* keep the real updateAudioUI and setupMediaSession, and bind the element's real event handlers
for (const k of ['updateAudioUI', 'showBadge', 'openAudiobookModal', 'updateMediaSessionMetadata',
  'updateAudiobookModalContent', 'showAudiobookLoading', 'updateEngineUI', 'preloadNextChapter',
  'clearHighlight', 'highlightWordAtIndex', 'setupMediaSession']) {
  if (LOCK && (k === 'updateAudioUI' || k === 'setupMediaSession')) continue;
  T[k] = noop;
}
T.refreshParagraphs = () => { T.paragraphs = els; };
const speakCalls = [];     // every speakParagraph(index) and when
if (LOCK) {
  const realSpeak = T.speakParagraph;
  T.speakParagraph = function (i) { speakCalls.push({ i, t: Date.now() }); return realSpeak.call(this, i); };
  T.bindAudioElementEvents();
  T.setupMediaSession();
}
const H = mediaSession.handlers;
T.engineModeAtLoad = T.engineMode;
T.engineMode = 'edge';
const events = [];
T.logEvent = (m) => events.push(m);
T.stopWatchdog();
const out = { scenario };

async function tick(n, ms) {
  for (let i = 0; i < n; i++) { await sleep(ms); T.checkHealth(); }
}

(async () => {
  if (scenario === 'ellipsis-edge') {
    T.start(0);
    await sleep(50);
    out.afterFirst = T.currentIndex;
    // the audio element's 'ended' for line 0 hands over to line 1, which is only "…"
    T.speakParagraph(1);
    await sleep(50);
    // it holds a short silence on the "…" line, then the silence ending moves on
    out.onBeat = T.currentIndex;
    out.beatIsSilence = Object.values(T._silenceUris || {}).indexOf(T.audioElement.src) !== -1;
    T.speakParagraph(T.indexAfterAudio());  // what the "ended" event does
    await sleep(50);
    out.afterEllipsis = T.currentIndex;
    out.fetched = fetched;
    out.usedDeviceVoice = T.isUsingDeviceVoice;
    out.spoken = spoken.filter((s) => s.volume !== 0).map((s) => s.text);
  } else if (scenario === 'ellipsis-device') {
    T.start(0);
    await sleep(400);
    out.index = T.currentIndex;
    out.spoken = spoken.filter((s) => s.volume !== 0).map((s) => s.text);
    out.fetched = fetched;
    out.isPlaying = T.isPlaying;
  } else if (scenario === 'device-never-ends') {
    sandbox.navigator.onLine = false;
    T.DEVICE_LINE_SLACK_MS = 400;
    T.BUFFER_CHARS_PER_SECOND = 1000;     // budget = 400 ms + a sliver for the words
    T.start(0);
    await sleep(250);
    out.beforeTimeout = T.currentIndex;
    await tick(40, 100);       // one second of words plus the slack, about 3 s
    out.afterTimeout = T.currentIndex;
    out.spoken = spoken.filter((s) => s.volume !== 0).map((s) => s.text);
    out.events = events.filter((e) => /timed out/.test(e));
  } else if (scenario === 'fetch-hangs' || scenario === 'play-hangs') {
    T.LINE_STALL_MS = 500;
    T.start(0);
    await sleep(100);
    T.checkHealth();
    out.beforeTimeout = T.currentIndex;
    await tick(10, 100);
    out.afterTimeout = T.currentIndex;
    out.fetched = fetched;
    out.events = events.filter((e) => /timed out/.test(e));
  } else if (scenario === 'long-line-plays') {
    T.LINE_STALL_MS = 300;
    T.start(0);
    await sleep(100);
    await tick(15, 100);
    out.index = T.currentIndex;
    out.events = events.filter((e) => /timed out/.test(e));
  } else if (scenario === 'refused-line-skips') {
    T.start(0);
    await sleep(9000);                        // two retries (1.5 s, 3 s), then the skip
    out.index = T.currentIndex;
    out.isPaused = T.isPaused;
    out.isPlaying = T.isPlaying;
    out.fetched = fetched;
    out.toasts = toasts;
  } else if (AWAY) {
    T.start(0);
    await sleep(1900);
    out.whileAway = { index: T.currentIndex, isPaused: T.isPaused };
    await sleep(2100);
    out.after = { index: T.currentIndex, isPaused: T.isPaused, isPlaying: T.isPlaying, sound: !!T.audioElement.src && !T.audioElement.paused && !T.audioElement.loop };
    out.toasts = toasts;
    out.events = events;
  } else if (scenario === 'slow-pc-line') {
    out.defaultMode = T.engineModeAtLoad;
    T.engineMode = 'kokoro';
    T.kokoro = { device: 'cpu', deviceName: 'test', rtf: 10 };
    await T.getAudioBlobUrl('Slow line one.', 'en-US-BrianNeural', '+0%', undefined, 0);
    out.usableAfterOneSlow = T.kokoroUsable();
    out.toasts = toasts;
  } else if (scenario === 'bad-line-keeps-voice') {
    T.engineMode = 'kokoro';
    T.kokoro = { device: 'cpu', deviceName: 'test', rtf: 10 };
    const fetchLine = async (t) => { try { return !!(await T.getAudioBlobUrl(t, 'en-US-BrianNeural', '+0%', undefined, 0)); } catch (e) { return 'threw: ' + e.message; } };
    out.good1 = await fetchLine('First good line.');
    out.bad1 = await fetchLine('Bad line one.');
    out.usableAfterOneBad = T.kokoroUsable();
    out.streakAfterOneBad = T._pcFailStreak;
    out.good2 = await fetchLine('Second good line.');
    out.activeAfterGood = T.engineActive;
    out.streakAfterGood = T._pcFailStreak;
    for (const t of ['Bad line two.', 'Bad line three.', 'Bad line four.']) await fetchLine(t);
    out.usableAfterThreeInARow = T.kokoroUsable();
    out.events = events.filter((e) => /PC voice/.test(e));
  } else if (scenario === 'cloud-down-asks-again') {
    T.start(0);
    await sleep(2200);     // the first asks again (1.5 s) and the second asks again too
    out.spoken = spoken.filter((s) => s.volume !== 0).map((s) => s.text);
    out.usingDevice = T.isUsingDeviceVoice;
    out.fetchCount = fetched.length;
    out.retryLogged = events.some((e) => /asking again/.test(e));
    out.stillPlaying = T.isPlaying && !T.isPaused;
  } else if (scenario === 'lockscreen-skip-offline') {
    // Paused at line 0, the car's next button, then play: the skip must not be lost
    T.start(0);
    await sleep(100);
    H.pause();
    await sleep(50);
    sandbox.navigator.onLine = false;       // nothing can be fetched for line 1 while paused
    H.nexttrack();
    out.indexAfterSkip = T.currentIndex;
    const before = speakCalls.length;
    H.play();
    await sleep(300);
    out.indexAfterPlay = T.currentIndex;
    out.spokeAfterPlay = speakCalls.slice(before).map((c) => c.i);
  } else if (scenario === 'lockscreen-interrupted') {
    // The phone or the car's Bluetooth takes the audio while the page is hidden, and the retry cannot play yet
    T.start(0);
    await sleep(700);                         // past the quiet window speakParagraph opens
    out.stateWhilePlaying = mediaSession.playbackState;
    sandbox.document.hidden = true;
    lock.refusePlay = true;
    T.audioElement.pause();
    await sleep(600);                         // the pause is judged after 250 ms
    out.stateWhileRetrying = mediaSession.playbackState;
    out.isPaused = T.isPaused;
    lock.refusePlay = false;
    await T.audioElement.play();              // the retry (or anything else) gets the audio back
    await sleep(100);
    out.stateAfterPlay = mediaSession.playbackState;
  } else if (/^lockscreen-(route-delay|route-stuck|dead-element)$/.test(scenario)) {
    // Pause, then the car's play. route-delay: audio takes 3 s to reach the car. route-stuck: it never arrives
    // but the element says it is playing. dead-element: play() resolves and the element stays paused.
    T.start(0);
    await sleep(100);
    H.pause();
    await sleep(50);
    if (scenario === 'lockscreen-route-delay') lock.routeDelayMs = 3000;
    if (scenario === 'lockscreen-route-stuck') lock.routeDelayMs = 600000;
    if (scenario === 'lockscreen-dead-element') lock.dead = true;
    const before = speakCalls.length;
    const t0 = Date.now();
    H.play();
    await sleep(scenario === 'lockscreen-dead-element' ? 2200 : 6500);
    out.rebuilds = speakCalls.slice(before).map((c) => ({ i: c.i, at: c.t - t0 }));
    out.audioMoved = T.audioElement.currentTime > 0;
  } else if (scenario === 'lockscreen-nothing') {
    // Play pressed with nothing to read: start() returns at once, so the lock screen must not claim "playing"
    H.play();
    await sleep(50);
    out.isPlaying = T.isPlaying;
    out.playbackState = mediaSession.playbackState;
  } else if (scenario === 'relay-out-of-time') {
    T.engineMode = 'kokoro';
    T.kokoro = { device: 'cpu', deviceName: 'test', rtf: 10 };
    const fetchLine = async (t) => { try { return !!(await T.getAudioBlobUrl(t, 'en-US-BrianNeural', '+0%', undefined, 0)); } catch (e) { return 'threw: ' + e.message; } };
    const asked = (t) => relayCalls.filter((x) => x === t).length;
    const edgeFor = (t) => fetched.filter((x) => x === t).length - asked(t);
    out.good1 = await fetchLine('First good line.');
    const t0 = Date.now();
    out.slow1 = await fetchLine('Slow line one.');
    out.slow1Ms = Date.now() - t0;
    out.slow1Asked = asked('Slow line one.');
    out.slow1Edge = edgeFor('Slow line one.');
    out.usableAfterFirst = T.kokoroUsable();
    out.good2 = await fetchLine('Second good line.');       // a PC success in between starts the count again
    out.slow2 = await fetchLine('Slow line two.');
    out.usableAfterReset = T.kokoroUsable();
    out.slow3 = await fetchLine('Slow line three.');         // the previous PC line was also out of time
    out.usableAfterTwoInARow = T.kokoroUsable();
    out.events = events.filter((e) => /PC voice/.test(e));
  } else if (scenario === 'lockscreen-play-event-reload') {
    // Paused, the car's next button, then the OS itself resumes the element (no media-session play): it must start the new line
    T.start(0);
    await sleep(100);
    H.pause();
    await sleep(50);
    sandbox.navigator.onLine = false;
    H.nexttrack();
    out.indexAfterSkip = T.currentIndex;
    const before = speakCalls.length;
    await T.audioElement.play();
    await sleep(300);
    out.indexAfterPlay = T.currentIndex;
    out.spokeAfterPlay = speakCalls.slice(before).map((c) => c.i);
  } else if (scenario === 'lockscreen-skip-in-window') {
    // Car play, audio still on its way to the car, and the listener skips before the 1.5 s check: no rebuild of the old line
    T.start(0);
    await sleep(100);
    H.pause();
    await sleep(50);
    lock.routeDelayMs = 600000;
    H.play();
    await sleep(300);
    T.nextParagraph();                         // a new paragraph starts: a new session
    const before = speakCalls.length;
    await sleep(6500);
    out.rebuilds = speakCalls.slice(before).map((c) => c.i);
  } else if (scenario === 'stall-hold-offline') {
    // Dead zone, page hidden, the line is on the phone but the tank read is slow: the silent hold must keep the audio alive
    sandbox.navigator.onLine = false;
    sandbox.document.hidden = true;
    T.start(0);
    await sleep(300);
    out.loop = T.audioElement.loop;
    out.isLoading = T.isLoading;
    out.playing = !T.audioElement.paused;
  } else if (scenario === 'stall-tank-hangs') {
    // The tank's get() never answers: it must be treated as a miss and the line fetched from the network
    T.TANK_READ_TIMEOUT_MS = 300;
    T.start(0);
    await sleep(1500);
    out.fetched = fetched;
    out.pending = T.pendingFetches.size;
    out.isLoading = T.isLoading;
    out.playing = !T.audioElement.paused && String(T.audioElement.src).indexOf('blob:') === 0;
    // A fetch that was replaced by a newer one for the same line must not delete the newer one's entry when it ends
    const text = 'Overlap line here.';
    const key = T.cacheKeyFor(text, T.selectedVoice, T.pitch, T.engineForNextFetch());
    const first = T.getAudioBlobUrl(text, T.selectedVoice, 1.0, T.pitch, 0);
    await sleep(50);                                  // still inside the tank wait
    const newer = new Promise(noop);
    T.pendingFetches.set(key, newer);
    await first;
    out.newerSurvives = T.pendingFetches.get(key) === newer;
  } else if (scenario === 'stall-tank-reset') {
    // Offline, the tank read hangs: the connection is dropped and the read tried once more, never the network
    sandbox.navigator.onLine = false;
    T.TANK_READ_TIMEOUT_MS = 300;
    T.start(0);
    await sleep(1500);
    out.resets = win.AudioTank.resets;
    out.fetched = fetched;
    out.playing = !T.audioElement.paused && String(T.audioElement.src).indexOf('blob:') === 0;
  } else if (scenario === 'stall-tank-ready-slow') {
    // _ready (which also covers trim and the screen update) is slow but fine: it is not a timed-out read
    T.TANK_READ_TIMEOUT_MS = 300;
    T.TANK_READY_TIMEOUT_MS = 3000;
    T.start(0);
    await sleep(1500);
    out.timedOut = events.filter((e) => /tank read timed out/.test(e)).length;
    out.resets = win.AudioTank.resets;
    out.fetched = fetched;
    out.playing = !T.audioElement.paused && String(T.audioElement.src).indexOf('blob:') === 0;
  } else if (scenario === 'stall-thaw') {
    // A frozen page thawed an hour later: one tick must not skip the line
    T.start(0);
    await sleep(100);
    skew.ms += 3600000;
    T.checkHealth();
    await sleep(50);
    out.index = T.currentIndex;
    out.events = events.filter((e) => /timed out/.test(e));
  } else if (scenario === 'stall-moving') {
    // A line that is really playing must never be skipped, however far the clock has jumped
    T.start(0);
    await sleep(200);
    for (let i = 0; i < 6; i++) {
      skew.ms += 60000;
      await sleep(60);                                // the audio moves between ticks
      T.checkHealth();
    }
    out.index = T.currentIndex;
    out.events = events.filter((e) => /timed out/.test(e));
  } else if (scenario === 'stall-throttled') {
    // Timers throttled to one a minute: every watchdog tick stands for 60 s of real time
    T.start(0);
    await sleep(100);
    let ticks = 0;
    while (ticks < 8 && T.currentIndex === 0) {
      skew.ms += 60000;
      T.checkHealth();
      await sleep(20);
      ticks++;
    }
    out.ticks = ticks;
    out.index = T.currentIndex;
  } else if (scenario === 'stall-timeupdate') {
    // Timers are frozen, but the silent loop still fires timeupdate: that alone must get the stuck line skipped
    T.start(0);
    await sleep(100);
    let calls = 0;
    while (calls < 8 && T.currentIndex === 0) {
      skew.ms += 60000;
      try { T._onTimeUpdateHandler(); } catch (e) { out.handlerError = String(e && e.message); }
      await sleep(20);
      calls++;
    }
    out.calls = calls;
    out.index = T.currentIndex;
  } else if (scenario === 'stall-loading-pause') {
    // The system pauses the silent hold while a download is under way (hidden page)
    sandbox.document.hidden = true;
    T.isPlaying = true; T.isPaused = false; T.isLoading = true;
    T.audioElement.loop = true;
    T.audioElement.paused = true;
    T._ignorePauseUntil = 0;
    const playsBefore = T.audioElement.plays || 0;
    T._onPauseHandler();
    await sleep(500);
    out.playCalls = (T.audioElement.plays || 0) - playsBefore;
    out.recovery = events.filter((e) => /paused by the system while backgrounded/.test(e)).length;
  } else if (/^stall-giveup/.test(scenario)) {
    // Forty failed tries to get the audio back: it must pause with a message, not sit there silently.
    // stall-giveup: page hidden (phone notification wanted). -visible: one banner only. -aborted: the last play() was
    // aborted because a new paragraph took the element, so nothing may be paused.
    T.start(0);
    await sleep(100);
    sandbox.document.hidden = scenario !== 'stall-giveup-visible';
    T._interruptSince = Date.now();
    T._interruptTries = 39;
    lock.refusePlay = true;
    T.audioElement.pause();
    T.tryRecoverFromInterruption(T.playbackSessionId);
    if (scenario === 'stall-giveup-aborted') T.playbackSessionId++;     // before the rejected play() is looked at
    await sleep(100);
    out.isPaused = T.isPaused;
    out.events = events.filter((e) => /PAUSED: Audio was interrupted/.test(e));
    out.toasts = toasts;
    out.notified = tankNotes;
  } else if (scenario === 'device-ios') {
    // 1. Voices arrive late, through voiceschanged
    T.init(noop);
    out.voicesAtStart = T._deviceVoices.length;
    voices = [
      { name: 'Thomas', lang: 'fr-FR', localService: true },
      { name: 'Samantha', lang: 'en-US', localService: true },
      { name: 'Fred', lang: 'en-US', localService: true },
    ];
    if (synthListeners.voiceschanged) synthListeners.voiceschanged();
    out.voicesAfterEvent = T._deviceVoices.length;
    // 2. He taps play: the tap must unlock speech even though cloud audio is what plays
    inTap = true;
    T.start(0);
    inTap = false;
    out.primed = T._speechPrimed;
    out.primerSpoken = spoken.some((s) => s.volume === 0);
    T.stop();
    // 3. Later, with no tap, the cloud voice fails and the phone's voice takes over
    T.blobCache.clear();   // nothing saved for the line, or it would simply play from the saved audio
    sandbox.navigator.onLine = false;
    T.isPlaying = true; T.isPaused = false;
    synth.paused = true;          // iOS left it paused after an interruption
    T.speakParagraph(0);
    // wait for the second line itself: on a full PC a fixed 0.4 s was too short
    for (let i = 0; i < 200 && spoken.filter((s) => s.volume !== 0).length < 2; i++) await sleep(25);
    await sleep(100);   // a third line would be a fault: leave it time to show
    out.spoken = spoken.filter((s) => s.volume !== 0).map((s) => ({ text: s.text, voice: s.voice, lang: s.lang }));
    out.droppedSpeaks = synthLog.filter((l) => /:dropped|:paused/.test(l) && !/" "/.test(l));
    out.resumed = synthLog.includes('resume');
    // 4. A phone that was never tapped refuses: it must pause and ask, not race through the chapter
    T.blobCache.clear();
    T.stop();
    allowed = false;
    T._speechPrimed = false;
    T.isPlaying = true; T.isPaused = false;
    T.speakParagraph(0);
    await sleep(300);
    out.notAllowedPaused = T.isPaused;
    out.notAllowedIndex = T.currentIndex;
  }
  T.stopWatchdog();
  console.log(JSON.stringify(out));
  process.exit(0);
})().catch((e) => { console.error(e && e.stack); process.exit(1); });
