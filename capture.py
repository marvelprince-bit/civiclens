#!/usr/bin/env python3
"""CivicLens capture: a witness at the polling unit photographs the result form; the phone fingerprints it; CivicLens keeps it unchanged and signs a receipt.

    py capture.py keygen                                 a new receipt-signing key (set it as CIVICLENS_RECEIPT_KEY; never in a file)
    py capture.py serve DIR [--host 127.0.0.1] [--port 8090]
    py capture.py show DIR SUBMISSION_ID                 everything recorded for one capture (location only if the witness shared it)
    py capture.py list DIR [--pu CODE]                   captures, newest first
    py capture.py verify-receipt RECEIPT.json            check a receipt's signature offline
    py capture.py prune DIR                              delete staged uploads never submitted (older than staging_hours); stored evidence is never touched

What the page does (capture_static/): a guide frame on the live camera (or the phone's own camera app), up to 5 photos and one short video,
a sharpness, glare and resolution check on the phone that warns but never blocks, the SHA-256 of each original file computed on the phone before upload,
and an offline queue: if there is no signal the capture is saved on the phone and sent automatically when a connection returns.

What the server does: every file is streamed to disk while its SHA-256 is computed; if it differs from the phone's fingerprint the upload is refused as changed in transit.
Files are stored write-once (archive/objects/<sha256><ext>) exactly as received. The submission is recorded in the same private queue as intake.py (reviewed with
`py intake.py pending|show|decide`), with: the server's time of receipt, the phone's clock and the difference, how the form was seen (posted / handed over /
watched being filled), the role of each file, the phone's and the server's own quality measurements, and the witness's location only if they chose to share it.
The witness gets a receipt code (made on the phone, shown once; only its hash is stored) and a receipt signed with Ed25519 that anyone can check against
the published key. Within seal_every_seconds the combined fingerprint and the time enter the public hash-chained history (nothing else); with
CIVICLENS_SIGNING_KEY set, a signed checkpoint follows every checkpoint_every_seconds, and timestamp authorities are asked if anchor.tsa_urls is configured.

Nothing identifies the witness: no account, no name, no phone number, no stored network address. Location is optional, private and never published.
A witness who is willing to make a sworn statement can say so: their name and phone number are sealed at once to a public key whose private half is not on
this server (witness.py), stored apart from the photos, never published, and withdrawable at any time with the receipt code.
Not done: the picture's content is not analysed on receipt, so an edited or staged photo is not detected; a fingerprint shows the file did not change after it arrived.
Marked ballots must never be photographed or sent; the page says so. Run behind HTTPS (the phone's fingerprinting needs a secure page); see README.
"""
import argparse
import hashlib
import io
import json
import math
import os
import re
import secrets
import socketserver
import sys
import threading
import time
import urllib.parse
import http.server

import ed25519
import intake as IN
import investigator as inv
import merkle
import witness as WT

HERE = os.path.dirname(os.path.abspath(__file__))
STATIC = os.path.join(HERE, "capture_static")
KEY_ENV = "CIVICLENS_RECEIPT_KEY"
DEFAULTS = {
    "elections": {"pres2027": "Presidential (16 Jan 2027)", "sen2027": "Senate (16 Jan 2027)", "rep2027": "House of Representatives (16 Jan 2027)", "gov2027": "Governorship (6 Feb 2027)", "sha2027": "State House of Assembly (6 Feb 2027)"},
    "max_photos": 5, "max_photo_mb": 30, "max_video_mb": 250,
    "max_submissions_per_ip_per_day": 40, "max_upload_mb_per_ip_per_day": 1500, "max_challenges_per_ip_per_day": 30, "max_claims_per_ip_per_day": 30,
    "seal_every_seconds": 60, "checkpoint_every_seconds": 600, "staging_hours": 72, "slots": 32,
    "trust_proxy": False,
}
HOW_SEEN = {"posted": "Posted at the polling unit after counting", "handed": "A copy handed to a party agent or observer",
            "watched": "Photographed while being filled in or announced", "other": "Other (explain in the notes)"}
ROLES = ("form", "close-up", "angle", "context", "video")
FORM_TYPES = {"EC8A": "Polling unit result (EC8A)", "EC8B": "Ward collation (EC8B)", "EC8C": "Local government collation (EC8C)",
              "EC8D": "State collation (EC8D)", "EC8E": "Declaration of result (EC8E)"}
AREA_PARTS = {"EC8A": 4, "EC8B": 3, "EC8C": 2, "EC8D": 1, "EC8E": 0}
CAPACITIES = {"citizen": "A voter or member of the public", "party_agent": "An accredited polling or collation agent of a party",
              "observer": "An accredited election observer", "journalist": "An accredited journalist"}
AREA_RE = {4: re.compile(r"\d{1,2}/\d{1,2}/\d{1,2}/\d{1,4}"), 3: re.compile(r"\d{1,2}/\d{1,2}/\d{1,2}"), 2: re.compile(r"\d{1,2}/\d{1,2}"), 1: re.compile(r"\d{1,2}"), 0: re.compile(r"NG")}
META_SCHEMA = """
CREATE TABLE IF NOT EXISTS capture_meta(submission_id INTEGER PRIMARY KEY, form_type TEXT NOT NULL, capacity TEXT NOT NULL, party TEXT);
CREATE TRIGGER IF NOT EXISTS capture_meta_no_update BEFORE UPDATE ON capture_meta BEGIN SELECT RAISE(ABORT,'capture_meta is write-once'); END;
CREATE TRIGGER IF NOT EXISTS capture_meta_no_delete BEFORE DELETE ON capture_meta BEGIN SELECT RAISE(ABORT,'capture_meta is write-once'); END;
"""


