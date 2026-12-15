#!/usr/bin/env python3
"""CivicLens triage 0.1: which pages from other sources are worth keeping, decided by fixed, explainable rules. Nothing is dropped silently.

    python triage.py list DIR [--decision left|keep] [--limit 50]
    python triage.py explain DIR URL            # every signal, how many times it matched and the points it gave
    python triage.py keep DIR URL               # you override a decision: the page is fetched and kept on the next crawl
    python triage.py leave DIR URL              # you override a decision: the page is left

Applies only to context pages (hosts in crawl.context_hosts). INEC's own pages are always kept. Turn it on in sources.json:
    "triage": {"enabled": true, "keep_threshold": 6, "trusted_hosts": ["example-observer-group.org"]}

For each context page the crawler scores the visible text with the same rules everywhere: signals that make a page useful as evidence (INEC named,
polling unit codes, result form names, election and register terms, counts of voters and votes, discrepancy language, court or tribunal language,
trusted hosts) add points; signals that make it unlikely to matter (shops, entertainment, near-empty pages) subtract points. At or above
keep_threshold the page is kept privately with its fingerprint. Below it the page is LEFT: its bytes are not stored, but its address, title,
fingerprint, score and the reasons are recorded and published in results/triage.csv, so anyone can see what was left and why, and you can overrule
any decision. The score says how likely a page is to matter. It says nothing about whether the page is true.

Not done: no language model is used, so a relevant page that uses none of the signals can be left; the rules are tuned by reading, not by testing on
a large sample. Treat the threshold as a starting point and look at the left list.
"""
import argparse
import csv
import io
import json
import os
import re
import sys
import urllib.parse

import investigator as inv
import privacy

TSCHEMA = """
CREATE TABLE IF NOT EXISTS triage(url TEXT, sha256 TEXT, host TEXT, title TEXT, score INTEGER, decision TEXT, reasons TEXT, decided_at TEXT, PRIMARY KEY(url, sha256));
CREATE TABLE IF NOT EXISTS triage_override(url TEXT PRIMARY KEY, decision TEXT, at TEXT);
"""
DEFAULTS = {"enabled": False, "keep_threshold": 6, "trusted_hosts": [], "max_text": 60000, "keep_all": False}
# (name, pattern, points per match, most matches counted)
SIGNALS = [
    ("polling unit code", r"\b\d{1,2}/\d{1,2}/\d{1,2}/\d{1,4}\b", 3, 3),
    ("INEC named", r"\binec\b|independent national electoral commission", 3, 1),
    ("result form or portal", r"\bec8[a-e]\b|\bec60e\b|\birev\b|result sheet|collation", 4, 2),
    ("election and register terms", r"\b(?:election|governorship|presidential|national assembly|senatorial|voter register|register of voters|pvc|permanent voter card|bvas)\b", 1, 4),
    ("voter and vote counts", r"\b(?:registered voters|accredited|votes cast|valid votes|rejected votes|total votes)\b", 2, 3),
    ("discrepancy language", r"discrepanc|mismatch|inconsisten|over-?voting|irregularit|duplicate|tamper|altered|(?:did|does) not (?:add|tally)", 3, 2),
    ("court or tribunal", r"election petition|tribunal|supreme court|court of appeal|judgment", 2, 1),
    ("Nigerian place terms", r"\bnigeria\b|\blga\b|local government area|\bward\b", 1, 2),
    ("2026 or 2027", r"\b202[67]\b", 1, 1),
    ("shop or entertainment", r"\b(?:add to cart|buy now|subscribe|celebrity|lifestyle|horoscope|betting|casino|football|transfer news|fashion)\b", -3, 2),
]
COMPILED = [(n, re.compile(p, re.I), w, cap) for n, p, w, cap in SIGNALS]


def conf(d):
    c = dict(DEFAULTS)
    try:
        c.update(inv.load_config(d).get("triage") or {})
    except OSError:
        pass
    return c


def enabled(c):
    return bool(c.get("enabled"))


def open_db(d):
    db = inv.open_db(d)
    db.executescript(TSCHEMA)
    return db


def page_text(ext, data, path=None, limit=60000):
    """Visible text of a page for scoring only. It is not stored."""
    try:
        if ext in (".html", ".htm"):
            s = data.decode("utf-8", "replace")
            s = re.sub(r"(?is)<(script|style|noscript)\b.*?</\1>", " ", s)
            s = re.sub(r"(?s)<[^>]+>", " ", s)
            return " ".join(s.split())[:limit]
        if ext == ".pdf" and path:
            return " ".join((inv.read_text(path) or "").split())[:limit]
        if ext in (".txt", ".csv", ".json"):
            return " ".join(data.decode("utf-8", "replace").split())[:limit]
    except Exception:
        pass
    return ""


def score(url, title, text, c):
    host = (urllib.parse.urlparse(url).hostname or "").lower()
    hay = "%s %s %s" % (title or "", title or "", text or "")        # the title counts twice
    pts, reasons = 0, []
    for name, pat, w, cap in COMPILED:
        n = min(len(pat.findall(hay)), cap)
        if n:
            reasons.append({"signal": name, "matches": n, "points": n * w})
            pts += n * w
    if host and any(host == h.lower() or host.endswith("." + h.lower()) for h in c.get("trusted_hosts", [])):
        reasons.append({"signal": "trusted host", "matches": 1, "points": 5})
        pts += 5
    if len(text or "") < 200:
        reasons.append({"signal": "almost no text", "matches": 1, "points": -2})
        pts -= 2
    reasons.sort(key=lambda r: -abs(r["points"]))
    return {"score": pts, "decision": "keep" if pts >= int(c.get("keep_threshold", 6)) else "left", "reasons": reasons}


