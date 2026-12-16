import http.server
import socketserver
import socket
import math
import os
import io
import json
import re
try:
    import cgi  # Python 3.12 and older; the live Render container is on 3.9
except ModuleNotFoundError:  # 3.13 dropped cgi, so a newer Python (the PC) uses our own parser
    cgi = None
import time
import uuid
BOOT_ID = uuid.uuid4().hex[:12]
APP_VERSION = "v56"
import urllib.parse
import mimetypes
import hashlib
import hmac
import tempfile
import asyncio
import sys
import threading
import html
import collections

# Ensure user site-packages is searched for neural TTS modules
for p in [os.path.expanduser("~/Library/Python/3.9/lib/python/site-packages"),
          os.path.expanduser("~/.local/lib/python3.9/site-packages")]:
    if os.path.exists(p) and p not in sys.path:
        sys.path.insert(0, p)

import ipaddress
import traceback
import database
import epub_parser
import pdf_parser
import sample_books
from html_sanitizer import sanitize_html

PORT = int(os.environ.get("PORT", 8000))
BASE_DIR = os.path.dirname(os.path.abspath(__file__))
PUBLIC_DIR = os.path.join(BASE_DIR, "public")

TTS_CACHE_DIR = os.path.join(tempfile.gettempdir(), "byob_tts_cache")
os.makedirs(TTS_CACHE_DIR, exist_ok=True)

BUILTIN_NEURAL_VOICES = [
    {"id": "en-US-BrianNeural", "name": "Brian", "description": "Rich Baritone (Default)", "gender": "Male"},
    {"id": "en-US-AvaNeural", "name": "Ava", "description": "Expressive & Natural", "gender": "Female"},
    {"id": "en-US-AndrewNeural", "name": "Andrew", "description": "Dynamic American", "gender": "Male"},
    {"id": "en-US-EmmaNeural", "name": "Emma", "description": "Warm & Articulate", "gender": "Female"},
    {"id": "en-US-ChristopherNeural", "name": "Christopher", "description": "Deep Resonant", "gender": "Male"},
    {"id": "en-GB-RyanNeural", "name": "Ryan", "description": "Classic British", "gender": "Male"},
    {"id": "en-GB-SoniaNeural", "name": "Sonia", "description": "Refined British", "gender": "Female"},
    {"id": "en-AU-WilliamMultilingualNeural", "name": "William", "description": "Smooth Australian", "gender": "Male"},
    {"id": "en-US-AvaMultilingualNeural", "name": "Ava HD", "description": "Most natural storyteller (new)", "gender": "Female"},
    {"id": "en-US-EmmaMultilingualNeural", "name": "Emma HD", "description": "Warm, lifelike narrator (new)", "gender": "Female"},
    {"id": "en-US-BrianMultilingualNeural", "name": "Brian HD", "description": "Lifelike deep narrator (new)", "gender": "Male"}
]

HTML_TAG_RE = re.compile(
    r"</?(?:a|abbr|b|big|blockquote|br|center|cite|code|del|div|em|figcaption|figure|font|h[1-6]|hr|i|img|ins|li|mark|ol|p|pre|q|rp|rt|ruby|s|section|small|span|strong|sub|sup|table|tbody|td|th|thead|tr|tt|u|ul|wbr)"
    r"(?:\s+[A-Za-z_:][\w:.-]*\s*=\s*(?:\"[^\"]*\"|'[^']*'|[^\s<>\"']+))*\s*/?>"
)

from tools import speechclean as _speechclean  # noqa: E402


def normalize_text_for_narration(text: str) -> str:
    """Preprocesses web novel prose to ensure natural human cadence and eliminate robotic monotone."""
    if not text:
        return ""
    # 1. First unescape HTML entities (&lt;&lt;Example&gt;&gt; -> <<Example>>) so entities don't choke SSML/TTS
    clean = html.unescape(text)
    # 2. Strip genuine leaked HTML tags (e.g. <br>, </p>, <span class="x">) using a whitelist of real tag names.
    clean = HTML_TAG_RE.sub(" ", clean)
    # 3. Unwrap decorated names/titles: <<Herald>>, <Herald>, «Herald», ‹Herald›, 〈Herald〉
    clean = re.sub(r"<{1,3}\s*([^<>\n]{1,120}?)\s*>{1,3}", r" \1 ", clean)
    clean = re.sub(r"[«‹〈]\s*([^«»‹›〈〉\n]{1,120}?)\s*[»›〉]", r" \1 ", clean)
    # 4. Convert evolution / transition arrows like >> or -> or ==> into natural spoken pauses
    clean = re.sub(r">>+|—>|->|==>|=>|→|⇒", " — evolving to — ", clean)
    # 5. Convert double colons into single colon
    clean = re.sub(r"::+", ": ", clean)
    # 6. Convert status/system brackets like [Level Up] or 【Warning】 into natural spoken clauses
    clean = re.sub(r"[\[【《〔「『{](.*?)[\]】》〕」』}]", r" \1 ", clean)
    # 7. Convert rank ratios like (15/15) or (5/5) into natural '15 of 15'
    clean = re.sub(r"\((\d+)\s*/\s*(\d+)\)", r"(\1 of \2)", clean)
    # 7a. Quotation marks are never spoken and only confuse the voices (a line of just "...Okay."
    # sent a bare quote mark to Studio and an empty line to Kokoro and Edge, 2026-12-08), so they go
    # first, before the ellipsis rule looks at what is next to the dots. Apostrophes in words stay.
    clean = _speechclean.strip_quotes(clean)
    # 7b. Interjections the voices spell out ("huh" as H-U-H): same respellings as the app and Kokoro.
    try:
        from tools import pronounce as _pron
        clean = _pron.respell_interjections(clean)
    except Exception:
        pass
    # 8. Ellipses become one pause: same rule as the app (tools/speechclean.py). A comma or a run of
    # dots left floating is spoken out loud as "comma" or "dot dot dot", so the pause is attached to
    # the word before it and an ellipsis with no word before it is dropped.
    clean = _speechclean.pause_marks(clean)
    # 9. Convert em-dashes into spaced em-dashes for natural dialogue beats
    clean = re.sub(r"[\u2013\u2014]+|--+", " — ", clean)
    # 10. Remove leftover decorative symbols hugging words (*Herald*, |Herald|, ~Herald~, _Herald_, stray < >)
    # Strip any remaining angle brackets so Azure/Edge-TTS never sees stray XML delimiters that cause it to skip or misinterpret words
    clean = re.sub(r"[<>«»‹›〈〉\[\]【】《》〔〕「」『』{}|*_~^]+", " ", clean)
    # 11. Collapse multiple whitespace
    clean = re.sub(r"\s+", " ", clean).strip()
    # 12. Remove stray spaces left before punctuation by tag/symbol removal ("now ." -> "now.")
    clean = re.sub(r"\s+([,!?;:]|\.(?!\.))", r"\1", clean)
    # 13. Nothing may be left standing on its own: a lone comma, semicolon or colon between spaces
    # or at either end is read aloud by name.
    clean = re.sub(r"(?:(?<=\s)|^)[,;:]+(?=\s|$)", " ", clean)
    clean = re.sub(r"^[\s,;:.]+", "", clean)
    # A paragraph that now ends on the pause an ellipsis left should just stop.
    clean = re.sub(r"[,;:]+$", ".", clean)
    clean = re.sub(r"\s+", " ", clean).strip()
    return clean

def normalize_rate(rate_str):
    if not rate_str:
        return "+0%"
    rate_str = str(rate_str).strip()
    try:
        val = float(rate_str.replace('%', '').replace('+', ''))
        if 0.1 <= val <= 3.0 and '%' not in rate_str:
            pct = int(round((val - 1.0) * 100))
            return f"+{pct}%" if pct >= 0 else f"{pct}%"
    except ValueError:
        pass

    m = re.match(r'^[+\-]?\s*(\d+)\s*%?$', rate_str)
    if m:
        val = int(m.group(1))
        if rate_str.strip().startswith('-'):
            return f"-{val}%"
        else:
            return f"+{val}%"
    return "+0%"

def normalize_pitch(pitch_str):
    if not pitch_str:
        return "+0Hz"
    pitch_str = str(pitch_str).strip()
    m = re.match(r'^[+\-]?\s*(\d+)\s*Hz$', pitch_str, re.IGNORECASE)
    if m:
        val = int(m.group(1))
        val = max(-50, min(50, val))
        return f"-{val}Hz" if pitch_str.strip().startswith('-') else f"+{val}Hz"
    try:
        val = int(round(float(pitch_str.replace('Hz', '').replace('hz', ''))))
        val = max(-50, min(50, val))
        return f"+{val}Hz" if val >= 0 else f"{val}Hz"
    except ValueError:
        pass
    return "+0Hz"

VALID_VOICES = {
    "en-US-BrianNeural",
    "en-US-AvaNeural",
    "en-US-AndrewNeural",
    "en-US-EmmaNeural",
    "en-US-ChristopherNeural",
    "en-GB-RyanNeural",
    "en-GB-SoniaNeural",
    "en-AU-WilliamNeural",
    "en-AU-NatashaNeural",
    # Still accepted so a setting saved before the English-only change does not 400; narration maps
    # each of these to its English-only twin (see MULTILINGUAL_TO_ENGLISH).
    "en-AU-WilliamMultilingualNeural",
    "en-US-AvaMultilingualNeural",
    "en-US-EmmaMultilingualNeural",
    "en-US-BrianMultilingualNeural"
}

# Endpoints that read out or change an account wholesale. They need proof the caller is that account: a registered
# device token (X-Device-Token header, added by the app) or the account's sync key. Accounts that do not exist yet are
# let through, because the request is what creates them (first upload, or a restore after a free-tier reset).
MAX_JSON_BODY = 1 * 1024 * 1024
LARGE_BODY_LIMITS = {"/api/restore": 50 * 1024 * 1024, "/api/novels/cover": 8 * 1024 * 1024}
MAX_UPLOAD_FILES = 50

class RateLimiter:
    """Small in-memory sliding window, enough to stop one client hammering account creation or paid TTS."""
    def __init__(self):
        self._hits = {}
        self._lock = threading.Lock()

    def allow(self, bucket, client, limit, window=60.0):
        now = time.time()
        key = (bucket, client)
        with self._lock:
            hits = [t for t in self._hits.get(key, ()) if now - t < window]
            if len(hits) >= limit:
                self._hits[key] = hits
                return False, max(1, int(window - (now - hits[0])))
            hits.append(now)
            self._hits[key] = hits
            if len(self._hits) > 5000:  # drop idle clients
                for k in [k for k, v in self._hits.items() if not v or now - v[-1] > window]:
                    self._hits.pop(k, None)
            return True, 0

RATE_LIMITER = RateLimiter()
RATE_LIMITS = {"register": 30, "upload": 20, "restore": 10, "tts": 300, "engine": 120}

# --- The PC voice (Kokoro) -------------------------------------------------------------------------
# Rocco's PC runs Kokoro on its graphics card and publishes itself through a Cloudflare tunnel. The
# tunnel address changes whenever the PC restarts, so the PC tells this server where it is every 45
# seconds (POST /api/tts/engine) and the app asks this server for it (GET /api/tts/engines).
# Nothing is stored on disk: Render wipes it anyway, and the PC re-announces within a minute.
# An announcement older than KOKORO_STALE_SECONDS counts as gone, which is what makes the app drop
# back to Edge by itself when the PC sleeps, loses its connection or is switched off.
#
# The PC's voice server needs a shared key on every request, and this server is the only thing that
# ever holds it: it is never sent to the browser and never written down here.
# The PC hands the key over itself, inside the announcement, and the announcement has to prove it
# owns the account (its sync key or a registered device of it) before anything is believed - so a
# stranger who knew an account id still cannot point the app at a machine of their own. That is why
# nothing has to be configured by hand for the voice to work (2026-11-24).
# KOKORO_KEY stays supported as an extra: if it is set in the environment it also lets a PC announce
# without the account secret, and it is used as the key when an announcement carries none. It is
# never preferred over the key the PC just announced, because a stale or mistyped value there would
# make every call to the PC answer 401 and the voice would quietly drop to Edge.
# An announcement with no key at all, from either source, is refused: a half-registered PC would show
# up in the app as an available voice that answers 401 to everything.
KOKORO_STALE_SECONDS = 150
KOKORO_KEY = (os.environ.get("KOKORO_KEY") or "").strip()
_KOKORO_ENGINES = {}
_KOKORO_LOCK = threading.Lock()

# What the voice did lately, in memory only, newest last. Rocco's phone is the one thing in this
# system nobody can look inside: when it says the PC is unreachable there is no way to tell a stale
# copy of the app from a real fault, and both nights of this bug were spent guessing. Every question
# the app asks about engines, every paragraph relayed and every announcement from the PC leaves one
# line here, and the account owner can read them back from /api/tts/diag (2026-11-25).
_KOKORO_DIARY = collections.deque(maxlen=120)