def parties_of(d):
    try:
        import autoread as _AR
        return ((inv.load_config(d).get("ai_reader") or {}).get("parties")) or _AR.DEFAULT_PARTIES
    except Exception:
        return []
SCHEMA = """
CREATE TABLE IF NOT EXISTS captures(id INTEGER PRIMARY KEY AUTOINCREMENT, submission_id INTEGER UNIQUE NOT NULL, receipt_hash TEXT UNIQUE NOT NULL,
  received_at TEXT NOT NULL, phone_time TEXT, clock_skew_seconds REAL, how_seen TEXT NOT NULL, files TEXT NOT NULL, phone_quality TEXT, server_quality TEXT,
  location TEXT, client TEXT, signed_receipt TEXT NOT NULL);
CREATE TRIGGER IF NOT EXISTS captures_no_update BEFORE UPDATE ON captures BEGIN SELECT RAISE(ABORT,'captures are write-once'); END;
CREATE TRIGGER IF NOT EXISTS captures_no_delete BEFORE DELETE ON captures BEGIN SELECT RAISE(ABORT,'captures are write-once'); END;
"""
HEX64 = re.compile(r"[0-9a-f]{64}")
CODE_RE = re.compile(r"[A-Za-z0-9_-]{22,64}")


def cfg(d):
    c = dict(DEFAULTS)
    try:
        c.update(inv.load_config(d).get("capture") or {})
    except OSError:
        pass
    return c


def open_db(d):
    db = IN.open_db(d)
    db.executescript(SCHEMA + WT.SCHEMA + META_SCHEMA)
    return db


def canon(v):
    return json.dumps(v, sort_keys=True, separators=(",", ":"), ensure_ascii=True).encode()


def seed(env=None):
    env = env if env is not None else os.environ
    v = (env.get(KEY_ENV) or "").strip()
    if not HEX64.fullmatch(v):
        raise SystemExit("Set %s to 64 hex characters from `py capture.py keygen` (an environment variable, never a file)." % KEY_ENV)
    return bytes.fromhex(v)


def sign_receipt(body, s):
    return {"body": body, "public_key": ed25519.public_key(s).hex(), "signature": ed25519.sign(s, canon(body)).hex(), "algorithm": "Ed25519 over canonical JSON of body"}


def verify_receipt(r, expected_public_key=None):
    try:
        ok = ed25519.verify(bytes.fromhex(r["public_key"]), canon(r["body"]), bytes.fromhex(r["signature"]))
    except Exception:
        return False
    return ok and (expected_public_key is None or r["public_key"] == expected_public_key)


def staging_dir(d):
    p = os.path.join(d, "capture", "staging")
    os.makedirs(p, exist_ok=True)
    return p


def _find(d, sha):
    for base in (staging_dir(d), os.path.join(d, "archive", "objects")):
        if os.path.isdir(base):
            for ext in (".jpg", ".png", ".webp", ".heic", ".avif", ".tif", ".gif", ".bmp", ".mp4", ".mov", ".webm"):
                p = os.path.join(base, sha + ext)
                if os.path.exists(p):
                    return p, ext
    return None, None


def stage_stream(d, rfile, n, claimed, limit):
    """Streams n bytes to a temporary file while hashing. Returns (sha, ext, kind, size, new)."""
    if claimed is not None and not HEX64.fullmatch(claimed):
        raise ValueError("bad fingerprint header")
    if n <= 0 or n > limit:
        raise ValueError("file too large or empty")
    sd = staging_dir(d)
    tmp = os.path.join(sd, ".up-" + secrets.token_hex(8))
    h = hashlib.sha256()
    head = b""
    got = 0
    try:
        with open(tmp, "wb") as fh:
            while got < n:
                chunk = rfile.read(min(1 << 20, n - got))
                if not chunk:
                    break
                if len(head) < 64:
                    head += chunk[: 64 - len(head)]
                h.update(chunk)
                fh.write(chunk)
                got += len(chunk)
        if got != n:
            raise ValueError("upload incomplete")
        sha = h.hexdigest()
        if claimed is not None and sha != claimed:
            raise ValueError("the file changed in transit (fingerprint mismatch); it was not kept")
        s = IN.sniff(head + b"\0" * 16)
        if not s or s[1] not in ("image", "video"):
            raise ValueError("only photos (JPEG, PNG, WebP, HEIC) and videos (MP4, MOV, WebM) are accepted")
        ext, kind = s
        old, _ = _find(d, sha)
        if old:
            os.remove(tmp)
            return sha, ext, kind, n, False
        os.replace(tmp, os.path.join(sd, sha + ext))
        return sha, ext, kind, n, True
    finally:
        if os.path.exists(tmp):
            os.remove(tmp)


