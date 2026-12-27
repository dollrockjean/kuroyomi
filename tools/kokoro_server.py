"""BYoB Kokoro voice server: runs on Rocco's PC graphics card and speaks paragraphs as MP3.

Why it exists: Edge TTS is free but unofficial and a bit flat over hours. Kokoro-82M is an open model
that sounds more like a narrator and costs nothing to run here. The reader app asks this server first
and falls straight back to Edge (through Render) whenever the PC is off, asleep or slow.

What it does
  GET  /health                      -> {"ok": true, "device": "cuda", "voices": [...], ...}
  GET  /tts?text=&voice=&pitch=     -> audio/mpeg, Content-Length, byte ranges (iOS Safari needs both)
  POST /prefetch {"texts": [...]}   -> renders those paragraphs into the cache in the background, returns at once
  GET  /voices                      -> the narrator voices worth offering

Nothing else exists: there is no route that reads a file, runs a command or changes a setting, and
every one of the four needs the shared key in an X-BYoB-Token header or answers 401. The key is in
the supervisor's config file on this PC and in the BYoB server's environment, never in the app's
JavaScript and never in the repo. The socket is bound to 127.0.0.1, so the Cloudflare tunnel is the
only way in, and each route has a per-minute ceiling (429 over it) so a leaked key cannot turn the
graphics card into someone else's speech service.

Speed comes from three things: the model stays loaded, finished MP3s are cached on disk, and the app
prefetches the next paragraphs so almost every request is a cache hit and costs only the download.

Standard library plus kokoro-onnx, onnxruntime-gpu, lameenc, numpy. No network calls, no accounts.
Run: python kokoro_server.py [--port 8766] [--models DIR] [--cpu] [--token SECRET]
"""
import _thread
import argparse
import collections
import hashlib
import hmac
import json
import os
import re
import site
import sys
import threading
import time
import urllib.parse
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import pronounce  # noqa: E402  words espeak says wrong (lead, read, close...)
import speechclean  # noqa: E402  quote marks and ellipses, cleaned the same way as the app

SERVER_VERSION = "kokoro-1.1"
DEFAULT_PORT = 8766
HOST = "127.0.0.1"  # not configurable on purpose: the tunnel is the only way in
HOME = os.path.expanduser("~")
DEFAULT_DATA = os.path.join(HOME, "BYoB Backups", "kokoro")
MAX_TEXT = 6000
CACHE_MAX_BYTES = 3 * 1024 * 1024 * 1024  # 3 GB of narrated paragraphs
CACHE_TARGET_BYTES = 2 * 1024 * 1024 * 1024
STYLE_ROW = int(os.environ.get("KOKORO_STYLE_ROW", "200") or 0)  # see Engine.style_for; 0 = off
MAX_PIECE_CHARS = int(os.environ.get("KOKORO_PIECE_CHARS", "280") or 280)  # sentences are grouped up to this
RENDER_VERSION = "r2"  # bump when the way pieces are cut, levelled or joined changes
MIN_PIECE_CHARS = 14  # a sentence shorter than this joins its neighbour (very short calls are the least steady)
STUDIO_PIECE_CHARS = int(os.environ.get("STUDIO_PIECE_CHARS", "420") or 420)  # Studio drifts per call: fewer, longer calls
MP3_BITRATE = 48  # kbps mono: speech-clean and ~6 KB per second of audio over cellular

# Edge voice -> closest Kokoro narrator, so a saved Edge voice keeps roughly the same character.
EDGE_TO_KOKORO = {
    "en-US-BrianNeural": "am_michael",
    "en-US-BrianMultilingualNeural": "am_michael",
    "en-US-AndrewNeural": "am_adam",
    "en-US-ChristopherNeural": "am_eric",
    "en-US-AvaNeural": "af_heart",
    "en-US-AvaMultilingualNeural": "af_heart",
    "en-US-EmmaNeural": "af_nicole",
    "en-US-EmmaMultilingualNeural": "af_nicole",
    "en-GB-RyanNeural": "bm_george",
    "en-GB-SoniaNeural": "bf_emma",
    "en-AU-WilliamMultilingualNeural": "bm_lewis",
}

# The ones worth putting in front of him. name/desc match the app's voice list style.
KOKORO_VOICES = [
    {"id": "am_michael", "name": "Michael", "desc": "Warm American narrator (default)"},
    {"id": "am_adam", "name": "Adam", "desc": "Steady American"},
    {"id": "am_eric", "name": "Eric", "desc": "Deeper American"},
    {"id": "am_fenrir", "name": "Fenrir", "desc": "Dark, heavy American"},
    {"id": "am_puck", "name": "Puck", "desc": "Lively American"},
    {"id": "am_onyx", "name": "Onyx", "desc": "Low and calm"},
    {"id": "af_heart", "name": "Heart", "desc": "Expressive American"},
    {"id": "af_bella", "name": "Bella", "desc": "Rich American"},
    {"id": "af_nicole", "name": "Nicole", "desc": "Soft, close-mic American"},
    {"id": "af_aoede", "name": "Aoede", "desc": "Clear American"},
    {"id": "bm_george", "name": "George", "desc": "Classic British"},
    {"id": "bm_fable", "name": "Fable", "desc": "Storybook British"},
    {"id": "bm_lewis", "name": "Lewis", "desc": "Gravelly British"},
    {"id": "bf_emma", "name": "Emma", "desc": "Refined British"},
    {"id": "bf_isabella", "name": "Isabella", "desc": "Bright British"},
    # The second engine: VoiceStudio's OmniVoice, running on this same PC. "vs_" ids are rendered by
    # it; when it is down the BYoB server asks again with the Kokoro default (see server.py).
    {"id": "vs_default", "name": "Studio", "desc": "American male, best quality, PC only"},
]
VALID_KOKORO = {v["id"] for v in KOKORO_VOICES}
DEFAULT_VOICE = "am_michael"
VS_URL = os.environ.get("OMNIVOICE_URL", "http://127.0.0.1:3900").rstrip("/")
VS_KEY_FILE = os.environ.get("BYOB_VS_KEY_FILE") or os.path.join(HOME, "claude-work", "voicestudio", "api-key.txt")
VS_TIMEOUT = 15  # per sentence (1-6 s when healthy); a busy card fails fast and Kokoro reads it
# Quality and style sent with every Studio request: exactly the clip Rocco picked in the Studio Voice
# Lab (2026-11-28): male, American, moderate pitch, 32 unmasking steps (the model's quality preset),
# default guidance, seed 7. The fixed seed keeps the same voice from line to line; without it the
# voice-design model can drift between sentences. Override with OMNIVOICE_PARAMS='{"num_step": 64}'.
VS_PARAMS = {"num_step": 32, "seed": 7, "instruct": "male, moderate pitch, american accent"}
try:
    VS_PARAMS.update(json.loads(os.environ.get("OMNIVOICE_PARAMS") or "{}"))
