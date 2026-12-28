#!/usr/bin/env python3
"""CivicLens review desk 0.1: a page on your own computer where you vet what came in and press publish. Nothing here is reachable from the internet.

    python review.py DIR [--port 8090]

It prints an address with a private token. Open that address in your browser. The desk listens only on this computer (127.0.0.1), refuses any
request without the token, and refuses requests whose Host is not this computer.

What you see and can do:
  Waiting for you: everything the machine was not sure about (human_queue.py). Answer yes, no or cannot tell. Nothing on it is ever deleted.
  Submissions waiting: the unit, category, what the person wrote, the link they gave, the files' fingerprints and the form INEC published for that unit.
     Publish (with the public wording you choose), Hold, or Reject. A file opens only when you click Show file, and only images are shown on the page.
  Reviewed submissions and kept pages: Post to the press page with a headline and a note.
  Pages left by triage: Keep, so the next crawl stores the page.
Publishing shows records only. Files and page copies stay private in the archive, and nothing is ever moved or deleted.
If a file shows a child in an illegal way, close it, do not publish it, and report it to the authorities.
"""
import argparse
import html
import http.cookies
import http.server
import json
import os
import secrets
import sys
import re
import urllib.parse

import human_queue as HQ
import intake
import investigator as inv
import press
import triage
import reader
import disc
import suspect

E = html.escape
MIME = {".jpg": "image/jpeg", ".png": "image/png", ".webp": "image/webp"}
SOUND = {".mp3": "audio/mpeg"}
CSS = ("body{font:16px/1.5 system-ui,sans-serif;max-width:900px;margin:0 auto;padding:12px;background:#f6f7f4;color:#1d302d}h1{font-size:24px}h2{font-size:19px;margin-top:28px}"
       "article{border:1px solid #d5ddd6;background:#fff;border-radius:8px;padding:10px 14px;margin:10px 0}textarea,input{width:100%;box-sizing:border-box;font:inherit;padding:6px;border:1px solid #9fb0a8;border-radius:6px}"
       "button{font:inherit;font-weight:700;padding:7px 14px;border:0;border-radius:6px;margin:6px 6px 0 0;color:#fff;background:#14532d}button.h{background:#78350f}button.r{background:#991b1b}"
       ".m{font:13px ui-monospace,monospace;overflow-wrap:anywhere}small{color:#566a62}.warn{background:#fef3c7;padding:6px 10px;border-radius:6px}.ok{color:#14532d;font-weight:700}")


def doc(title, body):
    return ("<!doctype html><html lang=en><meta charset=utf-8><meta name=viewport content='width=device-width,initial-scale=1'><title>%s</title><style>%s</style>%s</html>"
            % (E(title), CSS, body)).encode("utf-8")


def card_submission(r, token, form):
    files = "".join("<li class=m>%s, %s bytes, SHA-256 %s &middot; <a href=\"/view?id=%d&n=%d&t=%s\">Show file</a></li>" % (
        E(f["kind"]), f["size"], E(f["sha256"]), r["id"], i, E(token)) for i, f in enumerate(r["files"]))
    pf = r.get("published_form")
    cmp_ = ("<p>Form INEC published for this unit: <span class=m>%s</span> (uploaded %s, SHA-256 %s)</p>" % (E(pf["form_url"] or "none listed"), E(str(pf.get("uploaded_at") or "")[:19]),
            E((pf.get("form_sha256") or "not kept yet")[:16]))) if pf else "<p><small>No published form is recorded for this unit yet.</small></p>"
    link = ("<p>Link given by the sender (shown as text, not fetched): <span class=m>%s</span></p>" % E(r["source_url"])) if r.get("source_url") else ""
    return ("<article><b>#%d</b> &middot; %s &middot; %s &middot; <b>%s</b> &middot; %s<p>%s</p>%s%s<ul>%s</ul>"
            "<form method=post action=/do><input type=hidden name=t value=\"%s\"><input type=hidden name=id value=%d>"
            "<label>Public wording (edit out anything that should not be public)</label><textarea name=description rows=3>%s</textarea>"
            "<label>Note (kept privately)</label><input name=note>"
            "<button name=action value=publish>Publish record</button><button class=h name=action value=hold>Hold</button><button class=r name=action value=reject>Reject</button></form></article>") % (
        r["id"], E(r["created_at"][:19].replace("T", " ")), E(r["election"]), E(r["pu_code"]), E(intake.CATEGORIES.get(r["category"], r["category"])),
        E(r["description"] or "(no description)"), link, cmp_, files or "<li>no files</li>", E(token), r["id"], E(r["description"] or ""))


