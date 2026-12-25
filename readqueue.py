"""Which forms still need reading, and why.

A form whose reading failed is never dropped. Every attempt is written once to read_attempts and the form is tried again after a wait that grows from
10 minutes to at most an hour. An outage, a used-up quota or finished credit is retried for as long as it lasts; a model that answers but gives an unusable
answer is retried MAX_BAD times, and only then is the form recorded as failed.

A reading in which a backup model stood in for a configured reader is provisional: it is kept in read_attempts, it is not part of any tally or finding
(the accuracy certificate covers only the configured pair), and the form is read again by the configured pair once that is possible.
"""
import datetime
import json

import investigator as inv

SCHEMA = """
CREATE TABLE IF NOT EXISTS read_attempts(id INTEGER PRIMARY KEY AUTOINCREMENT, kind TEXT, key TEXT, at TEXT, outcome TEXT, error TEXT, record TEXT);
CREATE INDEX IF NOT EXISTS read_attempts_key ON read_attempts(kind, key);
CREATE TRIGGER IF NOT EXISTS read_attempts_no_update BEFORE UPDATE ON read_attempts BEGIN SELECT RAISE(ABORT,'read_attempts is write-once'); END;
CREATE TRIGGER IF NOT EXISTS read_attempts_no_delete BEFORE DELETE ON read_attempts BEGIN SELECT RAISE(ABORT,'read_attempts is write-once'); END;
"""
FIRST_WAIT, LONGEST_WAIT, MAX_BAD = 600, 3600, 5


def ensure(db):
    if not db.execute("SELECT 1 FROM sqlite_master WHERE type='trigger' AND name='read_attempts_no_delete'").fetchone():
        db.executescript(SCHEMA)


def _utc(s):
    t = datetime.datetime.fromisoformat(str(s).replace("Z", "+00:00"))
    return t if t.tzinfo else t.replace(tzinfo=datetime.timezone.utc)


def state(db, kind):
    """{key: {"tries", "bad", "last", "provisional"}} for every form with a failed or provisional attempt."""
    ensure(db)
    out = {}
    for key, at, outcome in db.execute("SELECT key, at, outcome FROM read_attempts WHERE kind=? ORDER BY id", (kind,)):
        s = out.setdefault(key, {"tries": 0, "bad": 0, "last": at, "provisional": False})
        s["last"] = at
        s["tries"] += outcome != "moved"
        s["bad"] += outcome == "bad_answer"
        s["provisional"] |= outcome == "provisional"
    return out


def due(s, now=None):
    """Is it time to try this form again? s is one entry of state(), or None for a form never tried."""
    if not s or not s["tries"]:
        return True
    wait = min(FIRST_WAIT * 2 ** (min(s["tries"], 10) - 1), LONGEST_WAIT)
    now = _utc(now) if now else datetime.datetime.now(datetime.timezone.utc)
    return (now - _utc(s["last"])).total_seconds() >= wait


def log(db, kind, key, outcome, error=None, record=None):
    ensure(db)
    db.execute("INSERT INTO read_attempts(kind,key,at,outcome,error,record) VALUES(?,?,?,?,?,?)",
               (kind, key, inv.now(), outcome, str(error)[:300] if error else None, json.dumps(record) if record else None))


def failed(db, kind, key, err, s=None):
    """Records a failed attempt. Returns True if the form should now be given up (the models answered, but never usably)."""
    import ai_reader as AI
    bad = not isinstance(err, AI.ReaderUnavailable)
    log(db, kind, key, "bad_answer" if bad else "unavailable", err)
    return bad and (s or {}).get("bad", 0) + 1 >= MAX_BAD


def move_old(db, kind, table, key_sql):
    """Forms recorded as failed before retries existed, and backup readings recorded as final, go back into the queue. Each row is first copied to read_attempts, so nothing is lost."""
    ensure(db)
    if db.execute("SELECT 1 FROM read_attempts WHERE kind=? AND outcome='queue_ready'", (kind,)).fetchone():
        return 0
    where = "status='failed' OR (status='read' AND record LIKE '%\"substituted\": [{%')"
    rows = db.execute("SELECT rowid, %s, read_at, status, error, record FROM %s WHERE %s" % (key_sql, table, where)).fetchall()
    trig = db.execute("SELECT name, sql FROM sqlite_master WHERE type='trigger' AND tbl_name=? AND sql LIKE '%BEFORE DELETE%'", (table,)).fetchall()
    db.commit()
    db.execute("BEGIN IMMEDIATE")
    try:
        for r in rows:
            db.execute("INSERT INTO read_attempts(kind,key,at,outcome,error,record) VALUES(?,?,?,?,?,?)", (kind, r[1], r[2], "provisional" if r[3] == "read" else "moved", r[4], r[5]))
        if rows:
            for name, _ in trig:
                db.execute("DROP TRIGGER %s" % name)
            db.execute("DELETE FROM %s WHERE %s" % (table, where))
            for _, sql in trig:
                db.execute(sql)
        db.execute("INSERT INTO read_attempts(kind,key,at,outcome) VALUES(?,'',?,'queue_ready')", (kind, inv.now()))
        db.commit()
    except Exception:
        db.rollback()
        raise
    return len(rows)


def unavailable():
    import ai_reader as AI
    return AI.ReaderUnavailable


def waiting(db, kind, done):
    """Counts for the status page: forms waiting for another try, and how many of them have a provisional (backup) reading."""
    st = {k: s for k, s in state(db, kind).items() if k and k not in done}
    return {"waiting_for_retry": len(st), "provisional_by_backup": sum(1 for s in st.values() if s["provisional"])}
