#!/usr/bin/env python3
"""CivicLens evidence intake 0.1: a place where anyone can send photos or videos about a published result or form. Private by default.

    python intake.py serve DIR [--host 127.0.0.1] [--port 8080]     # the upload page; run it on your own computer first
    python intake.py pending DIR                                      # submissions waiting for you
    python intake.py show DIR ID                                      # what was sent (text, file fingerprints, the unit's published form)
    python intake.py decide DIR ID --publish [--description "text"]  # publish the record (never the files)
    python intake.py decide DIR ID --hold|--reject [--note "why"]

How it works. Every file sent is kept exactly as received, write-once, under DIR/archive/objects with its SHA-256 fingerprint. The server has no
address that serves a stored file, so nothing sent can be opened from the web. The person gets a receipt code, shown once, which proves later what
they sent and when; only a hash of the code is stored. No account, no stored network address, no cookies. At the moment of receipt, the combined
fingerprint and the time go into the public hash-chained history (nothing else), so the time of receipt can be shown without anyone reading the file.
You review each submission on your computer. Publishing shows only: the unit code, the category, the times, the file fingerprints and a short
description with personal data removed, labelled as submitted and not verified. The files themselves are released only when a court, a journalist
or an observer group needs them, and anyone can check that a file matches its published fingerprint.

Not done: the content of photos and videos is not analysed, so a fake or an edited picture is not detected. A fingerprint shows that a file did not
change after it was received. It does not show the picture is genuine. If a file shows a child in a way that is illegal, do not open it again, do
not publish it, and report it to the authorities.
"""
import argparse
import email
import email.policy
import hashlib
import html
import http.server
import json
import os
import re
import secrets
import socketserver
import sys
import threading
import time
import urllib.parse

import investigator as inv
import privacy
import results as R

ISCHEMA = """
CREATE TABLE IF NOT EXISTS submissions(id INTEGER PRIMARY KEY AUTOINCREMENT, receipt_hash TEXT UNIQUE, created_at TEXT, election TEXT, pu_code TEXT, category TEXT,
  description TEXT, public_description TEXT, fingerprint TEXT, files TEXT, status TEXT, note TEXT, reviewed_at TEXT, published_at TEXT, source_url TEXT);
"""
CATEGORIES = {
    "posted_copy": "A photo of the result form posted at the polling unit",
    "form_differs": "A form shown on INEC's portal differs from the one I saw or photographed at the unit",
    "same_form_twice": "The same form appears for more than one unit",
    "figures_dont_add": "The figures on a form do not add up",
    "form_missing": "No form is shown for a unit that voted",
    "other": "Something else about a published result or form",
}
COPY_CATEGORIES = ("posted_copy", "form_differs")  # a photo in one of these categories counts as a second copy of the unit's form
DEFAULTS = {"max_files": 5, "max_total_mb": 100, "max_per_ip_per_day": 20, "max_description": 800, "public_url": ""}
STATUSES = ("received", "published", "held", "rejected")
CODE = re.compile(r"\d{1,2}/\d{1,2}/\d{1,2}/\d{1,4}")
SLUG = re.compile(r"[a-z0-9][a-z0-9_-]{2,60}")


def cfg(d):
    c = dict(DEFAULTS)
    try:
        c.update(inv.load_config(d).get("intake") or {})
    except OSError:
        pass
    return c


def open_db(d):
    db = R.open_results_db(d)
    db.executescript(ISCHEMA)
    try:
        db.execute("ALTER TABLE submissions ADD COLUMN source_url TEXT")      # databases made before links were accepted
    except Exception:
        pass
    return db


def sniff(data):
    """What a file really is, from its first bytes, never from its name. Returns (extension, kind) or None."""
    h = data[:16]
    if h[:3] == b"\xff\xd8\xff":
        return ".jpg", "image"
    if h[:8] == b"\x89PNG\r\n\x1a\n":
        return ".png", "image"
    if h[:4] == b"RIFF" and data[8:12] == b"WEBP":
        return ".webp", "image"
    for sig, ext in ((b"BM", ".bmp"), (b"II*\x00", ".tif"), (b"MM\x00*", ".tif"), (b"GIF87a", ".gif"), (b"GIF89a", ".gif")):
        if h.startswith(sig):
            return ext, "image"
    if data[4:8] == b"ftyp":
        brand = data[8:12]
        if brand in (b"avif", b"avis"):
            return ".avif", "image"
        if brand in (b"heic", b"heix", b"hevc", b"mif1", b"msf1", b"heim", b"heis"):
            return ".heic", "image"
        if brand == b"qt  ":
            return ".mov", "video"
        return ".mp4", "video"
    if h[:4] == b"\x1a\x45\xdf\xa3":
        return ".webm", "video"
    if h[:5] == b"%PDF-":
        return ".pdf", "document"
    return None


