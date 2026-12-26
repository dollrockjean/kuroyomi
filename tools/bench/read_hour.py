"""Reads like a person for a set time: a phone and a PC at once, both hidden, on the same made-up account.
Real touches, wheel turns, keys and clicks; after every page it checks that the words are there and the place did not jump.

  python read_hour.py --root <checkout> --seed-db <file from bench_server --seed> --out <folder> --minutes 60 [--dwell 9]
"""
import argparse, asyncio, io, json, os, random, shutil, subprocess, sys, tempfile, time, zipfile
from playwright.async_api import async_playwright

ap = argparse.ArgumentParser()
ap.add_argument("--root", required=True); ap.add_argument("--seed-db", required=True); ap.add_argument("--out", required=True)
ap.add_argument("--minutes", type=float, default=60); ap.add_argument("--dwell", type=float, default=9)
ap.add_argument("--port", type=int, default=28793); ap.add_argument("--only", default="")
ap.add_argument("--browser", default="", help="a Chromium program to use instead of Edge (the Mac has no Edge)")
ap.add_argument("--server-python", default=sys.executable, help="Python that has the packages the app needs")
a = ap.parse_args()
a.root, a.seed_db, a.out = map(os.path.abspath, (a.root, a.seed_db, a.out))
HERE = os.path.dirname(os.path.abspath(__file__)); BASE = f"http://127.0.0.1:{a.port}"
os.makedirs(a.out, exist_ok=True); T0 = time.time()
LOG = open(os.path.join(a.out, "log.txt"), "w", buffering=1, encoding="utf-8")
def say(*x):
    s = f"{(time.time()-T0)/60:6.2f} " + " ".join(map(str, x)); LOG.write(s + "\n"); print(s, flush=True)

class Server:
    def __init__(s):
        s.dir = tempfile.mkdtemp(prefix="byobhour"); s.db = os.path.join(s.dir, "r.db"); s.log = os.path.join(s.dir, "req.log")
        shutil.copy(a.seed_db, s.db); open(s.log, "w").close(); s.start()
    def start(s):
        import socket
        with socket.socket() as k:
            if k.connect_ex(("127.0.0.1", a.port)) == 0: raise SystemExit("something else answers on this port")
        s.err = open(os.path.join(a.out, "server-errors.txt"), "a")
        s.p = subprocess.Popen([a.server_python, "-X", "utf8", os.path.join(HERE, "bench_server.py"), "--root", a.root, "--db", s.db, "--port", str(a.port),
                                "--log", s.log, "--cpu-scale", "2"], stdout=subprocess.PIPE, stderr=s.err, text=True)
        while "ready" not in (l := s.p.stdout.readline()):
            if not l: raise SystemExit("the test server did not start")
    def halt(s): s.p.terminate(); s.p.wait(); s.err.close()
    def rows(s): return [json.loads(l) for l in open(s.log, encoding="utf-8") if l.strip()]

LOOK = """() => { const c = document.getElementById('readerContent'), o = document.getElementById('loadingOverlay'), R = window.Reader || Reader;
  const vis = e => { if (!e) return false; const s = getComputedStyle(e), b = e.getBoundingClientRect(); return s.display !== 'none' && s.visibility !== 'hidden' && +s.opacity > 0.05 && b.width > 1 && b.height > 1; };
  const ps = [...c.querySelectorAll('.reader-paragraph')], top = R.getTopVisibleParagraph && R.getTopVisibleParagraph();
  const el = top && (top.el || top); const mid = document.elementFromPoint(innerWidth / 2, innerHeight * .6);
  return { reading: vis(document.getElementById('readerView')), ch: R.currentChapter && R.currentChapter.global_index, novel: R.currentNovel && R.currentNovel.id,
    n: ps.length, words: c.innerText.trim().split(/\\s+/).length, title: document.getElementById('readerChapterTitle').textContent.trim(),
    pid: el ? [...c.querySelectorAll('p,h1,h2,h3,li,blockquote')].indexOf(el) : null, off: el && el.getBoundingClientRect ? Math.round(el.getBoundingClientRect().top) : null, y: Math.round(scrollY), h: document.documentElement.scrollHeight, ih: innerHeight,
    wide: document.documentElement.scrollWidth - innerWidth, busy: !!o && o.classList.contains('active') && vis(o), over: mid ? (mid.closest('[id]') || {}).id : null,
    tts: window.TTSEngine ? { on: TTSEngine.isPlaying, paused: TTSEngine.isPaused, i: TTSEngine.currentIndex, n: TTSEngine.paragraphs.length } : null,
    toast: [...document.querySelectorAll('[class*=toast]')].filter(vis).map(e => e.innerText.trim()).join(' | ').slice(0, 160) }; }"""
INIT = """(() => { if (!location.href.startsWith('http') || localStorage.getItem('hour_test')) return; localStorage.setItem('hour_test', '1');
  localStorage.setItem('byob_device_token', 'bench_device'); localStorage.setItem('byob_sync_key', 'BENCH-0000-TEST'); })();"""