def _measure(gray):
    """Sharpness (variance of the Laplacian) and clipped-highlight share of a grayscale image no larger than 512 px, the same measure the phone uses."""
    try:
        import numpy as np
        g = np.asarray(gray, dtype=np.float32)
        lap = 4 * g[1:-1, 1:-1] - g[:-2, 1:-1] - g[2:, 1:-1] - g[1:-1, :-2] - g[1:-1, 2:]
        return float(lap.var()), float((g >= 254).mean())
    except ImportError:
        w, h = gray.size
        px = list(gray.getdata())
        vals = [4 * px[y * w + x] - px[y * w + x - 1] - px[y * w + x + 1] - px[(y - 1) * w + x] - px[(y + 1) * w + x] for y in range(1, h - 1) for x in range(1, w - 1)]
        m = sum(vals) / max(1, len(vals))
        return sum((v - m) ** 2 for v in vals) / max(1, len(vals)), sum(1 for v in px if v >= 254) / max(1, len(px))


def warnings_for(width, height, sharp, clipped):
    w = []
    if sharp < 60:
        w.append("may be blurry")
    if clipped > 0.6:
        w.append("overexposed: the whole photo is very bright")
    elif clipped > 0.01:
        w.append("glare or very bright patches")
    if min(width, height) < 1000:
        w.append("low resolution")
    return w


def server_quality(path, kind):
    """The server's own measurement of a photo (the phone's report is kept too, but not relied on). Thresholds are first settings, not calibrated on real forms."""
    if kind != "image":
        return {"checked": False}
    try:
        import formvision
        from PIL import Image
        with Image.open(path) as im:
            w, h = im.size
            g = im.convert("L")
            g.thumbnail((512, 512))
            sharp, clipped = _measure(g)
        return {"checked": True, "width": w, "height": h, "sharpness": round(sharp), "clipped_highlights": round(clipped, 3), "warnings": warnings_for(w, h, sharp, clipped)}
    except Exception as e:
        return {"checked": False, "reason": type(e).__name__}


def _num(v, lo, hi):
    if isinstance(v, bool) or not isinstance(v, (int, float)) or not math.isfinite(v) or not lo <= v <= hi:
        raise ValueError("invalid location")
    return v


def _phone_time(v):
    if v is None:
        return None, None
    if not isinstance(v, str) or len(v) > 40 or not re.fullmatch(r"\d{4}-\d\d-\d\dT\d\d:\d\d:\d\d(\.\d+)?(Z|[+-]\d\d:\d\d)", v):
        raise ValueError("invalid phone time")
    from datetime import datetime
    t = datetime.fromisoformat(v.replace("Z", "+00:00"))
    return v, t


