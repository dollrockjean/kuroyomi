// Runs the real public/js reader.js, app.js, sync.js and sw.js in Node's vm with small browser stubs and prints one
// JSON object for the scenario named on the command line. Used by test_fast_loading.py.
'use strict';
const fs = require('fs');
const path = require('path');
const vm = require('vm');

const PUBLIC = path.join(__dirname, '..', 'public');
const json = (body) => ({ ok: true, status: 200, json: async () => JSON.parse(JSON.stringify(body)) });
const settle = () => new Promise(r => setTimeout(r, 30));

function load(file, name, stubs) {
  const ctx = {
    console: { log() {}, warn() {}, error() {} }, setTimeout, clearTimeout, setInterval() {}, clearInterval() {}, AbortController,
    URL, navigator: { onLine: true }, location: { search: '', href: 'http://x/' },
    document: { getElementById: () => null, querySelector: () => null, querySelectorAll: () => [], addEventListener() {}, visibilityState: 'visible' },
    addEventListener() {}, scrollTo() {}, ...stubs
  };
  ctx.window = ctx;
  vm.createContext(ctx);
  vm.runInContext(fs.readFileSync(path.join(PUBLIC, file), 'utf8') + (name ? `\n;globalThis.__it = ${name};` : ''), ctx, { filename: file });
  return name ? ctx.__it : ctx;
}

function app(stubs, novels = []) {
  const drawn = { n: 0 };
  const it = load('js/app.js', 'App', {
    Storage: { getUserId: () => 'u', getDeviceToken: () => '', getLocalProgress: () => null },
    SyncService: { currentUserId: 'u', fetchState: async () => null, reconcileProgress: async () => ({ pushed: 0, pulled: 0 }) },
    Reader: {}, TTSEngine: {}, AutoScroll: {}, ReaderSettings: {},
    Quick: { get: async () => null, set: async () => true, remove: async () => true },
    IDB: { getLibraryMirror: async () => null, getMirrorIndex: async () => null },
    ...stubs
  });
  it.renderLibraryGrid = () => { drawn.n++; };
  for (const f of ['renderResumeHero', 'updateMirrorStatus', 'updateOfflineBadges', 'hideLoading', 'showLoading', 'showToast']) it[f] = () => {};
  it.updateDeviceMirror = async () => false;
  it.withFreshLocalProgress = (b) => b;
  it.novels = novels;
  it.drawn = drawn;
  return it;
}

