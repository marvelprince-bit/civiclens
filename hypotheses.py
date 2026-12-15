#!/usr/bin/env python3
"""Hypothesis runner: the AI asks its own questions about the records, and they are tested in a locked sandbox.

    py hypotheses.py propose WORKSPACE [--n 5]         ask the configured AI provider for new questions (it sees table and column names only, never documents)
    py hypotheses.py add WORKSPACE questions.json      add questions you or a reviewer wrote: [{"question": "...", "sql": "SELECT ..."}]
    py hypotheses.py rerun WORKSPACE                   run everything again; a changed answer is recorded as a change
    py hypotheses.py approve WORKSPACE ID              a person makes a question a standing check (re-run every cycle, kept forever)
    py hypotheses.py show WORKSPACE

How it is kept safe:
  The AI writes a single SELECT. It is run against a read-only copy of the ledger. Only the listed tables can be read (never submissions, evidence files, readings or anything private).
  Writes, ATTACH, PRAGMA and extensions are refused by the database itself, not by checking the text. A query is stopped after a time limit and returns at most 500 rows.
  Every query is run twice; the answer counts only if both runs give identical rows. Each run is kept forever with the fingerprint of its answer. Nothing is edited or deleted.
  The AI cannot change how answers are checked, and cannot turn a question into a standing check. A person does that.
What an answer is: rows computed from our own records. It is not a finding. A question that returns something unusual is a lead to look at the records behind it.
"""
import argparse
import hashlib
import json
import os
import re
import sqlite3
import sys
import time

import investigator as inv
import results as R

SCHEMA = """CREATE TABLE IF NOT EXISTS hyp_questions(id INTEGER PRIMARY KEY AUTOINCREMENT, question TEXT, sql TEXT UNIQUE, proposer TEXT, proposed_at TEXT, standing INTEGER DEFAULT 0, approved_at TEXT);
CREATE TABLE IF NOT EXISTS hyp_runs(id INTEGER PRIMARY KEY AUTOINCREMENT, qid INTEGER, run_at TEXT, ok INTEGER, rows INTEGER, answer_sha256 TEXT, answer TEXT, error TEXT, changed INTEGER);"""
ALLOWED = {"pu_units", "pu_results", "irev_forms", "form_status", "dir_snapshots", "dir_rows", "dir_diffs", "dir_changes", "dir_reference", "ocds_releases", "fin_flags", "flag_archive", "signal_archive",
           "x_observations", "x_investigations", "x_history", "citizen_compare", "claims", "sources", "versions", "named", "commitments", "register_aggregates"}
LIMIT_ROWS, LIMIT_SECONDS = 500, 10


def open_rw(d):
    db = R.open_results_db(d)
    db.executescript(SCHEMA)
    return db


def _auth(action, a1, a2, a3, a4):
    if action in (sqlite3.SQLITE_SELECT, sqlite3.SQLITE_FUNCTION, sqlite3.SQLITE_RECURSIVE):
        return sqlite3.SQLITE_OK
    if action == sqlite3.SQLITE_READ:
        return sqlite3.SQLITE_OK if (a1 or "").lower() in ALLOWED else sqlite3.SQLITE_DENY
    return sqlite3.SQLITE_DENY


def execute(d, sql):
    """Run one SELECT in the sandbox. Returns (columns, rows). Raises ValueError with the reason."""
    s = (sql or "").strip().rstrip(";").strip()
    if not re.match(r"(?is)^(select|with)\b", s) or ";" in s:
        raise ValueError("only a single SELECT is allowed")
    p = os.path.join(d, "ledger.sqlite")
    if not os.path.exists(p):
        raise ValueError("no ledger")
    con = sqlite3.connect("file:%s?mode=ro" % p.replace("\\", "/"), uri=True)
    try:
        con.set_authorizer(_auth)
        end = time.time() + LIMIT_SECONDS
        con.set_progress_handler(lambda: 1 if time.time() > end else 0, 10000)
        try:
            cur = con.execute(s)
            rows = cur.fetchmany(LIMIT_ROWS)
            cols = [c[0] for c in cur.description or []]
        except sqlite3.DatabaseError as e:
            raise ValueError("refused or failed: %s" % str(e)[:160])
        return cols, [list(r) for r in rows]
    finally:
        con.close()