def receive(d, m, env=None, lock=None):
    """Records one capture. m is the JSON the page sends. Returns the signed receipt. Idempotent on the receipt code."""
    c = cfg(d)
    s = seed(env)
    if not isinstance(m, dict):
        raise ValueError("invalid request")
    code = m.get("receipt_code")
    if not isinstance(code, str) or not CODE_RE.fullmatch(code):
        raise ValueError("invalid receipt code")
    rh = hashlib.sha256(code.encode()).hexdigest()
    election = str(m.get("election") or "").strip().lower()
    if election not in c["elections"]:
        raise ValueError("Choose the election.")
    ftype = str(m.get("form_type") or "EC8A").strip().upper()
    if ftype not in FORM_TYPES:
        raise ValueError("Choose which result form this is.")
    pu = str(m.get("pu_code") or "").strip().upper()
    if not AREA_RE[AREA_PARTS[ftype]].fullmatch(pu):
        raise ValueError({"EC8A": "The polling unit code must look like 13/02/03/005.", "EC8B": "The ward code must look like 13/02/03.",
                          "EC8C": "The local government code must look like 13/02.", "EC8D": "The state code must look like 13.",
                          "EC8E": "For the declaration form, enter NG."}[ftype])
    capacity = str(m.get("capacity") or "citizen").strip()
    if capacity not in CAPACITIES:
        raise ValueError("Say in what capacity you took the photo.")
    party = None
    if capacity == "party_agent":
        party = str(m.get("party") or "").strip().upper()
        if party not in parties_of(d):
            raise ValueError("Choose the party you are an agent for.")
    how = m.get("how_seen")
    if how not in HOW_SEEN:
        raise ValueError("Say how you saw the form.")
    files = m.get("files")
    if not isinstance(files, list) or not files:
        raise ValueError("Add at least one photo of the form.")
    photos = [f for f in files if isinstance(f, dict) and f.get("role") != "video"]
    vids = [f for f in files if isinstance(f, dict) and f.get("role") == "video"]
    if not photos or len(photos) > int(c["max_photos"]) or len(vids) > 1 or len(photos) + len(vids) != len(files):
        raise ValueError("Between 1 and %d photos and at most one video." % int(c["max_photos"]))
    if not any(f.get("role") == "form" for f in photos):
        raise ValueError("Mark one photo as the whole form.")
    shas = []
    for f in files:
        if f.get("role") not in ROLES or not isinstance(f.get("sha256"), str) or not HEX64.fullmatch(f["sha256"]):
            raise ValueError("invalid file entry")
        if f["sha256"] in shas:
            raise ValueError("the same file is listed twice")
        shas.append(f["sha256"])
    desc = IN.clean_text(m.get("notes"), 800)
    loc = None
    if m.get("location") is not None:
        L = m["location"]
        if not isinstance(L, dict):
            raise ValueError("invalid location")
        loc = {"lat": _num(L.get("lat"), -90, 90), "lon": _num(L.get("lon"), -180, 180), "accuracy_m": _num(L.get("accuracy_m", 0), 0, 100000)}
    pq = m.get("phone_quality") or {}
    if not isinstance(pq, dict) or len(canon(pq)) > 20000:
        raise ValueError("invalid quality report")
    client = m.get("client") or {}
    if not isinstance(client, dict) or len(canon(client)) > 2000:
        raise ValueError("invalid client report")
    pt, ptd = _phone_time(m.get("phone_time"))
    wit = None
    if m.get("witness") is not None:
        wpub = WT.public_key(env)
        if not wpub:
            raise ValueError("Witness registration is not available on this server.")
        wit = WT.clean(m["witness"])
    pre = {}
    for f in files:
        p, ext = _find(d, f["sha256"])
        if p:
            pre[f["sha256"]] = server_quality(p, "video" if ext in (".mp4", ".mov", ".webm") else "image")
    lock = lock or threading.Lock()
    with lock:
        db = open_db(d)
        try:
            old = db.execute("SELECT c.signed_receipt, s.election, s.pu_code, s.files FROM captures c JOIN submissions s ON s.id=c.submission_id WHERE c.receipt_hash=?", (rh,)).fetchone()
            if old:
                if old["election"] != election or old["pu_code"] != pu or sorted(x["sha256"] for x in json.loads(old["files"])) != sorted(shas):
                    raise ValueError("this receipt code was already used for a different capture")
                return json.loads(old["signed_receipt"])
            if db.execute("SELECT 1 FROM submissions WHERE receipt_hash=?", (rh,)).fetchone():
                raise ValueError("this receipt code was already used")
            meta, sq = [], {}
            for f in files:
                p, ext = _find(d, f["sha256"])
                if not p:
                    raise ValueError("a file was not uploaded yet; the phone will retry")
                kind = "video" if ext in (".mp4", ".mov", ".webm") else "image"
                if (f["role"] == "video") != (kind == "video"):
                    raise ValueError("a video is listed as a photo or the other way round")
                size = os.path.getsize(p)
                meta.append({"sha256": f["sha256"], "ext": ext, "kind": kind, "size": size, "role": f["role"]})
            od = os.path.join(d, "archive", "objects")
            os.makedirs(od, exist_ok=True)
            for x in meta:
                p, _ = _find(d, x["sha256"])
                dst = os.path.join(od, x["sha256"] + x["ext"])
                if os.path.abspath(p) != os.path.abspath(dst):
                    if os.path.exists(dst):
                        os.remove(p)
                    else:
                        os.replace(p, dst)
                h = hashlib.sha256()
                with open(dst, "rb") as fh:
                    for chunk in iter(lambda: fh.read(1 << 20), b""):
                        h.update(chunk)
                if h.hexdigest() != x["sha256"]:
                    raise ValueError("stored file does not match its fingerprint")
                sq[x["sha256"]] = pre.get(x["sha256"]) or server_quality(dst, x["kind"])
            created = inv.now()
            from datetime import datetime
            skew = (ptd - datetime.fromisoformat(created.replace("Z", "+00:00"))).total_seconds() if ptd else None
            fp = IN.submission_fingerprint(created, election, pu, "posted_copy", desc, [x["sha256"] for x in meta])
            cur = db.execute("INSERT INTO submissions(receipt_hash,created_at,election,pu_code,category,description,fingerprint,files,status,source_url) VALUES(?,?,?,?,?,?,?,?,?,?)",
                             (rh, created, election, pu, "posted_copy", desc, fp, json.dumps([{k: x[k] for k in ("sha256", "ext", "kind", "size")} for x in meta]), "received", None))
            sid = cur.lastrowid
            db.execute("INSERT INTO capture_meta VALUES(?,?,?,?)", (sid, ftype, capacity, party))
            body = {"v": 1, "type": "civiclens-capture-receipt", "submission": sid, "received_at": created, "election": election, "pu_code": pu,
                    "form_type": ftype, "capacity": capacity,
                    "how_seen": how, "fingerprint": fp, "files": [{k: x[k] for k in ("sha256", "kind", "size", "role")} for x in meta],
                    "receipt_code_sha256": rh, "notes_sha256": hashlib.sha256(desc.encode()).hexdigest(),
                    "statement": "CivicLens received these files with these fingerprints at this time. It does not say the pictures are genuine or what they show."}
            rec = sign_receipt(body, s)
            db.execute("INSERT INTO captures(submission_id,receipt_hash,received_at,phone_time,clock_skew_seconds,how_seen,files,phone_quality,server_quality,location,client,signed_receipt) "
                       "VALUES(?,?,?,?,?,?,?,?,?,?,?,?)",
                       (sid, rh, created, pt, skew, how, json.dumps(meta), json.dumps(pq), json.dumps(sq), json.dumps(loc) if loc else None, json.dumps(client), json.dumps(rec)))
            if wit:
                WT.record(db, sid, wit, wpub, created)
            inv.event(db, "evidence_received", "A capture of a result form with %d file(s) was received. Combined fingerprint %s. It is held privately until it is reviewed." % (len(meta), fp), author="system")
            db.commit()
            return rec
        finally:
            db.close()