const scenarios = {
  async 'page-turn'() {
    const turn = async (bookVersion) => {
      const seen = { fetches: 0, loading: 0 };
      let saved = null;
      const R = load('js/reader.js', 'Reader', {
        App: { showLoading() { seen.loading++; }, hideLoading() {}, showToast() {}, switchView() {} },
        Storage: { getUserId: () => 'u' }, SyncService: { currentUserId: 'u' }, TTSEngine: { refreshParagraphs() {} },
        IDB: {
          getCachedChapter: async () => ({ id: 'b', novel_id: 'n', content_html: 'saved b', book_version: 100 }),
          saveCachedChapter(c) { saved = c; }, getChapter: async () => null
        },
        fetch: async () => { seen.fetches++; return json({ id: 'b', novel_id: 'n', content_html: 'server b' }); }
      });
      for (const f of ['renderChapterHtml', 'renderTOC', 'updateProgressPill', 'prefetchUpcomingChapters', 'saveCurrentProgress']) R[f] = () => {};
      R.currentNovel = { id: 'n', updated_at: bookVersion };
      R.chapterList = ['a', 'b', 'c'].map((id, i) => ({ id, title: id, global_index: i + 1 }));
      const ch = await R.loadChapter('b');
      return { ch, seen, saved };
    };
    const now = await turn(100);
    const old = await turn(200);
    return {
      current: { text: now.ch.content_html, ...now.seen, prev: now.ch.prev_chapter.id, next: now.ch.next_chapter.id },
      outdated: { text: old.ch.content_html, ...old.seen, stamp: old.saved && old.saved.book_version }
    };
  },

  async 'quiet-refresh'() {
    const before = { novels: [{ id: 'n', updated_at: 1, chapter_count: 2 }], progress: [] };
    const loads = async (state, pulled = 0) => {
      let n = 0;
      const it = app({ SyncService: { currentUserId: 'u', fetchState: async () => state, reconcileProgress: async () => ({ pushed: 0, pulled }) } }, [{ id: 'n' }]);
      it._seenState = { uid: 'u', key: it.stateKey(before) };
      it.loadLibrary = async () => { n++; };
      await it.refreshLibrary();
      return n;
    };
    return {
      same: await loads(before),
      movedOnServer: await loads({ ...before, progress: [{ novel_id: 'n', chapter_id: 'c', updated_at: 5 }] }),
      placePulled: await loads(before, 1),
      serverSilent: await loads(null)
    };
  },

  async 'saved-library'() {
    const start = async (search, notes) => {
      const it = app({ location: { search }, Quick: { get: async (k) => notes[k] || null, set: async () => true } });
      await it.showSavedLibrary();
      return { titles: it.novels.map(n => n.title), cover: (it.novels[0] || {}).cover_data, drawn: it.drawn.n };
    };
    const notes = { 'library:u': { novels: [{ id: 'n', title: 'Book' }], last_read: null }, 'covers:u': { n: { tag: 't', data: 'PIC' } } };
    return { normal: await start('', notes), pairing: await start('?pair=x', notes), nothingSaved: await start('', {}) };
  },

  async 'early-picture'() {
    const after = async (shownFor, answer) => {
      const it = app({ fetch: async (url) => {
        if (answer === null) throw new Error('no network');
        return json(url.startsWith('/api/novels') ? { novels: answer } : { last_read: null });
      } }, [{ id: 'mine' }]);
      it._savedShownFor = shownFor;
      await it.loadLibrary();
      return it.novels.map(n => n.id);
    };
    return {
      serverEmpty: await after('u', []),
      otherAccount: await after('someone', [{ id: 'theirs' }]),
      serverSilent: await after('u', null)
    };
  },

  async 'restore-missing'() {
    const visit = async (held) => {
      const seen = { restores: 0, wholeCopyReads: 0 };
      const copy = { novels: held.map(id => ({ id })), chapters: [] };
      const it = app({
        IDB: { getMirrorIndex: async () => copy, getLibraryMirror: async () => { seen.wholeCopyReads++; return copy; } },
        fetch: async (url) => {
          if (url === '/api/restore') { seen.restores++; return json({ success: true, novels_restored: 1 }); }
          return json(url.startsWith('/api/novels') ? { novels: [{ id: 'one' }] } : { last_read: null });
        }
      });
      await it.loadLibrary();
      await settle();
      return seen;
    };
    return { missing: await visit(['one', 'two']), nothingMissing: await visit(['one']) };
  },

  async 'card-place'() {
    const n = { id: 'n', last_chapter_title: 'Chapter 191', progress_overall_percent: 76.2, last_read_at: 5000 };
    const card = (local, book = n) => app({
      Storage: { getUserId: () => 'u', getDeviceToken: () => '', getLocalProgress: () => local }
    }).cardPlace(book);
    return {
      readElsewhere: card({ chapterId: 'c', scrollPercent: 59, savedAt: 5000000 }),
      leftoverZero: card({ chapterId: 'c', scrollPercent: 0, overallPercent: 0, chapterTitle: 'Chapter 1', savedAt: 5000000 }),
      readOnHere: card({ chapterId: 'd', scrollPercent: 10, overallPercent: 80, chapterTitle: 'Chapter 200', savedAt: 9000000 }),
      noLocal: card(null),
      neverRead: card(null, { id: 'x' })
    };
  },

  async 'server-silent'() {
    const chapters = [1, 2, 3, 4].map(i => ({ id: 'c' + i, novel_id: 'n', volume_id: 'v', title: 'Chapter ' + i, global_index: i }));
    const copy = {
      novels: [{ id: 'n', title: 'Book' }, { id: 'm', title: 'Other' }], volumes: [{ id: 'v', novel_id: 'n', volume_number: 2 }], chapters,
      progress: [{ novel_id: 'n', chapter_id: 'c2', scroll_percent: 60, updated_at: 5 }]
    };
    const known = [{ id: 'n', total_chapters: 4, volume_count: 1, last_chapter_title: 'Chapter 2', progress_overall_percent: 40, last_read_at: 5, progress_chapter_id: 'c2' },
      { id: 'm', total_chapters: 250, volume_count: 3 }];
    const visit = async (answer, savedList, local) => {
      const seen = { restores: 0 };
      const it = app({
        Storage: { getUserId: () => 'u', getDeviceToken: () => '', getLocalProgress: (id) => id === 'n' ? local : null },
        Quick: { get: async () => savedList ? { novels: savedList } : null, set: async () => true },
        IDB: { getMirrorIndex: async () => null, getLibraryMirror: async () => copy },
        fetch: async (url) => {
          if (url === '/api/restore') { seen.restores++; return json({ success: false }); }
          return answer ? json(url.startsWith('/api/novels') ? answer : { last_read: null }) : { ok: false, status: 503, json: async () => ({}) };
        }
      });
      it.renderResumeHero = (r) => { seen.resume = r && [r.novel_title, r.volume_number, r.chapter_title, Math.round(r.progress_overall_percent)].join(' / '); };
      await it.loadLibrary();
      await settle();
      return { ...seen, counts: it.novels.map(n => n.total_chapters), card: it.cardPlace(it.novels[0]) };
    };
    return {
      asleep: await visit(null, known, { chapterId: 'c4', chapterTitle: 'Chapter 4', overallPercent: 80, scrollPercent: 20, savedAt: 9000 }),
      noSavedList: await visit(null, null, null),
      lostBooks: await visit({ novels: [] }, known, null)
    };
  },

  async 'worker-assets'() {
    const asked = [];
    const res = { status: 200, ok: true, clone() { return res; }, text: async () => 'x', arrayBuffer: async () => new ArrayBuffer(1) };
    const cache = { match: async () => res, put: async () => {}, addAll: async () => {}, keys: async () => [], delete: async () => true };
    const ctx = load('sw.js', null, {
      self: { addEventListener() {}, location: { origin: 'http://x' }, clients: { matchAll: async () => [] } },
      caches: { open: async () => cache, match: async () => res, keys: async () => [] },
      fetch: async (req, opts) => { asked.push([req.url, opts && opts.cache]); return res; }
    });
    for (let i = 0; i < 3; i++) {
      await ctx.revalidateAsset({ url: 'http://x/js/app.js' }, res);
      await ctx.revalidateAsset({ url: 'http://x/icons/icon-192.png' }, res);
    }
    return {
      script: asked.filter(a => a[0].endsWith('.js')).length, icon: asked.filter(a => a[0].endsWith('.png')).length,
      mode: [...new Set(asked.map(a => a[1]))].join()
    };
  }
};

scenarios[process.argv[2]]().then(
  (out) => { console.log(JSON.stringify(out)); process.exit(0); },
  (err) => { console.error(err && err.stack); process.exit(1); }
);
