"""Early warning on government announcements and spending, from the public pages we have archived (government hosts only: budget, procurement, treasury, auditor, National Assembly).

What it does, with fixed rules only (no model): reads each archived government page once, finds sentences that state a naira amount together with a spending or giveaway word (cash transfer, palliative, grant, recruitment, salary, bonus, award of contract,
distribution, inauguration ...), stores each one word for word with its page, the date the page gives for itself and the date we first saw it, and counts them per week of the page's own date (pages without one are listed apart). A week is shown as a "spike" when it has at least `min_items` such items and at least `ratio` times the median of the
previous `baseline_weeks` weeks. It also lists the items inside the `window_days` before each election date in settings (earlywarning.election_dates).

What it never does: say why a number is high, say it is connected to the election, or call anything improper. A timing note says only "a public page announced X on date D, N days before the election". The decision to say more is a person's.
"""
import json
import os
import re
import statistics
import sys
import time
from datetime import datetime, timezone
from urllib.parse import urlparse

import agents as A
import investigate as IV
from evidence_workflow import require

SCHEMA = """
CREATE TABLE IF NOT EXISTS ew_items(id INTEGER PRIMARY KEY AUTOINCREMENT, sha256 TEXT, url TEXT, host TEXT, seen_on TEXT, amount_naira REAL, category TEXT, quote TEXT, collected_at TEXT, UNIQUE(sha256, quote));
CREATE TABLE IF NOT EXISTS ew_dates(sha256 TEXT PRIMARY KEY, stated TEXT, how TEXT);
CREATE TABLE IF NOT EXISTS ew_done(sha256 TEXT PRIMARY KEY, at TEXT, items INTEGER);
"""
CATEGORIES = [("cash transfer or palliative", r"cash transfer|palliative|conditional cash|stipend|relief material|food (?:items|distribution)"),
              ("grant or loan", r"\bgrants?\b|\bloans?\b|intervention fund|empowerment"),
              ("recruitment or pay", r"recruit|salary|salaries|allowance|bonus|arrears|wage|minimum wage|promotion"),
              ("contract or project", r"contracts?\b|award(?:ed)?\b|commission(?:ed|ing)|inaugurat|flag(?:ged)? off|groundbreaking|project"),
              ("release of funds", r"releas(?:e|ed|es) of|approv(?:e|ed|es)|disburs|supplementary budget|virement")]
AMOUNT = re.compile(r"(?:₦|\bNGN\s?|\bN(?=\d))\s?(\d{1,3}(?:,\d{3})+(?:\.\d+)?|\d+(?:\.\d+)?)\s?(trillion|billion|million|bn|m|tn)?\b", re.I)
SCALE = {"trillion": 1e12, "tn": 1e12, "billion": 1e9, "bn": 1e9, "million": 1e6, "m": 1e6, None: 1}
GOV_HINTS = (".gov.ng", "budgetoffice", "bpp.", "oaugf", "opentreasury", "nass.", "nocopo", "finance", "cbn.")


def open_db(d):
    db = A.open_db(d)
    db.executescript(SCHEMA)
    db.executescript("CREATE TRIGGER IF NOT EXISTS ew_items_no_update BEFORE UPDATE ON ew_items BEGIN SELECT RAISE(ABORT,'ew_items is write-once'); END;"
                     "CREATE TRIGGER IF NOT EXISTS ew_items_no_delete BEFORE DELETE ON ew_items BEGIN SELECT RAISE(ABORT,'ew_items is write-once'); END;")
    return db


def cfg(d):
    c = {"hosts": [], "window_days": 60, "baseline_weeks": 4, "ratio": 3.0, "min_items": 5, "election_dates": {}}
    c.update(A.config(d).get("earlywarning") or {})
    return c


def amount_of(s):
    m = AMOUNT.search(s)
    if not m:
        return None
    return float(m.group(1).replace(",", "")) * SCALE[(m.group(2) or "").lower() or None]


def category_of(s):
    for name, rx in CATEGORIES:
        if re.search(rx, s, re.I):
            return name
    return None


def items_in(text):
    out = []
    for s in re.split(r"(?<=[.!?])\s+|\n+", text or ""):
        s = s.strip()
        if 25 <= len(s) <= 600:
            a, c = amount_of(s), category_of(s)
            if a and c and a >= 1e6:
                out.append((a, c, s))
    return out


MONTHS = {m: i for i, m in enumerate("january february march april may june july august september october november december".split(), 1)}


def stated_date(ext, data, url, text, first_seen=""):
    """(YYYY-MM-DD, how) as the page itself states it, or ('', ''): its own publication tag, a date in its address, or "Published/Posted/Date: 5 January 2027" in its words. The day we first
    saw a page is not the day it was published, so it is never used as one."""
    import livefeed as LF
    f = LF.page_facts(ext, data, url)
    day, how = f["published"], "the page's own publication date"
    if not day:
        m = re.search(r"\b(?:published|posted|date|dated|updated)\b\s*(?:on|:)?\s*(?:[A-Z][a-z]+day,?\s*)?(\d{1,2})(?:st|nd|rd|th)?\s+([A-Z][a-z]+),?\s+(20\d\d)", text[:6000], re.I)
        n = re.search(r"\b(?:published|posted|date|dated|updated)\b\s*(?:on|:)?\s*(?:[A-Z][a-z]+day,?\s*)?([A-Z][a-z]+)\s+(\d{1,2})(?:st|nd|rd|th)?,?\s+(20\d\d)", text[:6000], re.I)
        got = (m.group(3), m.group(2), m.group(1)) if m else (n.group(3), n.group(1), n.group(2)) if n else None
        if got and got[1].lower() in MONTHS:
            day, how = "%s-%02d-%02d" % (got[0], MONTHS[got[1].lower()], int(got[2])), "a date written on the page"
    try:
        datetime.strptime(day, "%Y-%m-%d")
    except (ValueError, TypeError):
        return "", ""
    if first_seen and day > first_seen[:10]:
        return "", ""                                             # a page cannot be published after we saw it: that date is about something else
    return day, how