def status(d, code):
    if not isinstance(code, str) or not CODE_RE.fullmatch(code):
        return None
    rh = hashlib.sha256(code.encode()).hexdigest()
    db = open_db(d)
    try:
        r = db.execute("SELECT c.signed_receipt, c.submission_id, s.status, s.fingerprint FROM captures c JOIN submissions s ON s.id=c.submission_id WHERE c.receipt_hash=?", (rh,)).fetchone()
        wst = WT.status(db, r["submission_id"]) if r else None
    finally:
        db.close()
    if not r:
        return None
    lp, _ = merkle._paths(d)
    idx = None
    if os.path.exists(lp):
        for i, line in enumerate(x for x in open(lp, "rb").read().split(b"\n") if x.strip()):
            if r["fingerprint"].encode() in line:
                idx = i
                break
    cps = merkle.checkpoints(d)
    cp = next((c for c in cps if idx is not None and c["size"] > idx), None)
    return {"status": r["status"], "receipt": json.loads(r["signed_receipt"]), "witness": wst,
            "public_history": {"recorded": idx is not None, "line": idx, "signed_checkpoint": bool(cp), "checkpoint_time": cp["time"] if cp else None}}


def withdraw_witness(d, code, lock=None):
    if not isinstance(code, str) or not CODE_RE.fullmatch(code):
        raise ValueError("invalid receipt code")
    rh = hashlib.sha256(code.encode()).hexdigest()
    with (lock or threading.Lock()):
        db = open_db(d)
        try:
            r = db.execute("SELECT submission_id FROM captures WHERE receipt_hash=?", (rh,)).fetchone()
            if not r:
                raise ValueError("no capture matches that code")
            ok = WT.withdraw(db, r[0], inv.now())
            db.commit()
            return ok
        finally:
            db.close()


class Sealer(threading.Thread):
    """Moves new receipts into the public history every seal_every_seconds and signs a checkpoint every checkpoint_every_seconds."""
    daemon = True

    def __init__(self, d, lock, env=None):
        super().__init__()
        self.d, self.lock, self.env = d, lock, env if env is not None else os.environ
        self.stop = threading.Event()
        self.last_cp = 0.0
        self.last_events = None

    def once(self):
        c = cfg(self.d)
        with self.lock:
            db = open_db(self.d)
            try:
                n = db.execute("SELECT COUNT(*) FROM events").fetchone()[0]
                if n != self.last_events:
                    inv.publish(db, self.d, "election", inv.load_config(self.d).get("publisher", "operator"))
                    self.last_events = n
            finally:
                db.close()
        out = {"sealed_events": self.last_events}
        if self.env.get(merkle.ENV) and time.time() - self.last_cp >= float(c["checkpoint_every_seconds"]):
            out["checkpoint"] = merkle.checkpoint(self.d, self.env)
            self.last_cp = time.time()
            if out["checkpoint"] and (inv.load_config(self.d).get("anchor") or {}).get("tsa_urls"):
                try:
                    import anchor
                    out["timestamps"] = anchor.stamp(self.d)
                except Exception as e:
                    out["timestamp_error"] = type(e).__name__
        return out

    def run(self):
        while not self.stop.wait(float(cfg(self.d)["seal_every_seconds"])):
            try:
                self.once()
            except Exception as e:
                sys.stderr.write("seal failed: %s\n" % e)


TYPES = {".html": "text/html; charset=utf-8", ".js": "text/javascript; charset=utf-8", ".webmanifest": "application/manifest+json", ".svg": "image/svg+xml"}
CSP = ("default-src 'none'; script-src 'self'; style-src 'self' 'unsafe-inline'; img-src 'self' blob: data:; media-src 'self' blob: mediastream:; "
       "connect-src 'self'; worker-src 'self'; manifest-src 'self'; frame-ancestors 'none'; form-action 'none'; base-uri 'none'")