def press_form(token, kind, ref, headline=""):
    return ("<form method=post action=/do><input type=hidden name=t value=\"%s\"><input type=hidden name=action value=press><input type=hidden name=kind value=%s>"
            "<input type=hidden name=ref value=\"%s\"><label>Headline</label><input name=headline value=\"%s\" maxlength=120 required><label>Short note for the press page</label>"
            "<textarea name=note rows=2 maxlength=600></textarea><button>Post to press page</button></form>") % (E(token), E(kind), E(ref, quote=True), E(headline, quote=True))


def forms_queue(d, token):
    db = reader.open_db(d)
    try:
        open_items = {x["scope"].split("|")[0] for x in disc.read(d, status="open") if x["kind"] in ("sum_differs", "header_mismatch", "observation")}
        rows = db.execute("SELECT s.* FROM form_status s WHERE s.reading IN ('disagree','disputed','agreed','unreadable') ORDER BY s.election, s.pu_code").fetchall()
    finally:
        db.close()
    rank = {"disputed": 0, "disagree": 1, "agreed": 2, "unreadable": 3}
    rows = sorted(rows, key=lambda r: (r["pu_code"] not in open_items, rank[r["reading"]], r["election"], r["pu_code"]))
    out = "<h1>Forms desk</h1><p><a href=\"/?t=%s\">Back to the review desk</a></p><div class=warn>Type what the form says before you see the AI's reading. Two people who match, or one person who matches the AI, confirm a form. Leave a box empty if you cannot read it.</div>" % E(token)
    out += "<h2>Waiting for a person (%d)</h2>" % len(rows)
    for r in rows[:150]:
        why = {"disputed": "people and the AI disagree", "disagree": "the AI's passes disagreed", "agreed": "read by AI, no person yet", "unreadable": "could not be read by the AI"}[r["reading"]]
        flag = " &middot; <b>has an open discrepancy</b>" if r["pu_code"] in open_items else ""
        out += "<article><b class=m>%s</b> &middot; %s &middot; %s%s &middot; <a href=\"/form?e=%s&u=%s&t=%s\">Open</a></article>" % (
            E(r["pu_code"]), E(r["election"]), E(why), flag, urllib.parse.quote(r["election"]), urllib.parse.quote(r["pu_code"]), E(token))
    if not rows:
        out += "<p>Nothing waiting.</p>"
    return doc("Forms desk", out)