GAPS = """() => { clearInterval(window.__gapT); const g = window.__gaps = {list: [], heard: 0}; let t = -1, src = '', still = performance.now(), last = still, begun = false;
  window.__gapT = setInterval(() => { const n = performance.now(), E = window.TTSEngine, a = E && E.audioElement; if (!E.isPlaying || E.isPaused) { still = last = n; return; }
    const c = a ? a.currentTime : 0, moves = a && !a.paused && !a.ended && !a.loop && (c !== t || a.src !== src); t = c; src = a ? a.src : '';
    if (moves) { if (begun && last - still > 250) g.list.push([Math.round(last - still), E.currentIndex]); begun = true; still = n; g.heard += n - last; } last = n; }, 20);
  window.__gapEnd = () => { if (last - still > 250) g.list.push([Math.round(last - still), TTSEngine.currentIndex]); }; }"""

def epub():
    """A small real book with the things real files hold: quotes, italics, a scene break, a list, odd names."""
    ch = lambda n: ('<?xml version="1.0" encoding="utf-8"?><html xmlns="http://www.w3.org/1999/xhtml"><head><title>c</title></head><body>'
        f'<h2>Chapter {n}: The Harbor &amp; the Bell</h2>' + "".join(f'<p>“Wait,” said Mira. <i>Not now</i>, she thought; the café bell rang {k} times — twice more than usual. Dr. Oh’s 3rd letter lay unopened on the table beside the lamp.</p>' for k in range(1, 26))
        + '<p>* * *</p><ul><li>one lantern</li><li>two keys</li></ul><p>The end of it.</p></body></html>')
    b = io.BytesIO(); z = zipfile.ZipFile(b, "w"); z.writestr("mimetype", "application/epub+zip")
    z.writestr("META-INF/container.xml", '<?xml version="1.0"?><container version="1.0" xmlns="urn:oasis:names:tc:opendocument:xmlns:container"><rootfiles><rootfile full-path="c.opf" media-type="application/oebps-package+xml"/></rootfiles></container>')
    ids = range(1, 7)
    z.writestr("c.opf", '<?xml version="1.0"?><package xmlns="http://www.idpf.org/2007/opf" version="2.0" unique-identifier="i"><metadata xmlns:dc="http://purl.org/dc/elements/1.1/"><dc:title>Harbor Bell</dc:title><dc:creator>M. Tester</dc:creator><dc:identifier id="i">x1</dc:identifier><dc:language>en</dc:language></metadata><manifest>'
        + "".join(f'<item id="c{n}" href="c{n}.xhtml" media-type="application/xhtml+xml"/>' for n in ids) + '</manifest><spine>' + "".join(f'<itemref idref="c{n}"/>' for n in ids) + '</spine></package>')
    for n in ids: z.writestr(f"c{n}.xhtml", ch(n))
    z.close(); return b.getvalue()