def host_ok(url, hosts):
    h = (urlparse(url or "").hostname or "").lower()
    return bool(h) and (h in hosts or (not hosts and any(x in h for x in GOV_HINTS)))


def collect(db, d, limit=300):
    c = cfg(d)
    hosts = {x.lower() for x in c["hosts"]}
    n = {"pages": 0, "items": 0}
    rows = db.execute("SELECT v.sha256, v.ext, v.source_id, s.url, v.first_seen FROM versions v JOIN sources s ON s.id=v.source_id WHERE v.sha256 NOT IN (SELECT e.sha256 FROM ew_done e JOIN ew_dates t ON t.sha256=e.sha256) LIMIT ?", (limit * 5,)).fetchall()
    for r in rows:
        if n["pages"] >= limit:
            break
        if not host_ok(r[3], hosts):
            continue
        p, ext = IV.object_path(d, r[0], r[1], r[2])
        if not p:
            continue
        data = open(p, "rb").read()
        text = IV.doc_text(ext, data, p)
        db.execute("INSERT OR IGNORE INTO ew_dates VALUES(?,?,?)", (r[0],) + stated_date(ext, data, r[3], text, r[4] or ""))
        k = 0
        for a, cat, s in items_in(text):
            require(IV.norm_space(s) in IV.norm_space(text), "quote must be in the page")
            db.execute("INSERT OR IGNORE INTO ew_items(sha256,url,host,seen_on,amount_naira,category,quote,collected_at) VALUES(?,?,?,?,?,?,?,?)",
                       (r[0], r[3], (urlparse(r[3]).hostname or ""), (r[4] or "")[:10], a, cat, s[:600], IV.now()))
            k += 1
        db.execute("INSERT OR IGNORE INTO ew_done VALUES(?,?,?)", (r[0], IV.now(), k))
        n["pages"] += 1; n["items"] += k
    db.commit()
    return n


def week_of(day):
    t = datetime.strptime(day, "%Y-%m-%d").replace(tzinfo=timezone.utc)
    y, w, _ = t.isocalendar()
    return "%d-W%02d" % (y, w)


def weekly(db):
    wk = {}
    for r in db.execute("SELECT t.stated, i.amount_naira FROM ew_items i JOIN ew_dates t ON t.sha256=i.sha256 WHERE t.stated!=''"):
        w = week_of(r[0]); e = wk.setdefault(w, {"items": 0, "naira": 0.0}); e["items"] += 1; e["naira"] += r[1]
    return dict(sorted(wk.items()))


def spikes(wk, baseline_weeks=4, ratio=3.0, min_items=5):
    keys = list(wk)
    out = []
    for i, k in enumerate(keys):
        prev = [wk[x]["items"] for x in keys[max(0, i - baseline_weeks):i]]
        if len(prev) < 2:
            continue
        med = statistics.median(prev)
        if wk[k]["items"] >= min_items and wk[k]["items"] >= ratio * max(med, 1):
            out.append({"week": k, "items": wk[k]["items"], "median_of_previous_weeks": med, "naira": round(wk[k]["naira"])})
    return out


def timing(db, c):
    """Items whose page states a publication date inside the window. Pages without one are listed apart, as first seen by CivicLens, and are not counted as announced then."""
    res = {}
    for el, day in (c.get("election_dates") or {}).items():
        t0 = datetime.strptime(day, "%Y-%m-%d").replace(tzinfo=timezone.utc)
        items, undated = [], []
        for r in db.execute("SELECT i.seen_on, i.url, i.category, i.amount_naira, i.quote, i.sha256, t.stated, t.how FROM ew_items i JOIN ew_dates t ON t.sha256=i.sha256 ORDER BY i.amount_naira DESC"):
            on = r[6] or r[0]
            if not on:
                continue
            dd = (t0 - datetime.strptime(on, "%Y-%m-%d").replace(tzinfo=timezone.utc)).days
            if not 0 <= dd <= int(c["window_days"]):
                continue
            it = {"seen_on": r[0], "published_on": r[6], "page": r[1], "category": r[2], "amount_naira": round(r[3]), "quote": r[4], "page_sha256": r[5]}
            if r[6]:
                it.update({"days_before_election": dd, "date_basis": r[7], "note": "A public page dated %s, %d days before the election, says this; not a statement about cause." % (r[6], dd)})
                items.append(it)
            else:
                it["note"] = "First seen by CivicLens on %s. The page does not say when it was published, so it may be much older; not a statement about cause." % r[0]
                undated.append(it)
        res[el] = {"election_date": day, "items_in_window": len(items), "largest": items[:25], "undated_items_first_seen_in_window": len(undated), "undated": undated[:25]}
    return res


def run(d, db=None):
    own = db is None
    db = db or open_db(d)
    try:
        c = cfg(d)
        n = collect(db, d)
        wk = weekly(db)
        out = {"generated": IV.now(), "weekly": wk, "spikes": spikes(wk, int(c["baseline_weeks"]), float(c["ratio"]), int(c["min_items"])), "by_election": timing(db, c), "collected_this_run": n,
               "note": "Announcements and spending words found in archived government pages. A spike is a count, not a finding, and says nothing about why. Every item carries its sentence and page fingerprint."}
        A.write_public_root(d, "early_warning.json", out)
        return {"pages": n["pages"], "items": n["items"], "spikes": len(out["spikes"])}
    finally:
        if own:
            db.close()


if __name__ == "__main__":
    print(json.dumps(run(sys.argv[1])))
