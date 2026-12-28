#!/usr/bin/env python3
"""CivicLens Investigator 0.1.

Autonomous loop over PUBLIC documents: collect, hash, extract claims, find dependencies, conflicts and
discrepancies, follow leads, and publish everything as descriptive, checkable information. No findings are
deleted. Corrections and replies are appended. Nothing here accuses a person or concludes that fraud occurred.

    python investigator.py init DIR
    python investigator.py run DIR --phase before [--online]
    python investigator.py watch DIR --phase election --interval 600 [--online]
    python investigator.py import-audit DIR report.json
    python investigator.py correct DIR FINDING_ID "note" [--author NAME]
    python investigator.py reply DIR FINDING_ID "response" --author "INEC press office"

DIR holds sources.json (the source registry), archive/ (documents) and public/ (the published output).
Standard library only. Live web collection is implemented but has not been tested against real sites.
"""
import argparse
import hashlib
import html
import json
import os
import re
import shutil
import sqlite3
import subprocess
import sys
import time
import urllib.parse
import urllib.request
from collections import defaultdict
from datetime import datetime, timezone
from html.parser import HTMLParser

import privacy

VERSION = "civiclens-investigator-0.2"

KEYWORDS = [
    ("pvc_uncollected", r"\buncollected(?: PVCs?)?\b"),
    ("pvc_collected", r"\bPVCs? collected\b|\bcollected(?: their)?(?: permanent voter cards?| PVCs?)\b|\bnumber of collected\b"),
    ("votes_cast", r"\b(?:votes|ballots) cast\b"),
    ("valid_votes", r"\bvalid votes\b"),
    ("rejected_votes", r"\brejected (?:votes|ballots)\b"),
    ("accredited", r"\baccredited(?: voters)?\b"),
    ("registered", r"\bregistered(?: voters)?\b"),
    ("registrations_received", r"\bregistrations? (?:received|screened)\b|\brecords harvested\b"),
    ("invalid_removed", r"\binvalid registrations?\b"),
    ("abis_flagged", r"\bflagged\b"),
    ("deceased", r"\bdeceased\b"),
]
LABEL = {
    "pvc_uncollected": "uncollected PVCs", "pvc_collected": "collected PVCs", "votes_cast": "votes cast",
    "valid_votes": "valid votes", "rejected_votes": "rejected votes", "accredited": "accredited voters",
    "registered": "registered voters", "registrations_received": "registrations received",
    "invalid_removed": "invalid registrations removed", "abis_flagged": "records flagged by ABIS",
    "deceased": "deceased records",
}
NUM = re.compile(r"(?<![\d,])(\d{1,3}(?:,\d{3})+|\d{5,})(?!,?\d)")

# (code, title, kind, left, right-or-parts)
RELATIONS = [
    ("ID-BALLOTS", "Valid plus rejected votes against votes cast", "eq", "votes_cast", ["valid_votes", "rejected_votes"]),
    ("ID-PVC", "Collected plus uncollected PVCs against registered voters", "eq", "registered", ["pvc_collected", "pvc_uncollected"]),
    ("IN-CAST-ACC", "Votes cast against accredited voters", "le", "votes_cast", ["accredited"]),
    ("IN-ACC-REG", "Accredited voters against registered voters", "le", "accredited", ["registered"]),
    ("IN-CAST-REG", "Votes cast against registered voters", "le", "votes_cast", ["registered"]),
]
ALT = {
    "eq": ["The documents may use different reporting dates or category definitions.",
           "A figure may be mistranscribed here, or corrected in a later notice.",
           "Rounding, transfers or late corrections may not be reflected in every figure."],
    "le": ["The documents may refer to different dates or different elections.",
           "A figure may be mistranscribed here, or corrected in a later notice.",
           "Accreditation or counting procedures may differ from the assumption behind this comparison."],
    "conflict": ["The sources may refer to different dates, scopes or definitions.",
                 "One source may contain a typographical error or have been revised.",
                 "The figure may have been extracted from the wrong sentence; compare the excerpts."],
}
LARGE_GAP = 0.01


try:
    import verify_chain
except ImportError:  # message shown when used
    verify_chain = None


def slurp(path):
    if not os.path.exists(path):
        return ""
    with open(path, encoding="utf-8") as fh:
        return fh.read()


def now():
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


def canonical(o):
    return json.dumps(o, sort_keys=True, separators=(",", ":"), ensure_ascii=False)


def sha_bytes(b):
    return hashlib.sha256(b).hexdigest()


def read_bytes(path):
    with open(path, "rb") as fh:
        return fh.read()


def write_file(path, data, mode="w"):
    with open(path, mode, **({} if "b" in mode else {"encoding": "utf-8"})) as fh:
        fh.write(data)


# ------------------------------------------------------------------ reading
class _Strip(HTMLParser):
    def __init__(self):
        super().__init__()
        self.out, self.skip = [], 0

    def handle_starttag(self, tag, attrs):
        if tag in ("script", "style"):
            self.skip += 1
        if tag in ("p", "br", "tr", "li", "div", "h1", "h2", "h3"):
            self.out.append("\n")

    def handle_endtag(self, tag):
        if tag in ("script", "style") and self.skip:
            self.skip -= 1

    def handle_data(self, d):
        if not self.skip:
            self.out.append(d)


def _pdf_python(path):
    """Fallback when pdftotext is missing (for example on Windows): pip install pypdf. Text only, no OCR."""
    try:
        import logging
        import pypdf
        logging.getLogger("pypdf").setLevel(logging.ERROR)
    except ImportError:
        return None
    try:
        r = pypdf.PdfReader(path)
        if getattr(r, "is_encrypted", False):
            return None
        return "\n".join((p.extract_text() or "") for p in r.pages)
    except Exception:
        return None


def read_text(path):
    ext = os.path.splitext(path)[1].lower()
    if ext == ".pdf":
        exe = shutil.which("pdftotext")
        if not exe:
            return _pdf_python(path)
        r = subprocess.run([exe, "-layout", path, "-"], capture_output=True, timeout=120)
        return r.stdout.decode("utf-8", "replace") if r.returncode == 0 else None
    raw = read_bytes(path).decode("utf-8", "replace")
    if ext in (".html", ".htm"):
        p = _Strip()
        p.feed(raw)
        return "".join(p.out)
    return raw


