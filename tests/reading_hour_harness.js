// Runs the real reader.js and app.js pieces found broken while reading for an hour (2026-12-25), with browser stubs.
// Usage: node reading_hour_harness.js turn|text|glide|tap|titles|autoscroll
'use strict';
const fs = require('fs'), path = require('path'), vm = require('vm');
const JS = path.join(__dirname, '..', 'public', 'js');
const tick = ms => new Promise(r => setTimeout(r, ms));
const on = {}, add = (t, f) => { (on[t] = on[t] || []).push(f); };
const fire = (t, e) => (on[t] || []).forEach(f => f(e || {}));
const ids = {};
const win = { innerWidth: 390, innerHeight: 844, scrollY: 0, scrollTo(x, y) { ctx.scrollY = win.scrollY = typeof x === 'object' ? x.top : y; fire('scroll'); }, addEventListener: add, removeEventListener: (t, f) => { on[t] = (on[t] || []).filter(g => g !== f); } };
const decode = s => s.replace(/&lt;/g, '<').replace(/&quot;/g, '"').replace(/&#0?39;/g, "'").replace(/&amp;/g, '&');
const ctx = Object.assign(win, {
  console: { log() {}, warn() {}, error() {} }, setTimeout, clearTimeout, setInterval() {}, clearInterval() {}, Date, Math, Map, Set,
  requestAnimationFrame: f => setTimeout(f, 16), navigator: { onLine: true }, localStorage: { getItem: () => null, setItem() {} },
  getSelection: () => ({ toString: () => '' }), matchMedia: () => ({ matches: true, addEventListener() {} }),
  document: { getElementById: id => ids[id] || null, querySelector: () => null, querySelectorAll: () => [], addEventListener() {}, documentElement: { style: { setProperty() {} } }, body: {},
    createElement: () => ({ set innerHTML(v) { this.value = decode(String(v)); } }) }
});
ctx.window = ctx; ctx.globalThis = ctx; vm.createContext(ctx);
const load = (f, name) => vm.runInContext(fs.readFileSync(path.join(JS, f), 'utf8') + `\n;globalThis.${name} = typeof ${name} !== 'undefined' ? ${name} : globalThis.${name};`, ctx, { filename: f });

(async () => {
  const out = {};
  if (process.argv[2] === 'turn') {
    load('reader.js', 'Reader');
    const R = ctx.Reader;
    // 100 paragraphs whose height halves when the page is twice as wide
    const tall = () => Math.round(300 * 390 / win.innerWidth);
    const paras = [...Array(100).keys()].map(i => ({ i, isConnected: true, getBoundingClientRect: () => ({ top: i * tall() - win.scrollY, height: tall(), bottom: (i + 1) * tall() - win.scrollY, width: win.innerWidth }) }));
    ids.readerView = { style: { display: 'block' } };
    R.currentChapter = { id: 'c' }; R.getTopInset = () => 0;
    R.getTopVisibleParagraph = () => { const el = paras.find(p => p.getBoundingClientRect().bottom > 4); return { el, index: el.i, pid: el.i }; };
    R.keepPlaceWhenTurned();
    const top = () => R.getTopVisibleParagraph().pid;
    win.scrollTo(0, 20 * 300 + 90); await tick(200); out.before = top();
    win.innerWidth = 844; fire('resize'); out.wrapped = top(); await tick(700); out.sideways = top();
    win.innerWidth = 390; fire('resize'); await tick(700); out.back = top(); out.y = win.scrollY;
    fire('resize'); await tick(50); win.scrollTo(0, 3000); win.innerHeight = 700; fire('resize'); await tick(400); out.barSlide = win.scrollY;
  } else if (process.argv[2] === 'autoscroll') {
    load('autoscroll.js', 'AutoScroll');
    const A = ctx.AutoScroll;
    let now = 0, frame = null;
    ctx.performance = { now: () => now }; ctx.requestAnimationFrame = f => { frame = f; return 1; }; ctx.cancelAnimationFrame = () => { frame = null; };
    ctx.document.documentElement.scrollHeight = 1e6;
    ctx.scrollBy = (x, y) => { ctx.scrollY += Math.round(y); };  // what Chromium does with a part of a pixel
    const run = (hz, speed) => { ctx.scrollY = 0; A.start(speed); for (let i = 0; i < hz * 10; i++) { now += 1000 / hz; frame(); } const y = ctx.scrollY; A.stop(); return y; };
    out.at60 = run(60, 35); out.at120 = run(120, 35); out.at240 = run(240, 35); out.fast = run(120, 100);
    ctx.scrollY = 0; A.start(35); now += 600000; frame(); out.afterLock = ctx.scrollY; A.stop();
  } else if (process.argv[2] === 'text') {
    load('reader.js', 'Reader');
    const R = ctx.Reader;
    let tall = 300, paras;
    const draw = () => { (paras || []).forEach(p => { p.isConnected = false; }); paras = [...Array(100).keys()].map(i => ({ i, isConnected: true, getBoundingClientRect: () => ({ top: i * tall - win.scrollY, height: tall, bottom: (i + 1) * tall - win.scrollY, width: 390 }) })); };
    draw(); ctx.document.querySelectorAll = () => paras;
    ids.readerView = { style: { display: 'block' } };
    R.currentChapter = { id: 'c' }; R.getTopInset = () => 0;
    R.getTopVisibleParagraph = () => { const el = paras.find(p => p.getBoundingClientRect().bottom > 4); return { el, index: el.i, pid: el.i }; };
    const place = () => { const { el } = R.getTopVisibleParagraph(), b = el.getBoundingClientRect(); return [el.i, Math.round((4 - b.top) / b.height * 100)]; };
    win.scrollTo(0, 20 * 300 + 90); out.before = place();
    out.gives = R.keepLineWhile(() => { tall = 420; return 7; }); out.bigger = place();
    R.keepLineWhile(() => { tall = 260; draw(); }); out.redrawn = place();
    win.scrollTo(0, 0); R.keepLineWhile(() => { tall = 420; }); out.top = win.scrollY;
    ids.readerView.style.display = 'none'; win.scrollTo(0, 5000); R.keepLineWhile(() => { tall = 200; }); out.library = win.scrollY;
  } else if (process.argv[2] === 'glide') {
    load('reader.js', 'Reader');
    const R = ctx.Reader;
    R.holdChapterTop(); win.scrollTo(0, 180); out.glide = win.scrollY;
    fire('touchstart'); win.scrollTo(0, 200); out.finger = win.scrollY;
    win.scrollTo(0, 0); R.holdChapterTop(); await tick(1000); win.scrollTo(0, 300); out.later = win.scrollY;
    win.scrollTo(0, 0); R.holdChapterTop(); out.wheel = 0;
    for (let k = 0; k < 6; k++) { fire('wheel'); win.scrollTo(0, win.scrollY + 100); out.wheel = Math.max(out.wheel, win.scrollY); await tick(30); }
    await tick(420); fire('wheel'); win.scrollTo(0, 100); out.wheelAgain = win.scrollY;
    // a busy computer: the steps of the same turn come in late and far apart, past the first 900 ms
    win.scrollTo(0, 0); R._lastWheelAt = Date.now(); R.holdChapterTop(); out.slowWheel = 0;
    for (let k = 0; k < 6; k++) { await tick(190); fire('wheel'); win.scrollTo(0, win.scrollY + 100); out.slowWheel = Math.max(out.slowWheel, win.scrollY); }
    for (let k = 0; k < 4; k++) { await tick(120); fire('wheel'); } win.scrollTo(0, 100); out.longWheel = win.scrollY;  // but never held for good
  } else if (process.argv[2] === 'tap') {
    load('reader.js', 'Reader');
    const body = {}, wrapper = { addEventListener: (t, f) => { body[t] = f; }, contains: () => false }; ids.readerBodyWrapper = wrapper;
    let opened = 0; ctx.App = { openMobileQuickSheet: () => { opened++; }, toggleMasterPanel() {} };
    ctx.Reader.bindCenterScreenTap();
    const text = { closest: () => null, tagName: 'P' };
    const click = t => { let gone = false; fire('click', { timeStamp: t, target: {}, stopPropagation() { gone = true; }, stopImmediatePropagation() { gone = true; }, preventDefault() {} }); return gone; };
    if (body.pointerdown) body.pointerdown({ clientX: 100, clientY: 400, timeStamp: 990, pointerType: 'touch', target: text, isPrimary: true, button: 0 });
    body.pointerup({ clientX: 100, clientY: 400, timeStamp: 1000, pointerType: 'touch', target: text, isPrimary: true, button: 0 });
    out.opened = opened; out.sameTap = click(1006); out.nextTap = click(1300);
  } else {
    const src = fs.readFileSync(path.join(JS, 'app.js'), 'utf8');
    vm.runInContext(src.slice(src.indexOf('function plainTitle'), src.indexOf('const FALLBACK_COVER')) + ';globalThis.App1 = {' + src.slice(src.indexOf('  formatResumeChapterTag('), src.indexOf('  renderResumeHero(')) + '};', ctx);
    out.tag = ctx.App1.formatResumeChapterTag({ chapter_title: 'Chapter 1: The Harbor &amp; the Bell', volume_number: 1 });
    out.plain = ctx.plainTitle('Tom &amp; Jerry'); out.none = ctx.plainTitle(null); out.same = ctx.plainTitle('A < B');
  }
  console.log(JSON.stringify(out)); process.exit(0);
})().catch(e => { console.error(e.stack); process.exit(1); });
