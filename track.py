"""Automatic tracker: which collected documents bear on each commitment or recommendation, with no verdict.

For every commitment in the tracker, keywords are taken from its own sentence. Every document the crawler keeps (every version) is read as text and a document is listed
when several of those keywords appear close together in it. This is a keyword match: it says "this document talks about the subject", not "this document shows it was done".
CivicLens does not judge. The page lists the documents, the dates they were first seen and the terms that matched, so that people read them and decide.
New matches become change alerts. Nothing is deleted when a document changes: each version is its own line.
"""
import hashlib
import html
import json
import os
import re
import subprocess

import commitments as CM
import investigator as inv
import results as R

SCHEMA = """
CREATE TABLE IF NOT EXISTS commitment_matches(body TEXT, reference TEXT, source_id TEXT, sha256 TEXT, terms TEXT, hits INTEGER, first_seen TEXT, PRIMARY KEY(body, reference, sha256));
CREATE TABLE IF NOT EXISTS match_scanned(sha256 TEXT, kw_hash TEXT, at TEXT, PRIMARY KEY(sha256, kw_hash));
"""
STOP = set("""a an and are as at be been by can do does for from has have in into is it its of on or that the their these this to was were will with who which when where than then them they
should shall would could may might must not no all any each every other such more most also only both well good timely clear clearly effective effectively ensure make makes made take set sets
law laws election elections electoral nigeria nigerian inec including include includes allow allows give gives use used using""".split())
WINDOW = 700
MIN_DISTINCT = 4
MAX_TEXT = 3_000_000


def stem(w):
    for suf in ("ations", "ation", "ings", "ing", "ies", "ed", "es", "s"):
        if w.endswith(suf) and len(w) - len(suf) >= 4:
            return w[:-len(suf)]
    return w


def keywords(text):
    ws = [stem(w) for w in re.findall(r"[a-z][a-z\-]{3,}", text.lower()) if w not in STOP]
    seen, out = set(), []
    for w in ws:
        if w not in seen:
            seen.add(w)
            out.append(w)
    return out[:12]


def doc_text(path, ext):
    try:
        if ext in (".pdf",):
            r = subprocess.run(["pdftotext", "-q", "-l", "400", path, "-"], capture_output=True, timeout=120)
            return r.stdout.decode("utf-8", "replace")[:MAX_TEXT]
        with open(path, "rb") as fh:
            raw = fh.read(MAX_TEXT).decode("utf-8", "replace")
        if ext in (".html", ".htm"):
            raw = re.sub(r"(?is)<(script|style)[^>]*>.*?</\1>", " ", raw)
            raw = html.unescape(re.sub(r"<[^>]+>", " ", raw))
        return raw if ext in (".html", ".htm", ".txt", ".csv", ".json", ".md") else ""
    except Exception:
        return ""


def match(text, kws):
    """Return (distinct matched terms in the best window, number of windows) or None."""
    if len(kws) < MIN_DISTINCT:
        return None
    t = text.lower()
    pos = []
    for k in kws:
        for m in re.finditer(r"\b" + re.escape(k), t):
            pos.append((m.start(), k))
    pos.sort()
    best, lo, cnt, hits = set(), 0, {}, 0
    for hi in range(len(pos)):
        cnt[pos[hi][1]] = cnt.get(pos[hi][1], 0) + 1
        while pos[hi][0] - pos[lo][0] > WINDOW:
            cnt[pos[lo][1]] -= 1
            if not cnt[pos[lo][1]]:
                del cnt[pos[lo][1]]
            lo += 1
        if len(cnt) >= MIN_DISTINCT:
            hits += 1
            if len(cnt) > len(best):
                best = set(cnt)
    return (sorted(best), hits) if best else None


def run(d):
    if not os.path.exists(os.path.join(d, "ledger.sqlite")):
        return {"scanned": 0, "new_matches": 0}
    rows = CM.read(d)
    if not rows:
        return {"scanned": 0, "new_matches": 0}
    db = R.open_results_db(d)
    db.executescript(SCHEMA)
    st = {"scanned": 0, "new_matches": 0}
    try:
        vs = [dict(r) for r in db.execute("SELECT v.source_id, v.sha256, v.ext, v.first_seen FROM versions v").fetchall()]
        for c in rows:
            kws = keywords(c["commitment"])
            kh = hashlib.sha256(" ".join(kws).encode()).hexdigest()[:12]
            for v in vs:
                if db.execute("SELECT 1 FROM match_scanned WHERE sha256=? AND kw_hash=?", (v["sha256"], kh)).fetchone():
                    continue
                path = os.path.join(d, "archive", "objects", v["sha256"] + v["ext"])
                text = doc_text(path, v["ext"]) if os.path.exists(path) else ""
                m = match(text, kws) if text else None
                db.execute("INSERT OR REPLACE INTO match_scanned VALUES(?,?,?)", (v["sha256"], kh, inv.now()))
                st["scanned"] += 1
                if m:
                    db.execute("INSERT OR IGNORE INTO commitment_matches VALUES(?,?,?,?,?,?,?)", (c["body"], c["reference"], v["source_id"], v["sha256"], json.dumps(m[0]), m[1], inv.now()))
                    st["new_matches"] += 1
        db.commit()
    finally:
        db.close()
    return st


def read(d):
    if not os.path.exists(os.path.join(d, "ledger.sqlite")):
        return {}
    db = R.open_results_db(d)
    try:
        db.executescript(SCHEMA)
        out = {}
        for r in db.execute("SELECT m.*, s.title, s.url FROM commitment_matches m LEFT JOIN sources s ON s.id=m.source_id ORDER BY m.first_seen DESC").fetchall():
            out.setdefault((r["body"], r["reference"]), []).append({"source_id": r["source_id"], "sha256": r["sha256"], "terms": json.loads(r["terms"]), "hits": r["hits"], "first_seen": r["first_seen"],
                                                                     "title": r["title"] or "", "url": r["url"] or ""})
        return out
    finally:
        db.close()
