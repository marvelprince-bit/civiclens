"""The spending stop for form reading: tokens per model per day (UTC), shared by every process, kept in <workspace>/reader_spend.db.

A call is booked before it is sent, at EST tokens for an image, and corrected to the provider's own figure afterwards. A call that would pass the model's
token_cap is refused, so parallel workers cannot overshoot together. If a process dies mid-call its booking stays: the count errs on the safe side."""
import datetime
import os
import sqlite3
import threading
import time

EST = 45000
REST_AFTER, REST_SECONDS = 2, 600
_LOCK = threading.Lock()
_MEM = {}                                   # used when no workspace is given
_DOWN = {}                                  # (url, model) -> [failures in a row, rest until]


def today():
    return datetime.datetime.now(datetime.timezone.utc).strftime("%Y-%m-%d")


def _db(d):
    db = sqlite3.connect(os.path.join(d, "reader_spend.db"), timeout=60, isolation_level=None)
    db.execute("CREATE TABLE IF NOT EXISTS spend(day TEXT, provider TEXT, model TEXT, tokens INTEGER, calls INTEGER, PRIMARY KEY(day, provider, model))")
    return db


def book(d, p, tokens=EST):
    """Books tokens for one call. Returns False if that would pass the model's daily cap."""
    day = today()
    if not d:
        with _LOCK:
            k = (day, p.name, p.model)
            if p.token_cap and _MEM.get(k, 0) + tokens > p.token_cap:
                return False
            _MEM[k] = _MEM.get(k, 0) + tokens
            return day
    db = _db(d)
    try:
        db.execute("BEGIN IMMEDIATE")
        r = db.execute("SELECT tokens FROM spend WHERE day=? AND provider=? AND model=?", (day, p.name, p.model)).fetchone()
        if p.token_cap and (r[0] if r else 0) + tokens > p.token_cap:
            db.execute("ROLLBACK")
            return False
        db.execute("INSERT INTO spend VALUES(?,?,?,?,1) ON CONFLICT(day,provider,model) DO UPDATE SET tokens=tokens+excluded.tokens, calls=calls+1", (day, p.name, p.model, tokens))
        db.execute("COMMIT")
        return day
    finally:
        db.close()


def settle(d, p, day, actual, booked=EST):
    if not d:
        with _LOCK:
            _MEM[(day, p.name, p.model)] = _MEM.get((day, p.name, p.model), 0) + actual - booked
        return
    db = _db(d)
    try:
        db.execute("UPDATE spend SET tokens=tokens+? WHERE day=? AND provider=? AND model=?", (actual - booked, day, p.name, p.model))
    finally:
        db.close()


def used(d, day=None):
    """[(provider, model, tokens, calls)] for a day."""
    if not os.path.exists(os.path.join(d, "reader_spend.db")):
        return []
    db = _db(d)
    try:
        return db.execute("SELECT provider, model, tokens, calls FROM spend WHERE day=? ORDER BY provider", (day or today(),)).fetchall()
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