# ------------------------------------------------------------------ extraction
def keyword_spans(s):
    spans = []
    for metric, pat in KEYWORDS:
        for m in re.finditer(pat, s, re.I):
            spans.append((metric, m.start(), m.end()))
    keep = []
    for a in spans:
        if not any(b is not a and b[1] <= a[1] and a[2] <= b[2] and (b[2] - b[1]) > (a[2] - a[1]) for b in spans):
            keep.append(a)
    return sorted(keep, key=lambda x: x[1])


def extract_claims(text):
    """Deterministic extraction. Claims are candidates for checking, never facts. Confidence is 'high' only when a
    metric phrase directly precedes the number with nothing in between."""
    claims, seen = [], set()
    offset = 0
    for sent in re.split(r"(?<=[.;!?])\s+|\n+", text):
        pos = text.find(sent, offset)
        offset = pos + len(sent) if pos >= 0 else offset
        if not sent.strip():
            continue
        kws = keyword_spans(sent)
        nums = list(NUM.finditer(sent))
        for n in nums:
            before = [k for k in kws if k[2] <= n.start() and n.start() - k[2] <= 60]
            conf, pick = None, None
            if before:
                pick = max(before, key=lambda k: k[2])
                between = sent[pick[2]:n.start()]
                clean = not NUM.search(between) and not any(k[1] >= pick[2] and k[2] <= n.start() for k in kws)
                conf = "high" if (n.start() - pick[2] <= 40 and clean) else "low"
            else:
                after = [k for k in kws if k[1] >= n.end() and k[1] - n.end() <= 40]
                if after:
                    pick, conf = min(after, key=lambda k: k[1]), "low"
            if not pick:
                continue
            value = int(n.group(1).replace(",", ""))
            key = (pick[0], value, conf)
            if key in seen:
                continue
            seen.add(key)
            claims.append({"metric": pick[0], "value": value, "confidence": conf,
                           "excerpt": " ".join(sent.split())[:240], "locator": "char %d" % max(pos, 0)})
    return claims


# ------------------------------------------------------------------ ledger
SCHEMA = """
CREATE TABLE IF NOT EXISTS sources(id TEXT PRIMARY KEY, title TEXT, url TEXT, origin_group TEXT, scope TEXT, as_of TEXT,
  path TEXT, sha256 TEXT, fetched_at TEXT, status TEXT);
CREATE TABLE IF NOT EXISTS claims(id INTEGER PRIMARY KEY AUTOINCREMENT, source_id TEXT, sha256 TEXT, metric TEXT, value INTEGER,
  confidence TEXT, excerpt TEXT, locator TEXT, UNIQUE(source_id, sha256, metric, value, locator));
CREATE TABLE IF NOT EXISTS findings(id TEXT PRIMARY KEY, code TEXT, scope TEXT, status TEXT, first_seen TEXT, last_checked TEXT,
  first_published TEXT, payload TEXT);
CREATE TABLE IF NOT EXISTS leads(id TEXT PRIMARY KEY, finding_id TEXT, task TEXT, status TEXT, created TEXT);
CREATE TABLE IF NOT EXISTS versions(source_id TEXT, sha256 TEXT, ext TEXT, size INTEGER, first_seen TEXT, PRIMARY KEY(source_id, sha256));
CREATE TABLE IF NOT EXISTS questions(id TEXT PRIMARY KEY, text TEXT, reason TEXT, origin TEXT, finding_id TEXT, status TEXT,
  created TEXT, closed TEXT);
CREATE TABLE IF NOT EXISTS datasets(name TEXT PRIMARY KEY, path TEXT, sha256 TEXT, rows INTEGER, updated TEXT, note TEXT);
CREATE TABLE IF NOT EXISTS events(id INTEGER PRIMARY KEY AUTOINCREMENT, ts TEXT, finding_id TEXT, source_id TEXT, kind TEXT,
  text TEXT, author TEXT);
"""


def open_db(d):
    db = sqlite3.connect(os.path.join(d, "ledger.sqlite"), timeout=60)      # several services share this file: wait for a writer instead of failing
    db.row_factory = sqlite3.Row
    db.executescript(SCHEMA)
    return db


def event(db, kind, text, finding_id=None, source_id=None, author="system"):
    db.execute("INSERT INTO events(ts,finding_id,source_id,kind,text,author) VALUES(?,?,?,?,?,?)",
               (now(), finding_id, source_id, kind, text, author))


def load_config(d):
    with open(os.path.join(d, "sources.json"), encoding="utf-8") as fh:
        return json.load(fh)


def load_registry(d):
    return load_config(d)["sources"]


# ------------------------------------------------------------------ collection
def fetch(url, allowed_hosts, max_bytes=20_000_000):
    u = urllib.parse.urlparse(url)
    if u.scheme != "https" or u.hostname not in allowed_hosts:
        raise ValueError("host not allowed: %s" % u.hostname)

    class NoRedirect(urllib.request.HTTPRedirectHandler):
        def redirect_request(self, *a, **k):
            return None
    op = urllib.request.build_opener(NoRedirect)
    req = urllib.request.Request(url, headers={"User-Agent": "CivicLens-Investigator/0.1 (public records)"})
    with op.open(req, timeout=60) as r:
        data = r.read(max_bytes + 1)
    if len(data) > max_bytes:
        raise ValueError("document too large")
    return data


def find_local(d, sid):
    arch = os.path.join(d, "archive")
    if not os.path.isdir(arch):
        return None
    for f in sorted(os.listdir(arch)):
        if os.path.splitext(f)[0] == sid:
            return os.path.join(arch, f)
    return None


def store_object(d, data, ext):
    """Content-addressed, write-once evidence store: archive/objects/<full sha256><ext>. Never overwritten, never deleted."""
    h = sha_bytes(data)
    od = os.path.join(d, "archive", "objects")
    os.makedirs(od, exist_ok=True)
    p = os.path.join(od, h + ext)
    if not os.path.exists(p):
        write_file(p, data, "wb")
    return h, p


def record_version(db, sid, h, ext, size):
    if db.execute("SELECT 1 FROM versions WHERE source_id=? AND sha256=?", (sid, h)).fetchone():
        return False
    db.execute("INSERT INTO versions(source_id,sha256,ext,size,first_seen) VALUES(?,?,?,?,?)", (sid, h, ext, size, now()))
    return True


def privacy_verdict(path):
    text = read_text(path)
    return privacy.scan(text) if text is not None else privacy.scan_bytes(read_bytes(path))


