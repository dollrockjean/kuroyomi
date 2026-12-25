"""Measuring copy of the app: the real server.py of any checkout, on 127.0.0.1 only, with a made-up library,
a made-up voice (nothing leaves the computer) and a phone-like network added in front.

  python bench_server.py --root <checkout> --db <file> --port 8791 --log <file> [--seed]
"""
import argparse, base64, gzip, hashlib, io, json, os, random, sys, time

ap = argparse.ArgumentParser()
ap.add_argument("--root", required=True)
ap.add_argument("--db", required=True)
ap.add_argument("--port", type=int, default=8791)
ap.add_argument("--log", default="")
ap.add_argument("--seed", action="store_true")
ap.add_argument("--rtt", type=float, default=0.10)       # seconds added to each request
ap.add_argument("--mbps", type=float, default=10.0)      # download speed
ap.add_argument("--cpu-scale", type=float, default=5.0)  # the free host is far slower than this PC
ap.add_argument("--tts-delay", type=float, default=0.7)  # how long the made-up voice takes per line
a = ap.parse_args()
for _k in ("root", "db", "seed_db", "log"):
    if getattr(a, _k, None): setattr(a, _k, os.path.abspath(getattr(a, _k)))
os.environ["READER_DB_PATH"] = os.path.abspath(a.db)
sys.path.insert(0, os.path.abspath(a.root))
os.chdir(a.root)
import database, server  # noqa: E402

SYNC_KEY, TOKEN = "BENCH-0000-TEST", "bench_device"

def seed():
    rng = random.Random(7)
    words = ("the lantern river stone keeper walked slowly under a pale moon and every shadow on the wall seemed to "
             "listen while old bells rang across the valley nobody answered her question about the sealed gate").split()
    def sentence():
        s = " ".join(rng.choice(words) for _ in range(rng.randint(8, 18)))
        return s[0].upper() + s[1:] + "."
    def chapter():
        out, n = [], 0
        for i in range(34):
            t = " ".join(sentence() for _ in range(rng.randint(2, 4)))
            n += len(t.split())
            out.append(f'<p class="reader-paragraph" data-pid="{len(out)}">{t}</p>')
        return "".join(out), n
    database.init_db()
    uid = database.get_or_create_user(SYNC_KEY, "Bench")
    database.register_device(uid, TOKEN, "Bench phone", "bench", True)
    conn = database.get_db(); cur = conn.cursor()
    cur.execute("UPDATE users SET demo_seeded=1")
    now = time.time() - 86400
    books = [("Long Book", 3000, 12)] + [(f"Novel Number {i}", 250, 3) for i in range(1, 8)]
    for b, (title, count, vols) in enumerate(books):
        nid = f"nov_bench{b}"
        cover = "data:image/jpeg;base64," + base64.b64encode(jpeg(rng)).decode()
        cur.execute("INSERT INTO novels (id,title,author,description,cover_data,user_id,created_at,updated_at) VALUES (?,?,?,?,?,?,?,?)",
                    (nid, title, "A. Writer", "", cover, uid, now - b, now - b))
        per = count // vols
        for v in range(vols):
            cur.execute("INSERT INTO volumes (id,novel_id,volume_number,title,file_name,total_chapters,created_at) VALUES (?,?,?,?,?,?,?)",
                        (f"{nid}_v{v}", nid, v + 1, f"Volume {v+1}", "x.epub", per, now))
        for c in range(count):
            html, n = chapter()
            v = min(c // per, vols - 1)
            cur.execute("INSERT INTO chapters (id,novel_id,volume_id,chapter_index,global_index,title,content_html,word_count) VALUES (?,?,?,?,?,?,?,?)",
                        (f"{nid}_c{c}", nid, f"{nid}_v{v}", c - v * per + 1, c + 1, f"Chapter {c+1}: The {rng.choice(words).title()} Gate", html, n))
        spot = count // 2
        cur.execute("INSERT INTO reading_progress (id,user_id,novel_id,volume_id,chapter_id,paragraph_index,scroll_percent,updated_at) VALUES (?,?,?,?,?,?,?,?)",
                    (f"p{b}", uid, nid, f"{nid}_v{min(spot // per, vols - 1)}", f"{nid}_c{spot}", 0, 0, now - b * 100))
    conn.commit(); conn.execute("PRAGMA wal_checkpoint(TRUNCATE)"); conn.close()

def jpeg(rng):
    """A real 600x900 picture of about 90 KB when Pillow is here, so decoding it costs what a cover costs."""
    from PIL import Image
    small = Image.new("RGB", (60, 90))
    small.putdata([(rng.randint(20, 235), rng.randint(20, 235), rng.randint(20, 235)) for _ in range(5400)])
    buf = io.BytesIO(); small.resize((600, 900), Image.BICUBIC).save(buf, "JPEG", quality=88)
    return buf.getvalue()

if a.seed:
    seed(); print("seeded", os.path.getsize(a.db)); sys.exit(0)

# --- made-up voice: silent MPEG-2 layer 3 frames, the format the real one sends (24 kHz, 48 kbit/s, 24 ms a frame)
FRAME = bytes([0xFF, 0xF3, 0x64, 0xC4]) + bytes(140)
def fake_voice(text, *args, **kw):
    time.sleep(a.tts_delay)
    return FRAME * int(max(1.6, len(text) / 80.0) / 0.024)
server.synthesize_speech = fake_voice
for k in list(server.RATE_LIMITS):   # the limits are per address; a measuring run is one very fast address
    server.RATE_LIMITS[k] = 10 ** 9

LOG = open(a.log, "a", buffering=1, encoding="utf-8") if a.log else None
_gz = {}
class Handler(server.NovelReaderHandler):
    def log_message(self, *args): pass
    def _through(self, method):
        real = self.wfile
        self.wfile = io.BytesIO()
        t0, c0 = time.perf_counter(), time.thread_time()
        try:
            method()
            self.wfile.flush(); raw = self.wfile.getvalue()
        finally:
            self.wfile = real
        cpu = time.thread_time() - c0; took = time.perf_counter() - t0
        head, sep, body = raw.partition(b"\r\n\r\n")
        low = head.lower()
        if len(body) > 600 and b"content-encoding" not in low and b"content-range" not in low and \
                any(t in low for t in (b"json", b"javascript", b"text/", b"svg")):
            key = hashlib.md5(body).digest()
            t1 = time.perf_counter()
            z = _gz.get(key) or gzip.compress(body, 5)
            if len(body) < 400000: _gz[key] = z
            gz_took = time.perf_counter() - t1
            lines = [l for l in head.split(b"\r\n") if not l.lower().startswith(b"content-length")]
            head = b"\r\n".join(lines + [b"Content-Encoding: gzip", b"Content-Length: " + str(len(z)).encode()])
            wire = z
        else:
            gz_took, wire = 0.0, body
        time.sleep(max(0.0, a.rtt + cpu * (a.cpu_scale - 1) + len(wire) * 8 / (a.mbps * 1e6) - gz_took))
        if LOG:
            LOG.write(json.dumps({"t": time.time(), "m": self.command, "p": self.path.split("?")[0], "s": int(head.split(b" ")[1]),
                                  "raw": len(body), "wire": len(wire) + len(head), "ms": round(took * 1000, 1), "cpu": round(cpu * 1000, 1)}) + "\n")
        real.write(head + sep + wire)
    def do_GET(self): self._through(super().do_GET)
    def do_POST(self): self._through(super().do_POST)

database.init_db()
httpd = server.ThreadedHTTPServer(("127.0.0.1", a.port), Handler)
print("ready", flush=True)
httpd.serve_forever()