class Handler(http.server.BaseHTTPRequestHandler):
    server_version = "CivicLens"
    sys_version = ""
    timeout = 120

    def log_message(self, *a):
        pass

    def send(self, code, body, ctype="application/json", extra=None):
        if isinstance(body, (dict, list)):
            body = json.dumps(body).encode()
        self.send_response(code)
        self.send_header("Content-Type", ctype)
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Cache-Control", "no-store")
        self.send_header("X-Content-Type-Options", "nosniff")
        self.send_header("Referrer-Policy", "no-referrer")
        self.send_header("Content-Security-Policy", CSP)
        self.send_header("Permissions-Policy", "camera=(self), geolocation=(self), microphone=()")
        for k, v in (extra or {}).items():
            self.send_header(k, v)
        self.end_headers()
        self.wfile.write(body)

    def _client(self):
        """The phone's address, for rate limits only (never stored). Behind a trusted local proxy (Caddy), the proxy appends the real address to
        X-Forwarded-For; only the last entry is used, because earlier entries can be written by the phone itself."""
        ip = self.client_address[0]
        if self.server.trust_proxy and ip in ("127.0.0.1", "::1"):
            xff = [x.strip() for x in (self.headers.get("X-Forwarded-For") or "").split(",") if x.strip()]
            if xff:
                return xff[-1]
        return ip

    def _key(self):
        return hashlib.sha256(self.server.salt + self._client().encode()).hexdigest()

    def _allow(self, kind, amount, limit):
        now = time.time()
        k = (kind, self._key())
        with self.server.rate_lock:
            if len(self.server.hits) > 50000:
                for kk, v in list(self.server.hits.items()):
                    if not any(now - t < 86400 for t, _ in v):
                        self.server.hits.pop(kk, None)
                if len(self.server.hits) > 50000:
                    return False
            v = [(t, a) for t, a in self.server.hits.get(k, []) if now - t < 86400]
            if sum(a for _, a in v) + amount > limit:
                self.server.hits[k] = v
                return False
            v.append((now, amount))
            self.server.hits[k] = v
            return True

    def do_GET(self):
        path = urllib.parse.urlparse(self.path).path
        if path == "/" or (path == "/index.html" and not site_file(self.server.d, "index.html")):
            import home
            self.send(200, home.home_page(self.server.d).encode(), "text/html; charset=utf-8")
            return
        if path in ("/capture", "/capture/"):
            name = "index.html"
        elif path in ("/check", "/check.html"):
            name = "check.html"
        elif path in ("/capture.js", "/queue.js", "/sw.js", "/manifest.webmanifest", "/icon.svg", "/check.js"):
            name = path[1:]
        elif path == "/api/receipt-key":
            pub = ed25519.public_key(self.server.seed).hex()
            self.send(200, {"algorithm": "Ed25519", "public_key": pub, "key_id": pub[:16]})
            return
        elif path == "/api/config":
            c = cfg(self.server.d)
            self.send(200, {"elections": c["elections"], "how_seen": HOW_SEEN, "form_types": FORM_TYPES, "capacities": CAPACITIES, "parties": parties_of(self.server.d), "max_photos": c["max_photos"], "max_photo_mb": c["max_photo_mb"], "max_video_mb": c["max_video_mb"],
                            "witness_optin": bool(WT.public_key(self.server.env)), "witness_roles": WT.ROLES,
                            "ai_reads_photos": ((inv.load_config(self.server.d).get("ai_reader") or {}).get("send_capture_photos_to_ai") is True)})
            return
        elif path == "/healthz":
            self.send(200, b"ok", "text/plain")
            return
        elif path in ("/status", "/health"):
            import health
            if path == "/health":
                h = health.check(self.server.d)
                self.send(200 if h["ok"] else 503, h)
            else:
                self.send(200, health.page(self.server.d).encode(), "text/html; charset=utf-8")
            return
        elif path in ("/unit", "/contests", "/ladder"):
            import unitpage
            q = urllib.parse.parse_qs(urllib.parse.urlparse(self.path).query)
            body = unitpage.unit_page(self.server.d, (q.get("code") or [""])[0][:40]) if path == "/unit" else unitpage.contests_page(self.server.d) if path == "/contests" else __import__("ladder").page(self.server.d, *[(q.get(k) or [""])[0][:60] for k in "esl"])
            self.send(200, body.encode(), "text/html; charset=utf-8")
            return
        elif path in ("/records", "/records/"):
            self.send(200, records_page(self.server.d).encode(), "text/html; charset=utf-8")
            return
        elif path.startswith("/public/"):
            f = public_file(self.server.d, path[len("/public/"):])
            if not f:
                self.send(404, {"error": "not found"})
                return
            self.send(200, open(f, "rb").read(), PUBLIC_TYPES[os.path.splitext(f)[1]], {"Cache-Control": "no-cache"})
            return
        else:
            f = site_file(self.server.d, path.lstrip("/"))
            if f:
                self.send(200, open(f, "rb").read(), SITE_TYPES[os.path.splitext(f)[1]], {"Cache-Control": "no-cache"})
                return
            self.send(404, {"error": "not found"})
            return
        p = os.path.join(STATIC, name)
        body = open(p, "rb").read()
        extra = {"Service-Worker-Allowed": "/"} if name == "sw.js" else None
        self.send(200, body, TYPES.get(os.path.splitext(name)[1], "application/octet-stream"), extra)

    def do_POST(self):
        path = urllib.parse.urlparse(self.path).path
        c = cfg(self.server.d)
        if self.headers.get("Transfer-Encoding") or len(self.headers.get_all("Content-Length", [])) != 1:
            self.send(400, {"error": "invalid request framing"})
            return
        try:
            n = int(self.headers.get("Content-Length"))
        except (TypeError, ValueError):
            self.send(400, {"error": "invalid length"})
            return
        try:
            if path == "/api/blob":
                limit = int(c["max_video_mb"] if self.headers.get("X-Role") == "video" else c["max_photo_mb"]) * 1024 * 1024
                if not self._allow("bytes", max(n, 0), int(c["max_upload_mb_per_ip_per_day"]) * 1024 * 1024):
                    self.send(429, {"error": "daily upload limit reached for this connection"})
                    return
                claimed = (self.headers.get("X-Content-SHA256") or "").strip().lower() or None
                sha, ext, kind, size, new = stage_stream(self.server.d, self.rfile, n, claimed, limit)
                self.send(200, {"sha256": sha, "kind": kind, "size": size, "stored": "new" if new else "already"})
            elif path == "/api/submit":
                if n <= 0 or n > 200000:
                    self.send(413, {"error": "request too large"})
                    return
                m = json.loads(self.rfile.read(n))
                if not self._allow("submit", 1, int(c["max_submissions_per_ip_per_day"])):
                    self.send(429, {"error": "too many submissions from this connection today"})
                    return
                if isinstance(m, dict) and isinstance(m.get("client"), dict):
                    m["client"].pop("connection", None)
                if isinstance(m, dict):
                    m.setdefault("client", {})
                    if isinstance(m["client"], dict):
                        m["client"]["connection"] = self._key()[:24]     # salted per server run: groups one connection's sends, never its address
                rec = receive(self.server.d, m, self.server.env, self.server.lock)
                self.send(200, {"receipt": rec})
            elif path == "/api/status":
                if n <= 0 or n > 4096:
                    self.send(413, {"error": "request too large"})
                    return
                r = status(self.server.d, json.loads(self.rfile.read(n)).get("code"))
                self.send(200 if r else 404, r or {"error": "no capture matches that code"})
            elif path in ("/api/challenge", "/api/claim"):
                if n <= 0 or n > 8192:
                    self.send(413, {"error": "request too large"})
                    return
                m = json.loads(self.rfile.read(n))
                kind = path.rsplit("/", 1)[1]
                if not self._allow(kind, 1, int(c["max_%ss_per_ip_per_day" % kind])):
                    self.send(429, {"error": "too many requests from this connection today"})
                    return
                import ag_claims
                self.send(200, (ag_claims.receive_challenge if kind == "challenge" else ag_claims.receive_claim)(self.server.d, m))
            elif path == "/api/witness-withdraw":
                if n <= 0 or n > 4096:
                    self.send(413, {"error": "request too large"})
                    return
                self.send(200, {"withdrawn": withdraw_witness(self.server.d, json.loads(self.rfile.read(n)).get("code"), self.server.lock)})
            else:
                self.send(404, {"error": "not found"})
        except ValueError as e:
            self.send(400, {"error": str(e)})
        except (TimeoutError, ConnectionError, OSError):
            return