def collect(db, d, registry, online):
    notes = []
    hosts = {urllib.parse.urlparse(s["url"]).hostname for s in registry if s.get("url")}
    cols = "id,title,url,origin_group,scope,as_of,path,sha256,fetched_at,status"
    for s in registry:
        sid = s["id"]
        row = db.execute("SELECT sha256,status FROM sources WHERE id=?", (sid,)).fetchone()
        base = (sid, s.get("title"), s.get("url"), s.get("origin_group", sid), s.get("scope"), s.get("as_of"))
        if s.get("quarantined"):
            db.execute("INSERT OR REPLACE INTO sources(%s) VALUES(?,?,?,?,?,?,?,?,?,?)" % cols,
                       base + (None, s.get("sha256"), now(), "quarantined"))
            continue
        path = find_local(d, sid)
        if online and s.get("fetch") and s.get("url"):
            try:
                data = fetch(s["url"], hosts)
                ext = os.path.splitext(urllib.parse.urlparse(s["url"]).path)[1] or ".html"
                path = os.path.join(d, "archive", sid + ext)
                write_file(path, data, "wb")
            except Exception as e:
                notes.append("fetch failed for %s: %s" % (sid, e))
                event(db, "fetch_failed", str(e)[:200], source_id=sid)
        if not path:
            if row and row["status"] == "quarantined":
                continue
            db.execute("INSERT OR IGNORE INTO sources(id,title,url,origin_group,scope,as_of,status) VALUES(?,?,?,?,?,?,?)", base + ("missing",))
            notes.append("no document archived for %s" % sid)
            continue
        data = read_bytes(path)
        h = sha_bytes(data)
        ext = os.path.splitext(path)[1]
        if not row or row["sha256"] != h or row["status"] != "archived":
            v = privacy_verdict(path)
            if v["voter_level"]:
                qd = os.path.join(d, "quarantine")
                os.makedirs(qd, exist_ok=True)
                os.replace(path, os.path.join(qd, os.path.basename(path)))
                db.execute("INSERT OR REPLACE INTO sources(%s) VALUES(?,?,?,?,?,?,?,?,?,?)" % cols, base + (None, h, now(), "quarantined"))
                event(db, "private_data_quarantined",
                      "Set aside automatically: the document appears to contain voter-level personal data (%s). It is not published or "
                      "analysed. Only its SHA-256 is recorded." % v["reason"], source_id=sid)
                notes.append("quarantined %s: %s" % (sid, v["reason"]))
                continue
        store_object(d, data, ext)
        record_version(db, sid, h, ext, len(data))
        if row and row["sha256"] and row["sha256"] != h:
            event(db, "source_changed", "Archived document changed: %s... to %s..." % (row["sha256"][:12], h[:12]), source_id=sid)
        db.execute("INSERT OR REPLACE INTO sources(%s) VALUES(?,?,?,?,?,?,?,?,?,?)" % cols, base + (path, h, now(), "archived"))
    db.commit()
    return notes


def is_context(origin_group):
    return str(origin_group or "").startswith("context:")


def extract_all(db):
    """Figures are read only from primary sources. Documents kept as context (origin_group 'context:<host>') are archived but never read for figures."""
    notes = []
    for s in db.execute("SELECT * FROM sources WHERE status='archived' AND origin_group NOT LIKE 'context:%'").fetchall():
        if db.execute("SELECT 1 FROM claims WHERE source_id=? AND sha256=? LIMIT 1", (s["id"], s["sha256"])).fetchone():
            continue
        text = read_text(s["path"])
        if text is None:
            notes.append("cannot read text from %s (needs pdftotext or pypdf, or OCR for scans)" % s["id"])
            event(db, "unreadable", "No text could be extracted", source_id=s["id"])
            continue
        for c in extract_claims(text):
            db.execute("INSERT OR IGNORE INTO claims(source_id,sha256,metric,value,confidence,excerpt,locator) VALUES(?,?,?,?,?,?,?)",
                       (s["id"], s["sha256"], c["metric"], c["value"], c["confidence"], privacy.redact(c["excerpt"]), c["locator"]))
    db.commit()
    return notes


# ------------------------------------------------------------------ analysis
def fid(*parts):
    return "F-" + hashlib.sha256(canonical(parts).encode()).hexdigest()[:10]


def current_claims(db, confidence="high"):
    q = """SELECT c.id cid, c.metric, c.value, c.excerpt, c.locator, c.confidence, s.id sid, s.title, s.url, s.origin_group,
                  s.scope, s.sha256, s.as_of, s.path
           FROM claims c JOIN sources s ON s.id=c.source_id AND s.sha256=c.sha256 WHERE c.confidence=?"""
    return db.execute(q, (confidence,)).fetchall()


def operand(c):
    return {"metric": c["metric"], "label": LABEL[c["metric"]], "value": c["value"], "claim_id": c["cid"], "source_id": c["sid"],
            "source_title": c["title"], "url": c["url"], "locator": c["locator"], "excerpt": c["excerpt"],
            "source_sha256": c["sha256"], "origin_group": c["origin_group"],
            "evidence_path": "evidence/%s%s" % (c["sha256"], os.path.splitext(c["path"] or "")[1])}