def form_page(d, token, el, code, done=False, typist=""):
    db = reader.open_db(d)
    try:
        u = db.execute("SELECT * FROM irev_forms WHERE election=? AND pu_code=? ORDER BY version DESC LIMIT 1", (el, code)).fetchone()
        if not u or not u["form_sha256"]:
            return None
        ents = reader.last_entries(db, el, code, u["form_sha256"])
        st = db.execute("SELECT * FROM form_status WHERE election=? AND pu_code=? AND form_sha256=?", (el, code, u["form_sha256"])).fetchone()
        r = db.execute("SELECT json FROM form_reads WHERE election=? AND pu_code=? AND form_sha256=? AND ok=1 ORDER BY pass_no LIMIT 1", (el, code, u["form_sha256"])).fetchone()
    finally:
        db.close()
    q = lambda s: E(urllib.parse.quote(s))
    out = "<h1>%s</h1><p class=m>%s &middot; %s &middot; form SHA-256 %s</p><p><a href=\"/forms?t=%s\">Back to the queue</a></p>" % (E(code), E(el), E(u["pu_name"] or ""), E(u["form_sha256"]), E(token))
    out += "<p><img style='max-width:100%%' src=\"/formimg?e=%s&u=%s&t=%s\" alt=\"result form\"></p>" % (q(el), q(code), E(token))
    if st:
        out += "<p>Reading state: <b>%s</b> %s</p>" % (E(st["reading"]), E(st["note"] or ""))
    if done and r:
        ai = reader.validate(json.loads(r["json"]))
        out += "<div class=warn><b>The AI's reading</b> (shown now that you have entered yours)<br>%s</div>" % E(json.dumps({"figures": ai["figures"], "parties": ai["parties"], "unit code on the form": ai["header"]["pu_code"],
                                                                                                               "observations": ai["observations"], "illegible": ai["illegible"]}, ensure_ascii=False))
    if done:
        sx = [y for y in suspect.read(d) if y["pu_code"] == code and y["election"] == el]
        if sx:
            out += "<div class=warn><b>Private leads the AI logged for this form</b><br>%s</div>" % "<br>".join("%s <a href=\"/suspicion?id=%s&t=%s\">check</a>" % (E(suspect.describe(y)), E(y["id"]), E(token)) for y in sx)
    if ents:
        out += "<p>People who have entered this form: %s</p>" % E(", ".join(sorted(ents)))
    fields = "".join("<label>%s</label><input name=%s inputmode=numeric>" % (E(k.replace("_", " ")), k) for k in reader.FIG)
    obs = "".join("<label><input type=checkbox name=obs value=%s style='width:auto'> %s</label><br>" % (o, E(disc.OBS_TEXT[o])) for o in reader.OBS if o != "not_a_result_form")
    out += ("<form method=post action=/enter><input type=hidden name=t value=\"%s\"><input type=hidden name=e value=\"%s\"><input type=hidden name=u value=\"%s\">"
            "<label>Your name (kept with your entry)</label><input name=typist value=\"%s\" required>%s<label>Party votes, one per line, like APC=123</label><textarea name=parties rows=6></textarea>"
            "<label>Unit code written on the form</label><input name=pu_code><p>Do you see any of these on the form?<br>%s</p><button>Save my entry</button></form>") % (
        E(token), E(el, quote=True), E(code, quote=True), E(typist, quote=True), fields, obs)
    return doc("Form " + code, out)


def suspicions_queue(d, token):
    rows = suspect.read(d, "open", limit=150)
    rates = suspect.rates(d)
    out = "<h1>Suspicions</h1><p><a href=\"/?t=%s\">Back to the review desk</a> &middot; <a href=\"/forms?t=%s\">Forms desk</a></p>" % (E(token), E(token))
    out += ("<div class=warn>Private. Nothing on this page is published. Each line is something the AI noted for a person to check. Open it, look at the form, and record what you see. "
            "Two people who see the same thing confirm it. A suspicion is not a finding.</div>")
    if rates:
        out += "<p><small>How the AI's suspicions have held up so far: %s</small></p>" % E("; ".join("%s: %d logged, %d confirmed, %d dismissed" % (suspect.TEXT[k][:40], v["logged"], v["confirmed"], v["dismissed"]) for k, v in sorted(rates.items())))
    out += "<h2>Waiting for a check (%d shown)</h2>" % len(rows)
    for x in rows:
        out += "<article><b class=m>%s</b> &middot; score %d &middot; %s &middot; <small>%s</small> &middot; <a href=\"/suspicion?id=%s&t=%s\">Open</a></article>" % (
            E(x["pu_code"]), x["score"], E(suspect.describe(x)), E(x["status"].replace("_", " ")), E(x["id"]), E(token))
    if not rows:
        out += "<p>Nothing waiting.</p>"
    return doc("Suspicions", out)