def kokoro_note(user_id, what, **fields):
    try:
        entry = {"at": round(time.time(), 1), "user": (user_id or "")[:24], "what": what}
        entry.update({k: v for k, v in fields.items() if v not in (None, "")})
        _KOKORO_DIARY.append(entry)
    except Exception:  # noqa: BLE001 - a diary must never break the thing it is watching
        pass


_ASSET_VERSION_CACHE = []


def asset_version():
    """The build this server serves, read once out of the service worker that defines it."""
    if _ASSET_VERSION_CACHE:
        return _ASSET_VERSION_CACHE[0]
    version = ""
    try:
        with open(os.path.join(os.path.dirname(os.path.abspath(__file__)), "public", "sw.js"),
                  encoding="utf-8") as fh:
            found = re.search(r"ASSET_VERSION\s*=\s*'([0-9.]+)'", fh.read())
        version = found.group(1) if found else ""
    except Exception:  # noqa: BLE001 - only used for reporting
        version = ""
    _ASSET_VERSION_CACHE.append(version)
    return version


# A short memory of a PC that is registered but does not answer at all (connection refused, tunnel or
# DNS error, no bytes in a plain Kokoro timeout). Without it every paragraph and every look-ahead ask
# waits the whole timeout again. Never set by an HTTP answer from a live PC (503 "Studio resting") or
# by a slow Studio line. Cleared by any audio answer and by a fresh announcement from the PC.
KOKORO_DOWN_SECONDS = 45
_KOKORO_DOWN = {}


def kokoro_mark_down(user_id):
    if user_id:
        with _KOKORO_LOCK:
            _KOKORO_DOWN[user_id] = time.time() + KOKORO_DOWN_SECONDS


KOKORO_EVIDENCE_SECONDS = 60
_KOKORO_TIMEOUTS = {}  # user -> when the first lone timeout happened
_KOKORO_ALIVE = {}     # user -> when the PC last gave any real HTTP answer


def kokoro_clear_down(user_id):
    if user_id:
        with _KOKORO_LOCK:
            _KOKORO_DOWN.pop(user_id, None)
            _KOKORO_TIMEOUTS.pop(user_id, None)


def kokoro_note_alive(user_id):
    """The PC itself gave an HTTP answer (even "resting"): no timeout may count against it for a while."""
    if user_id:
        with _KOKORO_LOCK:
            _KOKORO_ALIVE[user_id] = time.time()
            _KOKORO_TIMEOUTS.pop(user_id, None)


def kokoro_note_timeout(user_id):
    """A timeout alone proves little (a PC busy with queued look-ahead lines is slow, not dead). The
    second one within KOKORO_EVIDENCE_SECONDS, with no HTTP answer in between, marks the PC down."""
    if not user_id:
        return
    now = time.time()
    with _KOKORO_LOCK:
        if now - _KOKORO_ALIVE.get(user_id, 0) < KOKORO_EVIDENCE_SECONDS:
            return
        first = _KOKORO_TIMEOUTS.get(user_id)
        if first is not None and now - first < KOKORO_EVIDENCE_SECONDS:
            _KOKORO_DOWN[user_id] = now + KOKORO_DOWN_SECONDS
            _KOKORO_TIMEOUTS.pop(user_id, None)
        else:
            _KOKORO_TIMEOUTS[user_id] = now


def kokoro_down_recently(user_id):
    if not user_id:
        return False
    with _KOKORO_LOCK:
        until = _KOKORO_DOWN.get(user_id)
        if until is None:
            return False
        if time.time() >= until:
            _KOKORO_DOWN.pop(user_id, None)
            return False
        return True


def kokoro_failure_kind(exc, voice, timeout):
    """What a failed ask says: "alive" (the PC answered over HTTP), "dead" (connection refused, DNS or
    tunnel error), "timeout" (no bytes in a plain Kokoro ask; weak evidence) or "ignore"."""
    import urllib.error as _ue
    if isinstance(exc, _ue.HTTPError):
        # 503 is the PC saying "resting/busy"; only the tunnel's own "nothing behind me" codes are dead.
        return "dead" if exc.code in (502, 504, 521, 522, 523, 524, 530) else "alive"
    reason = getattr(exc, "reason", None)
    if isinstance(exc, (socket.timeout, TimeoutError)) or isinstance(reason, (socket.timeout, TimeoutError)):
        # A slow Studio line, or a short budget cut off by the line deadline, proves nothing.
        if timeout >= 15 and not str(voice or "").startswith("vs_"):
            return "timeout"
        return "ignore"
    return "dead" if isinstance(exc, (_ue.URLError, OSError)) else "ignore"


def kokoro_set(user_id, info):
    with _KOKORO_LOCK:
        _KOKORO_DOWN.pop(user_id, None)  # a fresh announcement means the PC is back
        _KOKORO_TIMEOUTS.pop(user_id, None)
        if not info or not info.get("url"):
            _KOKORO_ENGINES.pop(user_id, None)
            return
        info["announced_at"] = time.time()
        _KOKORO_ENGINES[user_id] = info
        if len(_KOKORO_ENGINES) > 50:  # one entry per account; this is only a guard
            oldest = sorted(_KOKORO_ENGINES.items(), key=lambda kv: kv[1].get("announced_at", 0))
            for uid, _v in oldest[:10]:
                _KOKORO_ENGINES.pop(uid, None)


def kokoro_get(user_id):
    """The live PC voice for this account, or None when nothing has checked in recently."""
    with _KOKORO_LOCK:
        info = dict(_KOKORO_ENGINES.get(user_id) or {})
    if not info.get("url"):
        return None
    age = time.time() - info.get("announced_at", 0)
    if age > KOKORO_STALE_SECONDS:
        return None
    info["age_seconds"] = round(age, 1)
    info["_user"] = user_id
    return info


def kokoro_request_key(info):
    """The key to present to the PC: the one it announced, or KOKORO_KEY when it announced none."""
    return ((info or {}).get("token") or "").strip() or KOKORO_KEY


def looks_like_audio(data):
    """True for an MP3 (ID3 tag or frame sync), WAV, Ogg or FLAC body of a sensible size."""
    if not data or len(data) < 200:
        return False
    head = bytes(data[:4])
    if head[:3] == b"ID3" or head in (b"RIFF", b"OggS", b"fLaC"):
        return True
    return head[0] == 0xFF and (head[1] & 0xE0) == 0xE0


def fetch_kokoro_audio(info, text, voice, timeout=20):
    """Ask the PC for one paragraph as MP3. Returns the bytes, or None so the caller uses Edge."""
    import urllib.request as _ur
    url = (info["url"].rstrip("/") + "/tts?" + urllib.parse.urlencode(
        {"text": text, "voice": voice}))
    req = _ur.Request(url, headers={
        "X-BYoB-Token": kokoro_request_key(info),
        "User-Agent": "BYoB-Server/1",
    })
    try:
        with _ur.urlopen(req, timeout=timeout) as r:
            if r.status != 200:
                return None
            data = r.read()
        if not looks_like_audio(data):
            # A sign-in or error page answered with 200 must not go out (and be stored) as the voice.
            print(f"[TTS] PC voice answered with something that is not audio ({len(data or b'')} bytes)")
            return None
        kokoro_clear_down(info.get("_user"))
        kokoro_note_alive(info.get("_user"))
        return data
    except Exception as exc:  # noqa: BLE001 - any failure means fall back to Edge
        print(f"[TTS] PC voice unreachable ({type(exc).__name__}): {exc}")
        try:
            kind = kokoro_failure_kind(exc, voice, timeout)
            if kind == "alive":
                kokoro_note_alive(info.get("_user"))
            elif kind == "dead":
                kokoro_mark_down(info.get("_user"))
            elif kind == "timeout":
                kokoro_note_timeout(info.get("_user"))
        except Exception:  # noqa: BLE001 - the memory must never break the fallback
            pass
        return None


def fetch_kokoro_audio_retry(info, text, voice, timeout=20, deadline=None):
    """fetch_kokoro_audio, asked once more when the PC answered a failure quickly (a blip, or a line
    it choked on): one bad answer must not send the paragraph to the cloud voice. A slow failure
    (a timeout) is not asked again, the listener has already waited long enough.

    deadline (a time.time() value) caps the whole thing: no ask is started, or allowed to run, past
    it, so the answer always reaches the phone before the phone stops waiting for it."""
    def budget():
        if deadline is None:
            return timeout
        return min(timeout, deadline - time.time())

    started = time.time()
    if budget() < PC_MIN_ASK_SECONDS:
        return None
    data = fetch_kokoro_audio(info, text, voice, timeout=budget())
    if data is None and time.time() - started < PC_QUICK_FAIL_SECONDS \
            and not kokoro_down_recently(info.get("_user")):
        time.sleep(0.4)
        if budget() < PC_MIN_ASK_SECONDS:
            return None
        data = fetch_kokoro_audio(info, text, voice, timeout=budget())
    return data


PC_QUICK_FAIL_SECONDS = 8
PC_MIN_ASK_SECONDS = 3
# The phone gives a Studio line 50 s (STUDIO_RELAY_TIMEOUT_MS in tts.js). Studio (45 s), its quick
# retry and the Kokoro stand-in (20 s) used to add up to 65 s or more, so the phone had already given
# up - and marked the whole PC voice down - by the time the stand-in line was ready. Everything the
# server tries for one Studio line now fits inside this, with room for the trip back.
STUDIO_LINE_BUDGET_SECONDS = 46
# Studio's first ask is capped below the whole budget so the Kokoro stand-in keeps a real chance, and
# the Edge fallback gets only what is left of the same deadline (answer a quick 503 under the minimum).
STUDIO_FIRST_ASK_SECONDS = 38
EDGE_MIN_ASK_SECONDS = 5


def silence_wav(seconds=0.6, rate=16000):
    """A short silent WAV: the answer for a line that has nothing to say ("…", a lone quote mark),
    so a line like that is never an error and never a reason to drop the chosen voice."""
    import io as _io
    import wave as _wave
    buf = _io.BytesIO()
    with _wave.open(buf, "wb") as w:
        w.setnchannels(1)
        w.setsampwidth(2)
        w.setframerate(rate)
        w.writeframes(b"\x00\x00" * int(rate * seconds))
    return buf.getvalue()


def kokoro_prefetch(info, texts, voice, timeout=15):
    """Tell the PC which paragraphs are coming so it renders them before they are asked for. This is
    what keeps a chapter gapless on a slow link now that the phone never talks to the PC itself."""
    import urllib.request as _ur
    body = json.dumps({"texts": texts, "voice": voice}).encode("utf-8")
    req = _ur.Request(info["url"].rstrip("/") + "/prefetch", data=body, headers={
        "Content-Type": "application/json",
        "X-BYoB-Token": kokoro_request_key(info),
        "User-Agent": "BYoB-Server/1",
    })
    try:
        with _ur.urlopen(req, timeout=timeout) as r:
            return json.loads(r.read().decode("utf-8"))
    except Exception as exc:  # noqa: BLE001 - prefetching is an optimisation, never an error
        print(f"[TTS] PC prefetch failed ({type(exc).__name__}): {exc}")
        return None

_TTS_CACHE_MAX_BYTES = 400 * 1024 * 1024
_TTS_CACHE_TARGET_BYTES = 300 * 1024 * 1024
_tts_cache_writes = 0

def prune_tts_cache():
    """Anyone can ask for any text, so the on-disk audio cache must not be able to fill the disk."""
    try:
        entries = []
        total = 0
        now = time.time()
        for name in os.listdir(TTS_CACHE_DIR):
            path = os.path.join(TTS_CACHE_DIR, name)
            try:
                st = os.stat(path)
            except OSError:
                continue  # removed by another thread a moment ago
            if ".tmp" in name:
                # a write still going on is left alone; one left over from a crash goes
                if now - st.st_mtime > 3600:
                    try:
                        os.remove(path)
                    except OSError:
                        pass
                continue
            entries.append((st.st_mtime, st.st_size, path))
            total += st.st_size
        if total <= _TTS_CACHE_MAX_BYTES:
            return
        for _, size, path in sorted(entries):
            try:
                os.remove(path)
            except OSError:
                pass
            total -= size
            if total <= _TTS_CACHE_TARGET_BYTES:
                break
    except OSError:
        pass

def _read_tts_cache(path):
    """The cached audio, or None (missing, empty, or removed by the pruner a moment ago)."""
    try:
        with open(path, "rb") as f:
            data = f.read()
        return data or None
    except OSError:
        return None


