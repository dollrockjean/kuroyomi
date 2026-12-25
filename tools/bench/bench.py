"""Measures one checkout of the reader in a hidden browser with a phone's speed and network. No window opens.

  python bench.py --root <checkout> --seed-db <file from bench_server --seed> --out <results.json> --runs 5 [--only start,open]
"""
import argparse, json, os, shutil, subprocess, sys, tempfile, time
from playwright.sync_api import sync_playwright

ap = argparse.ArgumentParser()
ap.add_argument("--root", required=True); ap.add_argument("--seed-db", required=True); ap.add_argument("--out", required=True)
ap.add_argument("--runs", type=int, default=5); ap.add_argument("--port", type=int, default=8791)
ap.add_argument("--cpu", type=float, default=4.0); ap.add_argument("--idle", type=float, default=65)
ap.add_argument("--only", default=""); ap.add_argument("--shots", default="")
a = ap.parse_args()
for _k in ("root", "db", "seed_db", "log"):
    if getattr(a, _k, None): setattr(a, _k, os.path.abspath(getattr(a, _k)))
HERE = os.path.dirname(os.path.abspath(__file__)); BASE = f"http://127.0.0.1:{a.port}"
ONLY = set(filter(None, a.only.split(",")))
want = lambda n: not ONLY or n in ONLY

INIT = """(() => {
  if (!location.href.startsWith('http')) return;
  if (!localStorage.getItem('byob_bench')) {
    localStorage.setItem('byob_bench', '1');
    localStorage.setItem(KEYS.token, 'bench_device'); localStorage.setItem(KEYS.sync, 'BENCH-0000-TEST');
  }
  window.__m = {};
  const look = () => {
    const m = window.__m, now = performance.now();
    if (!m.shell && document.getElementById('novelGrid')) m.shell = now;
    if (!m.cards && document.querySelector('.novel-card,.novel-card-list')) m.cards = now;
    if (!m.hero) { const h = document.getElementById('resumeHero'); if (h && h.style.display === 'grid') m.hero = now; }
    if (!m.ready) { const o = document.getElementById('loadingOverlay');
      if (m.cards && (!o || getComputedStyle(o).display === 'none' || !o.classList.contains('active'))) m.ready = now; }
    if (!m.ready || !m.hero) requestAnimationFrame(look);
  };
  requestAnimationFrame(look);
  try { new PerformanceObserver(l => { for (const e of l.getEntries()) { window.__long = (window.__long||0) + e.duration; window.__longest = Math.max(window.__longest||0, e.duration); } }).observe({type:'longtask', buffered:true}); } catch (e) {}
  // gaps between spoken parts: from the end of one sound to the next one really moving
  window.__gaps = []; window.__firstSound = 0;
  const hook = () => { const el = window.TTSEngine ? TTSEngine.audioElement : (typeof TTSEngine !== 'undefined' ? TTSEngine.audioElement : null);
    if (!el) { setTimeout(hook, 50); return; }
    let endAt = 0;
    // the app may swap in the next sound a moment before the last one runs out, so any stop counts
    for (const ev of ['ended', 'pause', 'emptied']) el.addEventListener(ev, () => { if (!endAt && !el.loop && !(el.currentSrc||'').startsWith('data:')) endAt = performance.now(); });
    el.addEventListener('playing', () => { if (el.loop || (el.currentSrc||'').startsWith('data:')) return; const n = performance.now();
      if (!window.__firstSound) window.__firstSound = n; if (endAt) { window.__gaps.push(n - endAt); endAt = 0; } });
  };
  document.addEventListener('DOMContentLoaded', () => setTimeout(hook, 0));
})();"""