def suspicion_page(d, token, sid_):
    x = next((y for y in suspect.read(d) if y["id"] == sid_), None)
    if not x:
        return None
    units = x["detail"].get("units", [x["pu_code"]])[:6] if x["kind"] == "handwriting_cluster" else [x["pu_code"]]
    out = "<h1>%s</h1><p><a href=\"/suspicions?t=%s\">Back to the queue</a></p><div class=warn>Private lead. Look at the form and record only what you see.</div>" % (E(x["pu_code"]), E(token))
    out += "<p><b>%s</b> (score %d, %s)</p>" % (E(suspect.describe(x)), x["score"], E(x["status"].replace("_", " ")))
    out += "<div style='display:flex;flex-wrap:wrap;gap:8px'>" + "".join(
        "<div style='flex:1;min-width:%s'><p class=m>%s</p><img style='max-width:100%%' src=\"/formimg?e=%s&u=%s&t=%s\" alt=\"form\"></div>" % ("260px" if len(units) > 1 else "100%", E(u), E(urllib.parse.quote(x["election"])), E(urllib.parse.quote(u)), E(token))
        for u in units) + "</div>"
    if x["checks"]:
        out += "<p>Checks so far: %s</p>" % E("; ".join("%s: %s%s" % (c["checker"], c["verdict"].replace("_", " "), (" (" + c["note"] + ")") if c["note"] else "") for c in x["checks"]))
    out += ("<form method=post action=/check><input type=hidden name=t value=\"%s\"><input type=hidden name=id value=\"%s\"><label>Your name (kept with your check)</label><input name=checker required>"
            "<p><label><input type=radio name=verdict value=seen style='width:auto' required> I see it</label><br><label><input type=radio name=verdict value=not_seen style='width:auto'> I do not see it</label><br>"
            "<label><input type=radio name=verdict value=unclear style='width:auto'> Cannot tell</label></p><label>Note (no names of people)</label><input name=note><button>Save my check</button></form>") % (E(token), E(x["id"], quote=True))
    return doc("Suspicion", out)


def parse_parties(text):
    out = {}
    for line in (text or "").splitlines():
        m = re.match(r"\s*([A-Za-z0-9]{1,12})\s*[=:\s]\s*([0-9,]*)\s*$", line)
        if m:
            out[m.group(1).upper()] = int(m.group(2).replace(",", "")) if m.group(2) else None
    return out


def desk_db(d):
    import agents as A
    return A.open_db(d)


PER_PAGE = 50


def waiting_page(d, token, page=0, source="", who="", msg=""):
    db = desk_db(d)
    try:
        c = HQ.counts(db)
        rows = HQ.waiting(db, PER_PAGE, page * PER_PAGE, source if source in HQ.SOURCES else None)
        last = {r["key"]: HQ.item(db, r["key"])["answers"] for r in rows}
    finally:
        db.close()
    link = lambda s, p: "/waiting?t=%s&s=%s&p=%d&who=%s" % (E(token), E(s), p, E(urllib.parse.quote(who)))
    out = "<h1>Waiting for you: %d</h1><p><a href=\"/?t=%s\">Back to the review desk</a></p>" % (c["waiting"], E(token)) + ("<p class=ok>%s</p>" % E(msg) if msg else "")
    out += "<div class=warn>Private. The machine was not sure about these, so it did not use them. Read each one and answer. Your answer is kept with your name. Nothing is deleted, and nothing is published by answering.</div>"
    out += "<p><a href=\"%s\">Show all</a></p><ul>%s</ul>" % (link("", 0), "".join("<li><a href=\"%s\">%s</a>: %d</li>" % (link(k, 0), E(HQ.SOURCES[k][0]), n) for k, n in sorted(c["waiting_by_kind"].items(), key=lambda x: HQ.SOURCES[x[0]][1])))
    for r in rows:
        ev = ""
        if r["sha256"]:
            p, ext = evidence_path(d, r["sha256"])
            ev = ("<p><a href=\"/evidence?k=%s&t=%s\">%s</a></p>" % (E(urllib.parse.quote(r["key"], safe="")), E(token), "Listen to the recording" if ext in SOUND else "Show the picture") if ext else "") + "<p class=m>Fingerprint %s</p>" % E(r["sha256"][:16])
        src = "<p>Source: <span class=m>%s</span></p>" % E(r["url"]) if r["url"] else ""
        before = "".join("<p><small>%s, %s: %s%s</small></p>" % (E(a["at"][:16].replace("T", " ")), E(a["by"]), E(HQ.ANSWERS.get(a["answer"], a["answer"])), (". " + E(a["note"])) if a["note"] else "") for a in last[r["key"]])
        out += ("<article><b>%s</b>%s%s<p>%s</p><p><b>Why it is here:</b> %s</p>%s%s%s"
                "<form method=post action=/answer><input type=hidden name=t value=\"%s\"><input type=hidden name=key value=\"%s\"><input type=hidden name=p value=%d><input type=hidden name=s value=\"%s\">"
                "<label>Your name</label><input name=by required value=\"%s\"><label>Note (optional)</label><input name=note>"
                "<button name=answer value=yes>Yes, it is right</button><button class=r name=answer value=no>No, it is wrong</button><button class=h name=answer value=unsure>Cannot tell</button></form></article>") % (
            E(HQ.SOURCES[r["source"]][0]), " &middot; " + E(r["place"]) if r["place"] else "", " &middot; " + E(r["election"]) if r["election"] else "", E(r["what"]), E(r["why"]), src, ev, before,
            E(token), E(r["key"], quote=True), page, E(source, quote=True), E(who, quote=True))
    if not rows:
        out += "<p>Nothing waiting here.</p>"
    out += "<p>%s%s</p>" % ("<a href=\"%s\">Earlier</a> " % link(source, page - 1) if page else "", "<a href=\"%s\">Next</a>" % link(source, page + 1) if len(rows) == PER_PAGE else "")
    out += "<p><small>Settled and kept: %d. Received since the start: %d.</small></p>" % (c["settled_and_kept"], c["ever_received"])
    return doc("Waiting for a person", out)