def analyze(db):
    """Return a list of candidate finding dicts."""
    by = defaultdict(lambda: defaultdict(list))  # scope -> metric -> claims
    for c in current_claims(db):
        if c["scope"]:
            by[c["scope"]][c["metric"]].append(c)
    out = []
    for scope, metrics in by.items():
        consensus = {}
        for m, cs in metrics.items():
            vals = defaultdict(list)
            for c in cs:
                vals[c["value"]].append(c)
            if len(vals) > 1:
                ops = [operand(v[0]) for _, v in sorted(vals.items())]
                spread = max(vals) - min(vals)
                out.append({"id": fid("CF", scope, m, sorted(vals)), "code": "CF", "scope": scope,
                            "title": "Sources report different values for %s" % LABEL[m],
                            "statement": "For \"%s\", sources report %s for %s. The difference is %s." % (
                                scope, " and ".join("{:,}".format(v) for v in sorted(vals)), LABEL[m], "{:,}".format(spread)),
                            "values": {"reported": sorted(vals), "difference": spread}, "operands": ops, "kind": "conflict",
                            "independent_groups": 1, "nonreconciling": True, "rel_gap": spread / max(max(vals), 1)})
            else:
                v = next(iter(vals))
                consensus[m] = {"value": v, "claims": cs[0:1], "groups": {c["origin_group"] for c in cs},
                                "sources": {c["sid"] for c in cs}}
        for code, title, kind, left, rest in RELATIONS:
            parts = [rest] if kind == "le" and isinstance(rest, str) else rest
            if left not in consensus or any(p not in consensus for p in parts):
                continue
            a = consensus[left]["value"]
            ops = [operand(consensus[left]["claims"][0])] + [operand(consensus[p]["claims"][0]) for p in parts]
            groups = min(len(consensus[x]["groups"]) for x in [left] + parts)
            if kind == "eq":
                b = sum(consensus[p]["value"] for p in parts)
                gap = a - b
                ok = gap == 0
                stmt = "For \"%s\", %s is reported as %s. The sum of %s is %s. Difference: %s." % (
                    scope, LABEL[left], "{:,}".format(a), " and ".join(LABEL[p] for p in parts), "{:,}".format(b), "{:,}".format(gap))
                vals = {"left": a, "right": b, "difference": gap}
            else:
                b = consensus[parts[0]]["value"]
                gap = a - b
                ok = gap <= 0
                stmt = "For \"%s\", %s (%s) is %s %s (%s)." % (scope, LABEL[left], "{:,}".format(a),
                                                               "not greater than" if ok else "greater than", LABEL[parts[0]], "{:,}".format(b))
                vals = {"left": a, "right": b, "excess": max(gap, 0)}
            out.append({"id": fid(code, scope, a, b), "code": code, "scope": scope, "title": title, "statement": stmt, "values": vals,
                        "operands": ops, "kind": kind, "independent_groups": groups, "nonreconciling": not ok,
                        "rel_gap": abs(gap) / max(a, b, 1), "reconciles": ok})
    return out


def gate(f):
    """Automatic release gate. It blocks only what cannot be checked: a figure with no archived, hashed source, or a
    recalculation that does not reproduce. A single-origin discrepancy is published, labelled preliminary."""
    reasons = []
    if not all(o.get("source_sha256") for o in f["operands"]):
        reasons.append("an operand has no archived, hashed source")
    if f["kind"] == "eq" and f["values"]["left"] - f["values"]["right"] != f["values"]["difference"]:
        reasons.append("recalculation does not reproduce the stored difference")
    return (not reasons), reasons


def level(f):
    """Preliminary versus established. Both are published; the label tells readers how far to rely on it."""
    if f["kind"] == "conflict":
        return "preliminary", "Two different values were extracted automatically; compare both excerpts with the originals."
    if f.get("reconciles"):
        return "established", "The quoted figures reconcile exactly."
    if f["independent_groups"] >= 2:
        return "established", "Every figure is reported by at least two independent origins."
    return "preliminary", "The figures come from a single origin and were extracted automatically. Independent confirmation is being sought."


def render_alt(f):
    return ALT["conflict" if f["kind"] == "conflict" else f["kind"]]


def evidence_needed(f):
    return ["Original document for each operand, read visually: " + ", ".join(sorted({o["source_title"] or o["source_id"] for o in f["operands"]})),
            "Any correction notice or later revision covering the same figures."]


def update_findings(db, cands, publisher="operator"):
    t = now()
    seen = set()
    stats = {"published": 0, "withheld": 0, "superseded": 0, "preliminary": 0, "established": 0}
    for f in cands:
        ok, reasons = gate(f)
        status = "published" if ok else "withheld"
        lvl, why_level = level(f)
        payload = {k: f[k] for k in ("code", "title", "statement", "values", "operands", "independent_groups", "scope", "kind")}
        payload["reconciles"] = None if f["kind"] == "conflict" else f["reconciles"]
        payload["evidence_level"], payload["level_reason"] = lvl, why_level
        payload["alternative_explanations"] = render_alt(f)
        payload["evidence_needed"] = evidence_needed(f)
        payload["withheld_reasons"] = reasons
        payload["dependencies"] = {"claims": [o["claim_id"] for o in f["operands"]],
                                   "sources": sorted({o["source_id"] for o in f["operands"]})}
        seen.add(f["id"])
        row = db.execute("SELECT status, first_published, payload FROM findings WHERE id=?", (f["id"],)).fetchone()
        fp = row["first_published"] if row else None
        prev = json.loads(row["payload"]).get("evidence_level") if row else None
        if status == "published" and not fp:
            fp = t
            event(db, "signed_off", "Automatic sign-off after the release gate passed; published as %s under the operator's responsibility" % lvl,
                  finding_id=f["id"], author=publisher)
        if row and row["status"] == "withheld" and status == "published":
            event(db, "released", "Gate passed on re-check", finding_id=f["id"])
        if prev and prev != lvl:
            event(db, "upgraded" if lvl == "established" else "downgraded", "Evidence level changed from %s to %s. %s" % (prev, lvl, why_level),
                  finding_id=f["id"])
            if lvl == "established":
                db.execute("UPDATE leads SET status='closed' WHERE finding_id=? AND task LIKE 'Find a second independent%'", (f["id"],))
        db.execute("INSERT INTO findings(id,code,scope,status,first_seen,last_checked,first_published,payload) VALUES(?,?,?,?,?,?,?,?) "
                   "ON CONFLICT(id) DO UPDATE SET status=excluded.status,last_checked=excluded.last_checked,"
                   "first_published=COALESCE(findings.first_published,excluded.first_published),payload=excluded.payload",
                   (f["id"], f["code"], f["scope"], status, t, t, fp, canonical(payload)))
        stats[status] += 1
        if status == "published":
            stats[lvl] += 1
        if f["nonreconciling"]:
            tasks = ["Obtain the primary document for: " + o["label"] + " (" + (o["source_title"] or o["source_id"]) + ")" for o in f["operands"]]
            tasks.append("Look for a correction notice or revised figure covering: " + f["title"])
            if lvl == "preliminary":
                tasks.append("Find a second independent source for each operand")
            for k in tasks:
                db.execute("INSERT OR IGNORE INTO leads(id,finding_id,task,status,created) VALUES(?,?,?,?,?)",
                           (hashlib.sha256((f["id"] + k).encode()).hexdigest()[:12], f["id"], k, "open", t))
    for r in db.execute("SELECT id FROM findings WHERE status IN ('published','withheld') AND code NOT LIKE 'AUD-%'").fetchall():
        if r["id"] not in seen:
            db.execute("UPDATE findings SET status='superseded', last_checked=? WHERE id=?", (t, r["id"]))
            event(db, "superseded", "Inputs changed; this finding no longer applies to the current documents", finding_id=r["id"])
            stats["superseded"] += 1
    db.commit()
    return stats