def _answer(d, sql):
    c1, r1 = execute(d, sql)
    c2, r2 = execute(d, sql)
    if (c1, r1) != (c2, r2):
        raise ValueError("two runs gave different rows; not counted")
    blob = json.dumps({"columns": c1, "rows": r1}, sort_keys=True, default=str)
    return blob, hashlib.sha256(blob.encode()).hexdigest(), len(r1)


def add(d, items, proposer="person"):
    db = open_rw(d)
    n = 0
    try:
        for it in items:
            q, sql = str(it.get("question") or "").strip()[:400], str(it.get("sql") or "").strip()
            if not q or not sql:
                continue
            if db.execute("INSERT OR IGNORE INTO hyp_questions(question,sql,proposer,proposed_at) VALUES(?,?,?,?)", (q, sql, proposer[:60], inv.now())).rowcount:
                n += 1
        db.commit()
    finally:
        db.close()
    return n


def run_all(d, only_standing=False):
    db = open_rw(d)
    st = {"ran": 0, "failed": 0, "changed": 0}
    try:
        for q in db.execute("SELECT * FROM hyp_questions" + (" WHERE standing=1" if only_standing else "")).fetchall():
            prev = db.execute("SELECT answer_sha256 FROM hyp_runs WHERE qid=? AND ok=1 ORDER BY id DESC LIMIT 1", (q["id"],)).fetchone()
            try:
                blob, sha, n = _answer(d, q["sql"])
                ch = 1 if prev and prev[0] != sha else 0
                db.execute("INSERT INTO hyp_runs(qid,run_at,ok,rows,answer_sha256,answer,error,changed) VALUES(?,?,?,?,?,?,?,?)", (q["id"], inv.now(), 1, n, sha, blob, "", ch))
                st["ran"] += 1
                st["changed"] += ch
                if ch:
                    try:
                        inv.event(db, "hypothesis_answer_changed", "The answer to a standing question changed: %s" % q["question"][:120])
                    except Exception:
                        pass
            except ValueError as e:
                db.execute("INSERT INTO hyp_runs(qid,run_at,ok,rows,answer_sha256,answer,error,changed) VALUES(?,?,?,?,?,?,?,0)", (q["id"], inv.now(), 0, 0, "", "", str(e)[:300]))
                st["failed"] += 1
        db.commit()
    finally:
        db.close()
    return st


def approve(d, qid):
    db = open_rw(d)
    try:
        ok = db.execute("UPDATE hyp_questions SET standing=1, approved_at=? WHERE id=?", (inv.now(), int(qid))).rowcount
        db.commit()
        return bool(ok)
    finally:
        db.close()


def schema_text(d):
    con = sqlite3.connect("file:%s?mode=ro" % os.path.join(d, "ledger.sqlite").replace("\\", "/"), uri=True)
    try:
        out = []
        for (t,) in con.execute("SELECT name FROM sqlite_master WHERE type='table' ORDER BY name"):
            if t.lower() in ALLOWED:
                out.append("%s(%s)" % (t, ", ".join(c[1] for c in con.execute("PRAGMA table_info(%s)" % t))))
        return "\n".join(out)
    finally:
        con.close()