def evidence_path(d, sha):
    if not re.fullmatch(r"[0-9a-f]{64}", sha or ""):
        return None, None
    for ext in list(MIME) + list(SOUND):
        p = os.path.join(d, "archive", "objects", sha + ext)
        if os.path.exists(p):
            return p, ext
    return None, None


def dashboard(d, token, msg=""):
    db = intake.open_db(d)
    ids = [r[0] for r in db.execute("SELECT id FROM submissions WHERE status IN ('received','held') ORDER BY id")]
    pub = [r[0] for r in db.execute("SELECT id FROM submissions WHERE status='published' ORDER BY id DESC")]
    db.close()
    posted = {(r["kind"], r["ref"]) for r in press.read(d) if r["status"] == "posted"}
    out = "<h1>Review desk</h1>" + ("<p class=ok>%s</p>" % E(msg) if msg else "")
    db2 = reader.open_db(d)
    try:
        waiting = db2.execute("SELECT COUNT(*) FROM form_status WHERE reading IN ('disagree','disputed','agreed','unreadable')").fetchone()[0]
    finally:
        db2.close()
    db3 = desk_db(d)
    try:
        hq = HQ.counts(db3)["waiting"]
    finally:
        db3.close()
    out += "<p><a href=\"/waiting?t=%s\"><b>Waiting for you: %d things the machine was not sure about</b></a></p>" % (E(token), hq)
    out += "<p><a href=\"/forms?t=%s\"><b>Forms desk: %d forms waiting for a person</b></a></p>" % (E(token), waiting)
    out += "<p><a href=\"/suspicions?t=%s\"><b>Suspicions (private): %d waiting for a check</b></a></p>" % (E(token), len(suspect.read(d, "open")))
    out += "<div class=warn>This desk is only on your computer. Publishing shows records only. Files and page copies stay in the private archive.</div>"
    out += "<h2>Submissions waiting (%d)</h2>" % len(ids)
    for i in ids:
        out += card_submission(intake.show(d, i), token, True)
    if not ids:
        out += "<p>Nothing waiting.</p>"
    out += "<h2>Reviewed submissions (%d)</h2>" % len(pub)
    for i in pub:
        r = intake.show(d, i)
        out += "<article><b>#%d</b> &middot; %s &middot; <b>%s</b> &middot; %s<p>%s</p>%s</article>" % (
            r["id"], E(r["election"]), E(r["pu_code"]), E(intake.CATEGORIES.get(r["category"], r["category"])), E(r["description"] or ""),
            ("<p class=ok>On the press page.</p>" if ("submission", str(i)) in posted else press_form(token, "submission", str(i), "")))
    s = triage.read_summary(d)
    kept = [x for x in s["rows"] if x["decision"] == "keep"]
    left = [x for x in s["rows"] if x["decision"] == "left"]
    out += "<h2>Pages kept from other sources (%d)</h2>" % len(kept)
    for x in kept[:100]:
        out += "<article><b>%s</b><br><span class=m>%s</span><br><small>score %d &middot; %s</small>%s</article>" % (
            E(x["title"] or x["url"]), E(x["url"]), x["score"], E("; ".join("%s x%d" % (r["signal"], r["matches"]) for r in x["reasons"])),
            "<p class=ok>On the press page.</p>" if ("page", x["url"]) in posted else press_form(token, "page", x["url"], x["title"] or ""))
    out += "<h2>Pages left by triage (%d)</h2><p><small>Not stored. Keep one to have the next crawl store it.</small></p>" % len(left)
    for x in left[:100]:
        out += ("<article><b>%s</b><br><span class=m>%s</span><br><small>score %d &middot; %s</small><form method=post action=/do><input type=hidden name=t value=\"%s\">"
                "<input type=hidden name=action value=keep><input type=hidden name=ref value=\"%s\"><button>Keep this page</button></form></article>") % (
            E(x["title"] or x["url"]), E(x["url"]), x["score"], E("; ".join("%s x%d" % (r["signal"], r["matches"]) for r in x["reasons"])), E(token), E(x["url"], quote=True))
    return doc("Review desk", out)