def override_for(db, url):
    r = db.execute("SELECT decision FROM triage_override WHERE url=?", (url,)).fetchone()
    return r[0] if r else None


def decide(db, c, url, title, ext, data, path, sha):
    """Returns True to keep the page. Records the decision either way."""
    res = score(url, title, page_text(ext, data, path, int(c.get("max_text", 60000))), c)
    ov = override_for(db, url)
    decision = ov if ov in ("keep", "left") else res["decision"]
    if ov:
        res["reasons"].append({"signal": "overridden by the operator", "matches": 1, "points": 0})
    elif c.get("keep_all") and decision == "left":
        decision = "keep"
        res["reasons"].append({"signal": "kept because keep_all is on (the score only sets priority)", "matches": 1, "points": 0})
    db.execute("INSERT OR REPLACE INTO triage(url,sha256,host,title,score,decision,reasons,decided_at) VALUES(?,?,?,?,?,?,?,?)",
               (url[:500], sha, (urllib.parse.urlparse(url).hostname or "")[:100], privacy.redact(" ".join(str(title or "").split()))[:160], res["score"], decision,
                json.dumps(res["reasons"]), inv.now()))
    return decision == "keep"


def write_csv(db, d):
    rows = db.execute("SELECT * FROM triage ORDER BY decided_at, url").fetchall()
    buf = io.StringIO()
    w = csv.writer(buf, lineterminator="\n")
    w.writerow(["url", "host", "title", "sha256", "score", "decision", "reasons", "decided_at"])
    for r in rows:
        why = "; ".join("%s x%d = %+d" % (x["signal"], x["matches"], x["points"]) for x in json.loads(r["reasons"]))
        cell = lambda v: ("'" + str(v)) if str(v)[:1] in ("=", "+", "-", "@") else str(v)
        w.writerow([cell(x) for x in (r["url"], r["host"], r["title"], r["sha256"], r["score"], r["decision"], why, r["decided_at"])])
    data = buf.getvalue().encode("utf-8")
    os.makedirs(os.path.join(d, "public", "results"), exist_ok=True)
    with open(os.path.join(d, "public", "results", "triage.csv"), "wb") as fh:
        fh.write(data)
    db.execute("INSERT OR REPLACE INTO datasets(name,path,sha256,rows,updated,note) VALUES(?,?,?,?,?,?)",
               ("triage", "results/triage.csv", inv.sha_bytes(data), len(rows), inv.now(),
                "Every page from other sources that was looked at, with the score, the decision (kept or left) and the reasons. Left pages are not stored."))


def read_summary(d):
    db = open_db(d)
    try:
        rows = [dict(r) for r in db.execute("SELECT * FROM triage ORDER BY decided_at DESC")]
    finally:
        db.close()
    for r in rows:
        r["reasons"] = json.loads(r["reasons"])
    return {"kept": sum(1 for r in rows if r["decision"] == "keep"), "left": sum(1 for r in rows if r["decision"] == "left"), "rows": rows}


def set_override(d, url, decision):
    db = open_db(d)
    try:
        db.execute("INSERT OR REPLACE INTO triage_override(url, decision, at) VALUES(?,?,?)", (url, decision, inv.now()))
        db.commit()
    finally:
        db.close()
    if decision == "keep":                       # make sure the next crawl fetches the page again
        import crawler
        st = crawler.load_state(d)
        for u in (url, st.get("aliases", {}).get(url)):
            if u and u in st["urls"]:
                st["urls"][u].pop("etag", None)
                st["urls"][u].pop("last_modified", None)
                st["urls"][u]["last_fetched_ts"] = 1.0   # not 0: a falsy time means never fetched, and the page would not be queued
                st["urls"][u]["left"] = False
        crawler.save_state(d, st)


def main(argv=None):
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    sub = ap.add_subparsers(dest="cmd", required=True)
    l = sub.add_parser("list"); l.add_argument("dir"); l.add_argument("--decision", choices=["keep", "left"]); l.add_argument("--limit", type=int, default=50)
    e = sub.add_parser("explain"); e.add_argument("dir"); e.add_argument("url")
    for n in ("keep", "leave"):
        k = sub.add_parser(n); k.add_argument("dir"); k.add_argument("url")
    a = ap.parse_args(argv)
    if a.cmd == "list":
        s = read_summary(a.dir)
        print("kept %d, left %d" % (s["kept"], s["left"]))
        for r in [x for x in s["rows"] if not a.decision or x["decision"] == a.decision][:a.limit]:
            print("%3d  %-4s  %s  %s" % (r["score"], r["decision"], r["url"], r["title"]))
    elif a.cmd == "explain":
        rows = [r for r in read_summary(a.dir)["rows"] if r["url"] == a.url]
        if not rows:
            print("That address has not been looked at.")
            return 1
        r = rows[0]
        print("%s: score %d, %s (threshold %d)" % (r["url"], r["score"], r["decision"], int(conf(a.dir)["keep_threshold"])))
        for x in r["reasons"]:
            print("  %-28s x%d  %+d" % (x["signal"], x["matches"], x["points"]))
    else:
        d = "keep" if a.cmd == "keep" else "left"
        set_override(a.dir, a.url, d)
        print("Recorded: %s will be %s%s." % (a.url, "kept" if d == "keep" else "left", " on the next crawl" if d == "keep" else ""))
    return 0


if __name__ == "__main__":
    sys.exit(main())