def _write_tts_cache(path, data):
    """Write to a temporary name and rename into place, so a reader never sees half a file and a
    crash mid-write never leaves a cut-off clip that is served forever."""
    tmp = "%s.tmp%d" % (path, threading.get_ident())
    try:
        with open(tmp, "wb") as f:
            f.write(data)
        os.replace(tmp, path)
        _note_tts_cache_write()
    except OSError as exc:
        print(f"[TTS] could not store audio in the cache ({type(exc).__name__}): {exc}")
        try:
            os.remove(tmp)
        except OSError:
            pass


def _note_tts_cache_write():
    global _tts_cache_writes
    _tts_cache_writes += 1
    if _tts_cache_writes % 100 == 0:
        prune_tts_cache()

TTS_CONCURRENCY_SEMAPHORE = threading.Semaphore(6)
_IN_FLIGHT_TTS = {}
_IN_FLIGHT_LOCK = threading.Lock()

def use_new_edge_tts_endpoint():
    """Microsoft moved the free Read Aloud service to a new host in Oct 2026; the old one now answers 403, which made
    every cloud voice request fail until edge-tts ships a fix (rany2/edge-tts#490, #491). Point the library at the new
    host. Does nothing once the installed edge-tts already uses it, or if EDGE_TTS_ENDPOINT=legacy is set."""
    if os.environ.get("EDGE_TTS_ENDPOINT", "").lower() == "legacy":
        return False
    try:
        import edge_tts.communicate as edge_comm
        import edge_tts.constants as edge_const
    except Exception:
        return False
    if "speech.platform.bing.com" not in getattr(edge_comm, "WSS_URL", ""):
        return False
    edge_comm.WSS_URL = (
        "wss://api.msedgeservices.com/tts/cognitiveservices/websocket/v1"
        f"?Ocp-Apim-Subscription-Key={edge_const.TRUSTED_CLIENT_TOKEN}"
    )
    return True

use_new_edge_tts_endpoint()


# --- English narration ------------------------------------------------------------------------
# Rocco only reads English books, and read-aloud was pronouncing invented names ("Kael", "Varyn")
# with a French accent. The cause is the "Multilingual" voices: they detect a language phrase by
# phrase and switch accent mid-sentence. Azure's documented fix, a <lang xml:lang="en-US"> element
# inside <voice>, is NOT accepted by the free Read Aloud endpoint - tested 2026-11-23, it answers
# NoAudioReceived for every voice, multilingual or not. So the fix is to narrate with the plain
# en-US (and en-AU, en-GB) voices, which only know English and read a strange name as English.
# A saved multilingual voice is mapped to its own twin, so an old setting still works.
MULTILINGUAL_TO_ENGLISH = {
    "en-US-AvaMultilingualNeural": "en-US-AvaNeural",
    "en-US-EmmaMultilingualNeural": "en-US-EmmaNeural",
    "en-US-BrianMultilingualNeural": "en-US-BrianNeural",
    "en-US-AndrewMultilingualNeural": "en-US-AndrewNeural",
    "en-US-ChristopherMultilingualNeural": "en-US-ChristopherNeural",
    "en-GB-RyanMultilingualNeural": "en-GB-RyanNeural",
    "en-GB-SoniaMultilingualNeural": "en-GB-SoniaNeural",
    "en-AU-WilliamMultilingualNeural": "en-AU-WilliamNeural",
    "en-AU-NatashaMultilingualNeural": "en-AU-NatashaNeural",
}
FORCE_ENGLISH_NARRATION = os.environ.get("BYOB_FORCE_ENGLISH", "1") != "0"


def english_only_voice(voice):
    """The voice actually used for narration: never a language-guessing multilingual one."""
    if not FORCE_ENGLISH_NARRATION:
        return voice
    return MULTILINGUAL_TO_ENGLISH.get(voice, voice)


print(f"[TTS] English-only narration: {'on' if FORCE_ENGLISH_NARRATION else 'off'}")


class _TtsSlot:
    """A place in the Edge concurrency limit. With a deadline, waiting for a place never outlasts it:
    raises TimeoutError instead, so a busy queue cannot hold a line past what the phone will wait."""
    def __init__(self, deadline=None):
        self.deadline = deadline

    def __enter__(self):
        if self.deadline is None:
            TTS_CONCURRENCY_SEMAPHORE.acquire()
        elif not TTS_CONCURRENCY_SEMAPHORE.acquire(timeout=max(0.0, self.deadline - time.time())):
            raise TimeoutError("no free Edge slot before the deadline")
        return self

    def __exit__(self, *exc):
        TTS_CONCURRENCY_SEMAPHORE.release()
        return False


def synthesize_speech(text, voice="en-US-BrianNeural", rate="+0%", pitch="+0Hz", deadline=None):
    """deadline (a time.time() value) caps the Edge render and its retry so the answer is back in time."""
    clean_text = normalize_text_for_narration(text)
    if not clean_text:
        return None

    if voice not in VALID_VOICES:
        print(f"[TTS] Voice '{voice}' not in whitelist, falling back to en-US-BrianNeural")
        voice = "en-US-BrianNeural"
    # A saved multilingual voice becomes its English-only twin here, so the same paragraph never
    # comes back in a French accent.
    voice = english_only_voice(voice)
    if voice not in VALID_VOICES:
        voice = "en-US-BrianNeural"

    norm_rate = normalize_rate(rate)
    norm_pitch = normalize_pitch(pitch)

    cache_key = hashlib.sha256(
        f"{voice}_{norm_rate}_{norm_pitch}_{clean_text}".encode('utf-8')).hexdigest()
    cache_file = os.path.join(TTS_CACHE_DIR, f"{cache_key}.mp3")
    cached = _read_tts_cache(cache_file)
    if cached:
        return cached
    timeout_sec = max(35.0, min(90.0, 15.0 + len(clean_text) * 0.08))
    if deadline is not None:
        timeout_sec = max(0.5, min(timeout_sec, deadline - time.time()))

    # Deduplicate concurrent requests for the exact same paragraph to prevent duplicate WebSockets
    wait_event = None
    with _IN_FLIGHT_LOCK:
        if cache_key in _IN_FLIGHT_TTS:
            wait_event = _IN_FLIGHT_TTS[cache_key]
        else:
            wait_event = None
            my_entry = threading.Event()
            my_entry.result = None
            _IN_FLIGHT_TTS[cache_key] = my_entry

    if wait_event is not None:
        # Wait as long as the first try may take (it used to give up after 25 s while the render it
        # waited on was allowed up to 90 s, and the request failed for nothing).
        # With a deadline the wait ends at the deadline (no extra 5 s on top of it).
        if deadline is not None:
            wait_event.wait(timeout=max(0.0, deadline - time.time()))
        else:
            wait_event.wait(timeout=timeout_sec + 5.0)
        # The first request hands over what it got on the entry: a plain-pitch retry is not cached
        # under the pitched key, so the cache alone would leave the waiter with nothing.
        return _read_tts_cache(cache_file) or getattr(wait_event, "result", None)

    try:
        import edge_tts

        async def _synth_single(txt, v, r, p):
            comm = edge_tts.Communicate(txt, v, rate=r, pitch=p)
            buf = io.BytesIO()
            async for chunk in comm.stream():
                if chunk['type'] == 'audio':
                    buf.write(chunk['data'])
            return buf.getvalue()

        async def _run(v, r, p):
            # For long prose paragraphs (>400 chars), split at sentence boundaries and synthesize concurrently
            if len(clean_text) > 400:
                sentences = [s.strip() for s in re.split(r'(?<=[.!?])\s+', clean_text) if s.strip()]
                if len(sentences) >= 2:
                    tasks = [_synth_single(s, v, r, p) for s in sentences]
                    results = await asyncio.gather(*tasks)
                    return b"".join(results)
            return await _synth_single(clean_text, v, r, p)

        with _TtsSlot(deadline):
            data = asyncio.run(asyncio.wait_for(_run(voice, norm_rate, norm_pitch), timeout=timeout_sec))
            if data and len(data) > 100:
                _write_tts_cache(cache_file, data)
                my_entry.result = data
                return data
    except Exception as e:
        print(f"[TTS] Neural TTS synthesis error ({type(e).__name__}) for voice='{voice}' rate='{norm_rate}' pitch='{norm_pitch}': {e}")
        try:
            time.sleep(0.3)
            if deadline is not None:
                timeout_sec = min(timeout_sec, deadline - time.time())
                if timeout_sec < EDGE_MIN_ASK_SECONDS:
                    return None
            with _TtsSlot(deadline):
                data = asyncio.run(asyncio.wait_for(_run(voice, "+0%", "+0Hz"), timeout=timeout_sec))
                if data and len(data) > 100:
                    # The retry is at the plain rate and pitch: only store it where that is what was asked
                    # for, or every later request at this pitch gets the plain one from the cache.
                    if norm_rate == "+0%" and norm_pitch == "+0Hz":
                        _write_tts_cache(cache_file, data)
                    my_entry.result = data
                    return data
        except Exception as retry_err:
            print(f"[TTS] Retry failed ({type(retry_err).__name__}) for voice='{voice}': {retry_err}")
    finally:
        with _IN_FLIGHT_LOCK:
            ev = _IN_FLIGHT_TTS.pop(cache_key, None)
            if ev:
                ev.set()

    return None

def _finite_float(text):
    value = float(text)
    if not math.isfinite(value):
        raise ValueError("number out of range")
    return value


def _no_constants(name):
    raise ValueError("NaN and Infinity are not JSON")


def parse_json_body(raw):
    """Decode a request body to a dict. Bad UTF-8, bad JSON, NaN/Infinity (Python's json accepts them, the browser
    cannot read them back) and anything that is not an object all become {} so the route answers 400, not a crash."""
    try:
        text = raw.decode("utf-8") if isinstance(raw, (bytes, bytearray)) else (raw or "")
        body = json.loads(text, parse_float=_finite_float, parse_constant=_no_constants) if text else {}
    except (UnicodeDecodeError, ValueError, RecursionError):
        return {}
    return body if isinstance(body, dict) else {}


CLIENT_GONE = (BrokenPipeError, ConnectionResetError, ConnectionAbortedError)


# Shared, owner-less ids: the no-account guest spot and the device-mirror placeholders have nothing to prove.
OPEN_USER_IDS = ("guest", "universal_device_mirror", "default_user")