def import_audit(db, d, path):
    with open(path, encoding="utf-8") as fh:
        rep = json.load(fh)
    claimed = rep.pop("sha256", None)
    if claimed != sha_bytes(canonical(rep).encode("utf-8")):
        raise ValueError("report checksum does not match its contents; not imported")
    rep["sha256"] = claimed
    schema = rep.get("schema", "")
    if schema.startswith("civiclens-ec8a"):
        counts = {k: v for k, v in rep["form_check_counts"].items() if v}
        stmt = "In %s, %s of %s coded result forms failed at least one arithmetic, duplication or cross-source check (%s%%). Counts by check: %s." % (
            rep["dataset"], "{:,}".format(rep["tier1_flagged_forms"]), "{:,}".format(rep["coverage"]["forms_loaded"]),
            rep["tier1_flag_rate_pct"], ", ".join("%s %s" % (k, "{:,}".format(v)) for k, v in counts.items()) or "none")
        code = "AUD-EC8A"
    elif schema.startswith("civiclens-register"):
        counts = {k: v for k, v in rep["check_counts"].items() if v}
        stmt = "In %s, register checks flagged: %s across %s LGAs." % (
            rep["dataset"], ", ".join("%s %s" % (k, v) for k, v in counts.items()) or "nothing", "{:,}".format(rep["coverage"]["lgas_loaded"]))
        code = "AUD-REG"
    else:
        raise ValueError("unknown report schema")
    payload = {"code": code, "title": "Audit report: " + rep["dataset"], "statement": stmt, "scope": rep["dataset"], "kind": "audit",
               "values": {"report_sha256": claimed}, "operands": [], "independent_groups": 1, "reconciles": None,
               "alternative_explanations": [q.get("alternative_explanation", "") for q in rep.get("review_queue", [])][:8] or
               ["Flags are review items; clerical errors produce many of them."],
               "evidence_needed": [q.get("required_evidence", "") for q in rep.get("review_queue", [])][:8],
               "withheld_reasons": [], "dependencies": {"claims": [], "sources": []},
               "evidence_level": "audit", "level_reason": "Deterministic checks on the supplied data; flags are review items, not conclusions.",
               "cannot_detect": rep.get("cannot_detect", [])}
    f = fid(code, claimed)
    t = now()
    db.execute("INSERT OR REPLACE INTO findings(id,code,scope,status,first_seen,last_checked,first_published,payload) VALUES(?,?,?,?,?,?,?,?)",
               (f, code, rep["dataset"], "published", t, t, t, canonical(payload)))
    db.commit()
    return f


# ------------------------------------------------------------------ publishing
class history_lock:
    """Exclusive lock around reading the chain head and appending to it, shared by every process that publishes (runner, agents, autoread, operator commands).
    Without it two writers can read the same head and the second one's entries link to a stale previous fingerprint, which forks the chain."""

    def __init__(self, out):
        self.path = os.path.join(out, ".history.lock")

    def __enter__(self):
        os.makedirs(os.path.dirname(self.path), exist_ok=True)
        self.fh = open(self.path, "a+b")
        try:
            import fcntl
            fcntl.flock(self.fh, fcntl.LOCK_EX)
        except ImportError:
            import msvcrt                     # Windows: lock one byte, waiting until it is free
            self.fh.seek(0)
            while True:
                try:
                    msvcrt.locking(self.fh.fileno(), msvcrt.LK_LOCK, 1)
                    break
                except OSError:
                    time.sleep(0.05)
        return self

    def __exit__(self, *a):
        try:
            try:
                import fcntl
                fcntl.flock(self.fh, fcntl.LOCK_UN)
            except ImportError:
                import msvcrt
                self.fh.seek(0)
                msvcrt.locking(self.fh.fileno(), msvcrt.LK_UNLCK, 1)
        finally:
            self.fh.close()


def seal_history(out, events, content_sha, publisher, n_findings, n_sources):
    with history_lock(out):
        return _seal_history(out, events, content_sha, publisher, n_findings, n_sources)


def _seal_history(out, events, content_sha, publisher, n_findings, n_sources):
    """Append new events and (when the published content changed) a release entry to the hash-chained changelog, and
    record the new head in anchors.txt. Never rewrites an existing line."""
    if verify_chain is None:
        raise SystemExit("verify_chain.py is missing. Copy it next to investigator.py (it ships in civiclens_toolchain.zip).")
    logp = os.path.join(out, "changelog.jsonl")
    text = slurp(logp)
    state = verify_chain.check(text)
    have, last_release = set(), None
    for line in text.splitlines():
        try:
            j = json.loads(line)
        except ValueError:
            continue
        if j.get("n") is not None:
            have.add(j["n"])
        if j.get("kind") == "release":
            last_release = j.get("content_sha256")
    prev, new_lines = state["head"], []
    entries = [{"n": e["id"], **{k: e[k] for k in ("ts", "kind", "finding_id", "source_id", "text", "author")}}
               for e in events if e["id"] not in have]
    if content_sha != last_release:
        entries.append({"n": None, "ts": now(), "kind": "release", "finding_id": None, "source_id": None, "author": publisher,
                        "content_sha256": content_sha,
                        "text": "Release: %d findings, %d documents. Content fingerprint %s." % (n_findings, n_sources, content_sha[:16])})
    for e in entries:
        e["prev"] = prev
        e["hash"] = verify_chain.link(prev, e)
        prev = e["hash"]
        new_lines.append(json.dumps(e, ensure_ascii=False))
    if new_lines:
        with open(logp, "a", encoding="utf-8", newline="\n") as fh:
            fh.write("".join(l + "\n" for l in new_lines))
    total = state["length"] + len(new_lines)
    ap = os.path.join(out, "anchors.txt")
    old = slurp(ap)
    heads = [l.split()[2] for l in old.splitlines() if l.strip() and not l.startswith("#") and len(l.split()) == 3]
    if new_lines and (not heads or heads[-1] != prev):
        with open(ap, "a", encoding="utf-8", newline="\n") as fh:
            if not old:
                fh.write("# CivicLens history anchors: time, number of entries, head hash. Copy this file somewhere the publisher does not control.\n")
            fh.write("%s %d %s\n" % (now(), total, prev))
        heads.append(prev)
    anchors_text = slurp(ap) if os.path.exists(ap) else None
    full = verify_chain.check(slurp(logp), anchors_text)
    return {"chain_entries": full["length"], "chain_head": full["head"], "chain_ok": full["ok"], "problems": full["problems"][:5],
            "anchors": len(heads), "rule": "sha256(previous hash + newline + canonical JSON of the entry). See verify_chain.py."}