PUBLIC_TYPES = {".json": "application/json", ".jsonl": "application/x-ndjson; charset=utf-8", ".csv": "text/csv; charset=utf-8", ".md": "text/markdown; charset=utf-8",
                ".txt": "text/plain; charset=utf-8", ".xml": "application/atom+xml"}


def public_file(d, rel):
    """A file under DIR/public, by a plain relative path, only of the listed types. Nothing outside DIR/public, no hidden files."""
    rel = urllib.parse.unquote(rel)
    if not rel or "\\" in rel or any(p in ("", ".", "..") or p.startswith(".") for p in rel.split("/")):
        return None
    base = os.path.realpath(os.path.join(d, "public"))
    f = os.path.realpath(os.path.join(base, rel))
    if not f.startswith(base + os.sep) or os.path.splitext(f)[1] not in PUBLIC_TYPES or not os.path.isfile(f):
        return None
    return f


SITE_TYPES = {".html": "text/html; charset=utf-8", ".css": "text/css; charset=utf-8", ".js": "text/javascript; charset=utf-8", ".json": "application/json",
              ".csv": "text/csv; charset=utf-8", ".svg": "image/svg+xml", ".png": "image/png", ".txt": "text/plain; charset=utf-8", ".xml": "application/atom+xml", ".ics": "text/calendar"}


def site_file(d, rel):
    """A page of the public website the investigator rebuilds each cycle (DIR/site). Same rules as public_file: no hidden files, nothing outside."""
    rel = urllib.parse.unquote(rel)
    if not rel or "\\" in rel or any(p in ("", ".", "..") or p.startswith(".") for p in rel.split("/")):
        return None
    base = os.path.realpath(os.path.join(d, "site"))
    f = os.path.realpath(os.path.join(base, rel))
    if not f.startswith(base + os.sep) or os.path.splitext(f)[1] not in SITE_TYPES or not os.path.isfile(f):
        return None
    return f


def records_page(d, limit=300):
    """The public history, newest first, as a plain page (the signed file itself is at /public/changelog.jsonl)."""
    import html
    p = os.path.join(d, "public", "changelog.jsonl")
    rows = []
    if os.path.exists(p):
        for raw in open(p, encoding="utf-8").read().splitlines()[-limit:]:
            try:
                rows.append(json.loads(raw))
            except ValueError:
                pass
    E = html.escape
    items = "\n".join('<li><span class="k">%s</span> <span class="t">%s</span><br>%s</li>' % (E(str(r.get("kind", ""))), E(str(r.get("ts", ""))), E(str(r.get("text", "")))) for r in reversed(rows))
    links = " &middot; ".join('<a href="/public/%s">%s</a>' % (x, x) for x in ("changelog.jsonl", "agents/status.json", "agents/collation_bounds.json", "agents/reported_figures.csv", "agents/bulletin/today.md"))
    return ("<!doctype html><html lang=en><head><meta charset=utf-8><meta name=viewport content='width=device-width,initial-scale=1'><title>CivicLens public records</title>"
            "<style>body{font:15px/1.5 system-ui,sans-serif;max-width:860px;margin:0 auto;padding:14px;color:#17201b}h1{font-size:20px}li{margin:0 0 12px}.k{font-weight:600;color:#0b5d3b}"
            ".t{color:#5b665f;font-size:13px}ul{padding-left:18px}</style></head><body><h1>CivicLens public records</h1>"
            "<p>Every line published automatically, newest first. Each is arithmetic or a comparison, not a statement about cause. The signed history: %s. "
            "To challenge a reading or check a circulating result sheet: <a href='/check'>/check</a>. Your polling unit: <a href='/unit'>/unit</a>. The collation ladder: <a href='/ladder'>/ladder</a>. 2027 contests: <a href='/contests'>/contests</a>.</p><ul>%s</ul></body></html>" % (links, items or "<li>Nothing published yet.</li>"))