def parse_multipart(ctype, body):
    """Returns (fields, files) from a multipart/form-data body. files is a list of bytes."""
    msg = email.message_from_bytes(b"Content-Type: " + ctype.encode("latin-1", "replace") + b"\r\nMIME-Version: 1.0\r\n\r\n" + body, policy=email.policy.HTTP)
    fields, files = {}, []
    if not msg.is_multipart():
        raise ValueError("not a form upload")
    for part in msg.iter_parts():
        name = part.get_param("name", header="content-disposition")
        if not name:
            continue
        payload = part.get_payload(decode=True) or b""
        if part.get_filename() is not None or name == "files":
            if payload:
                files.append(payload)
        else:
            fields[name] = payload.decode("utf-8", "replace")
    return fields, files


LOOSE_PHONE = re.compile(r"(?<![\d/])\+?\d(?:[\s().-]?\d){9,14}(?![\d/])")


def clean_text(s, n):
    """Free text from a person: identifier-like strings are removed, including phone numbers written with spaces or dashes. A reviewer still reads it before publication."""
    s = re.sub(r"[\x00-\x08\x0b\x0c\x0e-\x1f\x7f]", " ", str(s or ""))
    return LOOSE_PHONE.sub("[redacted number]", privacy.redact(s.strip()))[:n]


def submission_fingerprint(created_at, election, pu_code, category, description, file_hashes, source_url=""):
    body = {"created_at": created_at, "election": election, "pu_code": pu_code, "category": category, "description": description, "files": file_hashes}
    if source_url:
        body["source_url"] = source_url
    blob = json.dumps(body,
                      sort_keys=True, separators=(",", ":"), ensure_ascii=True)
    return hashlib.sha256(blob.encode("utf-8")).hexdigest()


def clean_link(u):
    """A public link the person points to, for example a post on a social network. It is only recorded: nothing is fetched from it and nobody logs in."""
    u = str(u or "").strip()
    if not u:
        return ""
    if len(u) > 300 or re.search(r"\s", u) or not re.fullmatch(r"https?://[^/\s]+(?:/\S*)?", u):
        raise ValueError("The link must start with https:// and contain no spaces.")
    return u


def receive(d, fields, files, publish=True):
    """Stores one submission. Returns (receipt, fingerprint). Raises ValueError with a message safe to show the person."""
    c = cfg(d)
    election = str(fields.get("election") or "").strip().lower()
    code = str(fields.get("pu_code") or "").strip()
    cat = str(fields.get("category") or "").strip()
    if not SLUG.fullmatch(election):
        raise ValueError("Choose the election.")
    if not CODE.fullmatch(code):
        raise ValueError("The polling unit code must look like 13/02/03/005.")
    if cat not in CATEGORIES:
        raise ValueError("Choose what you want to report.")
    desc = clean_text(fields.get("description"), int(c["max_description"]))
    link = clean_link(fields.get("source_url"))
    if not files and not link:
        raise ValueError("Add at least one photo, video or document, or the link to a public post or page.")
    if len(files) > int(c["max_files"]):
        raise ValueError("At most %d files at a time." % int(c["max_files"]))
    if sum(len(data) for data in files) > int(c["max_total_mb"]) * 1024 * 1024:
        raise ValueError("Total evidence exceeds the configured size limit.")
    kept = []
    for data in files:
        s = sniff(data)
        if not s:
            raise ValueError("Only photos (JPEG, PNG, WebP, HEIC), videos (MP4, MOV, WebM) and PDF files are accepted.")
        kept.append((data, s))
    db = open_db(d)
    try:
        hashes, meta = [], []
        for data, (ext, kind) in kept:
            h, _ = inv.store_object(d, data, ext)
            hashes.append(h)
            meta.append({"sha256": h, "ext": ext, "kind": kind, "size": len(data)})
        created = inv.now()
        fp = submission_fingerprint(created, election, code, cat, desc, hashes, link)
        receipt = secrets.token_urlsafe(12)
        db.execute("INSERT INTO submissions(receipt_hash,created_at,election,pu_code,category,description,fingerprint,files,status,source_url) VALUES(?,?,?,?,?,?,?,?,?,?)",
                   (hashlib.sha256(receipt.encode()).hexdigest(), created, election, code, cat, desc, fp, json.dumps(meta), "received", link or None))
        inv.event(db, "evidence_received", "A submission with %d file(s)%s was received. Combined fingerprint %s. It is held privately until it is reviewed." % (len(meta), " and a link" if link else "", fp), author="system")
        db.commit()
        if publish:
            inv.publish(db, d, "election", inv.load_config(d).get("publisher", "operator"))
    finally:
        db.close()
    return receipt, fp