def publish(db, d, phase, publisher="operator"):
    out = os.path.join(d, "public")
    os.makedirs(out, exist_ok=True)
    events = [dict(r) for r in db.execute("SELECT * FROM events ORDER BY id").fetchall()]
    ev_by = defaultdict(list)
    for e in events:
        ev_by[e["finding_id"]].append({k: e[k] for k in ("ts", "kind", "text", "author")})
    findings = []
    for r in db.execute("SELECT * FROM findings ORDER BY first_seen, id").fetchall():
        p = json.loads(r["payload"])
        p.update({"id": r["id"], "status": r["status"], "first_published": r["first_published"], "last_checked": r["last_checked"],
                  "history": ev_by.get(r["id"], [])})
        findings.append(p)
    srcs = [dict(r) for r in db.execute("SELECT id,title,url,origin_group,scope,as_of,sha256,fetched_at,status FROM sources ORDER BY id").fetchall()]
    vers = defaultdict(list)
    cfg = load_config(d)
    ctx = {r["id"]: True for r in srcs if is_context(r["origin_group"])}
    for r in srcs:
        if ctx.get(r["id"]):
            r["title"] = privacy.redact(r["title"] or "")[:200]
            r["tier"] = "context"
    ev_dir = os.path.join(out, "evidence")
    for v in db.execute("SELECT v.source_id, v.sha256, v.ext, v.size, v.first_seen FROM versions v JOIN sources s ON s.id=v.source_id "
                        "WHERE s.status!='quarantined' ORDER BY v.first_seen").fetchall():
        rel = "evidence/%s%s" % (v["sha256"], v["ext"])
        vers[v["source_id"]].append({"sha256": v["sha256"], "first_seen": v["first_seen"], "size": v["size"], "evidence_path": rel})
        src_obj = os.path.join(d, "archive", "objects", v["sha256"] + v["ext"])
        if ctx.get(v["source_id"]):  # third-party material: fingerprint and link are public, the copy stays private
            vers[v["source_id"]][-1]["evidence_path"] = ""
            vers[v["source_id"]][-1]["private"] = True
            continue
        if cfg.get("publish_evidence_copies", True) and os.path.exists(src_obj):
            os.makedirs(ev_dir, exist_ok=True)
            dst = os.path.join(out, rel)
            if not os.path.exists(dst):
                shutil.copy(src_obj, dst)
    for sc in srcs:
        sc["versions"] = vers.get(sc["id"], [])
    leads = [dict(r) for r in db.execute("SELECT id,finding_id,task,status FROM leads ORDER BY created, id").fetchall()]
    questions = [dict(r) for r in db.execute("SELECT id,text,reason,origin,finding_id,status,created,closed FROM questions ORDER BY created, id").fetchall()]
    datasets = [dict(r) for r in db.execute("SELECT name,path,sha256,rows,updated,note FROM datasets ORDER BY name").fetchall()]
    live = [f for f in findings if f["status"] == "published" and not f["code"].startswith("AUD-")]
    eq = [f for f in live if f.get("reconciles") is True]
    neq = [f for f in live if f.get("reconciles") is False]
    conf = [f for f in live if f["code"] == "CF"]
    held = [f for f in findings if f["status"] == "withheld"]
    estab = [f for f in neq if f.get("evidence_level") == "established"]
    changed = [e for e in events if e["kind"] == "source_changed"]
    quar = [e for e in events if e["kind"] == "private_data_quarantined"]
    concl = ["%d relationships between published figures were checked; %d reconcile exactly and %d do not reconcile." % (
        len(eq) + len(neq), len(eq), len(neq))]
    if neq:
        size = lambda f: abs(f["values"].get("difference", f["values"].get("excess", 0)))
        big = max(neq, key=size)
        concl.append("Largest unreconciled difference: %s (%s, %s)." % ("{:,}".format(size(big)), big["title"], big["scope"]))
        concl.append("Of the figures that do not reconcile, %d are established (confirmed by two or more independent origins) and %d are "
                     "preliminary (a single origin, extracted automatically)." % (len(estab), len([f for f in neq if f.get("evidence_level") == "preliminary"])))
    concl.append("%d figure(s) are reported differently by different sources." % len(conf))
    concl.append("%d document change(s) were detected after first archiving; every version is kept and linked." % len(changed))
    if held:
        concl.append("%d finding(s) could not be checked (missing hashed source or failed recalculation) and are listed with reasons." % len(held))
    if quar:
        concl.append("%d document(s) were set aside automatically because they appeared to contain voter-level personal data; only their hashes are recorded." % len(quar))
    concl.append("These statements describe what the documents contain. They do not say why, and they are not allegations.")
    activity = [{k: e[k] for k in ("ts", "kind", "finding_id", "source_id", "text", "author")} for e in events[-60:]][::-1]
    feed = {"schema": VERSION, "digest": concl, "phase": phase, "generated_at": now(), "published_by": publisher,
            "sign_off": "Automatic. Every release is signed off by the publisher named here, who takes responsibility for it.",
            "notice": "Descriptive information with provenance. Nothing here is an accusation or a finding of fraud. Verify against the original documents.",
            "levels": {"established": "Reconciles exactly, or every figure is reported by at least two independent origins.",
                       "preliminary": "A single origin or an automatic extraction that a person has not yet compared with the original. "
                                      "Treat as a lead to check, not as a settled fact."},
            "sources": srcs, "findings": findings, "open_leads": [l for l in leads if l["status"] == "open"],
            "research_questions": questions, "datasets": datasets, "activity": activity, "source_events": [e for e in events if e["source_id"]]}
    core = {k: v for k, v in feed.items() if k not in ("generated_at", "feed_sha256", "integrity")}
    content_sha = sha_bytes(canonical(core).encode())
    feed["integrity"] = seal_history(out, events, content_sha, publisher, len(live), len(srcs))
    feed["feed_sha256"] = sha_bytes(canonical(feed).encode())
    write_file(os.path.join(out, "feed.json"), json.dumps(feed, indent=2, ensure_ascii=False))
    write_html(os.path.join(out, "index.html"), feed)
    return feed


