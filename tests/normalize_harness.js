// Loads the real public/js/tts.js in Node and prints normalizeForSpeech(line) for every line of
// the JSON array given on stdin, as a JSON array. tests/test_narration_text.py compares it with
// the Python rule (server.normalize_text_for_narration) over one table of lines.
'use strict';
const fs = require('fs');
const path = require('path');
const vm = require('vm');

const noop = () => {};
const win = {
  ReaderSettings: {}, addEventListener: noop, innerWidth: 440, innerHeight: 956,
  location: { href: 'https://byob.test/' }, scrollY: 0,
};
const sandbox = {
  window: win,
  document: {
    querySelectorAll: () => [], querySelector: () => null, getElementById: () => null,
    addEventListener: noop, createElement: () => ({ style: {}, appendChild: noop, setAttribute: noop }),
    body: { appendChild: noop }, hidden: false, documentElement: { scrollHeight: 1000 },
  },
  navigator: { onLine: true, userAgent: 'node', mediaSession: null },
  localStorage: { getItem: () => null, setItem: noop, removeItem: noop },
  Storage: { getUserId: () => 'usr_test', getLocalSettings: () => ({}), setLocalSettings: noop },
  fetch: () => Promise.resolve({ ok: true, status: 200, json: async () => ({}) }),
  AbortController, setTimeout, clearTimeout, setInterval, clearInterval,
  console: { log: noop, warn: noop, error: noop }, URL, Blob, Date, Math, JSON, Promise, Set, Map, Uint8Array,
  performance: { now: () => Date.now() },
  Audio: function () { return {}; },
  SpeechSynthesisUtterance: function () {},
};
sandbox.globalThis = sandbox;
vm.createContext(sandbox);
vm.runInContext(fs.readFileSync(path.join(__dirname, '..', 'public', 'js', 'tts.js'), 'utf8'), sandbox, { filename: 'tts.js' });
const T = win.TTSEngine;
T.stopWatchdog && T.stopWatchdog();

let raw = '';
process.stdin.on('data', (d) => { raw += d; });
process.stdin.on('end', () => {
  const lines = JSON.parse(raw);
  process.stdout.write(JSON.stringify(lines.map((l) => T.normalizeForSpeech(l))));
  process.exit(0);
});