def receipt_status(d, receipt):
    db = open_db(d)
    try:
        r = db.execute("SELECT * FROM submissions WHERE receipt_hash=?", (hashlib.sha256(str(receipt).strip().encode()).hexdigest(),)).fetchone()
    finally:
        db.close()
    if not r:
        return None
    return {"received_at": r["created_at"], "status": r["status"], "fingerprint": r["fingerprint"], "files": [(f["sha256"], f["kind"], f["size"]) for f in json.loads(r["files"])]}


# ------------------------------------------------------------------ review
def known_form(db, code):
    try:
        r = db.execute("SELECT form_url, form_sha256, uploaded_at FROM irev_forms WHERE pu_code=? ORDER BY version DESC LIMIT 1", (code,)).fetchone()
    except Exception:
        r = None
    if not r:
        r = db.execute("SELECT form_url, form_sha256, published_at AS uploaded_at FROM pu_results WHERE pu_code=? ORDER BY version DESC LIMIT 1", (code,)).fetchone()
    return dict(r) if r else None


def level(db, d, row):
    """Preliminary unless INEC's own listing shows the same thing. Anonymous submissions cannot prove they are independent, so they are counted, not trusted."""
    if row["category"] == "same_form_twice":
        try:
            import irev
            ck = irev.read_forms(d).get(row["election"], {}).get("checks", {})
            for key in ("same_link", "same_file", "same_doc"):
                if any(row["pu_code"] in codes for _, codes in ck.get(key, [])):
                    return "Established: INEC's own listing shows the same %s on more than one unit" % key[5:]
        except Exception:
            pass
    n = db.execute("SELECT COUNT(*) FROM submissions WHERE status='published' AND election=? AND pu_code=? AND category=?", (row["election"], row["pu_code"], row["category"])).fetchone()[0]
    return "Preliminary: %d separate published submission%s, not independently verified" % (n, "" if n == 1 else "s")


def pending(d):
    db = open_db(d)
    try:
        return [dict(r) for r in db.execute("SELECT id, created_at, election, pu_code, category, status FROM submissions WHERE status IN ('received','held') ORDER BY id")]
    finally:
        db.close()


def show(d, sid):
    db = open_db(d)
    try:
        r = db.execute("SELECT * FROM submissions WHERE id=?", (sid,)).fetchone()
        if not r:
            return None
        out = dict(r)
        out["files"] = json.loads(r["files"])
        out["stored_at"] = [os.path.join(d, "archive", "objects", f["sha256"] + f["ext"]) for f in out["files"]]
        out["published_form"] = known_form(db, r["pu_code"])
        return out
    finally:
        db.close()


def write_public(db, d):
    rows = db.execute("SELECT * FROM submissions WHERE status='published' ORDER BY id").fetchall()
    import csv
    import io
    buf = io.StringIO()
    w = csv.writer(buf, lineterminator="\n")
    w.writerow(["record", "election", "pu_code", "category", "received_at", "published_at", "level", "description", "files", "fingerprint", "source_url"])
    for r in rows:
        files = ";".join("%s:%s:%d" % (f["sha256"], f["kind"], f["size"]) for f in json.loads(r["files"]))
        w.writerow([R.csv_cell(x) for x in (r["fingerprint"][:12], r["election"], r["pu_code"], r["category"], r["created_at"], r["published_at"], level(db, d, r),
                                           r["public_description"] or "", files, r["fingerprint"], r["source_url"] or "")])
    data = buf.getvalue().encode("utf-8")
    h = inv.sha_bytes(data)
    os.makedirs(os.path.join(d, "public", "results"), exist_ok=True)
    with open(os.path.join(d, "public", "results", "submissions.csv"), "wb") as fh:
        fh.write(data)
    db.execute("INSERT OR REPLACE INTO datasets(name,path,sha256,rows,updated,note) VALUES(?,?,?,?,?,?)",
               ("submissions", "results/submissions.csv", h, len(rows), inv.now(),
                "Published records of submitted evidence: unit, category, times, file fingerprints and a short description. The files are not published. Submitted, not verified."))