class Server(socketserver.ThreadingMixIn, http.server.HTTPServer):
    daemon_threads = True

    def __init__(self, addr, d, env=None, seal=True):
        self.env = env if env is not None else os.environ
        self.seed = seed(self.env)
        super().__init__(addr, Handler)
        self.d = d
        open_db(d).close()
        self.salt = secrets.token_bytes(16)
        self.hits = {}
        self.lock = threading.Lock()
        self.rate_lock = threading.Lock()
        self.slots = threading.BoundedSemaphore(int(cfg(d)["slots"]))
        self.trust_proxy = bool(cfg(d).get("trust_proxy"))
        self.sealer = Sealer(d, self.lock, self.env)
        if seal:
            self.sealer.start()

    def process_request(self, request, client_address):
        if not self.slots.acquire(blocking=False):
            self.shutdown_request(request)
            return
        try:
            super().process_request(request, client_address)
        except BaseException:
            self.slots.release()
            raise

    def process_request_thread(self, request, client_address):
        try:
            super().process_request_thread(request, client_address)
        finally:
            self.slots.release()


def show(d, sid):
    db = open_db(d)
    try:
        r = db.execute("SELECT * FROM captures WHERE submission_id=?", (int(sid),)).fetchone()
        s = db.execute("SELECT * FROM submissions WHERE id=?", (int(sid),)).fetchone()
    finally:
        db.close()
    if not r:
        return None
    out = dict(r)
    for k in ("files", "phone_quality", "server_quality", "location", "client", "signed_receipt"):
        out[k] = json.loads(out[k]) if out[k] else None
    out["submission"] = {k: s[k] for k in ("election", "pu_code", "description", "status", "fingerprint")}
    return out


def prune(d):
    c = cfg(d)
    cut = time.time() - float(c["staging_hours"]) * 3600
    n = 0
    sd = staging_dir(d)
    for f in os.listdir(sd):
        p = os.path.join(sd, f)
        if os.path.isfile(p) and os.path.getmtime(p) < cut:
            os.remove(p)
            n += 1
    return n


def main(argv=None):
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    sub = ap.add_subparsers(dest="cmd", required=True)
    sub.add_parser("keygen")
    s = sub.add_parser("serve"); s.add_argument("dir"); s.add_argument("--host", default="127.0.0.1"); s.add_argument("--port", type=int, default=8090)
    w = sub.add_parser("show"); w.add_argument("dir"); w.add_argument("id", type=int)
    l = sub.add_parser("list"); l.add_argument("dir"); l.add_argument("--pu")
    v = sub.add_parser("verify-receipt"); v.add_argument("file"); v.add_argument("--public-key")
    p = sub.add_parser("prune"); p.add_argument("dir")
    a = ap.parse_args(argv)
    if a.cmd == "keygen":
        k = secrets.token_hex(32)
        print("Receipt signing key (set as %s; keep it secret, never in a file or chat):\n%s\nPublic key (publish this): %s" % (KEY_ENV, k, ed25519.public_key(bytes.fromhex(k)).hex()))
    elif a.cmd == "serve":
        srv = Server((a.host, a.port), a.dir)
        print("Capture page on http://%s:%d  (put it behind HTTPS before phones use it; Ctrl+C to stop)" % (a.host, a.port))
        try:
            srv.serve_forever()
        except KeyboardInterrupt:
            srv.sealer.once()
    elif a.cmd == "show":
        r = show(a.dir, a.id)
        print(json.dumps(r, indent=1) if r else "No capture with that submission ID.")
    elif a.cmd == "list":
        db = open_db(a.dir)
        try:
            q = "SELECT c.submission_id, c.received_at, s.pu_code, c.how_seen, s.status FROM captures c JOIN submissions s ON s.id=c.submission_id"
            rows = db.execute(q + (" WHERE s.pu_code=?" if a.pu else "") + " ORDER BY c.id DESC", (a.pu,) if a.pu else ()).fetchall()
        finally:
            db.close()
        for r in rows:
            print("%6d  %s  %-14s %-8s %s" % tuple(r))
        print("%d captures" % len(rows))
    elif a.cmd == "verify-receipt":
        r = json.load(open(a.file, encoding="utf-8-sig"))
        r = r.get("receipt", r)
        ok = verify_receipt(r, a.public_key)
        print("VALID receipt signed by %s..." % r["public_key"][:16] if ok else "INVALID: the signature does not match (or a different key than expected)")
        return 0 if ok else 1
    else:
        print("%d staged files removed" % prune(a.dir))
    return 0


if __name__ == "__main__":
    sys.exit(main())