def write_html(path, feed):
    E = html.escape

    def link(href, text):
        return '<a href="%s">%s</a>' % (E(href, quote=True), E(text)) if href else E(text)

    def card(f):
        ops = "".join("<li>%s: <b>%s</b>. Original: %s%s. Locator %s. <i>%s</i></li>" % (
            E(o["label"]), "{:,}".format(o["value"]), link(o.get("evidence_path"), "archived copy (SHA-256 %s)" % o["source_sha256"][:12]),
            (" | " + link(o["url"], "source page")) if (o.get("url") or "").startswith(("http://", "https://")) else "",
            E(o["locator"]), E(o["excerpt"])) for o in f.get("operands", []))
        alt = "".join("<li>%s</li>" % E(a) for a in f["alternative_explanations"])
        need = "".join("<li>%s</li>" % E(a) for a in f["evidence_needed"])
        hist = "".join("<li>%s %s: %s (%s)</li>" % (E(h["ts"]), E(h["kind"]), E(h["text"]), E(h["author"])) for h in f["history"])
        why = ("<p><b>Could not be checked:</b> %s</p>" % E("; ".join(f["withheld_reasons"]))) if f["withheld_reasons"] else ""
        lv = f.get("evidence_level", "")
        badge = "<span class=b-%s>%s</span> " % (E(lv), E(lv.upper())) if lv else ""
        res = "" if f.get("reconciles") is None else ("Reconciles. " if f["reconciles"] else "Does not reconcile. ")
        return ("<article><small>%s %s</small><h3>%s%s</h3><p>%s%s</p><p><small>%s</small></p>%s<details><summary>Evidence, alternatives, history</summary>"
                "<ul>%s</ul><p>Alternative explanations</p><ul>%s</ul><p>Evidence needed</p><ul>%s</ul><p>History</p><ul>%s</ul>"
                "<p>Independent origin groups behind the operands: %s</p></details></article>") % (
            E(f["code"]), E(f["id"]), badge, E(f["title"]), E(res), E(f["statement"]), E(f.get("level_reason", "")), why, ops, alt, need,
            hist or "<li>none</li>", f.get("independent_groups", 1))

    def section(title, items):
        return ("<h2>%s (%d)</h2>%s" % (E(title), len(items), "".join(card(f) for f in items))) if items else ""

    fs = feed["findings"]
    shown = [f for f in fs if f["status"] == "published"]
    body = (section("Established", [f for f in shown if f.get("evidence_level") == "established"]) +
            section("Preliminary, to be checked", [f for f in shown if f.get("evidence_level") == "preliminary"]) +
            section("Audit results", [f for f in shown if f.get("evidence_level") == "audit"]) +
            section("Not currently shown as findings", [f for f in fs if f["status"] != "published"])) or "<p>No findings yet.</p>"
    leads = "".join("<li>%s <small>(%s)</small></li>" % (E(l["task"]), E(l["finding_id"])) for l in feed["open_leads"]) or "<li>none</li>"
    qs = "".join("<li>%s <small>(%s, %s)</small></li>" % (E(q["text"]), E(q["origin"]), E(q["status"])) for q in feed["research_questions"]
                 if q["status"] == "open") or "<li>none</li>"
    act = "".join("<li><small>%s</small> %s: %s</li>" % (E(a["ts"]), E(a["kind"]), E(a["text"])) for a in feed["activity"][:40]) or "<li>none</li>"
    srcs = "".join("<li>%s. %s. SHA-256 %s%s</li>" % (
        E(s["title"] or s["id"]), E(s["status"]), E((s["sha256"] or "not archived")[:16]),
        ("; versions: " + ", ".join(link(v["evidence_path"], v["first_seen"][:10]) for v in s["versions"])) if s["versions"] else "")
        for s in feed["sources"])
    page = ("<!doctype html><meta charset=utf-8><meta name=viewport content='width=device-width,initial-scale=1'><title>CivicLens Investigator</title>"
            "<style>body{font:16px/1.55 system-ui;max-width:900px;margin:20px auto;padding:0 14px;color:#1d302d;background:#f4f6f3}"
            "article{border:1px solid #dce4de;border-radius:10px;padding:12px 16px;margin:12px 0;background:#fff}small{color:#5a7068}"
            ".b-established,.b-preliminary,.b-audit{font:700 12px system-ui;padding:2px 8px;border-radius:99px;border:1px solid;vertical-align:middle}"
            ".b-established{color:#14532d;background:#dcfce7}.b-preliminary{color:#78350f;background:#fef3c7}.b-audit{color:#1e3a5f;background:#e0ecfb}</style>"
            "<h1>CivicLens Investigator</h1><p><b>%s</b></p><p>Published by %s. Phase: %s. Generated %s. Feed checksum %s</p>"
            "<p><small>Established: %s<br>Preliminary: %s</small></p>"
            "<h2>What the documents show</h2><ul>%s</ul>%s"
            "<h2>What the system is looking for now</h2><ul>%s</ul><h2>Open leads for investigators</h2><ul>%s</ul>"
            "<h2>Latest activity</h2><ul>%s</ul><h2>Sources archived</h2><ul>%s</ul>") % (
        E(feed["notice"]), E(feed["published_by"]), E(feed["phase"]), E(feed["generated_at"]), E(feed["feed_sha256"][:16]),
        E(feed["levels"]["established"]), E(feed["levels"]["preliminary"]),
        "".join("<li>%s</li>" % E(x) for x in feed["digest"]), body, qs, leads, act, srcs)
    write_file(path, page)


# ------------------------------------------------------------------ cli
def run_once(d, phase, online):
    db = open_db(d)
    notes = collect(db, d, load_registry(d), online)
    notes += extract_all(db)
    pub = load_config(d).get("publisher", "operator")
    stats = update_findings(db, analyze(db), pub)
    feed = publish(db, d, phase, pub)
    db.close()
    return stats, notes, feed