def decide(d, sid, action, note=None, description=None, publish=True):
    if action not in ("publish", "hold", "reject"):
        raise ValueError("action must be publish, hold or reject")
    db = open_db(d)
    try:
        r = db.execute("SELECT * FROM submissions WHERE id=?", (sid,)).fetchone()
        if not r:
            raise ValueError("no submission with that number")
        status = {"publish": "published", "hold": "held", "reject": "rejected"}[action]
        pub_desc = clean_text(description if description is not None else r["description"], 800) if action == "publish" else None
        db.execute("UPDATE submissions SET status=?, note=?, reviewed_at=?, published_at=?, public_description=? WHERE id=?",
                   (status, (note or "")[:300] or None, inv.now(), inv.now() if action == "publish" else None, pub_desc, sid))
        if action == "publish":
            inv.event(db, "evidence_published", "Submitted evidence published for unit %s (%s): fingerprint %s. Submitted, not verified. The files stay private."
                      % (r["pu_code"], CATEGORIES[r["category"]], r["fingerprint"]), author="system")
        else:
            inv.event(db, "evidence_reviewed", "A submission (fingerprint %s) was reviewed and is %s. The file stays in the private archive." % (r["fingerprint"], status), author="system")
        write_public(db, d)
        db.commit()
        if publish:
            inv.publish(db, d, "election", inv.load_config(d).get("publisher", "operator"))
    finally:
        db.close()
    return status


def read_published(d):
    db = open_db(d)
    try:
        rows = db.execute("SELECT * FROM submissions WHERE status='published' ORDER BY id DESC").fetchall()
        out = []
        for r in rows:
            o = dict(r)
            o["files"] = json.loads(r["files"])
            o["level"] = level(db, d, r)
            out.append(o)
        return out
    finally:
        db.close()


# ------------------------------------------------------------------ the page
E = html.escape
STYLE = ("body{font:17px/1.55 system-ui,sans-serif;max-width:640px;margin:0 auto;padding:14px;color:#1d302d;background:#f6f7f4}h1{font-size:25px}"
         "label{display:block;margin:14px 0 4px;font-weight:600}input,select,textarea{width:100%;box-sizing:border-box;font:inherit;padding:8px;border:1px solid #9fb0a8;border-radius:6px}"
         "button{font:inherit;font-weight:700;padding:10px 18px;border:0;border-radius:6px;background:#14532d;color:#fff;margin-top:16px}"
         ".box{border:1px solid #d5ddd6;background:#fff;border-radius:8px;padding:10px 14px;margin:12px 0}.err{color:#991b1b;font-weight:700}.mono{font:13px ui-monospace,monospace;overflow-wrap:anywhere}small{color:#566a62}")


def page(title, body):
    return ("<!doctype html><html lang=en><meta charset=utf-8><meta name=viewport content='width=device-width,initial-scale=1'><title>%s</title><style>%s</style>%s</html>"
            % (E(title), STYLE, body)).encode("utf-8")


