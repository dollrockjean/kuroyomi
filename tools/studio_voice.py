"""Make the saved Studio voice "BYOB Narrator" in VoiceStudio (127.0.0.1 only), if it is missing.

The Studio voice used to be designed from a description on every call, and the voice came out
different for each paragraph (pitch spread 9.1 semitones over 15 paragraphs, 2026-12-09). This
renders one 7-8 s clip of that design voice (seed 7, the clip Rocco picked) and saves it as a clone
profile; kokoro_server.py then conditions every Studio call on that same clip (spread 4.8 st).
VoiceStudio wants a 3-10 s reference when a transcript is given; this one is about 7.7 s.

    python tools/studio_voice.py          # make it if missing, print its id
"""
import json
import os
import sys
import urllib.request
import uuid

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import kokoro_server as ks  # noqa: E402

REF_TEXT = ("He read the letter twice, then folded it into quarters and put it in his coat. "
            "The road north was long, and the rain did not stop.")


def call(path, data=None, ctype="application/json", timeout=120):
    headers = {"Authorization": "Bearer " + ks.vs_key()}
    if data is not None:
        headers["Content-Type"] = ctype
    req = urllib.request.Request(ks.VS_URL + path, data=data, headers=headers)
    with urllib.request.urlopen(req, timeout=timeout) as r:
        return r.read()


def main():
    name = ks.VS_VOICE or "BYOB Narrator"
    rows = json.loads(call("/profiles"))
    rows = rows if isinstance(rows, list) else rows.get("profiles") or rows.get("items") or []
    for p in rows:
        if str(p.get("name", "")).strip() == name:
            print("already there:", p["id"])
            return
    body = dict(ks.VS_PARAMS, model="omnivoice", input=REF_TEXT, voice="default", response_format="wav")
    wav = call("/v1/audio/speech", json.dumps(body).encode("utf-8"))
    b = uuid.uuid4().hex
    parts = [("--%s\r\nContent-Disposition: form-data; name=\"%s\"\r\n\r\n%s\r\n" % (b, k, v)).encode("utf-8")
             for k, v in (("name", name), ("ref_text", REF_TEXT), ("kind", "clone"), ("language", "English"))]
    parts.append(("--%s\r\nContent-Disposition: form-data; name=\"ref_audio\"; filename=\"ref.wav\"\r\n"
                  "Content-Type: audio/wav\r\n\r\n" % b).encode("utf-8") + wav + b"\r\n")
    parts.append(("--%s--\r\n" % b).encode("utf-8"))
    out = json.loads(call("/profiles", b"".join(parts), "multipart/form-data; boundary=" + b))
    print("made:", out.get("id"))


if __name__ == "__main__":
    main()