class Handler(http.server.BaseHTTPRequestHandler):
    server_version = "CivicLensDesk"
    sys_version = ""

    def log_message(self, *a):
        pass

    def send(self, code, body, ctype="text/html; charset=utf-8", extra=None):
        self.send_response(code)
        self.send_header("Content-Type", ctype)
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Cache-Control", "no-store")
        self.send_header("X-Content-Type-Options", "nosniff")
        self.send_header("Referrer-Policy", "no-referrer")
        self.send_header("Content-Security-Policy", "default-src 'none'; style-src 'unsafe-inline'; img-src 'self'; media-src 'self'; form-action 'self'; frame-ancestors 'none'")
        for k, v in (extra or {}).items():
            self.send_header(k, v)
        self.end_headers()
        self.wfile.write(body)

    def host_ok(self):
        port = self.server.server_address[1]
        return self.headers.get("Host", "") in ("127.0.0.1:%d" % port, "localhost:%d" % port)

    def token(self, q):
        if (q.get("t") or [""])[0] == self.server.token:
            return True
        c = http.cookies.SimpleCookie(self.headers.get("Cookie", ""))
        return "t" in c and secrets.compare_digest(c["t"].value, self.server.token)

    def do_GET(self):
        u = urllib.parse.urlparse(self.path)
        q = urllib.parse.parse_qs(u.query)
        if not self.host_ok() or not self.token(q):
            self.send(403, doc("Refused", "<h1>Refused</h1><p>Open the address printed in the window where you started the desk.</p>"))
            return
        ck = {"Set-Cookie": "t=%s; HttpOnly; SameSite=Strict; Path=/" % self.server.token}
        d = self.server.d
        if u.path == "/":
            self.send(200, dashboard(d, self.server.token, (q.get("m") or [""])[0][:120]), extra=ck)
        elif u.path == "/forms":
            self.send(200, forms_queue(d, self.server.token), extra=ck)
        elif u.path == "/waiting":
            pg = (q.get("p") or ["0"])[0]
            self.send(200, waiting_page(d, self.server.token, int(pg) if pg.isdigit() and len(pg) < 7 else 0, (q.get("s") or [""])[0], (q.get("who") or [""])[0][:80], (q.get("m") or [""])[0][:120]), extra=ck)
        elif u.path == "/evidence":
            db = desk_db(d)
            try:
                it = HQ.item(db, (q.get("k") or [""])[0])
            finally:
                db.close()
            p, ext = evidence_path(d, it["sha256"]) if it else (None, None)
            if not p:
                self.send(404, doc("Not found", "<h1>Not found</h1>"))
            elif (q.get("raw") or [""])[0] == "1":
                with open(p, "rb") as fh:
                    self.send(200, fh.read(), MIME.get(ext) or SOUND[ext])
            elif ext in SOUND:
                self.send(200, doc("Recording", "<h1>Recording</h1><p>%s</p><p><b>Why it is here:</b> %s</p><audio controls style='width:100%%' src=\"/evidence?raw=1&k=%s&t=%s\"></audio><p>Listen, then go back and answer: are these the figures that were read out?</p><p><a href=\"/waiting?t=%s\">Back to the list</a></p>" % (
                    E(it["what"]), E(it["why"]), E(urllib.parse.quote(it["key"], safe="")), E(self.server.token), E(self.server.token))))
            else:
                self.send(200, doc("Picture", ("<h1>Picture</h1><div class=warn>If it shows a child in an illegal way, close this page, do not publish it, and report it to the authorities.</div><p>%s</p>"
                    "<img style='max-width:100%%' src=\"/evidence?raw=1&k=%s&t=%s\" alt=\"evidence\"><p><a href=\"/waiting?t=%s\">Back to the list</a></p>") % (
                    E(it["what"]), E(urllib.parse.quote(it["key"], safe="")), E(self.server.token), E(self.server.token))))
        elif u.path == "/suspicions":
            self.send(200, suspicions_queue(d, self.server.token), extra=ck)
        elif u.path == "/suspicion":
            page = suspicion_page(d, self.server.token, (q.get("id") or [""])[0])
            self.send(200 if page else 404, page or doc("Not found", "<h1>Not found</h1>"))
        elif u.path == "/form":
            page = form_page(d, self.server.token, (q.get("e") or [""])[0], (q.get("u") or [""])[0], (q.get("done") or [""])[0] == "1", (q.get("who") or [""])[0])
            self.send(200 if page else 404, page or doc("Not found", "<h1>Not found</h1>"))
        elif u.path == "/formimg":
            db = reader.open_db(d)
            try:
                f = db.execute("SELECT * FROM irev_forms WHERE election=? AND pu_code=? ORDER BY version DESC LIMIT 1", ((q.get("e") or [""])[0], (q.get("u") or [""])[0])).fetchone()
            finally:
                db.close()
            if not f or not f["form_sha256"]:
                self.send(404, doc("Not found", "<h1>Not found</h1>"))
                return
            path, ext = reader.object_path(d, f["form_sha256"], f["form_url"] or "")
            if ext not in MIME or not os.path.exists(path):
                self.send(404, doc("Not found", "<h1>Not found</h1>"))
                return
            with open(path, "rb") as fh:
                self.send(200, fh.read(), MIME[ext])
        elif u.path in ("/view", "/file"):
            try:
                r = intake.show(d, int((q.get("id") or ["0"])[0]))
                f = r["files"][int((q.get("n") or ["0"])[0])]
            except (TypeError, ValueError, IndexError):
                self.send(404, doc("Not found", "<h1>Not found</h1>"))
                return
            if u.path == "/view":
                img = f["ext"] in MIME
                body = ("<h1>File %s</h1><div class=warn>Open only if you are prepared to see it. If it shows a child in an illegal way, close this page, do not publish it, and report it to the authorities.</div>"
                        "<p class=m>%s %d bytes SHA-256 %s</p>%s<p><a href=\"/?t=%s\">Back</a></p>") % (
                    E(f["sha256"][:12]), E(f["kind"]), f["size"], E(f["sha256"]),
                    ("<img style='max-width:100%%' src=\"/file?id=%d&n=%s&t=%s\" alt=\"submitted file\">" % (r["id"], E((q.get("n") or ["0"])[0]), E(self.server.token))) if img else
                    "<p>This type of file is not shown on the page. Open it from the archive folder with a program you trust.</p>", E(self.server.token))
                self.send(200, doc("File", body))
            else:
                if f["ext"] not in MIME:
                    self.send(404, doc("Not found", "<h1>Not found</h1>"))
                    return
                with open(os.path.join(d, "archive", "objects", f["sha256"] + f["ext"]), "rb") as fh:
                    self.send(200, fh.read(), MIME[f["ext"]])
        else:
            self.send(404, doc("Not found", "<h1>Not found</h1>"))

    def do_POST(self):
        path = urllib.parse.urlparse(self.path).path
        if not self.host_ok() or path not in ("/do", "/enter", "/check", "/answer"):
            self.send(403, doc("Refused", "<h1>Refused</h1>"))
            return
        n = int(self.headers.get("Content-Length") or 0)
        body_text = self.rfile.read(min(n, 100000)).decode("utf-8", "replace")
        f = {k: v[0] for k, v in urllib.parse.parse_qs(body_text).items()}
        if f.get("t") != self.server.token:
            self.send(403, doc("Refused", "<h1>Refused</h1>"))
            return
        d, act, msg = self.server.d, f.get("action"), ""
        if path == "/answer":
            db = desk_db(d)
            try:
                HQ.answer(db, f.get("key", ""), f.get("answer", ""), f.get("by", ""), f.get("note", ""))
                db.commit()
                msg = "Saved. The item and your answer are kept."
            except ValueError as e:
                msg = "Not saved: %s" % e
            finally:
                db.close()
            pg = f.get("p", "0")
            self.send(303, b"", extra={"Location": "/waiting?t=%s&s=%s&p=%s&who=%s&m=%s" % (self.server.token, urllib.parse.quote(f.get("s", "")), pg if pg.isdigit() else "0", urllib.parse.quote(f.get("by", "")), urllib.parse.quote(msg))})
            return
        if path == "/check":
            try:
                suspect.check(d, f.get("id", ""), f.get("checker", ""), f.get("verdict", ""), f.get("note", ""))
                import disc as _d
                _d.refresh(d)
            except ValueError:
                pass
            self.send(303, b"", extra={"Location": "/suspicions?t=%s" % self.server.token})
            return
        if path == "/enter":
            try:
                obs = [x for x in urllib.parse.parse_qs(body_text, keep_blank_values=True).get("obs", [])]
                fields = {"figures": {k: f.get(k) for k in reader.FIG}, "parties": parse_parties(f.get("parties")), "pu_code": f.get("pu_code"), "observations": obs}
                state = reader.enter(d, f.get("e", ""), f.get("u", ""), f.get("typist", ""), fields)
            except ValueError as e:
                self.send(303, b"", extra={"Location": "/forms?t=%s" % self.server.token})
                return
            self.send(303, b"", extra={"Location": "/form?e=%s&u=%s&t=%s&done=1&who=%s" % (urllib.parse.quote(f.get("e", "")), urllib.parse.quote(f.get("u", "")), self.server.token, urllib.parse.quote(f.get("typist", "")))})
            return
        try:
            if act in ("publish", "hold", "reject"):
                intake.decide(d, int(f["id"]), act, f.get("note"), f.get("description") if act == "publish" else None)
                msg = "Submission %s: %s." % (f["id"], {"publish": "published (record only)", "hold": "held", "reject": "rejected"}[act])
            elif act == "press":
                press.post(d, f["kind"], f["ref"], f.get("headline", ""), f.get("note", ""))
                msg = "Posted to the press page."
            elif act == "keep":
                triage.set_override(d, f["ref"], "keep")
                msg = "That page will be stored on the next crawl."
            else:
                raise ValueError("unknown action")
        except (ValueError, KeyError) as e:
            msg = "Not done: %s" % e
        self.send(303, b"", extra={"Location": "/?t=%s&m=%s" % (self.server.token, urllib.parse.quote(msg))})


class Desk(http.server.ThreadingHTTPServer):
    def __init__(self, d, port=8090):
        super().__init__(("127.0.0.1", port), Handler)
        self.d = d
        self.token = secrets.token_urlsafe(16)


def main(argv=None):
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("dir"); ap.add_argument("--port", type=int, default=8090)
    a = ap.parse_args(argv)
    HQ.run(a.dir)                                                # everything held back so far is on the list before the page opens
    srv = Desk(a.dir, a.port)
    print("Review desk (this computer only). Open:  http://127.0.0.1:%d/?t=%s   Ctrl+C to stop." % (srv.server_address[1], srv.token))
    try:
        srv.serve_forever()
    except KeyboardInterrupt:
        pass
    return 0


if __name__ == "__main__":
    sys.exit(main())