def form_page(d, error="", values=None):
    v = values or {}
    c = cfg(d)
    db = open_db(d)
    els = set()
    try:
        els |= {r[0] for r in db.execute("SELECT DISTINCT election FROM pu_results")}
        els |= {r[0] for r in db.execute("SELECT DISTINCT election FROM irev_forms")}
    except Exception:
        pass
    finally:
        db.close()
    els = sorted(els)
    opts = "".join("<option value=\"%s\"%s>%s</option>" % (E(k, quote=True), " selected" if v.get("category") == k else "", E(t)) for k, t in CATEGORIES.items())
    dl = "".join("<option value=\"%s\">" % E(e, quote=True) for e in els)
    body = ("<h1>Send evidence about a published result or form</h1>"
            "<div class=box>Everything you send is kept privately, exactly as you sent it, with a fingerprint. Nothing is published until it has been reviewed, and then only the unit, "
            "the category, the times, the fingerprints and a short description, marked as submitted and not verified. The files are not published. You do not need an account, "
            "and your network address and location are not stored. Please do not write names. Do not send anything you are not allowed to share.</div>"
            + ("<p class=err>%s</p>" % E(error) if error else "")
            + "<form method=post action=/submit enctype=multipart/form-data>"
              "<label for=election>Election</label><input id=election name=election list=els required placeholder='for example ekiti-governorship-2026' value=\"%s\"><datalist id=els>%s</datalist>"
              "<label for=pu>Polling unit code</label><input id=pu name=pu_code required placeholder='13/02/03/005' value=\"%s\">"
              "<label for=cat>What do you want to report?</label><select id=cat name=category>%s</select>"
              "<label for=desc>What did you see? (facts only, no names)</label><textarea id=desc name=description rows=5 maxlength=%d>%s</textarea>"
              "<label for=f>Photos, videos or PDF files (up to %d, %d MB in all)</label><input id=f type=file name=files multiple accept='image/*,video/*,application/pdf'>"
              "<label for=u>Or the link to a public post or page (optional)</label><input id=u name=source_url type=url placeholder='https://' value=\"%s\">"
              "<button type=submit>Send</button></form>"
              "<p><small>Already sent something? <a href=/receipt>Check your receipt</a>.</small></p>") % (
        E(v.get("election", ""), quote=True), dl, E(v.get("pu_code", ""), quote=True), opts, int(c["max_description"]), E(v.get("description", "")), int(c["max_files"]), int(c["max_total_mb"]), E(v.get("source_url", ""), quote=True))
    return page("Send evidence", body)


class Handler(http.server.BaseHTTPRequestHandler):
    server_version = "CivicLensIntake"
    sys_version = ""

    timeout = 15  # socket idle timeout; production proxy needs total request deadline

    def log_message(self, *a):   # no access log: network addresses are not kept
        pass

    def send(self, code, body, ctype="text/html; charset=utf-8"):
        self.send_response(code)
        self.send_header("Content-Type", ctype)
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Cache-Control", "no-store")
        self.send_header("X-Content-Type-Options", "nosniff")
        self.send_header("Referrer-Policy", "no-referrer")
        self.send_header("Content-Security-Policy", "default-src 'none'; style-src 'unsafe-inline'; form-action 'self'; frame-ancestors 'none'")
        self.end_headers()
        self.wfile.write(body)

    def limited(self):
        now = time.time()
        key = hashlib.sha256(self.server.salt + self.client_address[0].encode()).hexdigest()
        with self.server.rate_lock:
            # Bound memory and purge old counters. Fail closed at capacity.
            if len(self.server.hits) >= 10000:
                for k, values in list(self.server.hits.items()):
                    if not any(now - t < 86400 for t in values):
                        self.server.hits.pop(k, None)
                if key not in self.server.hits and len(self.server.hits) >= 10000:
                    return True
            hits = [t for t in self.server.hits.get(key, []) if now - t < 86400]
            if len(hits) >= int(cfg(self.server.d)["max_per_ip_per_day"]):
                self.server.hits[key] = hits
                return True
            hits.append(now)
            self.server.hits[key] = hits
            return False

    def do_GET(self):
        path = urllib.parse.urlparse(self.path).path
        if path == "/":
            self.send(200, form_page(self.server.d))
        elif path == "/receipt":
            self.send(200, page("Check a receipt", "<h1>Check your receipt</h1><form method=post action=/receipt><label for=c>Receipt code</label><input id=c name=code required autocomplete=off>"
                                "<button>Check</button></form>"))
        elif path == "/healthz":
            self.send(200, b"ok", "text/plain")
        else:
            self.send(404, page("Not found", "<h1>Not found</h1>"))

    def do_POST(self):
        path = urllib.parse.urlparse(self.path).path
        c = cfg(self.server.d)
        try:
            n = int(self.headers.get("Content-Length") or "0")
        except ValueError:
            n = -1
        cap = int(c["max_total_mb"]) * 1024 * 1024 + 65536
        if n <= 0 or n > cap:
            self.send(413, form_page(self.server.d, "That is too large or empty. The limit is %d MB in all." % int(c["max_total_mb"])))
            return
        if self.headers.get("Transfer-Encoding") or len(self.headers.get_all("Content-Length", [])) != 1:
            self.send(400, page("Invalid request", "<h1>Invalid request framing</h1>"))
            return
        if path not in ("/submit", "/receipt"):
            self.send(404, page("Not found", "<h1>Not found</h1>"))
            return
        if path == "/submit" and self.limited():
            self.send(429, form_page(self.server.d, "Too many submissions from this connection today. Please try again tomorrow."))
            return
        if path == "/receipt" and n > 4096:
            self.send(413, page("Invalid receipt", "<h1>Receipt request too large</h1>"))
            return
        try:
            body = self.rfile.read(n)
        except (TimeoutError, OSError):
            return
        if len(body) != n:
            self.send(400, page("Invalid request", "<h1>Incomplete request</h1>"))
            return
        if path == "/receipt":
            f = urllib.parse.parse_qs(body.decode("utf-8", "replace"))
            r = receipt_status(self.server.d, (f.get("code") or [""])[0])
            if not r:
                self.send(200, page("Receipt", "<h1>Check your receipt</h1><p class=err>No submission matches that code.</p><p><a href=/receipt>Try again</a></p>"))
            else:
                fl = "".join("<li class=mono>%s (%s, %d bytes)</li>" % (E(h), E(k), s) for h, k, s in r["files"])
                self.send(200, page("Receipt", "<h1>Your receipt</h1><div class=box><p>Received %s.</p><p>Status: <b>%s</b>. Files are never published.</p>"
                                    "<p class=mono>Combined fingerprint %s</p><ul>%s</ul></div>" % (E(r["received_at"]), E(r["status"]), E(r["fingerprint"]), fl)))
            return
        if path != "/submit":
            self.send(404, page("Not found", "<h1>Not found</h1>"))
            return
        try:
            fields, files = parse_multipart(self.headers.get("Content-Type", ""), body)
            with self.server.lock:
                receipt, fp = receive(self.server.d, fields, files)
        except ValueError as e:
            self.send(400, form_page(self.server.d, str(e), locals().get("fields")))
            return
        self.send(200, page("Received", "<h1>Received</h1><div class=box><p>Keep this receipt code. It is shown only once and cannot be recovered.</p>"
                            "<p class=mono style='font-size:20px'>%s</p><p class=mono>Combined fingerprint %s</p>"
                            "<p>Your files are kept privately. Nothing is published until it has been reviewed.</p></div><p><a href=/>Send another</a></p>" % (E(receipt), E(fp))))