except ValueError:
    pass
# A saved VoiceStudio voice (a clone profile made from one seed-7 clip of the voice above). With the
# design settings alone the voice is rebuilt from the text on every call, so it changed from line to
# line: measured 2026-12-09 on 15 paragraphs, pitch spread 9.1 semitones and loudness 9.8 dB (Kokoro:
# 1.8 st, 2 dB). Conditioning every call on the same clip cut the pitch spread to about 5 st. Used
# when VoiceStudio has a profile with this name (tools/studio_voice.py makes it); else the design
# settings. OMNIVOICE_VOICE="" turns it off.
VS_VOICE = os.environ.get("OMNIVOICE_VOICE", "BYOB Narrator").strip()
VS_PROFILE = {"checked": 0.0, "id": ""}


GPU_ERROR_RE = re.compile(r"CUDA|CUBLAS|cudnn|out of memory|GPU", re.I)
# Studio health for /health: the supervisor restarts VoiceStudio when it keeps failing (its CUDA state
# can stay broken after the card ran out of memory, answering 503 to everything until restarted).
# "warm" is False until Studio has answered once since this server started or since it was restarted: its
# first answer after a (re)start includes loading the model (~25 s), which is not a reason to rest it.
VS_STATE = {"fails": 0, "last_fail": 0.0, "last_ok": 0.0, "last_error": "", "cool_until": 0.0,
            "warm": False}
# When Studio is slow or failing (a game holding the graphics card), stop asking it for a while and
# answer at once, so the BYoB server reads that paragraph with Kokoro instead of making the listener
# wait out its timeout. One sentence slower than VS_SLOW_SECONDS, or any failure, starts the pause.
VS_RESTART_FAILS = 3  # same as the supervisor's "fails >= 3" that restarts VoiceStudio
VS_SLOW_SECONDS = 12
VS_COOLDOWN_SECONDS = 120


class StudioResting(Exception):
    pass


# Studio's engine held about 7 GB for days without being used, so it is only open while somebody listens
# with it (2026-12-25). A Studio line that has to be made touches this file; the supervisor sees it,
# starts the engine, and closes it again after a quiet while. Until it is ready Kokoro reads.
VS_WANTED_FILE = ""          # set in main(): <data>/studio-wanted
VS_WARM_TIMEOUT = 90         # the first line loads the model (~25 s)
VS_WARM_TRIES = 40           # 5 s apart: the engine itself needs a while to open its port
VS_WARM_WAIT = 5
VS_WARMING = threading.Lock()


def studio_wanted():
    if VS_WANTED_FILE:
        try:
            with open(VS_WANTED_FILE, "w", encoding="utf-8") as fh:
                fh.write("%d\n" % time.time())
        except OSError as exc:
            log("could not ask for Studio: %s" % exc)


def studio_open():
    import socket
    from urllib.parse import urlsplit
    u = urlsplit(VS_URL)
    try:
        with socket.create_connection((u.hostname, u.port or 80), timeout=0.5):
            return True
    except OSError:
        return False


def studio_gate():
    """Called before a Studio line is made. Raises StudioResting at once while the engine is not ready
    (Kokoro reads that line) and gets it ready in the background. Never counted as a failure."""
    studio_wanted()
    if VS_STATE["warm"] and studio_open():
        return
    VS_STATE["warm"] = False
    if VS_WARMING.acquire(blocking=False):
        try:
            _thread.start_new_thread(_warm_and_release, ())
        except Exception:
            VS_WARMING.release()
            raise
    raise StudioResting("Studio is starting")


def _warm_and_release():
    try:
        warm_studio()
    finally:
        VS_WARMING.release()


# The PC can be reached on a fixed address through its named Cloudflare tunnel, as
# https://hive.roccodoll.com/byob-kokoro/... (2026-12-03). Free quick tunnels get a new address on
# every restart and Cloudflare refuses new ones for a while when asked too often (429), which left the
# phone with no PC voice. The tunnel passes the path through, so drop the prefix here.
PATH_PREFIX = "/byob-kokoro"


def strip_prefix(path):
    if path == PATH_PREFIX or path.startswith(PATH_PREFIX + "/"):
        return path[len(PATH_PREFIX):] or "/"
    return path


def vs_key():
    key = (os.environ.get("OMNIVOICE_API_KEY") or "").strip()
    if key:
        return key
    try:
        with open(VS_KEY_FILE, "r", encoding="utf-8") as fh:
            return fh.read().strip()
    except OSError:
        return ""


def vs_profile():
    """Id of the saved Studio voice named VS_VOICE, or "" (looked up at most every 10 minutes)."""
    import urllib.request
    if not VS_VOICE:
        return ""
    if time.time() - VS_PROFILE["checked"] < 600:
        return VS_PROFILE["id"]
    VS_PROFILE["checked"] = time.time()
    try:
        req = urllib.request.Request(VS_URL + "/profiles", headers={"Authorization": "Bearer " + vs_key()})
        with urllib.request.urlopen(req, timeout=5) as r:
            rows = json.loads(r.read())
        rows = rows if isinstance(rows, list) else rows.get("profiles") or rows.get("items") or []
        VS_PROFILE["id"] = next((str(p["id"]) for p in rows if str(p.get("name", "")).strip() == VS_VOICE), "")
    except Exception as exc:  # noqa: BLE001 - keep the last answer; the design voice still works
        log("Studio voice lookup failed: %s" % str(exc)[:120])
    return VS_PROFILE["id"]


