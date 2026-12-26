"""What form reading costs, and the two things that keep it low.

1. Answers are kept (<workspace>/reader_cache.db, private): the same model is never asked the same question about the same picture twice. If one reader answers and
   the other is down, the answer already paid for is reused when the other comes back.
2. Tokens are counted per model per day (UTC) in <workspace>/reader_spend.db, shared by every process. A call is booked before it is sent and corrected to the
   provider's own figure afterwards, so parallel workers cannot pass a model's token_cap together. The cap does not apply on the days in ai_reader.no_cap_days.

python spend.py WORKSPACE [--days 14]     what was used, reused and (where a price is set) what it cost
"""
import argparse
import datetime
import hashlib
import json
import os
import sqlite3
import sys
import threading
import time
import zlib

EST = 12000                                 # tokens booked for one image call until the real figure is known
REST_AFTER, REST_SECONDS = 2, 600
KEEP_DAYS = 14
_LOCK = threading.Lock()
_MEM = {}                                   # used when no workspace is given
_DOWN = {}                                  # (url, model) -> (refusals in a row, rest until)
_PRUNED = {}


def today():
    return datetime.datetime.now(datetime.timezone.utc).strftime("%Y-%m-%d")


def uncapped(ranges, day=None):
    day = day or today()
    return any(a <= day <= b for a, b in (ranges or []))


def _db(d):
    db = sqlite3.connect(os.path.join(d, "reader_spend.db"), timeout=60, isolation_level=None)
    db.execute("CREATE TABLE IF NOT EXISTS reader_use(day TEXT, provider TEXT, model TEXT, booked INTEGER DEFAULT 0, tokens_in INTEGER DEFAULT 0, tokens_out INTEGER DEFAULT 0, "
               "calls INTEGER DEFAULT 0, reused INTEGER DEFAULT 0, cost REAL DEFAULT 0, PRIMARY KEY(day, provider, model))")
    return db


def _add(db, day, p, **k):
    db.execute("INSERT OR IGNORE INTO reader_use(day,provider,model) VALUES(?,?,?)", (day, p.name, p.model))
    db.execute("UPDATE reader_use SET %s WHERE day=? AND provider=? AND model=?" % ", ".join("%s=%s+?" % (c, c) for c in k), (*k.values(), day, p.name, p.model))


def book(d, p):
    """Books one call. Returns the day it is booked on, or None if it would pass the model's daily cap."""
    day = today()
    cap = 0 if uncapped(getattr(p, "no_cap_days", None), day) else p.token_cap
    if not d:
        with _LOCK:
            k = (day, p.name, p.model)
            if cap and _MEM.get(k, 0) + EST > cap:
                return None
            _MEM[k] = _MEM.get(k, 0) + EST
            return day
    db = _db(d)
    try:
        db.execute("BEGIN IMMEDIATE")
        r = db.execute("SELECT booked+tokens_in+tokens_out FROM reader_use WHERE day=? AND provider=? AND model=?", (day, p.name, p.model)).fetchone()
        if cap and (r[0] if r else 0) + EST > cap:
            db.execute("ROLLBACK")
            return None
        _add(db, day, p, booked=EST)
        db.execute("COMMIT")
        return day
    finally:
        db.close()


def settle(d, p, day, ti=0, to=0, ok=True):
    """Replaces the booking by what the provider reported. An answer without usage figures stays at the estimate; a failed call costs nothing."""
    if ok and ti + to <= 0:
        ti = EST
    if not d:
        with _LOCK:
            _MEM[(day, p.name, p.model)] = _MEM.get((day, p.name, p.model), 0) + ti + to - EST
        return
    db = _db(d)
    try:
        db.execute("BEGIN IMMEDIATE")
        _add(db, day, p, booked=-EST, tokens_in=ti, tokens_out=to, calls=int(ok), cost=(ti * p.price_in + to * p.price_out) / 1e6)
        db.execute("COMMIT")
    finally:
        db.close()


def resting(p):
    return time.time() < _DOWN.get((p.url, p.model), (0, 0))[1]


def outcome(p, ok, quota=False):
    """After REST_AFTER refusals in a row for quota, credit or access, a model is left alone for REST_SECONDS, so each form does not wait for it again."""
    with _LOCK:
        k = (p.url, p.model)
        if ok:
            _DOWN.pop(k, None)
        elif quota:
            n = _DOWN.get(k, (0, 0))[0] + 1
            _DOWN[k] = (0, time.time() + REST_SECONDS) if n >= REST_AFTER else (n, 0)


# ---- answers already paid for
def key(p, image, mime, prompt):
    h = hashlib.sha256()
    for x in (p.name, p.model, json.dumps(p.extra, sort_keys=True), p.image_detail or "", mime or "", prompt):
        h.update(str(x).encode() + b"\0")
    h.update(hashlib.sha256(image or b"").digest())
    return h.hexdigest()


def _cache(d):
    db = sqlite3.connect(os.path.join(d, "reader_cache.db"), timeout=60, isolation_level=None)
    db.execute("CREATE TABLE IF NOT EXISTS answers(key TEXT PRIMARY KEY, day TEXT, raw BLOB)")
    return db


def recall(d, p, k):
    if not d:
        return None
    db = _cache(d)
    try:
        r = db.execute("SELECT raw FROM answers WHERE key=?", (k,)).fetchone()
    finally:
        db.close()
    if not r:
        return None
    db = _db(d)
    try:
        db.execute("BEGIN IMMEDIATE"); _add(db, today(), p, reused=1); db.execute("COMMIT")
    finally:
        db.close()
    return zlib.decompress(r[0]).decode("utf-8")


def keep(d, k, raw):
    if not d:
        return
    day = today()
    db = _cache(d)
    try:
        db.execute("INSERT OR IGNORE INTO answers VALUES(?,?,?)", (k, day, zlib.compress(raw.encode("utf-8"))))
        if _PRUNED.get(d) != day:                       # the readings themselves are kept for good with each form; this is only the no-paying-twice copy
            _PRUNED[d] = day
            db.execute("DELETE FROM answers WHERE day < ?", ((datetime.date.fromisoformat(day) - datetime.timedelta(days=KEEP_DAYS)).isoformat(),))
    finally:
        db.close()


def used(d, days=1):
    if not os.path.exists(os.path.join(d, "reader_spend.db")):
        return []
    since = (datetime.date.fromisoformat(today()) - datetime.timedelta(days=days - 1)).isoformat()
    db = _db(d)
    try:
        return [dict(zip(("day", "provider", "model", "calls", "reused", "tokens_in", "tokens_out", "cost"), r)) for r in
                db.execute("SELECT day,provider,model,calls,reused,tokens_in,tokens_out,cost FROM reader_use WHERE day>=? ORDER BY day,provider", (since,))]
    finally:
        db.close()


def main(argv=None):
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("workspace"); ap.add_argument("--days", type=int, default=14)
    a = ap.parse_args(argv)
    rows = used(a.workspace, a.days)
    for r in rows:
        print("%s  %-7s %-24s %6d paid or free calls, %5d answers reused, %s tokens, about $%.4f" % (r["day"], r["provider"], r["model"], r["calls"], r["reused"], format(r["tokens_in"] + r["tokens_out"], ","), r["cost"]))
    print("Total: about $%.4f" % sum(r["cost"] for r in rows) if rows else "No form has been read yet.")
    return 0


if __name__ == "__main__":
    sys.exit(main())