class Server(socketserver.ThreadingMixIn, http.server.HTTPServer):
    daemon_threads = True

    def __init__(self, addr, d):
        super().__init__(addr, Handler)
        self.d = d
        self.salt = secrets.token_bytes(16)
        self.hits = {}
        self.lock = threading.Lock()
        self.rate_lock = threading.Lock()
        self.slots = threading.BoundedSemaphore(8)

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


def main(argv=None):
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    sub = ap.add_subparsers(dest="cmd", required=True)
    s = sub.add_parser("serve"); s.add_argument("dir"); s.add_argument("--host", default="127.0.0.1"); s.add_argument("--port", type=int, default=8080)
    p = sub.add_parser("pending"); p.add_argument("dir")
    w = sub.add_parser("show"); w.add_argument("dir"); w.add_argument("id", type=int)
    x = sub.add_parser("decide"); x.add_argument("dir"); x.add_argument("id", type=int)
    g = x.add_mutually_exclusive_group(required=True)
    g.add_argument("--publish", action="store_true"); g.add_argument("--hold", action="store_true"); g.add_argument("--reject", action="store_true")
    x.add_argument("--note"); x.add_argument("--description")
    a = ap.parse_args(argv)
    if a.cmd == "serve":
        srv = Server((a.host, a.port), a.dir)
        print("Upload page on http://%s:%d  (Ctrl+C to stop)" % (a.host, a.port))
        try:
            srv.serve_forever()
        except KeyboardInterrupt:
            pass
        return 0
    if a.cmd == "pending":
        rows = pending(a.dir)
        for r in rows:
            print("%d  %s  %s  %s  %s  [%s]" % (r["id"], r["created_at"], r["election"], r["pu_code"], r["category"], r["status"]))
        print("%d waiting" % len(rows))
        return 0
    if a.cmd == "show":
        r = show(a.dir, a.id)
        if not r:
            print("No such submission.")
            return 1
        print(json.dumps({k: r[k] for k in ("id", "created_at", "election", "pu_code", "category", "description", "source_url", "status", "fingerprint", "files", "stored_at", "published_form")}, indent=1))
        return 0
    act = "publish" if a.publish else "hold" if a.hold else "reject"
    print(decide(a.dir, a.id, act, a.note, a.description))
    return 0


if __name__ == "__main__":
    sys.exit(main())
