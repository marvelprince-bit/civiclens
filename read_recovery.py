"""Append-only retry history; old unique ledger rows are never overwritten."""
import json
import os
import time
import ai_reader as AI

SCHEMA = """
CREATE TABLE IF NOT EXISTS read_attempts(
 id INTEGER PRIMARY KEY, stream TEXT, sid INTEGER, sha TEXT, attempted REAL, retry_at REAL,
 reason TEXT, record TEXT);
CREATE INDEX IF NOT EXISTS attempt_lookup ON read_attempts(stream, sid, sha, id);
CREATE TRIGGER IF NOT EXISTS read_attempts_no_update BEFORE UPDATE ON read_attempts BEGIN SELECT RAISE(ABORT,'immutable'); END;
CREATE TRIGGER IF NOT EXISTS read_attempts_no_delete BEFORE DELETE ON read_attempts BEGIN SELECT RAISE(ABORT,'immutable'); END;
"""


def history(table, key):
    other = table + "_recovered"
    return f"""
CREATE TABLE IF NOT EXISTS {other} AS SELECT * FROM {table} WHERE 0;
CREATE INDEX IF NOT EXISTS {other}_lookup ON {other}({key});
CREATE TRIGGER IF NOT EXISTS {other}_no_update BEFORE UPDATE ON {other} BEGIN SELECT RAISE(ABORT,'immutable'); END;
CREATE TRIGGER IF NOT EXISTS {other}_no_delete BEFORE DELETE ON {other} BEGIN SELECT RAISE(ABORT,'immutable'); END;
CREATE VIEW IF NOT EXISTS {table}_latest AS
 SELECT t.* FROM {table} t WHERE NOT EXISTS(SELECT 1 FROM {other} r WHERE {match(key)})
 UNION ALL SELECT t.* FROM {other} t WHERE t.rowid=(SELECT MAX(r.rowid) FROM {other} r WHERE {match(key)});
"""


def match(key):
    return " AND ".join(f"t.{k}=r.{k}" for k in key.split(","))


def config(db):
    import investigator
    path = db.execute("PRAGMA database_list").fetchone()[2]
    if not path:
        return {}
    try:
        return investigator.load_config(os.path.dirname(path)).get("ai_reader") or {}
    except (OSError, ValueError, SystemExit):
        return {}


def failed(db, stream, sid, sha, reason, rec=None):
    now = time.time()
    n = db.execute("SELECT COUNT(*) FROM read_attempts WHERE stream=? AND sid=? AND sha=?", (stream,sid,sha)).fetchone()[0]
    delay = min(3600, 60 * 2**min(n, 9))          # never more than an hour: results night does not wait
    db.execute("INSERT INTO read_attempts(stream,sid,sha,attempted,retry_at,reason,record) VALUES(?,?,?,?,?,?,?)",
               (stream,sid,sha,now,now+delay,reason[:300],json.dumps(rec) if rec else None))
    db.commit()


def blocked(db, stream):
    return {(r[0],r[1]) for r in db.execute("SELECT sid,sha FROM read_attempts WHERE stream=? GROUP BY sid,sha HAVING MAX(retry_at)>?", (stream,time.time()))}


def valid(raw, cfg):
    try:
        return AI.primary_record(json.loads(raw),cfg)
    except (ValueError, TypeError, AttributeError):
        return False


def store(db, table, cols, values):
    """Preserve the old row if its unique key was already consumed before this fix."""
    marks = ",".join("?" for _ in values)
    if db.execute(f"INSERT OR IGNORE INTO {table}({cols}) VALUES({marks})", values).rowcount:
        return
    if table == "ai_form_reads":
        # A separate ID space keeps historical challenges linked to their original reading.
        cols, marks = "id,"+cols, "(SELECT -1-COALESCE(MAX(rowid),0) FROM ai_form_reads_recovered),"+marks
    db.execute(f"INSERT INTO {table}_recovered({cols}) VALUES({marks})", values)