class Server:
    def __init__(s, tag):
        s.dir = tempfile.mkdtemp(prefix="byobbench"); s.db = os.path.join(s.dir, "r.db"); s.log = os.path.join(s.dir, "req.log")
        shutil.copy(a.seed_db, s.db); open(s.log, "w").close()
        import socket
        with socket.socket() as k:
            if k.connect_ex(("127.0.0.1", a.port)) == 0: raise SystemExit("something else already answers on this port")
        s.p = subprocess.Popen([sys.executable, "-X", "utf8", os.path.join(HERE, "bench_server.py"), "--root", a.root, "--db", s.db,
                                "--port", str(a.port), "--log", s.log], stdout=subprocess.PIPE, stderr=subprocess.DEVNULL, text=True)
        while True:
            line = s.p.stdout.readline()
            if not line: raise SystemExit("the bench server did not start")
            if "ready" in line: break
    def rows(s): return [json.loads(l) for l in open(s.log, encoding="utf-8") if l.strip()]
    def stop(s): s.p.terminate(); s.p.wait(); shutil.rmtree(s.dir, ignore_errors=True)

def one(pw, run):
    r, srv = {}, Server(run)
    prof = tempfile.mkdtemp(prefix="byobprof")
    ctx = pw.chromium.launch_persistent_context(prof, channel="msedge", headless=True, viewport={"width": 390, "height": 844},
        device_scale_factor=2, has_touch=True, is_mobile=True,
        args=["--mute-audio", "--autoplay-policy=no-user-gesture-required", "--enable-precise-memory-info",
              "--host-resolver-rules=MAP * ~NOTFOUND, EXCLUDE 127.0.0.1", "--disable-background-networking", "--disable-sync", "--no-first-run"])
    try:
        # Google's font list stands in the way of the first paint, so it gets a phone's cost here too
        ctx.route("https://fonts.googleapis.com/**", lambda rt: (rt.fulfill(status=200, content_type="text/css", body="/* */")))
        keys = json.dumps({"token": "byob_device_token", "sync": "byob_sync_key"})
        ctx.add_init_script(INIT.replace("KEYS", keys))
        def mark(): return len(srv.rows())
        def since(i):
            x = srv.rows()[i:]
            return {"kb": round(sum(q["wire"] for q in x) / 1024, 1), "raw_kb": round(sum(q["raw"] for q in x) / 1024, 1), "n": len(x),
                    "srv_cpu_ms": round(sum(q["cpu"] for q in x), 1), "top": sorted(((q["p"], round(q["wire"] / 1024, 1), q["cpu"]) for q in x), key=lambda z: -z[1])[:6]}
        def page_open():
            p = ctx.new_page(); c = ctx.new_cdp_session(p); c.send("Performance.enable")
            c.send("Emulation.setCPUThrottlingRate", {"rate": a.cpu}); p.set_default_timeout(90000)
            p.on("pageerror", lambda e: r.setdefault("errors", []).append(str(e)[:200])); return p, c
        def perf(c): return {m["name"]: m["value"] for m in c.send("Performance.getMetrics")["metrics"]}
        def cost(c, b): e = perf(c); return {k: round((e[k] - b[k]) * 1000) for k in ("TaskDuration", "ScriptDuration", "LayoutDuration", "RecalcStyleDuration")}
        def heap(c): c.send("HeapProfiler.collectGarbage"); m = perf(c); return {"heap_mb": round(m["JSHeapUsedSize"] / 1e6, 1), "nodes": int(m["Nodes"]), "listeners": int(m["JSEventListeners"])}
        def quiet(p, secs=1.5, cap=60):
            """Until the server has had no request for a while."""
            t0 = time.time(); last, at = mark(), time.time()
            while time.time() - at < secs and time.time() - t0 < cap:
                p.wait_for_timeout(200); n = mark()
                if n != last: last, at = n, time.time()
        def launch(label, extra=0):
            i = mark(); p, c = page_open(); p.goto(BASE + "/", wait_until="commit")
            p.wait_for_function("window.__m && window.__m.ready && window.__m.hero")
            quiet(p)
            m = p.evaluate("({...window.__m, fcp:(performance.getEntriesByName('first-contentful-paint')[0]||{}).startTime, long:window.__long||0, longest:window.__longest||0})")
            r[label] = {k: round(v or 0) for k, v in m.items()}; r[label].update(net=since(i)); return p, c

        p, c = launch("first_start")
        # real life: the first visit lasts long enough for the offline copy to be kept
        t0 = time.time(); got = False
        while time.time() - t0 < 60 and not got:
            try: got = p.evaluate("(async () => typeof IDB !== 'undefined' && (await IDB.getMirroredCount(SyncService.currentUserId)) > 0)()")
            except Exception: pass
            p.wait_for_timeout(1000)
        r["first_start"]["offline_copy_kept"] = got; quiet(p); r["first_start"]["net_until_kept"] = since(0)
        r["first_start"]["page_loads"] = sum(q["p"] == "/" for q in srv.rows())
        p.close()
        for k in range(3):
            p, c = launch(f"start{k + 1}")
            if k < 2: p.close()
        r["start"] = r["start3"]
        r["start"]["heap"] = heap(c)
        if a.shots: p.screenshot(path=f"{a.shots}-library.png")

        if want("idle"):
            i = mark(); b = perf(c); p.wait_for_timeout(1000 * a.idle)
            r["idle"] = {"secs": a.idle, **cost(c, b), "net": since(i)}

        WAITCH = """async (want) => { const t0 = performance.now(); want.go && eval(want.go);
          for (;;) { await new Promise(q => requestAnimationFrame(q));
            const ch = Reader.currentChapter, el = document.getElementById('readerContent');
            const o = document.getElementById('loadingOverlay');
            if (ch && ch.id === want.id && el && el.querySelector('p') && document.getElementById('readerChapterTitle').textContent.includes(want.title)) {
              await new Promise(q => requestAnimationFrame(() => setTimeout(q, 0))); return performance.now() - t0; }
            if (performance.now() - t0 > 60000) return -1; } }"""
        if want("open") or want("turn") or want("scroll") or want("voice") or want("memory"):
            i = mark(); b = perf(c); p.evaluate("window.__long=0;window.__longest=0")
            ms = p.evaluate(WAITCH, {"go": "document.getElementById('resumeReadBtn').click()", "id": "nov_bench0_c1500", "title": "1501"})
            r["open_long_book"] = {"ms": round(ms), "net_at_text": since(i)}; quiet(p)
            r["open_long_book"].update(cost(c, b), longest=round(p.evaluate("window.__longest")), net=since(i))
            if a.shots: p.screenshot(path=f"{a.shots}-reader.png")
        if want("turn"):
            t = []; i = mark(); b = perf(c)
            for n in range(1501, 1511):
                t.append(round(p.evaluate(WAITCH, {"go": "document.getElementById('nextChapterBtn').click()", "id": f"nov_bench0_c{n}", "title": str(n + 1)}))); p.wait_for_timeout(1000 * 2.0)
            r["next_chapter"] = {"ms": t, **cost(c, b), "net": since(i)}
            t = []
            for n in (1509, 1508, 1507):
                t.append(round(p.evaluate(WAITCH, {"go": "document.getElementById('prevChapterBtn').click()", "id": f"nov_bench0_c{n}", "title": str(n + 1)}))); p.wait_for_timeout(1000 * 1.5)
            r["prev_chapter"] = {"ms": t}
        if want("scroll"):
            p.evaluate("window.scrollTo(0,0)"); p.wait_for_timeout(1000 * .8); b = perf(c)
            f = p.evaluate("""async () => { const d = []; let last = performance.now(), y = 0; const end = last + 5000;
              while (last < end) { y += 14; window.scrollTo(0, y); await new Promise(q => requestAnimationFrame(q)); const n = performance.now(); d.push(n - last); last = n; } return d; }""")
            f.sort(); r["scroll"] = {"frames": len(f), "median": round(f[len(f)//2], 1), "p95": round(f[int(len(f)*.95)], 1), "worst": round(f[-1], 1), "over_34ms": sum(x > 34 for x in f), **cost(c, b)}
            r["scroll"]["task_ms_per_frame"] = round(r["scroll"]["TaskDuration"] / len(f), 2)
        if want("return"):
            p.wait_for_timeout(1000 * 9); i = mark(); b = perf(c)
            p.evaluate("document.dispatchEvent(new Event('visibilitychange')); window.dispatchEvent(new Event('focus'))"); p.wait_for_timeout(1000 * 4)
            r["return_to_app"] = {**cost(c, b), "net": since(i)}
        if want("voice"):
            p.evaluate("window.scrollTo(0,0)"); p.wait_for_timeout(1000 * .6); i = mark(); b = perf(c)
            t = p.evaluate("""async () => { window.__firstSound = 0; window.__gaps = []; const t0 = performance.now(); TTSEngine.start(0);
              while (!window.__firstSound && performance.now() - t0 < 40000) await new Promise(q => setTimeout(q, 5)); return window.__firstSound ? window.__firstSound - t0 : -1; }""")
            p.wait_for_timeout(1000 * 45)
            g = p.evaluate("window.__gaps.map(x => Math.round(x))"); at = p.evaluate("TTSEngine.currentIndex")
            r["voice"] = {"first_sound_ms": round(t), "gaps": g, "reached": at, "secs": 45, **cost(c, b), "net": since(i)}
            if a.shots: p.screenshot(path=f"{a.shots}-voice.png")
            # last line of the chapter to the first line of the next one
            t = p.evaluate("""async () => { const id = Reader.currentChapter.id; window.__gaps = []; TTSEngine.speakParagraph(TTSEngine.paragraphs.length - 1); const t0 = performance.now();
              while (Reader.currentChapter.id === id && performance.now() - t0 < 40000) await new Promise(q => setTimeout(q, 20)); await new Promise(q => setTimeout(q, 2500)); return window.__gaps; }""")
            r["voice"]["chapter_gap"] = [round(x) for x in t]
            p.evaluate("TTSEngine.stop()"); p.wait_for_timeout(1000 * 1)
        if want("memory"):
            r["memory_before"] = heap(c)
            for n in range(40):
                p.evaluate("Reader.loadNextChapter()"); p.wait_for_timeout(1000 * 0.45)
                if n % 10 == 9:
                    p.evaluate("document.getElementById('backToLibraryBtn').click()"); p.wait_for_timeout(1000 * 1.2)
                    p.evaluate("document.getElementById('resumeReadBtn').click()"); p.wait_for_timeout(1000 * 2.5)
            quiet(p); r["memory_after"] = heap(c)
            r["memory_after"]["idb_opens"] = p.evaluate("window.__idbOpens || 0")
        r["db_ms"] = {}
        for q in srv.rows(): 
            if q["p"].startswith("/api/") and "tts" not in q["p"]:
                k = q["p"].split("/")[1:3]; k = "/".join(k) + ("/<id>" if q["p"].count("/") > 2 and k[1] in ("novels", "chapters") else ""); r["db_ms"].setdefault(k, []).append(q["ms"])
        r["db_ms"] = {k: {"n": len(v), "median": sorted(v)[len(v)//2]} for k, v in r["db_ms"].items()}
    finally:
        ctx.close(); srv.stop(); shutil.rmtree(prof, ignore_errors=True)
    return r

with sync_playwright() as pw:
    res = json.load(open(a.out, encoding="utf-8")) if os.path.exists(a.out) else []
    for k in range(a.runs):
        t = time.time(); x = one(pw, k); res.append(x); json.dump(res, open(a.out, "w", encoding="utf-8"), indent=1)
        print(f"run {k+1} took {time.time()-t:.0f}s", flush=True)