class Person:
    def __init__(s, name, ctx, srv, phone):
        s.name, s.ctx, s.srv, s.phone, s.rng = name, ctx, srv, phone, random.Random(3 if phone else 5)
        s.bad, s.did, s.pages, s.shots, s.expect_net = [], {}, 0, 0, False; s.quiet_y = None
    def note(s, what): s.did[what] = s.did.get(what, 0) + 1; say(s.name, "-", what)
    async def shot(s, tag):
        s.shots += 1; f = f"{s.name}-{s.shots:02d}-{tag}.png"
        try: await s.p.screenshot(path=os.path.join(a.out, f))
        except Exception as e: say(s.name, "no picture:", str(e)[:80])
        return f
    async def wrong(s, what, detail=""):
        f = await s.shot("PROBLEM"); s.bad.append({"min": round((time.time()-T0)/60, 2), "what": what, "detail": str(detail)[:400], "shot": f}); say(s.name, "PROBLEM", what, str(detail)[:400], f)
    async def open(s):
        s.p = p = await s.ctx.new_page(); p.set_default_timeout(20000)
        s.cdp = await s.ctx.new_cdp_session(p)
        p.on("pageerror", lambda e: (s.bad.append({"min": round((time.time()-T0)/60, 2), "what": "page error", "detail": str(e)[:400]}), say(s.name, "PROBLEM page error", str(e)[:300])))
        def con(m):
            if m.type == "error" and "Failed to load resource" not in m.text and not (s.expect_net and any(k in m.text for k in ("ERR_", "Failed to load", "fetch"))):
                s.bad.append({"min": round((time.time()-T0)/60, 2), "what": "console error", "detail": m.text[:400]}); say(s.name, "PROBLEM console", m.text[:300])
        p.on("console", con)
        p.on("response", lambda x: x.status >= 400 and say(s.name, "answer", x.status, x.request.method, x.url[len(BASE):][:120]))
        async def dlg(d): say(s.name, "asks:", d.type, d.message[:160]); s.asked = d.message; await d.accept()
        p.on("dialog", lambda d: asyncio.ensure_future(dlg(d)))
        for go in range(4):  # a person whose library stays away for half a minute loads the page again
            await p.goto(BASE + "/", wait_until="commit")
            try: await p.wait_for_selector(".novel-card,.novel-card-list", timeout=30000); break
            except Exception:
                await s.wrong("the library did not come up within 30 s", f"try {go + 1}")
                if go == 3: raise
        await s.settled()
    async def memory(s, when):
        """What the page still holds after a clean-up: words and code in MB, elements, and things that listen for taps."""
        await s.cdp.send("HeapProfiler.collectGarbage"); await s.cdp.send("Performance.enable")
        m = {x["name"]: x["value"] for x in (await s.cdp.send("Performance.getMetrics"))["metrics"]}
        r = [round((time.time() - T0) / 60, 1), s.pages, round(m["JSHeapUsedSize"] / 1e6, 1), int(m["Nodes"]), int(m["JSEventListeners"])]
        s.mem = getattr(s, "mem", []) + [r]; say(s.name, "memory", when, "(minute, pages, MB, elements, listeners)", r)
    async def look(s): return await s.p.evaluate(LOOK)
    async def wait(s, secs): await s.p.wait_for_timeout(int(secs * 1000))
    async def settled(s, cap=30):
        t = time.time()
        while (await s.look())["busy"]:
            if time.time() - t > cap: await s.wrong(f"loading cover still up after {cap} s"); return
            await s.wait(.1)
    async def press(s, sel):
        """A real tap or click on what is on screen; hidden or covered buttons fail like they would for a person."""
        spot = await s.p.evaluate("""sel => { for (const e of document.querySelectorAll(sel)) { let b = e.getBoundingClientRect(); if (b.width < 2 || getComputedStyle(e).visibility === 'hidden') continue;
          const box = e.closest('#mobileQuickSheet, .modal-content, .master-tab-content, #masterSidePanel, #libraryView, .modal, #uploadModal, #tocList'); if (box && (b.top < 0 || b.bottom > innerHeight)) { e.scrollIntoView({block: 'center'}); b = e.getBoundingClientRect(); }
          const x = b.left + b.width / 2, y = b.top + b.height / 2; if (x < 0 || y < 0 || x > innerWidth || y > innerHeight) continue; const hit = document.elementFromPoint(x, y);
          if (hit && (hit === e || e.contains(hit))) return {x, y}; window.__why = hit ? (hit.id || hit.className || hit.tagName) : 'nothing'; } return null; }""", sel)
        if not spot: raise RuntimeError(f"{sel} is not on the screen or is covered by {await s.p.evaluate('window.__why || null')}")
        if s.phone: await s.p.touchscreen.tap(spot["x"], spot["y"])
        else: await s.p.mouse.click(spot["x"], spot["y"])
        await s.wait(.15)
    async def finger(s, y, dy, x=None):
        """A real finger: down, many small moves, up."""
        x = x or s.p.viewport_size["width"] // 2; n = max(6, int(abs(dy) / 22)); send = lambda t, v: s.cdp.send("Input.dispatchTouchEvent", {"type": t, "touchPoints": [] if t == "touchEnd" else [{"x": x, "y": v}]})
        await send("touchStart", y)
        for k in range(1, n + 1): await send("touchMove", y + dy * k / n); await s.wait(.012)
        await send("touchEnd", 0)
    async def scroll(s, dy):
        if s.phone:
            h = s.p.viewport_size["height"]; left = dy
            while abs(left) > 15:
                step = max(-h * .55, min(h * .55, left)); left -= step; await s.finger(h * (.8 if step > 0 else .25), -step)
        else:
            await s.p.mouse.move(700, 500)
            for _ in range(max(1, round(abs(dy) / 100))): await s.p.mouse.wheel(0, 100 if dy > 0 else -100); await s.wait(.03)
        await s.wait(.35); await s.still()
    async def still(s):
        """A flick keeps gliding after the finger lifts: wait until the page rests."""
        y = None
        for _ in range(20):
            n = (await s.look())["y"]
            if n == y: return
            y = n; await s.wait(.15)
    async def open_menu(s):
        """A tap on the text opens it, the way the app teaches."""
        for y in (.45, .6, .35) if s.phone else (.45, .45, .6):  # on the PC the first click may only bring the bar back
            h = s.p.viewport_size["height"] * y; x = s.p.viewport_size["width"] * .4
            await (s.p.touchscreen.tap(x, h) if s.phone else s.p.mouse.click(x, h)); await s.wait(.8)
            if await s.sheet(): return True
        await s.wrong("a tap on the text did not open the menu", await s.look()); return False
    async def sheet(s): return await s.p.evaluate("!!document.querySelector('#drawerBackdrop.open,#quickSheetBackdrop.open')")
    async def close_menu(s):
        for _ in range(3):
            if not await s.sheet(): return
            await s.p.keyboard.press("Escape"); await s.wait(.4)
            for sel in ("#closeMasterPanelBtn", "#quickSheetBackdrop"):
                try:
                    if await s.p.locator(sel).is_visible(): await s.p.locator(sel).click(timeout=1500, position={"x": 20, "y": 20})
                except Exception: pass
            await s.wait(.4)
    async def page(s, dwell=None):
        """One screen of reading: check it, stay on it, make sure nothing moved by itself, go on."""
        l = await s.look()
        if not l["reading"]: await s.wrong("the reader closed by itself", l); await s.read(s.book); return
        if l["n"] < 1 or l["words"] < 40: await s.wrong("no words on the page", l)
        if l["wide"] > 2: await s.wrong("the page is wider than the screen", l["wide"])
        if l["busy"]: await s.settled()
        await s.wait(dwell if dwell is not None else a.dwell * s.rng.uniform(.5, 1.5)); m = await s.look()
        if m["ch"] != l["ch"] or abs(m["y"] - l["y"]) > 40 and m["pid"] != l["pid"]: await s.wrong("the page moved by itself while reading", {k: (l[k], m[k]) for k in ("ch", "y", "pid", "h", "toast")})
        s.pages += 1; l = m
        if l["y"] + l["ih"] >= l["h"] - 60: await s.next_chapter(l); return
        await s.scroll(l["ih"] * .8); m = await s.look()
        if await s.sheet(): await s.wrong("a swipe opened the menu"); await s.close_menu()
        elif m["ch"] == l["ch"] and m["y"] <= l["y"] + 20: await s.wrong("scrolling did nothing", (l["y"], m["y"], m["over"]))
    async def at_end(s):
        return await s.p.evaluate("document.getElementById('readerChapterEndTipText').textContent") == "End of novel"
    async def next_chapter(s, l):
        """On from the last line the way the page itself says: keep scrolling down."""
        if await s.at_end():
            if await s.p.locator("#footerNextBtn").is_visible(): await s.wrong("the last chapter still shows a Next button")
            await s.shot("end-of-book"); return
        t = time.time()
        for k in range(60):
            m = await s.look()
            if m["ch"] != l["ch"] or m["busy"]: break
            if m["y"] + m["ih"] < m["h"] - 60: t = time.time()  # the clock starts at the end of the text
            elif time.time() - t > 15: await s.wrong("pulling past the end did not open the next chapter"); await s.p.evaluate("Reader.loadNextChapter()"); break
            if s.phone: await s.finger(700, -430); await s.wait(.6)
            else:
                for _ in range(6): await s.p.mouse.wheel(0, 100); await s.wait(.03)
                await s.wait(.5)
            if await s.sheet(): await s.wrong("pulling to the next chapter opened the menu instead"); await s.close_menu()
        while time.time() - t < 25:
            m = await s.look()
            if m["ch"] == l["ch"] + 1 and not m["busy"] and m["n"]: break
            await s.wait(.05)
        else: await s.wrong("next chapter did not open in 25 s", m); return
        took = time.time() - t; await s.wait(.8); m = await s.look()
        if m["ch"] != l["ch"] + 1: await s.wrong("next chapter skipped or fell back", (l["ch"], m["ch"]))
        if m["y"] > (120 if s.phone else 150): await s.wrong("next chapter did not start at its top", m["y"])
        s.turns = getattr(s, "turns", []) + [round(took, 2)]
        if took > 6 and not s.expect_net: await s.wrong(f"next chapter took {took:.1f} s")
    async def read(s, book):
        """Open a book from its card in the library."""
        s.book = book; l = await s.look()
        if l["reading"]: await s.library()
        t = time.time(); await s.press(f'.read-novel-btn[data-id="{book}"]')
        while time.time() - t < 25:
            l = await s.look()
            if l["reading"] and l["novel"] == book and l["n"] and not l["busy"]: break
            await s.wait(.05)
        else: await s.wrong("the book did not open in 25 s", l); return
        await s.wait(1.2); return await s.look()
    async def library(s):
        if not (await s.look())["reading"]: return
        if not await s.p.locator("#backToLibraryBtn").is_visible() or await s.p.evaluate("document.getElementById('readerTopBar').classList.contains('minimized')"): await s.scroll(-120)
        for sel in ("#backToLibraryBtn", "#footerLibraryBtn"):
            for _ in range(3):
                try: await s.press(sel); await s.p.wait_for_selector("#libraryView", state="visible", timeout=5000); await s.wait(.6); return
                except Exception as e: why = str(e)[:150]; await s.wait(.5)
        await s.wrong("could not get back to the library", why)
        await s.p.evaluate("document.getElementById('backToLibraryBtn').click()"); await s.wait(1)
    async def same(s, before, what, slack=1):
        m = await s.look()
        if m["novel"] != before["novel"] or m["ch"] != before["ch"] or m["pid"] is None or abs(m["pid"] - (before["pid"] or 0)) > slack: await s.wrong(f"place lost: {what}", {k: (before[k], m[k]) for k in ("novel", "ch", "pid", "off", "y")})
        return m
    # ---- things people do between pages
    async def leave_and_return(s):
        s.note("back to the library, then open again"); await s.scroll(-120); await s.wait(2.5); b = await s.look(); await s.library(); await s.wait(2)
        say(s.name, "resume card says", await s.p.evaluate("document.getElementById('resumeNovelTitle').textContent + ' / ' + document.getElementById('resumeChapterTag').textContent + ' / ' + document.getElementById('resumeProgressPercent').textContent")); t = time.time(); await s.reopen(b)
        while not ((l := await s.look())["reading"] and l["n"] and not l["busy"]) and time.time() - t < 20: await s.wait(.05)
        await s.wait(1.2); await s.same(b, "library and back")
    async def reopen(s, b):
        """The resume card shows the account's newest book, which can be the other device's: then use the book's own card."""
        n = await s.p.evaluate("document.getElementById('resumeNovelTitle').textContent.trim()"); mine = b["title"].startswith(n + " ")
        await s.press("#resumeReadBtn" if mine else f'.read-novel-btn[data-id="{b["novel"]}"]')
    async def reload(s):
        s.note("close the app and start it again"); await s.wait(2.5); b = await s.look(); await s.p.reload(wait_until="commit")
        await s.p.wait_for_selector(".novel-card,.novel-card-list", state="attached", timeout=60000); await s.settled(); await s.wait(1.5)
        if not (await s.look())["reading"]: await s.reopen(b); await s.wait(2.5)
        await s.same(b, "closing the app")
    async def looks(s):
        s.note("change text size, spacing, bionic"); b = await s.look()
        if not await s.open_menu(): return
        await s.shot("menu")
        if s.phone:
            for sel in s.rng.sample(["#quickSheetFontUp", "#quickSheetFontUp", "#quickSheetLineUp", "#quickSheetLetterUp", "#quickSheetMarginsBtn", "#quickSheetFontDown", "#quickSheetLineDown", "#quickSheetLetterDown"], 5):
                try: await s.press(sel)
                except Exception as e: await s.wrong(f"could not press {sel}", str(e)[:200]); break
                await s.wait(.3)
        else:
            await s.press('[data-tab="tabPrefs"]'); await s.wait(.5); await s.shot("display")
            for sel in ("#fontSizeSlider", "#lineHeightSlider", "#letterSpacingSlider"):
                await s.p.focus(sel); await s.p.keyboard.press(s.rng.choice(["ArrowRight", "ArrowLeft", "ArrowRight"])); await s.wait(.3)
        if s.rng.random() < .5:
            try: await s.press("#quickSheetBionicBtn" if s.phone else s.rng.choice(["#panelModeBionicBtn", "#panelModeStandardBtn"])); await s.wait(.5)
            except Exception as e: await s.wrong("could not press bionic", str(e)[:200])
        await s.close_menu(); await s.wait(.8); m = await s.same(b, "changing how the text looks", 1)
        if m["wide"] > 2: await s.wrong("the page is wider than the screen after a text change", m["wide"])
    async def chapters(s):
        s.note("find a chapter in the list"); b = await s.look()
        if not await s.open_menu(): return
        try: await s.press("#quickSheetChaptersBtn" if s.phone else '[data-tab="tabChapters"]')
        except Exception as e: await s.wrong("could not press Chapters", str(e)[:200]); await s.close_menu(); return
        await s.wait(.8); want = max(1, (b["ch"] or 1) + s.rng.choice([-7, 12, 5])); await s.p.fill("#tocSearchInput", f"Chapter {want}:"); await s.wait(.8); await s.shot("chapters")
        rows = s.p.locator(".toc-item:not([hidden])")
        if not await rows.count(): await s.wrong("chapter search found nothing", want); await s.close_menu(); return
        await (rows.first.tap() if s.phone else rows.first.click()); await s.wait(2.5); await s.settled(); m = await s.look()
        if m["ch"] != want: await s.wrong("the list opened another chapter", (want, m["ch"], m["title"]))
        await s.close_menu()
    async def start(s, bar, tab, panel, tile):
        """The button on the floating bar; on the PC it opens the side panel, where the real start button is."""
        try: await s.press(bar); await s.wait(.6)
        except Exception:
            if not await s.open_menu(): return False
        if await s.sheet():
            if await s.p.evaluate("!!document.querySelector('#quickSheetBackdrop.open')"): await s.press(tile); await s.wait(.4); await s.close_menu()  # the scroll tile leaves the menu up for its speed
            else: await s.press(f'[data-tab="{tab}"]'); await s.wait(.4); await s.press(panel)
        await s.wait(.3); return True
    async def listen(s):
        s.note("listen for a minute, pause, skip, stop"); await s.close_menu(); await s.scroll(-60); b = await s.look()
        if not await s.start("#readerTTSBtn", "tabTTS", "#ttsPlayToggleBtn", "#quickSheetTTSBtn"): return
        t = time.time()
        while time.time() - t < 20:
            l = await s.look()
            if l["tts"]["on"] and await s.p.evaluate("TTSEngine.audioElement && TTSEngine.audioElement.currentTime > 0 && !TTSEngine.audioElement.paused"): break
            await s.wait(.1)
        else: await s.wrong("no sound within 20 s of pressing play", l); return
        s.sound = getattr(s, "sound", []) + [round(time.time() - t, 1)]; i0 = l["tts"]["i"]
        await s.p.evaluate(GAPS); await s.wait(45 if a.minutes > 20 else max(15, min(45, a.dwell * 5)))
        g = await s.p.evaluate("(clearInterval(window.__gapT), window.__gapEnd(), window.__gaps)"); s.gaps = getattr(s, "gaps", []) + [g["list"]]; s.heard = getattr(s, "heard", 0) + g["heard"] / 1000
        say(s.name, "voice: silences over 0.25 s while reading aloud (ms, line)", g["list"], "in", round(g["heard"] / 1000), "s heard"); await s.shot("listening"); l = await s.look()
        if l["ch"] == b["ch"] and l["tts"]["i"] <= i0: await s.wrong("reading aloud is stuck on one line", (i0, l["tts"]))
        for sel, test, txt in ((("#ttsMobilePlayPauseBtn", "#ttsPlayPauseBtn", "#modalPlayPauseBtn"), lambda x, y: y["paused"] or not y["on"], "pause"), (("#ttsMobilePlayPauseBtn", "#ttsPlayPauseBtn", "#modalPlayPauseBtn"), lambda x, y: y["on"] and not y["paused"], "play again")):
            x = await s.look(); hit = False
            for q in sel:
                if await s.p.locator(q).is_visible():
                    try: await s.press(q); hit = True; break
                    except Exception: pass
            if not hit: await s.wrong(f"no {txt} button to press", x["over"]); break
            await s.wait(2.5); y = await s.look()
            if not test(x["tts"], y["tts"]): await s.wrong(f"{txt} did not work", y["tts"])
        await s.wait(5); l = await s.look(); hit = False
        for q in ("#ttsMobileStopBtn", "#ttsStopBtn", "#audiobookModalStopBtn"):
            if await s.p.locator(q).is_visible():
                try: await s.press(q); hit = True; break
                except Exception: pass
        if not hit: await s.wrong("no stop button to press", l["over"]); await s.p.evaluate("TTSEngine.stop()")
        await s.wait(1.5); m = await s.look()
        if m["tts"]["on"]: await s.wrong("still reading aloud after stop", m["tts"])
        spoke = l["tts"]["i"]
        if m["ch"] == l["ch"] and m["pid"] is not None and abs(m["pid"] - spoke) > 6: await s.wrong("after stop the page is far from the line it read", (spoke, m["pid"]))
    async def autoscroll(s):
        s.note("scroll by itself"); await s.scroll(-60); b = await s.look()
        if not await s.start("#readerAutoScrollBtn", "tabScroll", "#panelAutoScrollToggleBtn", "#quickSheetAutoScrollBtn"): return
        await s.wait(12); l = await s.look(); await s.shot("autoscroll")
        if l["ch"] == b["ch"] and l["y"] <= b["y"] + 40: await s.wrong("scroll by itself did not move", (b["y"], l["y"], l["over"]))
        elif l["ch"] == b["ch"]: say(s.name, "scrolled by itself", l["y"] - b["y"], "px in about 12 s")
        try: await s.press("#autoscrollCloseBtn")
        except Exception as e: await s.wrong("could not close scroll by itself", str(e)[:200]); await s.p.evaluate("document.getElementById('autoscrollCloseBtn').click()")
        await s.wait(.6); y = (await s.look())["y"]; await s.wait(2)
        if abs((await s.look())["y"] - y) > 5: await s.wrong("still scrolling after it was closed")
    async def no_signal(s):
        s.note("lose the signal, read on, get it back"); s.expect_net = True; b = await s.look(); await s.ctx.set_offline(True); await s.wait(1)
        for _ in range(3): await s.page(2)
        await s.next_chapter(await s.look()); await s.page(2); await s.shot("offline"); l = await s.look(); await s.wait(2.5)
        await s.ctx.set_offline(False); await s.wait(9); s.expect_net = False
        await s.same(l, "after the signal came back"); await s.saved("reading without a signal")
    async def saved(s, what):
        """What the server holds must be the chapter on screen."""
        l = await s.look(); t = time.time()
        while time.time() - t < 25:
            r = await s.p.evaluate("""async id => { const r = await fetch('/api/sync/state?user_id=' + encodeURIComponent(SyncService.currentUserId), {headers: {'X-Device-Token': localStorage.getItem('byob_device_token') || ''}}); if (!r.ok) return {status: r.status};
               const j = await r.json(); return (j.progress || []).find(x => x.novel_id === id) || {keys: Object.keys(j)}; }""", l["novel"])
            if r and l["ch"] and str(r.get("chapter_id", "")).endswith(f"_c{l['ch']-1}"): return
            if r and r.get("chapter_id") and not str(r["chapter_id"]).startswith("nov_bench"): return
            await s.wait(1)
        await s.wrong(f"the server does not have the place: {what}", (l["ch"], l["pid"], r))
    async def turn_phone(s):
        if not s.phone: return
        s.note("turn the phone sideways and back"); b = await s.look(); v = dict(s.p.viewport_size)
        await s.p.set_viewport_size({"width": v["height"], "height": v["width"]}); await s.wait(1.5); m = await s.same(b, "turning the phone", 2); await s.shot("sideways")
        if m["wide"] > 2: await s.wrong("too wide when sideways", m["wide"])
        await s.wait(3); b = await s.look(); await s.p.set_viewport_size(v); await s.wait(1.5); await s.same(b, "turning the phone back", 2)
    async def shelf(s):
        s.note("search, sort and change the library view"); await s.library(); await s.p.fill("#librarySearchInput", "number 3"); await s.wait(.7)
        n = await s.p.locator(".novel-card,.novel-card-list").count()
        if n != 1: await s.wrong("library search shows the wrong number of books", n)
        await s.press("#librarySearchClearBtn"); await s.wait(.4)
        for v in await s.p.evaluate("[...document.getElementById('librarySortSelect').options].map(o => o.value)"): await s.p.select_option("#librarySortSelect", v); await s.wait(.4)
        for q in ("#viewListBtn", "#viewTileBtn"):
            await s.press(q); await s.wait(.6); await s.shot("library"); l = await s.look()
            if l["wide"] > 2: await s.wrong("the library is wider than the screen", l["wide"])
            # "Chapter 183" of a book with 250 chapters must say 73 percent, give or take the place inside the chapter
            off = await s.p.evaluate("""[...document.querySelectorAll('.novel-card,.novel-card-list')].map(c => c.innerText.replace(/\\s+/g, ' ')).map(t => {
              const ch = /Last: Chapter (\\d+)/.exec(t), of = /(\\d+) Ch/i.exec(t.replace(/Chapter \\d+/g, '')), pc = /(\\d+)%/.exec(t); if (!ch || !of || !pc) return null;
              return +pc[1] < (ch[1] - 1) / of[1] * 100 - 1 || +pc[1] > ch[1] / of[1] * 100 + 1 ? t.slice(0, 120) : null }).filter(Boolean)""")
            if off: await s.wrong("a library card shows the wrong percent", off)
            bare = await s.p.evaluate("[...document.querySelectorAll('.novel-card,.novel-card-list')].map(c => c.innerText.replace(/\\s+/g, ' ')).filter(t => /(^| )0 Ch/i.test(t)).map(t => t.slice(0, 60))")
            if bare: await s.wrong("library cards say 0 chapters", bare)
        await s.read(s.book)
    async def add_book(s):
        s.note("add a book file and read it"); keep = s.book; await s.library(); await s.press("#uploadNovelBtn"); await s.wait(.6)
        await s.p.set_input_files("#epubFileInput", {"name": "Harbor Bell.epub", "mimeType": "application/epub+zip", "buffer": epub()}); await s.wait(.8); await s.shot("add-book")
        await s.press("#startUploadBtn"); t = time.time()  # the app opens the new book by itself
        while time.time() - t < 40 and not ((l := await s.look())["reading"] and l["n"] and l["title"].startswith("Harbor Bell")): await s.wait(.1)
        if not l["reading"]: await s.wrong("the added book did not open by itself", l["toast"]); return
        s.opened = round(time.time() - t, 1); say(s.name, "the added book opened after", s.opened, "s")
        await s.wait(1); await s.library(); await s.wait(1)
        if "&amp;" in await s.p.evaluate("document.getElementById('libraryView').textContent"): await s.wrong("a title shows &amp; in the library")
        await s.read(l["novel"]); await s.wait(1); l = await s.look()
        if not l["reading"] or l["words"] < 200: await s.wrong("the added book does not open", l); return
        await s.shot("added-book"); txt = await s.p.evaluate("document.getElementById('readerContent').innerText")
        for want in ("“Wait,” said Mira.", "café", "one lantern", "3rd"):
            if want not in txt: await s.wrong("text of the added book changed", want)
        try:
            s.book = l["novel"]
            for _ in range(4): await s.page(3)
            await s.leave_and_return()
            for _ in range(80):
                l = await s.look()
                if await s.at_end() and l["y"] + l["ih"] >= l["h"] - 60: break
                await s.page(.3)
            else: await s.wrong("the added book never came to its end", l)
            await s.page(1)
        finally: s.book = keep
        await s.read(keep)

