"""Listens to what cannot be read: broadcasts, streams and radio. A recording becomes a transcript; the transcript is searched for results; each result is filed as a reported total
(reported_totals.py) with the recording's fingerprint beside it. Speech tools still make many mistakes, so nothing from speech is treated as more than "reported" until a person has listened:
every report from a recording is listed in public/listener_checks.json with the recording's fingerprint, for an ear check.

Transcription is off unless settings listener.enabled is true and a key is set (OPENAI_API_KEY by default; this is a paid service and is capped by listener.max_minutes_per_day). A
transcript from any other tool can be ingested directly. The words-to-digits step is deterministic (numwords.py): "four hundred and fifty" becomes 450, and the digit version is stored as its
own archived copy so every figure can be checked against the text it came from. Recordings and transcripts are kept as given; nothing is edited.
"""
import hashlib
import json
import mimetypes
import os
import re
import shutil
import sys
import time
import urllib.request
import uuid

import agents as A
import investigate as IV
import livefeed as LF
import numwords
import reported_totals as RT

API = "https://api.openai.com/v1/audio/transcriptions"


def digits_form(text):
    """Number words turned into digits, deterministically. Anything numwords does not understand is left as it was."""
    toks = re.findall(r"\S+", text or "")
    out, i = [], 0
    while i < len(toks):
        done = False
        for j in range(min(len(toks), i + 14), i, -1):
            span = " ".join(toks[i:j])
            clean = re.sub(r"[^\w\s\-&]", "", span).strip().lower()
            if not clean or not re.search(r"[a-z]", clean):
                continue
            v = numwords.to_int(clean)
            real = {w for w in re.split(r"[\s\-&]+", clean) if w in numwords.TENS or w in numwords.SCALES or w == "hundred" or (w in numwords.UNITS and w not in ("a", "none", "nil"))
                    or w.isdigit()}
            if not real:
                v = None
            if v is not None and (v >= 10 or j - i >= 2) and not re.fullmatch(r"(a|one|none|nil|zero)", clean):
                while j - 1 > i and re.sub(r"[^\w]", "", toks[j - 1]).lower() in ("votes", "vote", "only", "and", "naira"):
                    j -= 1                                           # filler words after the number stay in the text
                tail = re.search(r"[,.;:]+$", toks[j - 1])
                out.append(str(v) + (tail.group(0) if tail else ""))
                i, done = j, True
                break
        if not done:
            out.append(toks[i]); i += 1
    return " ".join(out)


def _multipart(fields, fname, data):
    b = uuid.uuid4().hex
    body = b""
    for k, v in fields.items():
        body += ("--%s\r\nContent-Disposition: form-data; name=\"%s\"\r\n\r\n%s\r\n" % (b, k, v)).encode()
    body += ("--%s\r\nContent-Disposition: form-data; name=\"file\"; filename=\"%s\"\r\nContent-Type: %s\r\n\r\n" % (b, fname, mimetypes.guess_type(fname)[0] or "application/octet-stream")).encode() + data + ("\r\n--%s--\r\n" % b).encode()
    return body, "multipart/form-data; boundary=" + b


def http_post(url, headers, body, timeout=300):
    req = urllib.request.Request(url, data=body, headers=headers, method="POST")
    with urllib.request.urlopen(req, timeout=timeout) as r:
        return json.loads(r.read().decode("utf-8"))


def transcribe(path, env, model="whisper-1", http=http_post, key_env="OPENAI_API_KEY"):
    key = env.get(key_env)
    if not key:
        raise RuntimeError("no transcription key is set (%s)" % key_env)
    body, ctype = _multipart({"model": model, "response_format": "json"}, os.path.basename(path), open(path, "rb").read())
    return (http(API, {"Authorization": "Bearer " + key, "Content-Type": ctype}, body) or {}).get("text", "")


def store_text(d, text):
    data = text.encode("utf-8")
    sha = hashlib.sha256(data).hexdigest()
    od = os.path.join(d, "archive", "objects")
    os.makedirs(od, exist_ok=True)
    p = os.path.join(od, sha + ".txt")
    if not os.path.exists(p):
        open(p, "wb").write(data)
    return sha


def store_file(d, path):
    h = hashlib.sha256()
    with open(path, "rb") as fh:
        for blk in iter(lambda: fh.read(1 << 20), b""):
            h.update(blk)
    sha = h.hexdigest()
    od = os.path.join(d, "archive", "objects")
    os.makedirs(od, exist_ok=True)
    ext = os.path.splitext(path)[1].lower()
    dst = os.path.join(od, sha + ext)
    if not os.path.exists(dst):
        shutil.copyfile(path, dst)
    return sha


def minutes_today(d):
    p = os.path.join(d, "listener_minutes.json")
    try:
        j = json.load(open(p))
        return j["minutes"] if j["day"] == time.strftime("%Y-%m-%d", time.gmtime()) else 0
    except (OSError, ValueError, KeyError):
        return 0


def add_minutes(d, m):
    json.dump({"day": time.strftime("%Y-%m-%d", time.gmtime()), "minutes": minutes_today(d) + m}, open(os.path.join(d, "listener_minutes.json"), "w"))


def ingest(db, d, election, url, kind, recording=None, transcript=None, env=None, http=http_post, minutes=0, prov=None, by="listener"):
    """kind: livestream or radio. Give a transcript, or a recording to transcribe (only if enabled and under the daily minutes cap)."""
    env = env if env is not None else os.environ
    conf = A.config(d).get("listener") or {}
    rec_sha = store_file(d, recording) if recording else ""
    if transcript is None:
        if not recording:
            raise ValueError("a transcript or a recording is needed")
        if not conf.get("enabled"):
            raise RuntimeError("transcription is off (settings listener.enabled)")
        cap = float(conf.get("max_minutes_per_day", 0))
        if cap <= 0 or minutes_today(d) + minutes > cap:
            raise RuntimeError("the daily transcription limit is reached or not set (listener.max_minutes_per_day)")
        transcript = transcribe(recording, env, conf.get("model", "whisper-1"), http)
        add_minutes(d, minutes)
    raw_sha = store_text(d, transcript)
    norm = digits_form(transcript)
    norm_sha = store_text(d, norm)
    n = LF.ingest_page(db, d, election, norm_sha, url, norm, source_kind=kind, prov=prov, by=by)
    checks = os.path.join(d, "public", "listener_checks.json")
    cur = {"items": []}
    if os.path.exists(checks):
        try:
            cur = json.load(open(checks))
        except ValueError:
            pass
    cur["items"].append({"url": url, "kind": kind, "recording_sha256": rec_sha, "transcript_sha256": raw_sha, "digits_form_sha256": norm_sha, "reports_filed": n["added"],
                         "status": "figures read from speech by a machine; needs an ear check against the recording", "at": IV.now()})
    cur["note"] = "Speech tools make mistakes. A figure from a recording stays 'reported' until a person has listened and agreed."
    os.makedirs(os.path.dirname(checks), exist_ok=True)
    json.dump(cur, open(checks, "w"), indent=1)
    n["transcript_sha256"], n["digits_form_sha256"] = raw_sha, norm_sha
    return n


if __name__ == "__main__":
    print(digits_form(sys.argv[1]) if len(sys.argv) > 1 else "")