class NovelReaderHandler(http.server.SimpleHTTPRequestHandler):
    # Without a socket timeout a client that sends fewer body bytes than its Content-Length says (a phone that loses
    # signal mid-save) pins a worker thread forever; enough of those and the server stops answering. This limits each
    # single wait on the socket, not the whole request, so a slow but moving upload is not cut off.
    timeout = 120

    def __init__(self, *args, **kwargs):
        super().__init__(*args, directory=PUBLIC_DIR, **kwargs)

    def send_json(self, data, status=200, extra_headers=None):
        body = json.dumps(data).encode("utf-8")
        self.send_response(status)
        self.send_header("Content-Type", "application/json; charset=utf-8")
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Access-Control-Allow-Origin", "*")
        self.send_header("Access-Control-Allow-Methods", "GET, POST, PUT, DELETE, OPTIONS")
        self.send_header("Access-Control-Allow-Headers", "Content-Type, Authorization, X-Device-Token")
        for hk, hv in (extra_headers or {}).items():
            self.send_header(hk, hv)
        self.end_headers()
        self.wfile.write(body)

    def send_error(self, code, message=None, explain=None):
        try:
            self.send_json({
                "error": message or f"HTTP {code}",
                "status": code,
                "explain": explain or ""
            }, status=code)
        except Exception:
            super().send_error(code, message, explain)

    def end_headers(self):
        # Sent on every response (pages, scripts, JSON, audio), not just JSON
        self.send_header("X-Content-Type-Options", "nosniff")
        self.send_header("X-Frame-Options", "SAMEORIGIN")
        self.send_header("Referrer-Policy", "strict-origin-when-cross-origin")
        self.send_header("Permissions-Policy", "camera=(), microphone=(), geolocation=(), payment=()")
        self.send_header("Content-Security-Policy", "object-src 'none'; base-uri 'self'; frame-ancestors 'self'; form-action 'self'")
        parsed = urllib.parse.urlparse(self.path)
        path = parsed.path
        if path in ("/sw.js", "/service-worker.js"):
            self.send_header("Cache-Control", "no-cache, no-store, must-revalidate")
            self.send_header("Pragma", "no-cache")
            self.send_header("Expires", "0")
        elif path in ("", "/", "/index.html"):
            self.send_header("Cache-Control", "no-cache, must-revalidate")
        elif any(path.startswith(p) for p in ("/js/", "/css/", "/icons/")):
            self.send_header("Cache-Control", "public, max-age=86400")
        super().end_headers()

    def client_ip(self):
        """The caller's address, looking through a hosting proxy (Render, Fly) when the direct peer is a private one."""
        peer = self.client_address[0] if getattr(self, "client_address", None) else "unknown"
        try:
            behind_proxy = ipaddress.ip_address(peer).is_private
        except ValueError:
            behind_proxy = False
        forwarded = self.headers.get("X-Forwarded-For", "") if getattr(self, "headers", None) else ""
        if behind_proxy and forwarded:
            return forwarded.split(",")[0].strip()[:64] or peer
        return peer

    def rate_limited(self, bucket):
        ok, retry_after = RATE_LIMITER.allow(bucket, self.client_ip(), RATE_LIMITS[bucket])
        if ok:
            return False
        body = json.dumps({"error": "Too many requests. Please wait a moment and try again."}).encode("utf-8")
        self.send_response(429)
        self.send_header("Content-Type", "application/json; charset=utf-8")
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Retry-After", str(retry_after))
        self.send_header("Access-Control-Allow-Origin", "*")
        self.end_headers()
        self.wfile.write(body)
        return True

    def is_authorized(self, user_id, sync_key=None, strict=False):
        """True if the caller may act on `user_id`: it has no account yet, or the caller proves it owns it.
        strict: actions a stranger could abuse while a usr_ account is missing or unclaimed after a restart (pointing
        its read-aloud at their own machine, deleting or rewriting its books, unlinking devices). Those stay closed
        then except to the sync key the id is derived from; reads, saves and restores stay open so the owner's phones
        and keeper can heal the account."""
        if not user_id or not isinstance(user_id, str):
            return False
        if not database.user_exists(user_id) or database.is_unclaimed(user_id):
            if strict and user_id.startswith("usr_"):
                return database.key_derives_user_id(sync_key, user_id)
            return True  # no account yet, or one made on the fly that no sync key has claimed: nothing to protect
        headers = getattr(self, "headers", None)
        token = (headers.get("X-Device-Token") if headers else "") or ""
        if token and database.device_belongs_to_user(token.strip(), user_id):
            return True
        return bool(sync_key and isinstance(sync_key, str) and database.sync_key_matches(user_id, sync_key))

    @staticmethod
    def progress_writes_open():
        """Switch-off for the progress/settings write gate (read per request so Render needs no deploy)."""
        return os.environ.get("BYOB_OPEN_PROGRESS_WRITES", "").strip().lower() in ("1", "true", "yes")

    @staticmethod
    def reads_open():
        """Switch-off for the personal-read gate (read per request so Render needs no deploy)."""
        return os.environ.get("BYOB_OPEN_READS", "").strip().lower() in ("1", "true", "yes")

    @staticmethod
    def is_personal_read(path):
        return path in ("/api/novels", "/api/last-read", "/api/settings") or bool(re.match(r"^/api/novels/[^/]+$", path))

    def deny(self):
        self.send_json({"error": "This device is not linked to that account. Reload the app to re-link it, then try again."}, status=401)

    def log_request(self, code="-", size="-"):
        """The access log line without the query string: a sync key (the keeper's reads, older apps) or a device token
        (device-session) can ride in one, and the host keeps this log."""
        parts = str(getattr(self, "requestline", "") or "").split(" ")
        if len(parts) >= 2:
            parts[1] = parts[1].split("?", 1)[0]
        code = getattr(code, "value", code)
        self.log_message('"%s" %s %s', " ".join(parts), str(code), str(size))

    def query_sync_key(self, query):
        """The sync key a GET proves itself with: the X-Sync-Key header (the keeper), else ?sync_key= (older callers)."""
        headers = getattr(self, "headers", None)
        given = (headers.get("X-Sync-Key") if headers else "") or ""
        return given.strip() or query.get("sync_key", [""])[0] or None

    def handle_one_request(self):
        try:
            super().handle_one_request()
        except CLIENT_GONE as exc:
            # The phone hung up (it aborts at its own timeout) before or while the answer went out.
            print(f"[http] client went away ({type(exc).__name__})")
            self.close_connection = True

    def server_error(self, where):
        if isinstance(sys.exc_info()[1], CLIENT_GONE):
            # Nobody is left to tell; a 500 write would only raise the same error again.
            print(f"[http] client went away during {where} ({type(sys.exc_info()[1]).__name__})")
            self.close_connection = True
            return
        traceback.print_exc()
        self.send_json({"error": f"Something went wrong on the server ({where}). Please try again."}, status=500)

    def do_OPTIONS(self):
        self.send_response(204)
        self.send_header("Access-Control-Allow-Origin", "*")
        self.send_header("Access-Control-Allow-Methods", "GET, POST, PUT, DELETE, OPTIONS")
        self.send_header("Access-Control-Allow-Headers", "Content-Type, Authorization, X-Device-Token")
        self.send_header("Access-Control-Max-Age", "86400")
        self.end_headers()

    def do_HEAD(self):
        parsed = urllib.parse.urlparse(self.path)
        path = parsed.path
        if path.startswith("/api/") or path in ("/health", "/ping"):
            self.send_response(200)
            self.send_header("Content-Type", "application/json")
            self.send_header("Access-Control-Allow-Origin", "*")
            self.end_headers()
            return
        if path in ("", "/"):
            self.path = "/index.html"
        return super().do_HEAD()

    def do_GET(self):
        parsed = urllib.parse.urlparse(self.path)
        path = parsed.path
        query = urllib.parse.parse_qs(parsed.query)

        # API routing & health checks
        if path.startswith("/api/") or path in ("/health", "/ping"):
            database.track_connections()
            try:
                if path in ("/api/backup", "/api/devices", "/api/sync/state") and not self.is_authorized(query.get("user_id", [""])[0], self.query_sync_key(query)):
                    self.deny()
                    return
                if self.is_personal_read(path) and not self.reads_open():
                    # One person's library list, book detail, last spot and settings need that account's device
                    # token or sync key. Chapter text stays reachable by its random chapter id.
                    uid = query.get("user_id", [""])[0]
                    if uid and uid not in OPEN_USER_IDS and not self.is_authorized(uid, self.query_sync_key(query)):
                        self.deny()
                        return
                if path == "/api/tts/speak" and self.rate_limited("tts"):
                    return
                self.handle_api_get(path, query)
            except Exception:
                self.server_error("GET")
            finally:
                database.release_connections()
            return

        # Default to index.html for SPA routes or root
        if path in ("", "/"):
            self.path = "/index.html"
            return super().do_GET()

        # Path traversal protection: ensure resolved path is inside PUBLIC_DIR
        disk_path = os.path.normpath(os.path.join(PUBLIC_DIR, path.lstrip("/")))
        if disk_path != PUBLIC_DIR and not disk_path.startswith(PUBLIC_DIR + os.sep):
            self.send_json({"error": "Forbidden"}, status=403)
            return

        # Check if file exists in public/
        if os.path.exists(disk_path) and os.path.isfile(disk_path):
            return super().do_GET()

        # Fallback to index.html
        self.path = "/index.html"
        return super().do_GET()

    def handle_api_get(self, path, query):
        conn = database.get_db()
        cur = conn.cursor()

        # 1. Device Session Check ("Remember This Device")
        if path == "/api/auth/device-session":
            device_token = query.get("device_token", [""])[0]
            if not device_token:
                self.send_json({"authenticated": False}, status=200)
                conn.close()
                return

            user_data = database.get_user_by_device(device_token)
            if not user_data:
                self.send_json({"authenticated": False}, status=200)
                conn.close()
                return

            cur.execute("SELECT * FROM user_settings WHERE user_id = ?", (user_data["id"],))
            settings_row = cur.fetchone()
            settings = dict(settings_row) if settings_row else {}

            self.send_json({
                "authenticated": True,
                "user_id": user_data["id"],
                "sync_key": user_data["sync_key"],
                "display_name": user_data["display_name"],
                "device_name": user_data.get("device_name", ""),
                "is_remembered": bool(user_data.get("is_remembered", 1)),
                "settings": settings
            })
            conn.close()
            return

        # 2. Get User Devices
        if path == "/api/devices":
            user_id = query.get("user_id", [""])[0]
            if not user_id:
                self.send_json({"error": "user_id required"}, status=400)
                conn.close()
                return
            devices = database.get_user_devices(user_id)
            self.send_json({"devices": devices})
            conn.close()
            return

        # 3. Get Novels List
        if path == "/api/novels":
            user_id = query.get("user_id", [""])[0]
            if not user_id or user_id in ("universal_device_mirror", "default_user"):
                self.send_json({"novels": []})
                conn.close()
                return

            # Ensure user row exists in users table
            cur.execute("SELECT id, demo_seeded, sync_key FROM users WHERE id = ?", (user_id,))
            user_row = cur.fetchone()
            if not user_row:
                conn.close()
                database.ensure_user_exists(user_id)
                conn = database.get_db()
                cur = conn.cursor()
                cur.execute("SELECT id, demo_seeded, sync_key FROM users WHERE id = ?", (user_id,))
                user_row = cur.fetchone()

            if user_row and not user_row["demo_seeded"]:
                cur.execute("SELECT COUNT(*) as cnt FROM novels WHERE user_id = ?", (user_id,))
                cnt = cur.fetchone()["cnt"]
                if cnt == 0 and (user_id.startswith("test_") or user_row["sync_key"] == "DEFAULT_READER"):
                    conn.close()
                    sample_books.seed_demo_novel(user_id)
                    conn = database.get_db()
                    cur = conn.cursor()
                else:
                    cur.execute("UPDATE users SET demo_seeded = 1 WHERE id = ?", (user_id,))
                    conn.commit()

            cur.execute("""
                SELECT n.*,
                       COUNT(DISTINCT v.id) as volume_count,
                       COUNT(DISTINCT c.id) as total_chapters,
                       p.chapter_id as progress_chapter_id,
                       p.paragraph_index as progress_paragraph,
                       p.scroll_percent as progress_scroll,
                       p.updated_at as last_read_at,
                       last_ch.title as last_chapter_title,
                       last_ch.global_index as last_chapter_global_index
                FROM novels n
                LEFT JOIN volumes v ON n.id = v.novel_id
                LEFT JOIN chapters c ON n.id = c.novel_id
                LEFT JOIN reading_progress p ON n.id = p.novel_id AND p.user_id = ?
                LEFT JOIN chapters last_ch ON p.chapter_id = last_ch.id
                WHERE n.user_id = ?
                GROUP BY n.id
                ORDER BY COALESCE(p.updated_at, n.created_at) DESC
            """, (user_id, user_id))
            rows = [dict(r) for r in cur.fetchall()]
            for r in rows:
                tot = r.get("total_chapters") or 0
                g_idx = r.get("last_chapter_global_index")
                s_pct = r.get("progress_scroll") or 0.0

                # If global_index was not joined, attempt lookup via progress_chapter_id
                if g_idx is None and r.get("progress_chapter_id"):
                    cur.execute("SELECT global_index, title FROM chapters WHERE id = ?", (r["progress_chapter_id"],))
                    found_ch = cur.fetchone()
                    if found_ch:
                        g_idx = found_ch["global_index"]
                        r["last_chapter_global_index"] = g_idx
                        if not r.get("last_chapter_title"):
                            r["last_chapter_title"] = found_ch["title"]

                if tot > 0 and g_idx is not None and g_idx > 0:
                    overall = ((g_idx - 1) + (s_pct / 100.0)) / float(tot) * 100.0
                    r["progress_overall_percent"] = round(min(100.0, max(0.0, overall)), 1)
                elif tot > 0 and r.get("progress_chapter_id"):
                    r["progress_overall_percent"] = round(min(100.0, max(0.0, s_pct / float(tot))), 1)
                else:
                    r["progress_overall_percent"] = 0.0
            conn.close()
            self.send_json({"novels": rows})
            return

        # 4. Get Novel Details + Volume Breakdown
        nov_match = re.match(r"^/api/novels/([^/]+)$", path)
        if nov_match:
            novel_id = nov_match.group(1)
            user_id = query.get("user_id", [""])[0]
            cur.execute("SELECT * FROM novels WHERE id = ?", (novel_id,))
            nov_row = cur.fetchone()
            if not nov_row:
                self.send_json({"error": "Novel not found"}, status=404)
                conn.close()
                return
            # The book's own owner decides, not the user_id in the query: proving any account (or none) must not
            # open someone else's book and its chapter ids.
            owner_uid = nov_row["user_id"]
            if (not self.reads_open() and owner_uid and owner_uid not in OPEN_USER_IDS
                    and not self.is_authorized(owner_uid, query.get("sync_key", [""])[0] or None)):
                conn.close()
                self.deny()
                return

            cur.execute("SELECT * FROM volumes WHERE novel_id = ? ORDER BY volume_number ASC", (novel_id,))
            volumes = [dict(v) for v in cur.fetchall()]

            cur.execute("""
                SELECT id, volume_id, chapter_index, global_index, title, word_count
                FROM chapters WHERE novel_id = ?
                ORDER BY global_index ASC
            """, (novel_id,))
            chapters = [dict(c) for c in cur.fetchall()]

            # Progress strictly scoped to requesting user
            progress = None
            if user_id:
                cur.execute("SELECT * FROM reading_progress WHERE novel_id = ? AND user_id = ?", (novel_id, user_id))
                prog_row = cur.fetchone()
                if prog_row:
                    progress = {k: v for k, v in dict(prog_row).items() if k not in ("client_id", "client_ts")}

            conn.close()
            novel_public = dict(nov_row)
            novel_public.pop("user_id", None)  # the owner's id is a credential-grade value; never hand it to other callers
            self.send_json({
                "novel": novel_public,
                "volumes": volumes,
                "chapters": chapters,
                "progress": progress
            })
            return

        # 5. Get Chapter Content
        ch_match = re.match(r"^/api/chapters/([^/]+)$", path)
        if ch_match:
            chapter_id = ch_match.group(1)
            cur.execute("""
                SELECT c.*, v.title as volume_title, v.volume_number, n.title as novel_title
                FROM chapters c
                JOIN volumes v ON c.volume_id = v.id
                JOIN novels n ON c.novel_id = n.id
                WHERE c.id = ?
            """, (chapter_id,))
            ch_row = cur.fetchone()
            if not ch_row:
                self.send_json({"error": "Chapter not found"}, status=404)
                conn.close()
                return

            ch_dict = dict(ch_row)
            global_idx = ch_dict.get("global_index", 1)
            novel_id = ch_dict.get("novel_id")

            # Prev chapter
            cur.execute("""
                SELECT id, title, global_index FROM chapters
                WHERE novel_id = ? AND global_index < ?
                ORDER BY global_index DESC LIMIT 1
            """, (novel_id, global_idx))
            prev_row = cur.fetchone()
            ch_dict["prev_chapter"] = dict(prev_row) if prev_row else None

            cur.execute("""
                SELECT id, title, global_index FROM chapters
                WHERE novel_id = ? AND global_index > ?
                ORDER BY global_index ASC LIMIT 1
            """, (novel_id, global_idx))
            next_row = cur.fetchone()
            ch_dict["next_chapter"] = dict(next_row) if next_row else None

            conn.close()
            ch_dict["content_html"] = sanitize_html(ch_dict.get("content_html") or "")
            self.send_json(ch_dict)
            return

        # 6. Last Read Novel / Quick Resume Hero (Strictly User Scoped)
        if path == "/api/last-read":
            user_id = query.get("user_id", [""])[0]
            last_data = None

            if user_id:
                cur.execute("""
                    SELECT p.*, n.title as novel_title, n.cover_data, n.author as novel_author,
                           c.title as chapter_title, c.chapter_index, c.global_index as chapter_global_index,
                           v.title as volume_title, v.volume_number
                    FROM reading_progress p
                    JOIN novels n ON p.novel_id = n.id
                    JOIN chapters c ON p.chapter_id = c.id
                    LEFT JOIN volumes v ON p.volume_id = v.id
                    WHERE p.user_id = ?
                    ORDER BY p.updated_at DESC LIMIT 1
                """, (user_id,))
                last_row = cur.fetchone()
                if last_row:
                    last_data = dict(last_row)
                    last_data.pop("client_id", None)
                    last_data.pop("client_ts", None)

            if last_data:
                cur.execute("SELECT COUNT(*) as total_chapters FROM chapters WHERE novel_id = ?", (last_data["novel_id"],))
                tot_row = cur.fetchone()
                tot = tot_row["total_chapters"] if tot_row else 1
                g_idx = last_data.get("chapter_global_index") or 1
                s_pct = last_data.get("scroll_percent") or 0.0
                if tot > 0:
                    overall = ((g_idx - 1) + (s_pct / 100.0)) / float(tot) * 100.0
                    last_data["progress_overall_percent"] = round(min(100.0, max(0.0, overall)), 1)
                else:
                    last_data["progress_overall_percent"] = 0.0
            conn.close()
            self.send_json({"last_read": last_data})
            return

        # 7. Get Settings
        if path == "/api/settings":
            user_id = query.get("user_id", [""])[0]
            if not user_id:
                self.send_json({"settings": {}})
                conn.close()
                return
            cur.execute("SELECT * FROM user_settings WHERE user_id = ?", (user_id,))
            row = cur.fetchone()
            conn.close()
            self.send_json({"settings": dict(row) if row else {}})
            return

        # 8. Realistic Neural TTS Audio Stream with HTTP Range Support (Required for Safari & iOS)
        if path == "/api/tts/speak":
            text = query.get("text", [""])[0]
            voice = query.get("voice", ["en-US-BrianNeural"])[0]
            rate = query.get("rate", ["+0%"])[0]
            pitch = query.get("pitch", ["+0Hz"])[0]

            if not text:
                conn.close()
                self.send_json({"error": "text query param required"}, status=400)
                return
            if len(text) > 6000:
                conn.close()
                self.send_json({"error": "text too long"}, status=413)
                return

            # A line with nothing to say once cleaned ("…", a lone quote mark) is answered with a
            # short silence under the engine that was asked for: never an error, never a fallback.
            if not _speechclean.has_speech(normalize_text_for_narration(text)):
                conn.close()
                quiet = silence_wav()
                self.send_response(200)
                self.send_header("Content-Type", "audio/wav")
                self.send_header("Content-Length", str(len(quiet)))
                self.send_header("Cache-Control", "no-store")
                self.send_header("Access-Control-Allow-Origin", "*")
                self.send_header("Access-Control-Expose-Headers", "X-BYoB-Engine, X-BYoB-Fallback, Content-Range")
                self.send_header("X-BYoB-Engine", "kokoro" if query.get("engine", [""])[0] == "kokoro" else "edge")
                self.end_headers()
                self.wfile.write(quiet)
                return

            # engine=kokoro asks the PC first and quietly uses Edge if the PC does not answer, so a
            # paragraph never fails just because the PC went to sleep halfway through a chapter.
            audio_data = None
            engine_used = "edge"
            fallback_reason = ""
            line_deadline = None
            if query.get("engine", [""])[0] == "kokoro":
                wanted_by = query.get("user_id", [""])[0]
                info = kokoro_get(wanted_by)
                recently_down = bool(info) and kokoro_down_recently(wanted_by)
                if recently_down:
                    info = None  # it just failed to answer: straight to Edge, no new wait
                if info:
                    kvoice = query.get("kvoice", [voice])[0]
                    studio = kvoice.startswith("vs_")
                    line_deadline = (time.time() + STUDIO_LINE_BUDGET_SECONDS) if studio else None
                    # Studio renders slower than Kokoro (and ~25 s for its first line after a restart).
                    audio_data = fetch_kokoro_audio_retry(info, text, kvoice,
                                                          timeout=STUDIO_FIRST_ASK_SECONDS if studio else 20,
                                                          deadline=line_deadline)
                    if audio_data:
                        engine_used = "kokoro"
                    elif studio and not kokoro_down_recently(wanted_by):
                        # The new voice (VoiceStudio) is down but the PC may be up: use Kokoro for
                        # this paragraph. Labelled so the app does not store it under the new voice's key.
                        audio_data = fetch_kokoro_audio_retry(info, text, "am_michael",
                                                              deadline=line_deadline)
                        if audio_data:
                            engine_used = "kokoro-fallback"
                if engine_used == "kokoro-fallback":
                    fallback_reason = "new voice down, Kokoro used"
                elif engine_used != "kokoro":
                    fallback_reason = ("PC did not answer (recently down)" if recently_down
                                       else "PC did not answer" if info else "no PC")
                kokoro_note(wanted_by, "paragraph asked for the PC",
                            answer=("kokoro" if engine_used == "kokoro" else fallback_reason))
            edge_skipped = False
            if audio_data is None:
                if line_deadline is not None and line_deadline - time.time() < EDGE_MIN_ASK_SECONDS:
                    # Too little time left for Edge: answer now ("busy" to the phone) rather than
                    # let it give up at 50 s and mark the whole PC voice down.
                    edge_skipped = True
                else:
                    audio_data = synthesize_speech(text, voice, rate, pitch, deadline=line_deadline)
            conn.close()
            if not audio_data:
                self.send_json({"error": "Neural TTS temporarily busy" if edge_skipped else "Neural TTS unavailable"},
                               status=503,
                               # Out of time: the phone must not retry (each retry re-runs the whole Studio chain).
                               extra_headers={"X-BYoB-Out-Of-Time": "1",
                                              "Access-Control-Expose-Headers": "X-BYoB-Out-Of-Time"}
                               if edge_skipped else None)
                return
            self._tts_engine_used = engine_used
            # Never cache an Edge fallback under a ?engine=kokoro URL: Safari would replay Edge for 24h
            # even after the PC comes back.
            audio_cache_control = "no-store" if fallback_reason else "public, max-age=86400"

            total_len = len(audio_data)
            range_header = self.headers.get("Range")

            if range_header and range_header.startswith("bytes="):
                parts = range_header[6:].split(",")[0].split("-")
                try:
                    if parts[0] == "" and len(parts) > 1 and parts[1]:
                        # Suffix range: last N bytes
                        start = max(0, total_len - int(parts[1]))
                        end = total_len - 1
                    else:
                        start = int(parts[0]) if parts[0] else 0
                        end = int(parts[1]) if len(parts) > 1 and parts[1] else total_len - 1
                except ValueError:
                    start, end = 0, total_len - 1
                start = min(start, total_len - 1)
                end = min(max(end, start), total_len - 1)

                chunk = audio_data[start:end + 1]
                self.send_response(206)
                self.send_header("Content-Type", "audio/mpeg")
                self.send_header("Content-Range", f"bytes {start}-{end}/{total_len}")
                self.send_header("Content-Length", str(len(chunk)))
                self.send_header("Accept-Ranges", "bytes")
                self.send_header("Cache-Control", audio_cache_control)
                self.send_header("Access-Control-Allow-Origin", "*")
                self.send_header("Access-Control-Expose-Headers", "X-BYoB-Engine, X-BYoB-Fallback, Content-Range")
                self.send_header("X-BYoB-Engine", getattr(self, "_tts_engine_used", "edge"))
                if fallback_reason:
                    self.send_header("X-BYoB-Fallback", fallback_reason)
                self.end_headers()
                self.wfile.write(chunk)
            else:
                self.send_response(200)
                self.send_header("Content-Type", "audio/mpeg")
                self.send_header("Content-Length", str(total_len))
                self.send_header("Accept-Ranges", "bytes")
                self.send_header("Cache-Control", audio_cache_control)
                self.send_header("Access-Control-Allow-Origin", "*")
                self.send_header("Access-Control-Expose-Headers", "X-BYoB-Engine, X-BYoB-Fallback, Content-Range")
                self.send_header("X-BYoB-Engine", getattr(self, "_tts_engine_used", "edge"))
                if fallback_reason:
                    self.send_header("X-BYoB-Fallback", fallback_reason)
                self.end_headers()
                self.wfile.write(audio_data)
            return

        # 9. Realistic Neural Voices List
        if path == "/api/tts/voices":
            conn.close()
            self.send_json({"voices": BUILTIN_NEURAL_VOICES})
            return

        # 9b. Which voice engines the app can use right now. "edge" is always there; "kokoro" only
        # while Rocco's PC has checked in. The app reads this to decide what Auto does.
        if path == "/api/tts/engines":
            conn.close()
            asked_for = query.get("user_id", [""])[0]
            info = kokoro_get(asked_for)
            kokoro_note(asked_for, "asked",
                        build=query.get("build", [""])[0][:12],
                        answer="up" if info else "no PC",
                        age=(info or {}).get("age_seconds"),
                        agent=(self.headers.get("User-Agent") or "")[:80])
            engines = {
                "edge": {"available": True, "label": "Edge",
                         "description": "Microsoft cloud voices (always available)"},
                "kokoro": {
                    "available": bool(info),
                    "label": "Kokoro",
                    "description": "Your PC's graphics card, more natural narration",
                },
            }
            if info:
                # The PC's address and key never leave this server (2026-11-24). They used to be
                # handed to a device that could prove it owned the account, which put both into the
                # phone's JavaScript, its URLs and anything watching them. The app asks this server
                # for the audio instead, and this server is the only thing that knows where the PC is.
                # The two fields stay, always empty, so an app still running the old code reads them
                # as "no direct path" rather than breaking.
                engines["kokoro"].update({
                    "url": None,
                    "token": None,
                    "direct": False,
                    "device": info.get("device"),
                    "device_name": info.get("device_name"),
                    "version": info.get("version"),
                    "realtime_factor": info.get("realtime_factor"),
                    "age_seconds": info.get("age_seconds"),
                })
            self.send_json({"engines": engines, "stale_after_seconds": KOKORO_STALE_SECONDS},
                           extra_headers={"Cache-Control": "no-store"})
            return

        # 9c. What the voice has been doing, for the account that owns it. This is the answer to
        # "his phone says the PC is unreachable and the PC is fine": it shows whether the phone
        # asked at all, which build asked, what it was told, and when the PC last checked in.
        if path == "/api/tts/diag":
            conn.close()
            user_id = query.get("user_id", [""])[0]
            if not user_id or not database.user_exists(user_id) \
                    or not self.is_authorized(user_id, query.get("sync_key", [""])[0]):
                self.deny()
                return
            info = kokoro_get(user_id)
            with _KOKORO_LOCK:
                known = dict(_KOKORO_ENGINES.get(user_id) or {})
            self.send_json({
                "now": round(time.time(), 1),
                "boot_id": BOOT_ID,
                "asset_version": asset_version(),
                "pc": {
                    "live": bool(info),
                    "announced_at": known.get("announced_at"),
                    "age_seconds": (info or {}).get("age_seconds"),
                    "device": known.get("device"),
                    "version": known.get("version"),
                    "has_key": bool(kokoro_request_key(known)),
                },
                "stale_after_seconds": KOKORO_STALE_SECONDS,
                "diary": [e for e in _KOKORO_DIARY if e.get("user") == user_id[:24]],
            }, extra_headers={"Cache-Control": "no-store"})
            return

        # 10. Health Check (for Cloud Deployments: Render, Railway, Fly.io)
        if path in ("/health", "/api/health"):
            conn.close()
            self.send_json({"status": "healthy", "service": "byob", "version": APP_VERSION, "boot_id": BOOT_ID, "timestamp": time.time()})
            return

        # 11. Database Backup Export (Safeguard for Free Ephemeral Hosting)
        if path == "/api/backup":
            user_id = query.get("user_id", [""])[0]
            conn.close()
            if not user_id or user_id in ("universal_device_mirror", "default_user"):
                self.send_json({"error": "user_id required"}, status=400)
                return
            backup_data = database.export_backup_data(user_id, query.get("novel_id", [""])[0] or None)
            self.send_json(backup_data)
            return

        # Cheap account summary (no chapter text) for cross-device sync and the keeper
        if path == "/api/sync/state":
            user_id = query.get("user_id", [""])[0]
            conn.close()
            if not user_id or not database.user_exists(user_id):
                self.send_json({"boot_id": BOOT_ID, "version": APP_VERSION, "exists": False, "novels": [], "progress": [], "settings": {}})
                return
            state = database.sync_state(user_id)
            # unclaimed: the row was made on the fly after a restart and no sync key has claimed it yet. The keeper and
            # the app link again when they see it, which claims it and closes the window where it is open to anyone.
            self.send_json({"boot_id": BOOT_ID, "version": APP_VERSION, "exists": True,
                            "unclaimed": database.is_unclaimed(user_id), **state})
            return

        conn.close()
        self.send_json({"error": "Endpoint not found"}, status=404)

    def do_POST(self):
        parsed = urllib.parse.urlparse(self.path)
        path = parsed.path

        try:
            content_length = max(0, int(self.headers.get("Content-Length", 0)))
        except ValueError:
            content_length = 0
        MAX_UPLOAD_SIZE = 50 * 1024 * 1024  # 50MB limit safeguard
        if content_length > MAX_UPLOAD_SIZE:
            self.send_json({"error": "Payload exceeds 50MB upload limit. Upload files individually."}, status=413)
            return

        if path == "/api/upload":
            if self.rate_limited("upload"):
                return
            database.track_connections()
            try:
                self.handle_upload()
            except Exception:
                self.server_error("upload")
            finally:
                database.release_connections()
            return

        if content_length > LARGE_BODY_LIMITS.get(path, MAX_JSON_BODY):
            # Read off (and discard) a modest oversized body so the client sees our 413 instead of a broken pipe
            remaining = content_length if content_length <= 10 * 1024 * 1024 else 0
            while remaining > 0:
                chunk = self.rfile.read(min(65536, remaining))
                if not chunk:
                    break
                remaining -= len(chunk)
            self.close_connection = True
            self.send_json({"error": "Request body too large"}, status=413)
            return

        try:
            post_data = self.rfile.read(content_length) if content_length > 0 else b"{}"
        except (socket.timeout, OSError):
            self.close_connection = True
            return  # the client stopped sending; nobody is left to answer
        body = parse_json_body(post_data)
        if not isinstance(body, dict):
            body = {}

        database.track_connections()
        try:
            if path == "/api/auth/register-device" and self.rate_limited("register"):
                return
            if path == "/api/restore" and self.rate_limited("restore"):
                return
            if path == "/api/tts/engine" and self.rate_limited("engine"):
                return
            if path == "/api/tts/prefetch" and self.rate_limited("tts"):
                return
            if path == "/api/tts/log" and self.rate_limited("engine"):
                return
            if path in ("/api/restore", "/api/tts/log", "/api/devices/unlink", "/api/novels/cover", "/api/novels/clean-text", "/api/novels/rechapter") or path.startswith("/api/novels/delete"):
                strict = path not in ("/api/restore", "/api/tts/log")
                if not self.is_authorized(body.get("user_id"), body.get("sync_key"), strict=strict):
                    self.deny()
                    return
            if path in ("/api/progress", "/api/settings") and not self.progress_writes_open():
                # Writes to a reading spot or settings need the device token (or sync key) of that account.
                # A progress save with no user id is the shared "guest" spot: it has no owner to prove.
                target = body.get("user_id") or ("guest" if path == "/api/progress" else None)
                if target and target != "guest" and not self.is_authorized(target, body.get("sync_key")):
                    self.deny()
                    return
            self.handle_api_post(path, body)
        except Exception:
            self.server_error("POST")
        finally:
            database.release_connections()

    def handle_api_post(self, path, body):
        import secrets
        conn = database.get_db()
        cur = conn.cursor()

        # 0. The PC says where its Kokoro voice can be reached (or that it is going away), and hands
        # over the key its voice server wants. The announcement has to prove itself first: either it
        # owns the account (sync key, or a device registered to it) or it carries KOKORO_KEY when one
        # is set here. Either way a stranger cannot point the app at a machine of their own, and
        # neither route needs anything configured by hand.
        # An empty url withdraws it and the app falls back to Edge immediately.
        if path == "/api/tts/engine":
            user_id = (body.get("user_id") or "").strip()
            conn.close()
            if not user_id:
                self.send_json({"error": "user_id required"}, status=400)
                return
            given = (self.headers.get("X-Kokoro-Key") or "").strip()
            has_server_key = bool(KOKORO_KEY) and hmac.compare_digest(
                given.encode("utf-8"), KOKORO_KEY.encode("utf-8"))
            sync_key = body.get("sync_key")
            # The app asks for the voice under the account id the server gave it, which is derived
            # from the sync key. The PC announces under the id written in its own config file. Those
            # are the same today and would be a silent, unfindable outage if they ever drifted, so
            # the voice also goes under the account the sync key owns (2026-11-25). Holding that key
            # proves that account; the config id itself is only used when the caller proves it too
            # (strict: an id the server lost or holds unclaimed is not open to anyone who names it).
            also = database.account_id_for_sync_key(sync_key)
            for_id = has_server_key or self.is_authorized(user_id, sync_key, strict=True)
            if not for_id and not also:
                # 401 when a key was offered and did not match, 403 when none was offered at all:
                # the PC's log then says which of the two went wrong.
                if given or KOKORO_KEY:
                    self.send_json({"error": "a key is required"}, status=401)
                else:
                    self.send_json({"error": "not authorized for this account"}, status=403)
                return
            url = (body.get("url") or "").strip()
            if not url:
                kokoro_set(user_id if for_id else also, None)
                self.send_json({"ok": True, "registered": False})
                return
            if not url.startswith("https://") or len(url) > 300:
                self.send_json({"error": "url must be https"}, status=400)
                return
            token = str(body.get("token") or "").strip()[:200]
            if not token and not KOKORO_KEY:
                # Nothing to lock the PC with: registering it would put a voice in the app that
                # answers 401 to every paragraph. Refuse instead, so the app stays on Edge.
                self.send_json({"error": "a key is required"}, status=401)
                return
            info = {
                "url": url.rstrip("/"),
                "token": token,
                "device": str(body.get("device") or "")[:20],
                "device_name": str(body.get("device_name") or "PC")[:60],
                "version": str(body.get("version") or "")[:40],
                "realtime_factor": body.get("realtime_factor"),
            }
            if for_id:
                kokoro_set(user_id, dict(info))
            if also and also != user_id:
                kokoro_set(also, dict(info))
            kokoro_note(user_id if for_id else also, "PC checked in", device=info["device"], also=also)
            self.send_json({"ok": True, "registered": True,
                            "stale_after_seconds": KOKORO_STALE_SECONDS})
            return

        # 0b. The app says which paragraphs are coming so the PC can render them ahead. It goes
        # through here because only this server knows where the PC is and holds its key.
        # 0b. The phone's own read-aloud log (why it paused, stopped or skipped), into the same diary
        # /api/tts/diag reads, so a stop in the background can be explained afterwards (2026-11-25).
        if path == "/api/tts/log":
            conn.close()
            user_id = (body.get("user_id") or "").strip()
            lines = [ln[:300] for ln in (body.get("lines") or []) if isinstance(ln, str) and ln.strip()][-40:]
            for ln in lines:
                kokoro_note(user_id, "client", line=ln, build=str(body.get("build") or "")[:16])
            self.send_json({"ok": True, "saved": len(lines)})
            return

        if path == "/api/tts/prefetch":
            conn.close()
            info = kokoro_get((body.get("user_id") or "").strip())
            if not info:
                self.send_json({"ok": False, "reason": "no PC voice right now"})
                return
            texts = [t.strip() for t in (body.get("texts") or [])
                     if isinstance(t, str) and t.strip()]
            texts = [t[:6000] for t in texts[:60]]
            if not texts:
                self.send_json({"ok": True, "queued": 0})
                return
            res = kokoro_prefetch(info, texts, body.get("voice") or "")
            self.send_json({"ok": bool(res), "queued": (res or {}).get("queued", 0),
                            "pending": (res or {}).get("pending", 0)})
            return

        # 1. Register Device / Sync Profile (High-Entropy Cryptographic Keys)
        if path == "/api/auth/register-device":
            sync_key = body.get("sync_key", "").strip().upper()
            device_token = body.get("device_token", "").strip() or f"dev_{secrets.token_hex(16)}"
            device_name = body.get("device_name", "Web Browser").strip()
            requested_user_id = body.get("user_id", "").strip()
            user_agent = self.headers.get("User-Agent", "")
            remember = bool(body.get("remember", True))

            # When a visitor opens the plain link for the first time without a sync key,
            # generate an isolated profile so they get their own fresh library
            if not sync_key or sync_key in ("OFFLINE", "DEFAULT_READER") or database.is_placeholder_key(sync_key):
                import hashlib
                sync_key = f"READER-{secrets.token_hex(6).upper()}"
                det_hash = hashlib.sha256(sync_key.encode("utf-8")).hexdigest()[:12]
                requested_user_id = f"usr_{det_hash}"

            user_id = database.get_or_create_user(sync_key, requested_user_id=requested_user_id)
            database.register_device(user_id, device_token, device_name, user_agent, remember)

            # Get user settings
            cur.execute("SELECT * FROM user_settings WHERE user_id = ?", (user_id,))
            s_row = cur.fetchone()
            settings = dict(s_row) if s_row else {}

            conn.close()
            self.send_json({
                "success": True,
                "user_id": user_id,
                "sync_key": sync_key,
                "device_token": device_token,
                "device_name": device_name,
                "is_remembered": remember,
                "settings": settings
            })
            return

        # 2. Unlink Device
        if path == "/api/devices/unlink":
            user_id = body.get("user_id")
            device_token = body.get("device_token")
            if user_id and device_token:
                database.unlink_device(user_id, device_token)
            conn.close()
            self.send_json({"success": True})
            return

        # 3. Save Reading Progress (Exact paragraph and scroll percent)
        if path == "/api/progress":
            user_id = body.get("user_id") or "guest"
            novel_id = body.get("novel_id")
            volume_id = body.get("volume_id")
            chapter_id = body.get("chapter_id")
            try:
                paragraph_index = max(0, min(int(body.get("paragraph_index", 0)), 10_000_000))
                scroll_percent = float(body.get("scroll_percent", 0.0))
                if scroll_percent != scroll_percent:  # NaN
                    raise ValueError("scroll_percent")
                scroll_percent = max(0.0, min(scroll_percent, 100.0))
            except (TypeError, ValueError):
                self.send_json({"error": "paragraph_index and scroll_percent must be numbers"}, status=400)
                conn.close()
                return

            if not all(isinstance(v, str) for v in (user_id, novel_id, chapter_id) if v is not None) or not novel_id or not chapter_id:
                self.send_json({"error": "Missing novel_id or chapter_id"}, status=400)
                conn.close()
                return

            # A novel this server no longer has (free hosting resets its database) cannot hold progress; saying so
            # beats failing a foreign key halfway through a write.
            cur.execute("SELECT 1 FROM chapters WHERE id = ? AND novel_id = ?", (chapter_id, novel_id))
            if not cur.fetchone():
                self.send_json({"error": "Chapter not found on this server", "missing": True}, status=404)
                conn.close()
                return

            # The chapter's own volume always wins. The app sends "vol_default" when it does not know the volume, and
            # trusting that made a phantom empty "Volume 1" row (12-11 audit) and a spot pointing at the wrong volume.
            cur.execute("SELECT volume_id FROM chapters WHERE id = ?", (chapter_id,))
            row = cur.fetchone()
            if row and row[0]:
                volume_id = row[0]
            elif not volume_id:
                volume_id = "vol_default"

            # Ensure volume row exists to satisfy relational consistency
            cur.execute("SELECT id FROM volumes WHERE id = ?", (volume_id,))
            if not cur.fetchone():
                cur.execute("INSERT OR IGNORE INTO volumes (id, novel_id, volume_number, title, file_name, created_at) VALUES (?, ?, 1, 'Volume 1', 'default.epub', ?)", (volume_id, novel_id, time.time()))
                conn.commit()

            database.ensure_user_exists(user_id)
            now = time.time()
            prog_id = f"prog_{uuid.uuid4().hex[:12]}"

            # Saves can reach the server out of order (slow cell signal, offline queue replays). The client stamps each
            # save; a save older than one already stored from the same client is dropped instead of overwriting it.
            client_id = body.get("client_id")
            client_id = str(client_id)[:64] if client_id else None
            try:
                client_ts = float(body["client_ts"]) if body.get("client_ts") is not None else None
            except (TypeError, ValueError):
                client_ts = None
            if client_ts is None:
                client_id = None
            # Devices stamp each save with the time it was made (ms). Using that time, not arrival time, means a save
            # queued offline on the phone cannot overwrite a newer place saved meanwhile on the computer.
            future_limit_ms = (now + 120) * 1000
            # Clock skew: a device that sends its own clock at send time (client_now, ms) lets us shift the save's
            # stamp into server time (server_now - client_now), so a fast or slow clock cannot beat a real newer save,
            # and a queued old save keeps its true age. Old clients send none and behave as before. Junk is ignored.
            skew_ms = None
            try:
                client_now = float(body["client_now"]) if body.get("client_now") is not None else None
            except (TypeError, ValueError):
                client_now = None
            if (client_now is not None and client_now == client_now and abs(client_now) != float("inf")
                    and abs(now * 1000 - client_now) < 400 * 86400 * 1000):
                skew_ms = now * 1000 - client_now
            refuse_if_row = False
            if client_ts is not None and skew_ms is not None and client_ts == client_ts and abs(client_ts) != float("inf"):
                # client_ts stays as the device's own stamp (it only orders that device's saves); updated_at is server time
                adjusted = client_ts + skew_ms
                if (now - 45 * 86400) * 1000 < adjusted <= now * 1000:
                    now = adjusted / 1000.0
                else:
                    # Over 45 days old, or stamped after its own send time (clock corrected while offline): its true
                    # age is unknown, so arrival time would beat newer saves from other devices. It may fill an empty
                    # slot, but never replaces a stored place.
                    refuse_if_row = True
            elif client_ts is not None and (now - 45 * 86400) * 1000 < client_ts < future_limit_ms:
                now = client_ts / 1000.0
            elif client_ts is not None and client_ts >= future_limit_ms:
                # A stamp from the future (clock a day ahead, junk like 1e300) must not be stored: every later,
                # correct save from that device would then look older than it and be dropped for good. A clock that
                # runs behind is fine: its stamps still order that device's own saves.
                client_id = client_ts = None

            if refuse_if_row:
                cur.execute("SELECT updated_at FROM reading_progress WHERE user_id = ? AND novel_id = ?", (user_id, novel_id))
                existing = cur.fetchone()
                if existing:
                    print(f"[progress] refused a queued save with an unusable stamp for {novel_id}; kept the stored place")
                    conn.close()
                    self.send_json({"success": True, "updated_at": existing[0], "applied": False})
                    return

            cur.execute("""
                INSERT INTO reading_progress (id, user_id, novel_id, volume_id, chapter_id, paragraph_index, scroll_percent, updated_at, client_id, client_ts)
                VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                ON CONFLICT(user_id, novel_id) DO UPDATE SET
                    volume_id = excluded.volume_id,
                    chapter_id = excluded.chapter_id,
                    paragraph_index = excluded.paragraph_index,
                    scroll_percent = excluded.scroll_percent,
                    updated_at = excluded.updated_at,
                    client_id = excluded.client_id,
                    client_ts = excluded.client_ts
                WHERE (reading_progress.updated_at IS NULL
                       OR excluded.updated_at >= reading_progress.updated_at)
                  AND NOT COALESCE(excluded.client_id = reading_progress.client_id
                                   AND excluded.client_ts < reading_progress.client_ts
                                   AND reading_progress.client_ts < ?, 0)
            """, (prog_id, user_id, novel_id, volume_id, chapter_id, paragraph_index, scroll_percent, now, client_id, client_ts,
                  future_limit_ms))
            applied = cur.rowcount != 0
            if not applied:
                cur.execute("SELECT updated_at FROM reading_progress WHERE user_id = ? AND novel_id = ?", (user_id, novel_id))
                row = cur.fetchone()
                now = row[0] if row else now
            conn.commit()
            conn.close()
            self.send_json({"success": True, "updated_at": now, "applied": applied})
            return

        # 4. Save Settings
        if path == "/api/settings":
            user_id = body.get("user_id")
            if not user_id:
                self.send_json({"error": "user_id required"}, status=400)
                conn.close()
                return

            database.ensure_user_exists(user_id)

            theme = body.get("theme", "monochrome-dark")
            font_family = body.get("font_family", "times")
            try:
                font_size = int(body.get("font_size", 19))
                line_height = float(body.get("line_height", 1.85))
                auto_scroll_speed = int(body.get("auto_scroll_speed", 35))
                tts_rate = float(body.get("tts_rate", 1.0))
                tts_pitch = float(body.get("tts_pitch", 0.0))
            except (TypeError, ValueError):
                self.send_json({"error": "Settings contain a value that is not a number"}, status=400)
                conn.close()
                return
            content_width = body.get("content_width", "normal")
            tts_voice = body.get("tts_voice", "en-US-JennyNeural")
            library_view_mode = body.get("library_view_mode", "tile")
            library_sort_by = body.get("library_sort_by", "last_read")
            now = time.time()
            # Newest change wins across devices: a device sends when the change was made; an older change is refused
            try:
                client_updated = float(body.get("client_updated_at")) if body.get("client_updated_at") is not None else None
            except (TypeError, ValueError):
                client_updated = None
            if client_updated is not None:
                client_updated = min(client_updated, now)
                cur.execute("SELECT * FROM user_settings WHERE user_id = ?", (user_id,))
                cur_row = cur.fetchone()
                if cur_row and (cur_row["updated_at"] or 0) > client_updated:
                    conn.close()
                    self.send_json({"success": True, "applied": False, "settings": dict(cur_row), "updated_at": cur_row["updated_at"]})
                    return
                now = client_updated
            known = {"user_id", "theme", "font_family", "font_size", "line_height", "content_width", "auto_scroll_speed", "tts_voice",
                     "tts_rate", "tts_pitch", "library_view_mode", "library_sort_by", "updated_at", "client_updated_at", "extra_json", "sync_key"}
            extra = {k: v for k, v in body.items() if k not in known and isinstance(v, (str, int, float, bool)) and len(str(v)) < 200}
            extra_json = json.dumps(dict(list(extra.items())[:60]))

            cur.execute("""
                INSERT INTO user_settings (user_id, theme, font_family, font_size, line_height, content_width, auto_scroll_speed, tts_voice, tts_rate, tts_pitch, library_view_mode, library_sort_by, extra_json, updated_at)
                VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                ON CONFLICT(user_id) DO UPDATE SET
                    theme = excluded.theme,
                    font_family = excluded.font_family,
                    font_size = excluded.font_size,
                    line_height = excluded.line_height,
                    content_width = excluded.content_width,
                    auto_scroll_speed = excluded.auto_scroll_speed,
                    tts_voice = excluded.tts_voice,
                    tts_rate = excluded.tts_rate,
                    tts_pitch = excluded.tts_pitch,
                    library_view_mode = excluded.library_view_mode,
                    library_sort_by = excluded.library_sort_by,
                    extra_json = excluded.extra_json,
                    updated_at = excluded.updated_at
            """, (user_id, theme, font_family, font_size, line_height, content_width, auto_scroll_speed, tts_voice, tts_rate, tts_pitch, library_view_mode, library_sort_by, extra_json, now))
            conn.commit()
            conn.close()
            self.send_json({"success": True, "applied": True, "updated_at": now})
            return

        # 5. Delete Novel (Strictly User Scoped)
        if path.startswith("/api/novels/delete"):
            novel_id = body.get("novel_id")
            user_id = body.get("user_id")
            if novel_id and user_id:
                cur.execute("DELETE FROM novels WHERE id = ? AND user_id = ?", (novel_id, user_id))
                cur.execute("UPDATE users SET demo_seeded = 1 WHERE id = ?", (user_id,))
                conn.commit()
            elif novel_id:
                conn.close()
                self.send_json({"error": "user_id required"}, status=400)
                return
            conn.close()
            self.send_json({"success": True})
            return

        # 6. Restore Database from Backup (Safeguard for Free Cloud Hosting)
        if path == "/api/restore":
            user_id = body.get("user_id")
            sync_key = body.get("sync_key")
            backup_data = body.get("backup_data")
            conn.close()
            if not user_id or not backup_data:
                self.send_json({"error": "user_id and backup_data required"}, status=400)
                return
            try:
                res = database.import_backup_data(backup_data, user_id, sync_key=sync_key)
                self.send_json({"success": True, **res})
            except Exception:
                traceback.print_exc()
                self.send_json({"error": "Restore failed. The backup file may be damaged."}, status=500)
            return

        # 7. Update Novel Cover Image
        if path == "/api/novels/cover":
            novel_id = body.get("novel_id")
            user_id = body.get("user_id") or "guest"
            cover_data = body.get("cover_data")
            conn.close()
            if not novel_id or not cover_data:
                self.send_json({"error": "novel_id and cover_data are required"}, status=400)
                return
            if not database.is_valid_cover_data(cover_data):
                self.send_json({"error": "cover_data must be a base64 image data URL under 6MB"}, status=400)
                return
            updated = database.update_novel_cover(novel_id, user_id, cover_data)
            self.send_json({"success": True, "updated": updated, "size_bytes": len(cover_data)})
            return

        # 8. De-obfuscate / Clean Dotted Censored Words
        if path == "/api/novels/clean-text":
            novel_id = body.get("novel_id")
            user_id = body.get("user_id")
            conn.close()
            if not novel_id or not user_id:
                self.send_json({"error": "novel_id and user_id are required"}, status=400)
                return
            res = database.clean_novel_obfuscation(novel_id, user_id)
            self.send_json(res)
            return

        # 9. Fix chapter breaks (fold page-split entries into real chapters)
        if path == "/api/novels/rechapter":
            novel_id = body.get("novel_id")
            user_id = body.get("user_id")
            conn.close()
            if not novel_id or not user_id:
                self.send_json({"error": "novel_id and user_id are required"}, status=400)
                return
            res = database.rechapter_novel(novel_id, user_id)
            self.send_json(res, status=200 if res.get("success") else 404)
            return

        conn.close()
        self.send_json({"error": "Endpoint not found"}, status=404)

    def handle_upload(self):
        # Parse multipart/form-data
        content_type = self.headers.get("Content-Type", "")
        if "multipart/form-data" not in content_type:
            self.send_json({"error": "Expected multipart/form-data"}, status=400)
            return

        # Use cgi.FieldStorage to extract uploaded files and fields
        environ = {
            'REQUEST_METHOD': 'POST',
            'CONTENT_TYPE': content_type,
            'CONTENT_LENGTH': self.headers.get('Content-Length', '0')
        }
        if cgi is not None:
            fs = cgi.FieldStorage(fp=self.rfile, headers=self.headers, environ=environ)
        else:
            import multipart_compat
            try:
                fs = multipart_compat.parse_multipart(
                    self.rfile, content_type, int(environ['CONTENT_LENGTH'] or 0))
            except ValueError:
                self.send_json({"error": "Malformed multipart upload"}, status=400)
                return

        user_id = fs.getvalue("user_id")
        if not user_id or not isinstance(user_id, str):
            self.send_json({"error": "user_id is required"}, status=400)
            return
        sync_key_field = fs.getvalue("sync_key")
        if not self.is_authorized(user_id, sync_key_field if isinstance(sync_key_field, str) else None):
            self.deny()
            return

        database.ensure_user_exists(user_id)

        novel_id = fs.getvalue("novel_id") or fs.getvalue("target_novel_id")  # Optional: add to existing novel series
        custom_series_title = fs.getvalue("series_title")

        # Collect files
        file_items = []
        if "files" in fs:
            items = fs["files"]
            if not isinstance(items, list):
                items = [items]
            for it in items:
                if it.filename:
                    file_items.append(it)
        elif "file" in fs:
            items = fs["file"]
            if not isinstance(items, list):
                items = [items]
            for it in items:
                if it.filename:
                    file_items.append(it)

        if not file_items:
            self.send_json({"error": "No EPUB or PDF files provided"}, status=400)
            return
        if len(file_items) > MAX_UPLOAD_FILES:
            self.send_json({"error": f"Too many files in one upload (limit {MAX_UPLOAD_FILES})"}, status=413)
            return

        # Determine client requested file order if provided
        file_order_raw = fs.getvalue("file_order")
        order_map = {}
        if file_order_raw:
            try:
                order_list = json.loads(file_order_raw) if isinstance(file_order_raw, str) else file_order_raw
                if isinstance(order_list, list):
                    order_map = {name: idx for idx, name in enumerate(order_list)}
            except Exception:
                order_map = {}

        def natural_sort_key(s):
            return [int(text) if text.isdigit() else text.lower() for text in re.split(r'(\d+)', s or '')]

        def file_item_sort_key(it):
            fname = it.filename or ''
            if fname in order_map:
                return (0, order_map[fname])
            v_num = epub_parser.detect_volume_number(fname, '')
            return (1, v_num if v_num is not None else 9999, natural_sort_key(fname))

        file_items.sort(key=file_item_sort_key)

        conn = database.get_db()
        cur = conn.cursor()
        now = time.time()
        import gc

        # Determine novel
        novel_title = None
        if novel_id:
            cur.execute("SELECT * FROM novels WHERE id = ? AND user_id = ?", (novel_id, user_id))
            target_novel = cur.fetchone()
            if not target_novel:
                self.send_json({"error": "Target novel not found"}, status=404)
                conn.close()
                return
            novel_title = target_novel["title"]

        cur.execute("SELECT COUNT(*) as v_count FROM volumes WHERE novel_id = ?", (novel_id or '',))
        v_count_row = cur.fetchone()
        existing_vol_count = v_count_row["v_count"] if v_count_row else 0

        existing_vol_ch_nums = set()
        existing_norm_titles = {}  # n_title -> volume_id
        existing_fingerprints = set()

        if novel_id:
            cur.execute("SELECT id, volume_id, chapter_index, global_index, title, SUBSTR(content_html, 1, 1500) as sample_html FROM chapters WHERE novel_id = ?", (novel_id,))
            for ech in cur.fetchall():
                ech_vol_id = ech["volume_id"]
                ech_title = ech["title"]
                c_num = epub_parser.extract_chapter_number(ech_title)
                if c_num is not None:
                    existing_vol_ch_nums.add((ech_vol_id, c_num))
                n_title = epub_parser.normalize_title(ech_title)
                if n_title:
                    existing_norm_titles[n_title] = ech_vol_id
                fp = epub_parser.compute_chapter_fingerprint(ech["sample_html"])
                if fp and len(fp) >= 30:
                    existing_fingerprints.add(fp)

        volumes_added = 0
        chapters_added = 0
        duplicates_skipped = 0

        # Stream & parse each file one-by-one to keep memory usage under 512MB Render limit
        for it in file_items:
            fname = it.filename
            data = it.file.read()
            try:
                if fname.lower().endswith('.pdf'):
                    parsed_res = pdf_parser.parse_single_pdf(data, fname)
                else:
                    parsed_res = epub_parser.parse_single_epub(data, fname)
            except Exception:
                conn.close()
                self.send_json({"error": f"Could not read {fname}. Make sure it is a valid EPUB or PDF."}, status=400)
                return
            finally:
                del data

            meta = parsed_res['metadata']
            ch_list = parsed_res['chapters']

            # If creating a new novel, initialize it from first file
            if not novel_id:
                if custom_series_title and custom_series_title.strip():
                    novel_title = custom_series_title.strip()
                else:
                    novel_title = epub_parser.extract_base_novel_title(meta['title'], fname)

                novel_id = f"nov_{uuid.uuid4().hex[:12]}"
                cover_data = meta.get('cover_data')
                if not database.is_valid_cover_data(cover_data):
                    cover_data = None
                cur.execute("""
                    INSERT INTO novels (id, title, author, description, cover_data, user_id, created_at, updated_at)
                    VALUES (?, ?, ?, ?, ?, ?, ?, ?)
                """, (
                    novel_id,
                    novel_title,
                    meta.get('author', 'Unknown Author'),
                    meta.get('description', ''),
                    cover_data,
                    user_id,
                    now,
                    now
                ))

            v_num = existing_vol_count + volumes_added + 1
            vol_id = f"vol_{uuid.uuid4().hex[:12]}"
            raw_title = meta.get('title') or fname
            v_title = f"Volume {v_num}: {raw_title}" if "volume" not in raw_title.lower() else raw_title

            cur.execute("""
                INSERT INTO volumes (id, novel_id, volume_number, title, file_name, total_chapters, created_at)
                VALUES (?, ?, ?, ?, ?, ?, ?)
            """, (vol_id, novel_id, v_num, v_title, fname, len(ch_list), now))

            for ch in ch_list:
                ch_num = epub_parser.extract_chapter_number(ch["title"])
                ch_norm_title = epub_parser.normalize_title(ch["title"])
                ch_fp = epub_parser.compute_chapter_fingerprint(ch["content_html"])

                is_duplicate = False
                if ch_fp and len(ch_fp) >= 30 and ch_fp in existing_fingerprints:
                    is_duplicate = True
                elif ch_norm_title and ch_norm_title in existing_norm_titles:
                    prev_vol_id = existing_norm_titles[ch_norm_title]
                    is_generic = bool(re.match(r'^(?:chapter|ch|c)[\s._-]*\d+$', ch_norm_title, re.I))
                    if not is_generic:
                        is_duplicate = True
                    elif prev_vol_id == vol_id:
                        is_duplicate = True
                elif ch_num is not None and (vol_id, ch_num) in existing_vol_ch_nums:
                    is_duplicate = True

                if is_duplicate:
                    duplicates_skipped += 1
                    continue

                ch_id = f"ch_{uuid.uuid4().hex[:12]}"
                cur.execute("""
                    INSERT INTO chapters (id, novel_id, volume_id, chapter_index, global_index, title, content_html, word_count)
                    VALUES (?, ?, ?, ?, ?, ?, ?, ?)
                """, (
                    ch_id,
                    novel_id,
                    vol_id,
                    ch['chapter_index'],
                    999999,
                    ch['title'],
                    ch['content_html'],
                    ch['word_count']
                ))
                if ch_num is not None:
                    existing_vol_ch_nums.add((vol_id, ch_num))
                if ch_norm_title:
                    existing_norm_titles[ch_norm_title] = vol_id
                if ch_fp and len(ch_fp) >= 30:
                    existing_fingerprints.add(ch_fp)

                chapters_added += 1

            volumes_added += 1

            del parsed_res
            del ch_list
            gc.collect()

        # Re-sequence all chapters for this novel to ensure clean, strictly continuous global_index 1..N
        cur.execute("""
            SELECT c.id, c.title, c.chapter_index, c.volume_id, v.volume_number, c.rowid
            FROM chapters c
            LEFT JOIN volumes v ON c.volume_id = v.id
            WHERE c.novel_id = ?
            ORDER BY v.volume_number ASC, c.rowid ASC
        """, (novel_id,))
        all_novel_chapters = [dict(r) for r in cur.fetchall()]

        def chapter_sort_key(item):
            v_num = item.get("volume_number") or 1
            c_num = epub_parser.extract_chapter_number(item["title"])
            rowid = item.get("rowid") or 0
            if c_num is not None:
                return (v_num, 0, c_num, rowid)
            return (v_num, 1, rowid)

        all_novel_chapters.sort(key=chapter_sort_key)

        for new_global_idx, ch_row in enumerate(all_novel_chapters, start=1):
            cur.execute("UPDATE chapters SET global_index = ? WHERE id = ?", (new_global_idx, ch_row["id"]))

        # Update each volume's total_chapters to match non-duplicate count
        cur.execute("""
            UPDATE volumes
            SET total_chapters = (SELECT COUNT(*) FROM chapters WHERE volume_id = volumes.id)
            WHERE novel_id = ?
        """, (novel_id,))

        # Initialize progress if novel has none
        cur.execute("SELECT id FROM reading_progress WHERE novel_id = ? AND user_id = ?", (novel_id, user_id))
        if not cur.fetchone():
            cur.execute("SELECT id, volume_id FROM chapters WHERE novel_id = ? ORDER BY global_index ASC LIMIT 1", (novel_id,))
            first_c = cur.fetchone()
            if first_c:
                cur.execute("""
                    INSERT INTO reading_progress (id, user_id, novel_id, volume_id, chapter_id, paragraph_index, scroll_percent, updated_at)
                    VALUES (?, ?, ?, ?, ?, ?, ?, ?)
                """, (f"prog_{uuid.uuid4().hex[:12]}", user_id, novel_id, first_c["volume_id"], first_c["id"], 0, 0.0, now))

        conn.commit()
        conn.close()

        self.send_json({
            "success": True,
            "novel_id": novel_id,
            "novel_title": novel_title,
            "volumes_added": volumes_added,
            "chapters_added": chapters_added,
            "duplicates_skipped": duplicates_skipped,
            "total_chapters": len(all_novel_chapters)
        })