async def main():
    srv = Server(); prof = [tempfile.mkdtemp(prefix="byobprof") for _ in "ab"]; res = {}
    try:
        async with async_playwright() as pw:
            args = ["--disable-audio-output" if a.browser else "--mute-audio", "--autoplay-policy=no-user-gesture-required", "--host-resolver-rules=MAP * ~NOTFOUND, EXCLUDE 127.0.0.1", "--disable-background-networking", "--disable-sync", "--no-first-run"]
            kw = dict(headless=True, args=args, **({"executable_path": a.browser} if a.browser else {"channel": "msedge"}))
            c1 = await pw.chromium.launch_persistent_context(prof[0], viewport={"width": 390, "height": 844}, device_scale_factor=2, has_touch=True, is_mobile=True, **kw)
            c2 = await pw.chromium.launch_persistent_context(prof[1], viewport={"width": 1440, "height": 900}, **kw)
            for c in (c1, c2):
                await c.route("https://fonts.googleapis.com/**", lambda rt: rt.fulfill(status=200, content_type="text/css", body="/* */")); await c.add_init_script(INIT)
            A, B = Person("phone", c1, srv, True), Person("pc", c2, srv, False); end = T0 + a.minutes * 60
            async def life(s, book):
                try: await s.open(); await s.shot("library"); await s.read(book); await s.shot("reader"); await s.memory("at the start")
                except Exception as e:  # a copy that does not even start must not idle for an hour beside the other one
                    await s.wrong("DID NOT START, the test ends here", repr(e)[:300]); stop(True); extra.cancel(); raise
                todo = ["looks", "listen", "leave_and_return", "chapters", "no_signal", "turn_phone", "autoscroll", "reload", "shelf", "add_book"]
                if a.only: todo = a.only.split(",")
                k = 0
                while time.time() < end - 60 and not s.stop:
                    for _ in range(s.rng.randint(4, 8) if a.minutes > 20 else 2):
                        await s.page()
                        if s.stop: return
                    job = todo[k % len(todo)]; k += 1
                    if k % 5 == 0: await s.memory("on the way")
                    if job == "add_book" and s.did.get("add a book file and read it"): continue
                    try: await getattr(s, job)()
                    except Exception as e:
                        await s.wrong(f"step {job} broke", repr(e)[:300]); s.expect_net = False; await s.ctx.set_offline(False)
                        await s.p.goto(BASE + "/"); await s.p.wait_for_selector(".novel-card,.novel-card-list", timeout=60000); await s.settled(); await s.wait(1); await s.read(s.book)
            async def together():
                """Once in the middle: the server is away for 40 s (a restart), and each device then picks up the other's book."""
                await asyncio.sleep(a.minutes * 60 * .45); say("server goes away for 40 s"); A.expect_net = B.expect_net = True
                srv.halt(); await asyncio.sleep(40); srv.start(); say("server is back"); await asyncio.sleep(35); A.expect_net = B.expect_net = False
            def stop(v): A.stop = B.stop = v
            stop(False); extra = asyncio.ensure_future(together())
            r = await asyncio.gather(life(A, "nov_bench1"), life(B, "nov_bench2"), return_exceptions=True)
            for s, x in zip((A, B), r):
                if isinstance(x, Exception): await s.wrong("the run broke", repr(x)[:300])
            if extra.cancelled() or not all(hasattr(s, "book") for s in (A, B)): raise SystemExit("the test did not start: see the PROBLEM lines")
            await extra
            for s in (A, B):
                await s.wait(3); await s.saved("end of the reading"); s.last = await s.look(); await s.memory("at the end")
            for s, o, theirs in ((A, B, B.book), (B, A, A.book)):
                say(s.name, "- picks up the other device's book"); await s.library(); await s.wait(35); l = await s.read(theirs)
                if not l or l["ch"] != o.last["ch"] or abs((l["pid"] or 0) - (o.last["pid"] or 0)) > 1: await s.wrong("the other device's place did not arrive", {"there": (o.last["ch"], o.last["pid"]), "here": l and (l["ch"], l["pid"])})
            for s in (A, B): res[s.name] = {"pages": s.pages, "did": s.did, "problems": s.bad, "turn_s": getattr(s, "turns", []), "first_sound_s": getattr(s, "sound", []), "memory": getattr(s, "mem", []), "voice_gaps_ms": getattr(s, "gaps", []), "voice_heard_s": round(getattr(s, "heard", 0))}
            rows = srv.rows(); res["server"] = {"requests": len(rows), "failed": [q for q in rows if q["s"] >= 400][:40]}
            await c1.close(); await c2.close()
    finally:
        json.dump(res, open(os.path.join(a.out, "result.json"), "w", encoding="utf-8"), indent=1); srv.halt()
        for d in prof + [srv.dir]: shutil.rmtree(d, ignore_errors=True)
    say("DONE", {k: (v.get("pages"), len(v.get("problems", []))) for k, v in res.items() if k != "server"}, "failed requests", len(res.get("server", {}).get("failed", [])))
asyncio.run(main())