def propose(d, n=5, gateway=None):
    """Ask the provider for questions. It is given table and column names only: no documents and no row values, so nothing in a document can steer it."""
    if gateway is None:
        import providers
        rc = (inv.load_config(d).get("reader") or {})
        gateway = providers.Gateway(d, rc, lambda p: "", lambda x: True)
    prompt = ("You are helping check Nigeria's election records for things that should agree but might not. Tables you may read (SQLite):\n%s\n\n"
              "Write %d different questions that a careful auditor might ask, each answered by ONE read-only SQLite SELECT using only these tables. "
              "Prefer comparisons between two sources that should agree, counts that should be equal, values outside the range of their peers, and changes over time. "
              "Do not assume wrongdoing. Reply with only a JSON list: [{\"question\": \"...\", \"sql\": \"SELECT ...\"}]." % (schema_text(d), n))
    try:
        text, who = gateway.complete(prompt, "You write read-only SQL questions for an audit. Reply with JSON only.", (), 3000)
    except (Exception, SystemExit) as e:
        return {"added": 0, "error": str(e)[:200]}
    m = re.search(r"\[.*\]", text or "", re.S)
    try:
        items = json.loads(m.group(0)) if m else []
    except ValueError:
        items = []
    return {"added": add(d, [i for i in items if isinstance(i, dict)], "ai:" + str(who)[:40]), "provider": who}


def read(d):
    if not os.path.exists(os.path.join(d, "ledger.sqlite")):
        return []
    db = open_rw(d)
    try:
        out = []
        for q in db.execute("SELECT * FROM hyp_questions ORDER BY id").fetchall():
            r = db.execute("SELECT * FROM hyp_runs WHERE qid=? ORDER BY id DESC LIMIT 1", (q["id"],)).fetchone()
            n = db.execute("SELECT COUNT(*), SUM(changed) FROM hyp_runs WHERE qid=?", (q["id"],)).fetchone()
            out.append(dict(dict(q), last=dict(r) if r else None, runs=n[0], changes=n[1] or 0))
        return out
    finally:
        db.close()


def page(d, base, title, wrap, E):
    qs = read(d)
    intro = ("<h1>Questions the system asked of the records</h1><div class=box>Some questions are written by people, others by an AI that is shown only table and column names. Each is answered by a single read-only query against our own records, "
             "run twice and kept with a fingerprint. <b>An answer is a count or list computed from our records, not a finding.</b> Only a person can make a question a standing check. A question not shown here has not been asked.</div>")
    body = ""
    for q in qs:
        l = q["last"]
        res = "not run" if not l else ("failed: " + E(l["error"]) if not l["ok"] else "%d row(s); answer fingerprint %s%s" % (l["rows"], E(l["answer_sha256"][:16]), "; changed since the run before" if l["changed"] else ""))
        body += "<tr><td>%d</td><td>%s</td><td class=mono>%s</td><td>%s</td><td>%s</td></tr>" % (q["id"], E(q["question"]), E(q["sql"][:300]), "standing" if q["standing"] else "not standing", res)
    t = ("<div class=sc><table><tr><th>#</th><th>Question</th><th>Query</th><th>Status</th><th>Latest answer</th></tr>" + body + "</table></div>") if body else "<p>No questions yet.</p>"
    return {"hypotheses.html": wrap("Questions asked", "Questions asked of the records.", intro + t, "", base, "hypotheses.html", title)}


def main(argv=None):
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    sub = ap.add_subparsers(dest="cmd", required=True)
    p = sub.add_parser("propose"); p.add_argument("dir"); p.add_argument("--n", type=int, default=5)
    a = sub.add_parser("add"); a.add_argument("dir"); a.add_argument("file")
    sub.add_parser("rerun").add_argument("dir")
    b = sub.add_parser("approve"); b.add_argument("dir"); b.add_argument("id")
    sub.add_parser("show").add_argument("dir")
    x = ap.parse_args(argv)
    if x.cmd == "propose":
        print(json.dumps(propose(x.dir, x.n)))
    elif x.cmd == "add":
        print(add(x.dir, json.load(open(x.file, encoding="utf-8-sig"))), "added")
    elif x.cmd == "rerun":
        print(json.dumps(run_all(x.dir)))
    elif x.cmd == "approve":
        print("standing" if approve(x.dir, x.id) else "no such question")
    else:
        for q in read(x.dir):
            l = q["last"]
            print("%d | %s | %s | %s" % (q["id"], "standing" if q["standing"] else "-", q["question"][:80], "not run" if not l else (l["error"] if not l["ok"] else "%d rows %s" % (l["rows"], l["answer_sha256"][:12]))))
    return 0


if __name__ == "__main__":
    sys.exit(main())