def vs_pcm(text, voice, timeout=None):
    """int16 mono samples and sample rate for one piece of text from VoiceStudio (127.0.0.1 only)."""
    import io
    import urllib.request
    import wave
    import array
    pid = vs_profile()
    params = {"voice": pid, "num_step": VS_PARAMS.get("num_step", 32), "seed": VS_PARAMS.get("seed", 7)} if pid else dict(VS_PARAMS, voice="default")
    body = json.dumps({"model": "omnivoice", "input": text, "response_format": "wav", **params}).encode("utf-8")
    req = urllib.request.Request(VS_URL + "/v1/audio/speech", data=body, headers={
        "Content-Type": "application/json", "Authorization": "Bearer " + vs_key()})
    if time.time() < VS_STATE["cool_until"]:
        raise StudioResting("Studio is resting (slow or failing a moment ago)")
    t0 = time.time()
    try:
        with urllib.request.urlopen(req, timeout=timeout or VS_TIMEOUT) as r:
            raw = r.read()
    except Exception as exc:  # noqa: BLE001
        VS_STATE["fails"] += 1
        VS_STATE["last_fail"] = time.time()
        VS_STATE["last_error"] = ("%s: %s" % (type(exc).__name__, exc))[:200]
        VS_STATE["cool_until"] = time.time() + VS_COOLDOWN_SECONDS
        # A single failure (a game holding the card) leaves the model loaded, so Studio stays warm and
        # its next slow line still earns the rest. Only the run of failures that makes the supervisor
        # restart VoiceStudio (3 in a row) means the model will have to load again.
        if VS_STATE["fails"] >= VS_RESTART_FAILS:
            VS_STATE["warm"] = False
        raise
    VS_STATE["fails"] = 0
    VS_STATE["last_ok"] = time.time()
    was_warm = VS_STATE.get("warm", True)
    VS_STATE["warm"] = True
    if time.time() - t0 > VS_SLOW_SECONDS:
        if was_warm:
            VS_STATE["cool_until"] = time.time() + VS_COOLDOWN_SECONDS
            log("Studio took %.1fs for one sentence; resting it for %ds" % (time.time() - t0, VS_COOLDOWN_SECONDS))
        else:
            # The first line after a (re)start loads the model: resting Studio for it put the book on
            # Kokoro for two minutes right after every PC restart that a real line, not warm_studio, hit first
            log("Studio took %.1fs for its first line (model loading); no rest" % (time.time() - t0))
    with wave.open(io.BytesIO(raw)) as w:
        sr, ch, width = w.getframerate(), w.getnchannels(), w.getsampwidth()
        frames = w.readframes(w.getnframes())
    if width != 2:
        raise ValueError("unexpected sample width %d" % width)
    arr = array.array("h")
    arr.frombytes(frames[: len(frames) - len(frames) % 2])
    if sys.byteorder == "big":
        arr.byteswap()
    if ch > 1:
        arr = array.array("h", [sum(arr[i:i + ch]) // ch for i in range(0, len(arr) - ch + 1, ch)])
    if not len(arr):
        raise ValueError("empty audio")
    return arr, sr

# A sentence ends at . ! ? or an ellipsis, plus any closing bracket or quote that belongs to it, and is
# followed by a space. The closers stay WITH their sentence (the old split ate them: "Yes." "No."
# became Yes. and "No.), and a full stop after an abbreviation or an initial is not an end.
_SENTENCE_END = re.compile(r"[.!?…]+[\"'”’)\]]*(?=\s)")
_ABBREVIATIONS = {"mr", "mrs", "ms", "dr", "prof", "sr", "jr", "st", "mt", "vs", "etc", "no", "fig",
                  "gen", "col", "capt", "lt", "sgt", "rev", "hon", "inc", "ltd", "co", "approx",
                  "a.m", "p.m", "e.g", "i.e", "u.s", "u.k"}


def _is_abbreviation_end(text, end):
    """True when the full stop that ends text[:end] belongs to Mr. / Dr. / an initial like J."""
    m = re.search(r"([A-Za-z.]+)\.$", text[:end])
    if not m:
        return False
    word = m.group(1)
    return word.lower() in _ABBREVIATIONS or (len(word) == 1 and word.isupper())


def _sentences(text):
    out, start = [], 0
    for m in _SENTENCE_END.finditer(text):
        if m.group(0).endswith(".") and not m.group(0).endswith("..") and _is_abbreviation_end(text, m.end()):
            continue
        out.append(text[start:m.end()])
        start = m.end()
    if start < len(text):
        out.append(text[start:])
    return [x.strip() for x in out if x.strip()]


def log(msg):
    print("%s %s" % (time.strftime("%Y-%m-%dT%H:%M:%S"), msg), flush=True)


def add_cuda_dlls_to_path():
    """The pip nvidia-* packages ship the CUDA and cuDNN DLLs, but nothing puts their folders on the
    search path, so cuDNN's own loader cannot find its plugin DLLs. Put every nvidia/*/bin on PATH."""
    roots = []
    for d in list(site.getsitepackages()) + [os.path.dirname(os.path.dirname(sys.executable))]:
        roots.append(os.path.join(d, "nvidia"))
        roots.append(os.path.join(d, "Lib", "site-packages", "nvidia"))
    added = []
    for root in roots:
        if not os.path.isdir(root):
            continue
        for name in sorted(os.listdir(root)):
            for sub in ("bin", os.path.join("lib", "x64")):
                p = os.path.join(root, name, sub)
                if os.path.isdir(p) and p not in added:
                    added.append(p)
                    try:
                        os.add_dll_directory(p)
                    except (OSError, AttributeError):
                        pass
    if added:
        os.environ["PATH"] = os.pathsep.join(added) + os.pathsep + os.environ.get("PATH", "")
    return added


def split_sentences(text, max_chars=None):
    """Break a paragraph into speakable pieces. Rendering piece by piece lets the first audio leave
    the PC sooner, and keeps any single model call short. Every piece has at least one letter or
    digit (a piece of only punctuation makes Studio mumble and gives Kokoro nothing to say, so it
    joins its neighbour), and no piece is ever empty. Text with nothing to say gives no pieces."""
    max_chars = max_chars or MAX_PIECE_CHARS
    pieces = []
    for piece in _sentences(text):
        if not speechclean.has_speech(piece) and pieces:
            pieces[-1] = pieces[-1] + " " + piece       # stray punctuation rides on the sentence before
        elif not speechclean.has_speech(piece):
            pieces.append(piece)                         # nothing before it: joins the next one below
        elif pieces and not speechclean.has_speech(pieces[-1]):
            pieces[-1] = pieces[-1] + " " + piece
        else:
            pieces.append(piece)
    if len(pieces) == 1 and not speechclean.has_speech(pieces[0]):
        return []
    # One sentence per model call, so the pause between sentences is ours (audiojoin) and not
    # whatever the installed kokoro-onnx adds (measured 120-715 ms, uneven, 2026-12-09). A sentence
    # shorter than MIN_PIECE_CHARS ("No.", "He nodded.") rides along with the next one: a very short
    # call is the least steady kind. Never past max_chars.
    parts, buf = [], ""
    for piece in pieces:
        if buf and (len(buf) >= MIN_PIECE_CHARS or len(buf) + 1 + len(piece) > max_chars):
            parts.append(buf)
            buf = piece
        else:
            buf = (buf + " " + piece).strip()
    if buf:
        if parts and len(buf) < MIN_PIECE_CHARS and len(parts[-1]) + 1 + len(buf) <= max_chars:
            parts[-1] = parts[-1] + " " + buf
        else:
            parts.append(buf)
    # A single sentence longer than max_chars still has to be cut somewhere: do it at a comma or space.
    out = []
    for p in parts:
        while len(p) > max_chars * 2:
            cut = p.rfind(", ", 0, max_chars * 2)
            if cut < max_chars // 2:
                cut = p.rfind(" ", 0, max_chars * 2)
            if cut < max_chars // 2:
                cut = max_chars * 2
            head = p[:cut].strip()
            if speechclean.has_speech(head):
                out.append(head)
            p = p[cut:].strip()
        if p and speechclean.has_speech(p):
            out.append(p)
    return out


class Engine:
    """Holds the loaded model. One lock: the GPU session is not thread safe."""

    def __init__(self, models_dir, prefer_gpu=True):
        self.models_dir = models_dir
        self.lock = threading.Lock()
        self.device = "cpu"
        self.kokoro = None
        self.sample_rate = 24000
        self.load_seconds = 0.0
        self.renders = 0
        self.audio_seconds = 0.0
        self.compute_seconds = 0.0
        self.gpu_lost = 0.0
        self._load(prefer_gpu)

    def _load(self, prefer_gpu):
        model = os.path.join(self.models_dir, "kokoro-v1.0.onnx")
        voices = os.path.join(self.models_dir, "voices-v1.0.bin")
        for p in (model, voices):
            if not os.path.exists(p):
                raise SystemExit("missing model file: %s (run install_kokoro_pc.py)" % p)
        t0 = time.time()
        if prefer_gpu:
            add_cuda_dlls_to_path()
        import onnxruntime
        if prefer_gpu:
            try:
                onnxruntime.preload_dlls()
            except Exception:  # noqa: BLE001 - older onnxruntime has no preload_dlls
                pass
        from kokoro_onnx import Kokoro

        session = None
        if prefer_gpu and "CUDAExecutionProvider" in onnxruntime.get_available_providers():
            try:
                opts = onnxruntime.SessionOptions()
                opts.log_severity_level = 3
                session = onnxruntime.InferenceSession(
                    model, sess_options=opts,
                    providers=["CUDAExecutionProvider", "CPUExecutionProvider"])
                if "CUDAExecutionProvider" in session.get_providers():
                    self.device = "cuda"
                else:
                    session = None
            except Exception as exc:  # noqa: BLE001
                log("GPU session failed, using the processor instead: %s" % exc)
                session = None
        if session is not None:
            self.kokoro = Kokoro.from_session(session, voices)
        else:
            self._load_cpu()
        self.load_seconds = time.time() - t0
        log("model loaded on %s in %.2fs" % (self.device, self.load_seconds))
        # First call compiles kernels; do it now so the first real paragraph is not the slow one.
        try:
            self.pcm("BYoB is ready.", DEFAULT_VOICE)
            log("warm-up done")
        except Exception as exc:  # noqa: BLE001
            log("warm-up failed: %s" % exc)
        # The warm-up pays for compiling the kernels, so counting it makes the speed the app shows
        # look terrible (0.5x) until enough real paragraphs even it out. Start the count clean.
        self.renders = 0
        self.audio_seconds = 0.0
        self.compute_seconds = 0.0

    def _load_cpu(self):
        import onnxruntime
        from kokoro_onnx import Kokoro
        opts = onnxruntime.SessionOptions()
        opts.log_severity_level = 3
        opts.intra_op_num_threads = min(16, os.cpu_count() or 8)
        session = onnxruntime.InferenceSession(
            os.path.join(self.models_dir, "kokoro-v1.0.onnx"), sess_options=opts,
            providers=["CPUExecutionProvider"])
        self.kokoro = Kokoro.from_session(session, os.path.join(self.models_dir, "voices-v1.0.bin"))
        self.device = "cpu"

    def style_for(self, voice):
        """What to hand Kokoro as the voice: the same style row whatever the piece's length.

        Kokoro picks its style vector by how many phonemes the piece has, so a 3-word sentence and a
        40-word one are read in measurably different voices (a short piece is about 3 dB louder and
        paced differently: checked 2026-12-09 with tools/voice_audit.py). Read sentence by sentence
        that is "switching tone between sentences". Using one row (KOKORO_STYLE_ROW, default 200
        phonemes, a mid-length row every length sounds right in) keeps one voice through the book.
        0 puts back the model's own choice; any failure also falls back to it."""
        row = STYLE_ROW
        if row <= 0 or voice.startswith("vs_"):
            return voice
        cache = self.__dict__.setdefault("_styles", {})
        if voice not in cache:
            try:
                import numpy as np
                full = self.kokoro.get_voice_style(voice)
                one = np.asarray(full)[min(row, len(full)) - 1]
                cache[voice] = np.repeat(one[None], len(full), axis=0)
            except Exception as exc:  # noqa: BLE001
                log("fixed voice style unavailable for %s (%s); using the model's own" % (voice, exc))
                cache[voice] = voice
        return cache[voice]

    def pcm(self, text, voice):
        """int16 mono samples for one piece of text.

        If the graphics card fails mid-run (a game took all its memory, or the driver reset: seen
        2026-12-03 as CUDA failure 999, then CUBLAS_STATUS_NOT_INITIALIZED on every render, forever),
        the CUDA session never recovers inside this process. So switch to the processor at once and
        keep talking, and mark gpu_lost so the supervisor restarts this server onto the card later."""
        import numpy as np
        with self.lock:
            t0 = time.time()
            try:
                samples, sr = self.kokoro.create(text, voice=self.style_for(voice), speed=1.0, lang="en-us")
            except Exception as exc:  # noqa: BLE001
                if self.device != "cuda" or not GPU_ERROR_RE.search(str(exc)):
                    raise
                log("graphics card failed (%s); switching to the processor" % str(exc)[:160])
                self.gpu_lost = time.time()
                self._load_cpu()
                t0 = time.time()
                samples, sr = self.kokoro.create(text, voice=self.style_for(voice), speed=1.0, lang="en-us")
            dt = time.time() - t0
        self.sample_rate = sr
        arr = np.asarray(samples, dtype="float32")
        peak = float(abs(arr).max()) if arr.size else 0.0
        if peak > 0:
            arr = arr * (0.95 / peak) if peak > 0.95 else arr
        self.renders += 1
        self.audio_seconds += len(arr) / float(sr)
        self.compute_seconds += dt
        return (arr * 32767.0).clip(-32768, 32767).astype("int16"), sr

    def realtime_factor(self):
        if self.compute_seconds <= 0:
            return 0.0
        return round(self.audio_seconds / self.compute_seconds, 1)


# The pause after each paragraph, at 1x. Kokoro and Studio clips start and end with uneven silence
# (0.1-0.5 s), so a paragraph break was sometimes a gasp and sometimes a long wait. Each paragraph
# is trimmed to a near-clean start and gets exactly this much silence at its end: a steady pause,
# about what Edge leaves between paragraphs. It is part of the audio, so the app's speed setting
# (playbackRate) shortens it by the same multiplier as the speech: 2x = 0.25 s (2026-12-03).
PARA_GAP_SECONDS = 0.5
LEAD_KEEP_SECONDS = 0.03
SILENCE_LEVEL = 330  # int16 amplitude, about -40 dB


# Every piece is brought to the same speaking level, so one line is never louder than the next. Studio
# clips varied 9.8 dB from one paragraph to the next (2026-12-09); Kokoro about 2 dB. The level is the
# median of the voiced 20 ms frames (pauses do not count), the peak is kept under 0.95, and a piece
# is never raised more than LEVEL_MAX_GAIN_DB (a whisper stays quieter). BYOB_LEVEL_DB=0 turns it off.
LEVEL_DB = float(os.environ.get("BYOB_LEVEL_DB", "-23") or 0)
LEVEL_MAX_GAIN_DB = 6.0


def level(pcm):
    import numpy as np
    a = np.asarray(pcm, dtype="int16")
    if not LEVEL_DB or a.size < 480:
        return a
    x = a.astype("float32") / 32768.0
    fr = x[: len(x) // 480 * 480].reshape(-1, 480)
    rms = np.sqrt((fr ** 2).mean(axis=1))
    rms = rms[rms > 0.01]
    if not rms.size:
        return a
    gain_db = min(LEVEL_DB - 20 * np.log10(float(np.median(rms))), LEVEL_MAX_GAIN_DB)
    g = 10 ** (gain_db / 20.0)
    peak = float(np.abs(x).max())
    if peak * g > 0.95:
        g = 0.95 / peak
    return (x * g * 32767.0).clip(-32768, 32767).astype("int16")


def shape_paragraph(chunks, sr):
    import numpy as np
    arrs = [np.asarray(c, dtype="int16") for c in chunks if len(c)]
    if not arrs:
        return chunks
    first, last = arrs[0], arrs[-1]
    loud = np.nonzero(np.abs(first.astype("int32")) > SILENCE_LEVEL)[0]
    if loud.size:
        arrs[0] = first[max(0, int(loud[0]) - int(LEAD_KEEP_SECONDS * sr)):]
        last = arrs[-1]
    loud = np.nonzero(np.abs(last.astype("int32")) > SILENCE_LEVEL)[0]
    if loud.size:
        arrs[-1] = last[:int(loud[-1]) + 1 + int(0.04 * sr)]
    arrs.append(np.zeros(int(PARA_GAP_SECONDS * sr), dtype="int16"))
    return arrs


def encode_mp3(pcm_chunks, sample_rate):
    import lameenc
    enc = lameenc.Encoder()
    enc.set_bit_rate(MP3_BITRATE)
    enc.set_in_sample_rate(sample_rate)
    enc.set_channels(1)
    enc.set_quality(5)
    out = bytearray()
    for chunk in pcm_chunks:
        out += enc.encode(chunk.tobytes())
    out += enc.flush()
    return bytes(out)


def _audiojoin():
    """tools/audiojoin.py, loaded when a paragraph is joined (it needs numpy, the voices already do)."""
    import audiojoin
    return audiojoin


def silence_mp3(sample_rate, seconds=0.6):
    """A short silent clip: the answer for a line that has nothing to say ("…", a lone quote mark)."""
    import numpy as np
    return encode_mp3([np.zeros(int(seconds * sample_rate), dtype="int16")], sample_rate)


class Cache:
    """Finished MP3s on disk, keyed by voice plus text. A re-read costs nothing."""

    def __init__(self, directory):
        self.dir = directory
        os.makedirs(directory, exist_ok=True)
        self.lock = threading.Lock()
        self.inflight = {}
        self.writes = 0
        self.hits = 0
        self.misses = 0

    def key(self, text, voice):
        extra = json.dumps(dict(VS_PARAMS, profile=vs_profile()), sort_keys=True) if voice.startswith("vs_") else ""
        extra += "|lvl%s" % LEVEL_DB if LEVEL_DB else ""
        # Everything that changes how a paragraph sounds is part of the key, so audio made by an older
        # pipeline is never replayed after an update (RENDER_VERSION: how pieces are cut and joined).
        piece = STUDIO_PIECE_CHARS if voice.startswith("vs_") else "%s/%s/%s" % (STYLE_ROW, MAX_PIECE_CHARS, MIN_PIECE_CHARS)
        return hashlib.sha256(("%s|%s|%d|%s|%s|%s|g%s|%s|%s" % (voice, text, MP3_BITRATE, pronounce.VERSION,
                                                              pronounce.user_version(), extra,
                                                              PARA_GAP_SECONDS, RENDER_VERSION,
                                                              piece)).encode("utf-8")).hexdigest()

    def path(self, key):
        return os.path.join(self.dir, key[:2], key + ".mp3")

    def get(self, key):
        p = self.path(key)
        try:
            with open(p, "rb") as fh:
                data = fh.read()
            os.utime(p, None)
            self.hits += 1
            return data
        except OSError:
            self.misses += 1
            return None

    def put(self, key, data):
        p = self.path(key)
        os.makedirs(os.path.dirname(p), exist_ok=True)
        tmp = p + ".tmp%d" % threading.get_ident()
        try:
            with open(tmp, "wb") as fh:
                fh.write(data)
            os.replace(tmp, p)
        except OSError as exc:
            log("cache write failed: %s" % exc)
            return
        self.writes += 1
        if self.writes % 200 == 0:
            threading.Thread(target=self.prune, daemon=True).start()

    def prune(self):
        files = []
        total = 0
        for root, _dirs, names in os.walk(self.dir):
            for n in names:
                if not n.endswith(".mp3"):
                    continue
                p = os.path.join(root, n)
                try:
                    st = os.stat(p)
                except OSError:
                    continue
                files.append((st.st_atime, st.st_size, p))
                total += st.st_size
        if total <= CACHE_MAX_BYTES:
            return
        files.sort()
        for _atime, size, p in files:
            try:
                os.remove(p)
                total -= size
            except OSError:
                pass
            if total <= CACHE_TARGET_BYTES:
                break
        log("cache pruned to %.0f MB" % (total / 1e6))

    def size_bytes(self):
        total = 0
        for root, _dirs, names in os.walk(self.dir):
            for n in names:
                try:
                    total += os.path.getsize(os.path.join(root, n))
                except OSError:
                    pass
        return total


class Renderer:
    def __init__(self, engine, cache):
        self.engine = engine
        self.cache = cache
        self.prefetch_lock = threading.Lock()
        self.prefetch_queue = []
        self.prefetch_seen = set()
        self.prefetch_worker = None

    def render(self, text, voice):
        """MP3 bytes for one paragraph. Shared work: two requests for the same text render once.

        The text is cleaned first (quote marks gone, ellipses as pauses, same rule as the app) so an
        old page that still sends "...Okay." gets the same audio as a new one. A line with nothing to
        say (only dots, quotes or dashes) is answered with a short silence, never an error: an error
        here made the app give up on the PC voice for the whole book (2026-12-08)."""
        text = speechclean.for_voice(text)
        if not speechclean.has_speech(text):
            return silence_mp3(self.engine.sample_rate), False
        key = self.cache.key(text, voice)
        hit = self.cache.get(key)
        if hit:
            if voice.startswith("vs_") and VS_STATE["warm"]:
                studio_wanted()  # still listening with it: keep the engine open
            return hit, True
        with self.cache.lock:
            event = self.cache.inflight.get(key)
            if event is None:
                event = threading.Event()
                self.cache.inflight[key] = event
                owner = True
            else:
                owner = False
        if not owner:
            event.wait(timeout=120)
            return self.cache.get(key) or b"", False
        try:
            chunks = []
            sr = self.engine.sample_rate
            studio = voice.startswith("vs_")
            if studio:
                studio_gate()
            changes = []
            spoken = pronounce.fix(text, mode="studio" if studio else "kokoro", log=changes)
            if studio and changes:
                # One line per Studio clip: which homographs were respelled and how (listen-check aid).
                log("studio respell: " + ", ".join("%s->%s" % c for c in changes))
            said = []
            for piece in split_sentences(spoken, max_chars=STUDIO_PIECE_CHARS if studio else None):
                if voice.startswith("vs_"):
                    pcm, sr = vs_pcm(piece, voice)
                else:
                    pcm, sr = self.engine.pcm(piece, voice)
                # level(): every piece to the same absolute loudness (a Studio paragraph was up to 9.8 dB
                # off the next); join_pieces(): trim, match within the paragraph, fade, steady pauses.
                chunks.append(level(pcm))
                said.append(piece)
            chunks = _audiojoin().join_pieces(chunks, said, sr) if chunks else chunks
            if not chunks:
                return silence_mp3(sr), False
            data = encode_mp3(shape_paragraph(chunks, sr), sr)
            self.cache.put(key, data)
            return data, False
        finally:
            with self.cache.lock:
                self.cache.inflight.pop(key, None)
            event.set()

    def queue_prefetch(self, texts, voice):
        added = 0
        with self.prefetch_lock:
            for t in texts:
                t = speechclean.for_voice(t)
                if not speechclean.has_speech(t):
                    continue
                key = self.cache.key(t, voice)
                if key in self.prefetch_seen or os.path.exists(self.cache.path(key)):
                    continue
                self.prefetch_seen.add(key)
                self.prefetch_queue.append((t, voice))
                added += 1
            if len(self.prefetch_seen) > 4000:
                self.prefetch_seen = set(list(self.prefetch_seen)[-1000:])
            if self.prefetch_worker is None or not self.prefetch_worker.is_alive():
                self.prefetch_worker = threading.Thread(target=self._drain, daemon=True)
                self.prefetch_worker.start()
        return added

    def _drain(self):
        while True:
            with self.prefetch_lock:
                if not self.prefetch_queue:
                    return
                text, voice = self.prefetch_queue.pop(0)
            try:
                self.render(text, voice)
            except StudioResting:
                self.prefetch_seen.discard(self.cache.key(text, voice))  # may be asked for again later
            except Exception as exc:  # noqa: BLE001
                log("prefetch render failed: %s" % exc)

    def pending(self):
        with self.prefetch_lock:
            return len(self.prefetch_queue)


class RateLimit:
    """A ceiling per route per minute. Everything arrives through the tunnel from 127.0.0.1, so there
    is no useful per-caller address to count: one ceiling for the route is the honest limit. Normal
    reading is one request per paragraph, a few a minute, so these are far above real use."""

    PER_MINUTE = {"/tts": 300, "/prefetch": 30, "/health": 120, "/voices": 60}
    DEFAULT = 60

    def __init__(self):
        self.lock = threading.Lock()
        self.hits = collections.defaultdict(collections.deque)
        self.rejected = 0

    def allow(self, route):
        cap = self.PER_MINUTE.get(route, self.DEFAULT)
        now = time.time()
        with self.lock:
            q = self.hits[route]
            while q and now - q[0] > 60:
                q.popleft()
            if len(q) >= cap:
                self.rejected += 1
                return False
            q.append(now)
            return True


class Handler(BaseHTTPRequestHandler):
    server_version = "BYoB-Kokoro/1.0"
    protocol_version = "HTTP/1.1"
    engine = None
    cache = None
    renderer = None
    token = ""
    limiter = RateLimit()
    allow_origin = ""
    refused = 0
    started_at = time.time()

    def log_message(self, fmt, *args):  # quieter: one line per real render, not per request
        pass

    # --- helpers ---------------------------------------------------------
    def cors(self):
        # Off unless asked for: the app reaches this server through the BYoB server, never from the
        # browser, so no web page has any business calling it.
        if not self.allow_origin:
            return
        self.send_header("Access-Control-Allow-Origin", self.allow_origin)
        self.send_header("Access-Control-Allow-Headers", "Content-Type, X-BYoB-Token, Range")
        self.send_header("Access-Control-Allow-Methods", "GET, POST, OPTIONS")
        self.send_header("Access-Control-Expose-Headers",
                         "Content-Length, Content-Range, X-BYoB-Cache, X-BYoB-Device")

    def send_json(self, obj, status=200):
        body = json.dumps(obj).encode("utf-8")
        self.send_response(status)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Cache-Control", "no-store")
        self.cors()
        self.end_headers()
        try:
            self.wfile.write(body)
        except (BrokenPipeError, ConnectionResetError):
            pass

    def token_ok(self):
        """The shared key, from the header only. It used to be allowed as a ?token= query parameter
        too, which wrote the key into every tunnel and proxy log: header only now (2026-11-24)."""
        if not self.token:
            return True
        given = self.headers.get("X-BYoB-Token") or ""
        return hmac.compare_digest(given.encode("utf-8"), self.token.encode("utf-8"))

    def guard(self, route):
        """Key first, then the ceiling. Returns True when the request may go ahead."""
        if not self.token_ok():
            Handler.refused += 1
            self.send_json({"error": "a key is required"}, status=401)
            return False
        if not self.limiter.allow(route):
            log("rate limit hit on %s" % route)
            self.send_json({"error": "too many requests"}, status=429)
            return False
        return True

    # --- routes ----------------------------------------------------------
    def do_OPTIONS(self):
        self.send_response(204)
        self.send_header("Content-Length", "0")
        self.cors()
        self.end_headers()

    def do_GET(self):
        parsed = urllib.parse.urlparse(self.path)
        path = strip_prefix(parsed.path)
        query = urllib.parse.parse_qs(parsed.query)

        if path not in ("/health", "/", "/voices", "/tts"):
            if not self.token_ok():
                Handler.refused += 1
                self.send_json({"error": "a key is required"}, status=401)
                return
            self.send_json({"error": "not found"}, status=404)
            return
        if not self.guard("/health" if path == "/" else path):
            return

        if path in ("/health", "/"):
            self.send_json({
                "ok": True,
                "service": "byob-kokoro",
                "version": SERVER_VERSION,
                "device": self.engine.device,
                "model": "kokoro-82M",
                "sample_rate": self.engine.sample_rate,
                "bitrate_kbps": MP3_BITRATE,
                "realtime_factor": self.engine.realtime_factor(),
                "renders": self.engine.renders,
                "cache_hits": self.cache.hits,
                "cache_misses": self.cache.misses,
                "prefetch_pending": self.renderer.pending(),
                "uptime_seconds": round(time.time() - self.started_at, 1),
                "needs_token": bool(self.token),
                "refused_no_key": Handler.refused,
                "refused_too_many": self.limiter.rejected,
                "bound_to": HOST,
                "pid": os.getpid(),
                "gpu_lost": bool(self.engine.gpu_lost),
                "studio_fails": VS_STATE["fails"],
                "studio_last_fail": VS_STATE["last_fail"],
                "studio_last_error": VS_STATE["last_error"],
                "studio_resting": time.time() < VS_STATE["cool_until"],
                "studio_ready": bool(VS_STATE["warm"]),
            })
            return

        if path == "/voices":
            self.send_json({"voices": KOKORO_VOICES, "default": DEFAULT_VOICE,
                            "edge_map": EDGE_TO_KOKORO})
            return

        if path == "/tts":
            text = (query.get("text", [""])[0] or "").strip()
            voice = query.get("voice", [DEFAULT_VOICE])[0]
            if not text:
                self.send_json({"error": "text query param required"}, status=400)
                return
            if len(text) > MAX_TEXT:
                self.send_json({"error": "text too long"}, status=413)
                return
            voice = EDGE_TO_KOKORO.get(voice, voice)
            if voice not in VALID_KOKORO:
                voice = DEFAULT_VOICE
            t0 = time.time()
            try:
                data, cached = self.renderer.render(text, voice)
            except Exception as exc:  # noqa: BLE001
                log("render failed: %s: %s" % (type(exc).__name__, exc))
                self.send_json({"error": "synthesis failed"}, status=503)
                return
            if not data:
                self.send_json({"error": "synthesis failed"}, status=503)
                return
            if not cached:
                log("rendered %d chars -> %d KB in %.2fs (%s)"
                    % (len(text), len(data) // 1024, time.time() - t0, voice))
            self.send_audio(data, cached)
            return

        self.send_json({"error": "not found"}, status=404)

    def send_audio(self, data, cached):
        total = len(data)
        rng = self.headers.get("Range")
        if rng and rng.startswith("bytes="):
            parts = rng[6:].split(",")[0].split("-")
            try:
                if parts[0] == "" and len(parts) > 1 and parts[1]:
                    start, end = max(0, total - int(parts[1])), total - 1
                else:
                    start = int(parts[0]) if parts[0] else 0
                    end = int(parts[1]) if len(parts) > 1 and parts[1] else total - 1
            except ValueError:
                start, end = 0, total - 1
            start = min(start, total - 1)
            end = min(max(end, start), total - 1)
            chunk = data[start:end + 1]
            self.send_response(206)
            self.send_header("Content-Type", "audio/mpeg")
            self.send_header("Content-Range", "bytes %d-%d/%d" % (start, end, total))
            self.send_header("Content-Length", str(len(chunk)))
            body = chunk
        else:
            self.send_response(200)
            self.send_header("Content-Type", "audio/mpeg")
            self.send_header("Content-Length", str(total))
            body = data
        self.send_header("Accept-Ranges", "bytes")
        self.send_header("Cache-Control", "public, max-age=604800")
        self.send_header("X-BYoB-Cache", "hit" if cached else "miss")
        self.send_header("X-BYoB-Device", self.engine.device)
        self.cors()
        self.end_headers()
        try:
            self.wfile.write(body)
        except (BrokenPipeError, ConnectionResetError):
            pass

    def do_POST(self):
        parsed = urllib.parse.urlparse(self.path)
        path = strip_prefix(parsed.path)
        query = urllib.parse.parse_qs(parsed.query)
        try:
            length = max(0, int(self.headers.get("Content-Length", 0)))
        except ValueError:
            length = 0
        raw = self.rfile.read(min(length, 2 * 1024 * 1024)) if length else b""

        if path != "/prefetch":
            if not self.token_ok():
                Handler.refused += 1
                self.send_json({"error": "a key is required"}, status=401)
                return
            self.send_json({"error": "not found"}, status=404)
            return
        if not self.guard("/prefetch"):
            return
        try:
            body = json.loads(raw.decode("utf-8") or "{}")
        except ValueError:
            self.send_json({"error": "bad json"}, status=400)
            return
        texts = [t.strip() for t in (body.get("texts") or []) if isinstance(t, str) and t.strip()]
        texts = [t[:MAX_TEXT] for t in texts[:80]]
        voice = body.get("voice") or DEFAULT_VOICE
        voice = EDGE_TO_KOKORO.get(voice, voice)
        if voice not in VALID_KOKORO:
            voice = DEFAULT_VOICE
        added = self.renderer.queue_prefetch(texts, voice)
        self.send_json({"queued": added, "pending": self.renderer.pending(),
                        "device": self.engine.device})


def warm_studio(tries=None, wait=None):
    """Studio (VoiceStudio) loads its model on the first request, about 25 s, and the app used to give
    up on that first line. Ask it for one short line in the background as soon as it is up."""
    if not vs_key():
        return
    wait = VS_WARM_WAIT if wait is None else wait
    for _ in range(tries or VS_WARM_TRIES):
        if not studio_open():
            time.sleep(wait)
            continue
        try:
            VS_STATE["cool_until"] = 0.0
            vs_pcm("Ready.", "vs_default", timeout=VS_WARM_TIMEOUT)
            VS_STATE["cool_until"] = 0.0  # the slow first load is expected: no rest for it
            log("Studio warmed up")
            return
        except Exception:  # noqa: BLE001 - not up yet, or still loading
            VS_STATE["fails"] = 0  # a backend still starting is not a broken one: no restart for it
            VS_STATE["cool_until"] = 0.0
            time.sleep(wait)


class VoiceServer(ThreadingHTTPServer):
    """Python's own version waits, with no time limit, for each new thread to say it has started. On
    2026-12-25 the PC ran out of memory for a moment, one thread died before it could say so, and the
    voice stayed open but answered nobody for hours. This starts the thread without that wait: a
    moment without memory now costs one request, not the whole voice."""

    def process_request(self, request, client_address):
        _thread.start_new_thread(self.process_request_thread, (request, client_address))


def stay_ready():
    """A program started by a scheduled task gets low memory and low disk priority from Windows. After some
    quiet hours the voice had been moved out of memory and came back at the slowest disk speed: 212, 138 and
    108 seconds for its first three sentences (2026-12-26), so the site gave up and used the cloud voice.
    Ask for normal memory and disk priority and keep the model in memory. The processor priority stays low."""
    if os.name != "nt":
        return ""
    import ctypes
    from ctypes import wintypes
    done = []
    try:
        k32 = ctypes.WinDLL("kernel32", use_last_error=True)
        adv = ctypes.WinDLL("advapi32", use_last_error=True)
        ntdll = ctypes.WinDLL("ntdll")
        k32.GetCurrentProcess.restype = wintypes.HANDLE
        me = wintypes.HANDLE(k32.GetCurrentProcess())
        normal = ctypes.c_ulong(5)
        if k32.SetProcessInformation(me, 0, ctypes.byref(normal), 4):      # ProcessMemoryPriority
            done.append("memory normal")
        normal = ctypes.c_ulong(2)
        if ntdll.NtSetInformationProcess(me, 33, ctypes.byref(normal), 4) == 0:      # ProcessIoPriority
            done.append("disk normal")

        class Luid(ctypes.Structure):
            _fields_ = [("count", wintypes.DWORD), ("low", wintypes.DWORD), ("high", wintypes.LONG),
                        ("attr", wintypes.DWORD)]
        token = wintypes.HANDLE()
        adv.OpenProcessToken(me, 0x28, ctypes.byref(token))
        want = Luid(1, 0, 0, 2)
        luid = ctypes.byref(want, 4)
        if adv.LookupPrivilegeValueW(None, "SeIncreaseWorkingSetPrivilege", luid):
            adv.AdjustTokenPrivileges(token, False, ctypes.byref(want), 0, None, None)
        k32.CloseHandle(token)

        class Mem(ctypes.Structure):
            _fields_ = [("cb", wintypes.DWORD), ("faults", wintypes.DWORD)] + [
                (n, ctypes.c_size_t) for n in ("peak", "now", "a", "b", "c", "d", "pagefile", "peakpage")]
        mem = Mem()
        mem.cb = ctypes.sizeof(mem)
        k32.K32GetProcessMemoryInfo(me, ctypes.byref(mem), mem.cb)
        keep = min(int(mem.now), 1536 << 20)
        k32.SetProcessWorkingSetSizeEx.argtypes = [wintypes.HANDLE, ctypes.c_size_t, ctypes.c_size_t, wintypes.DWORD]
        if k32.SetProcessWorkingSetSizeEx(me, keep, 8 << 30, 1 | 8):      # hard floor, soft ceiling
            done.append("%d MB kept in memory" % (keep >> 20))
    except Exception as exc:  # noqa: BLE001
        done.append("%s: %s" % (type(exc).__name__, exc))
    return ", ".join(done) or "nothing changed"


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--port", type=int, default=int(os.environ.get("KOKORO_PORT", DEFAULT_PORT)))
    ap.add_argument("--data", default=os.environ.get("KOKORO_DATA", DEFAULT_DATA))
    ap.add_argument("--models", default=None)
    ap.add_argument("--cpu", action="store_true", help="skip the graphics card (the default)")
    ap.add_argument("--gpu", action="store_true", help="use the graphics card for Kokoro")
    ap.add_argument("--token", default=os.environ.get("KOKORO_TOKEN", ""))
    ap.add_argument("--allow-origin", default="",
                    help="a web page allowed to call this directly; off by default")
    args = ap.parse_args()

    models = args.models or os.path.join(args.data, "models")
    cache_dir = os.path.join(args.data, "cache")
    pronounce.set_user_file(os.path.join(args.data, "pronunciations.json"))
    os.makedirs(args.data, exist_ok=True)

    # Kokoro runs on the processor by default (2026-12-03). It is nearly as fast there (5.6x real time
    # with Forza Horizon running, vs 6.8x on an idle card), and a game that fills the card made the
    # card version crawl (23 s a line) or break outright (CUDA out of memory). The card is left to
    # games and to Studio. --gpu or BYOB_KOKORO_GPU=1 puts Kokoro back on the card.
    use_gpu = (args.gpu or os.environ.get("BYOB_KOKORO_GPU") == "1") and not args.cpu
    engine = Engine(models, prefer_gpu=use_gpu)
    log("staying ready: " + stay_ready())
    cache = Cache(cache_dir)
    Handler.engine = engine
    Handler.cache = cache
    Handler.renderer = Renderer(engine, cache)
    Handler.token = args.token
    Handler.allow_origin = args.allow_origin
    Handler.started_at = time.time()

    # Always the loopback address, never a choice: the Cloudflare tunnel runs on this PC and is the
    # only thing meant to reach the model, so nothing on the home network can find it either.
    # Studio is not warmed here any more: its engine opens when a Studio line is asked for.
    global VS_WANTED_FILE
    VS_WANTED_FILE = os.path.join(args.data, "studio-wanted")
    httpd = VoiceServer((HOST, args.port), Handler)
    httpd.daemon_threads = True
    if not args.token:
        log("WARNING: no key given, so anything that can reach this port can use the graphics card")
    log("listening on http://%s:%d  device=%s  cache=%.0f MB  key=%s"
        % (HOST, args.port, engine.device, cache.size_bytes() / 1e6,
           "required" if args.token else "NOT REQUIRED"))
    try:
        httpd.serve_forever()
    except KeyboardInterrupt:
        log("stopping")


if __name__ == "__main__":
    main()