def selfcheck():
    here = os.path.dirname(os.path.abspath(__file__))
    need = ["ladder.py", "lean.py", "broadcast.py", "health.py", "human_queue.py", "investigate.py", "home.py", "acceptance.py", "deploy/refresh.sh", "deploy/server_defaults.json", "deploy/merge_settings.py", "ag_sheets.py", "refset.py", "rlacore.py", "rla.py", "tabulate.py", "docforensics.py", "patterns.py", "gaps.py", "method.py", "record.py", "verify_record.py", "bench_integrated.py", "METHOD_CHANGES.md", "numwords.py", "contests.py", "unitpage.py", "agents.py", "ag_crosscheck.py", "ag_collation.py", "ag_claims.py", "ag_news.py", "ag_coverage.py", "ag_cases.py", "ag_bulletin.py", "ag_broadcast.py", "capture_static/check.html", "capture_static/check.js", "ai_reader.py", "autoread.py", "live_test.py", "tribunal.py", "witness.py", "capture.py", "capture_load.py", "capture_static/capture.js", "capture_static/queue.js", "capture_static/sw.js", "capture_static/index.html", "addup.py", "transcribe.py", "vaultlink.py", "evidence001.py", "evidence_graph.py", "procurement_intelligence.py", "campaign_estimates.py", "public_acquisition.py", "fund_trace.py", "explain.py", "finance_audit.py", "finance_import.py", "finance_discovery.py", "review_archive.py", "research_workflow.py", "research_lab.py", "research_dashboard.py", "archive_coverage.py", "hierarchy.py", "archive_manifest.py", "error_diagnostics.py", "integrity.py", "integrity_workspace.py", "investigator.py", "privacy.py", "crawler.py", "civiclens_site.py", "verify_chain.py", "results.py", "pvc.py", "irev.py", "intake.py", "triage.py", "press.py", "review.py", "live.py", "others.py", "reader.py", "suspect.py", "disc.py", "chain.py", "imgfp.py", "versioned.py", "pulist.py", "declared.py", "legal.py", "dates.py", "incidents.py", "lang.py", "pages_extra.py", "disclosure.py", "alerts.py", "providers.py", "coverage.py", "commitments.py", "newsroom.py", "rules_log.py", "track.py", "deepdiscovery.py", "benchmark.py", "merkle.py", "ed25519.py", "flagarchive.py", "named.py", "runner.py", "citizen.py", "ocds.py", "unitdir.py", "agreements.py", "hypotheses.py", "anchor.py", "courtpack.py", "media.py", "seeds/eu_eom_nigeria_2023_recommendations.csv", "assets/calc.js", "legal.starter.csv", "assets/live.js", "assets/verify.js", "ec8a_audit.py", "register_audit.py"]
    missing = [n for n in need if not os.path.exists(os.path.join(here, n))]
    print("folder:", here)
    for n in need:
        print(("ok      " if n not in missing else "MISSING ") + n)
    if missing:
        print("Copy the missing files next to investigator.py (they ship together in civiclens_toolchain.zip).")
        return 1
    return 0


def main(argv=None):
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    sub = ap.add_subparsers(dest="cmd", required=True)
    i = sub.add_parser("init"); i.add_argument("dir")
    sub.add_parser("selfcheck")
    v = sub.add_parser("verify"); v.add_argument("dir"); v.add_argument("--anchors", nargs="*", default=[],
                                                                       help="copies of anchors.txt kept elsewhere, to detect rewrites")
    r = sub.add_parser("run"); r.add_argument("dir"); r.add_argument("--phase", default="before", choices=["before", "election", "after"])
    r.add_argument("--online", action="store_true")
    w = sub.add_parser("watch"); w.add_argument("dir"); w.add_argument("--phase", default="election", choices=["before", "election", "after"])
    w.add_argument("--interval", type=int, default=600); w.add_argument("--online", action="store_true")
    a = sub.add_parser("import-audit"); a.add_argument("dir"); a.add_argument("report")
    for name in ("correct", "reply"):
        c = sub.add_parser(name); c.add_argument("dir"); c.add_argument("finding"); c.add_argument("text"); c.add_argument("--author", default="operator")
    args = ap.parse_args(argv)
    if args.cmd == "selfcheck":
        return selfcheck()
    if args.cmd == "verify":
        if verify_chain is None:
            print("verify_chain.py is missing", file=sys.stderr)
            return 1
        pub = os.path.join(args.dir, "public")
        files = [os.path.join(pub, "anchors.txt")] + list(args.anchors) + [os.path.join(pub, "known_breaks.json")]
        return verify_chain.main([os.path.join(pub, "changelog.jsonl")] + [f for f in files if os.path.exists(f)])
    if args.cmd == "init":
        os.makedirs(os.path.join(args.dir, "archive"), exist_ok=True)
        p = os.path.join(args.dir, "sources.json")
        if not os.path.exists(p):
            write_file(p, json.dumps({"publisher": "Name of the person or organisation responsible for every release", "sources": [{"id": "example_source", "title": "Title of the document", "url": "https://example.org/doc.pdf",
                                    "origin_group": "who originally produced the figures (reports from one origin are not independent)",
                                    "scope": "what the figures describe, e.g. 2023 presidential national", "as_of": "YYYY-MM-DD", "fetch": False}]},
                      indent=2))
        print("Initialised", args.dir, "- edit sources.json, put documents in archive/<id>.<ext>")
    elif args.cmd == "run":
        stats, notes, feed = run_once(args.dir, args.phase, args.online)
        print(json.dumps(stats), "| feed", feed["feed_sha256"][:16])
        for n in notes:
            print("note:", n)
    elif args.cmd == "watch":
        while True:
            stats, notes, feed = run_once(args.dir, args.phase, args.online)
            print(now(), json.dumps(stats), flush=True)
            time.sleep(args.interval)
    elif args.cmd == "import-audit":
        db = open_db(args.dir)
        print("imported", import_audit(db, args.dir, args.report))
        publish(db, args.dir, "import", load_config(args.dir).get("publisher", "operator"))
        db.close()
    else:
        db = open_db(args.dir)
        if not db.execute("SELECT 1 FROM findings WHERE id=?", (args.finding,)).fetchone():
            print("unknown finding", file=sys.stderr)
            db.close()
            return 1
        event(db, "correction" if args.cmd == "correct" else "reply", args.text, finding_id=args.finding, author=args.author)
        db.commit()
        publish(db, args.dir, "update", load_config(args.dir).get("publisher", "operator"))
        db.close()
        print("recorded", args.cmd)
    return 0


if __name__ == "__main__":
    sys.exit(main())