class ThreadedHTTPServer(socketserver.ThreadingMixIn, http.server.HTTPServer):
    daemon_threads = True
    allow_reuse_address = True
    # Up to 40 requests run at once. A request that finds every slot busy waits in its own thread for up
    # to SLOT_WAIT_SECONDS instead of being refused on the spot: a Kokoro paragraph holds a slot for the
    # whole Render -> Cloudflare -> PC trip, and an instant 503 made the phone think the PC was down and
    # switch to Edge mid-chapter (the "worse voice after 9 minutes" bug). Only when even the waiting room
    # (MAX_WAITING) is full, or the wait runs out, does a request get the 503.
    MAX_RUNNING = 40
    MAX_WAITING = 120
    SLOT_WAIT_SECONDS = 6.0   # under the phone's 12 s relay timeout, so a busy answer arrives before it gives up
    _thread_semaphore = threading.Semaphore(MAX_RUNNING)
    _waiting_semaphore = threading.Semaphore(MAX_WAITING)

    @staticmethod
    def _send_busy(request):
        try:
            request.sendall(b"HTTP/1.1 503 Service Unavailable\r\nRetry-After: 1\r\nX-BYoB-Busy: 1\r\nContent-Type: text/plain\r\nContent-Length: 26\r\nConnection: close\r\n\r\nServer temporarily loaded.")
        except Exception:
            pass

    def process_request(self, request, client_address):
        if not self._waiting_semaphore.acquire(blocking=False):
            self._send_busy(request)
            self.shutdown_request(request)
            return
        try:
            super().process_request(request, client_address)
        except Exception:
            self._waiting_semaphore.release()
            raise

    def process_request_thread(self, request, client_address):
        try:
            if not self._thread_semaphore.acquire(timeout=self.SLOT_WAIT_SECONDS):
                self._send_busy(request)
                self.shutdown_request(request)
                return
            try:
                super().process_request_thread(request, client_address)
            finally:
                self._thread_semaphore.release()
        finally:
            self._waiting_semaphore.release()

    def handle_error(self, request, client_address):
        if isinstance(sys.exc_info()[1], CLIENT_GONE):
            print(f"[http] client went away ({type(sys.exc_info()[1]).__name__})")
            return
        super().handle_error(request, client_address)

    def server_bind(self):
        import socket as s
        self.socket.setsockopt(s.SOL_SOCKET, s.SO_REUSEADDR, 1)
        if hasattr(s, 'SO_REUSEPORT'):
            try:
                self.socket.setsockopt(s.SOL_SOCKET, s.SO_REUSEPORT, 1)
            except Exception:
                pass
        super().server_bind()

def run(port=PORT, host="0.0.0.0"):
    database.init_db()
    os.makedirs(PUBLIC_DIR, exist_ok=True)
    with ThreadedHTTPServer((host, port), NovelReaderHandler) as httpd:
        print(f"=== BYoB · Bring Your Own Books Server ===")
        print(f"Server running at: http://{host}:{port}")
        try:
            httpd.serve_forever()
        except KeyboardInterrupt:
            print("Server shutting down.")

if __name__ == "__main__":
    run()
