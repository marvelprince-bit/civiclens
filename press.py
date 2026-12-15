#!/usr/bin/env python3
"""CivicLens press page 0.1: items you have reviewed and decided to put in front of the public. The archive keeps everything either way.

An item can be a reviewed submission (see intake.py) or a page from another source that was kept (see triage.py). Posting adds a headline and a short
note written by you, next to the item's fingerprint and where it came from. The files and the copies of pages stay private in the archive. Posting
never moves, edits or deletes anything in the archive. Withdrawing an item marks it withdrawn on the page with the reason; the posting and the
withdrawal both stay in the public history, so nothing disappears without a trace.

    python press.py list DIR
    python press.py post DIR submission 3 --headline "..." --note "..."
    python press.py post DIR page https://example.org/report --headline "..." --note "..."
    python press.py withdraw DIR 2 --reason "..."
"""
import argparse
import csv
import io
import json
import os
import sys

import investigator as inv
import intake
import results as R
import triage

PSCHEMA = """
CREATE TABLE IF NOT EXISTS press(id INTEGER PRIMARY KEY AUTOINCREMENT, kind TEXT, ref TEXT, headline TEXT, note TEXT, posted_at TEXT, status TEXT, withdrawn_at TEXT, withdrawn_reason TEXT);
"""
KINDS = ("submission", "page")


def open_db(d):
    db = intake.open_db(d)
    db.executescript(PSCHEMA)
    db.executescript(triage.TSCHEMA)
    return db


def details(db, kind, ref):
    if kind == "submission":
        r = db.execute("SELECT * FROM submissions WHERE id=?", (int(ref),)).fetchone()
        if not r:
            return None
        return {"label": "Submitted by the public, not verified", "fingerprint": r["fingerprint"], "unit": r["pu_code"], "category": intake.CATEGORIES.get(r["category"], r["category"]),
                "files": json.loads(r["files"]), "link": r["source_url"], "ok": r["status"] == "published"}
    r = db.execute("SELECT * FROM triage WHERE url=? AND decision='keep' ORDER BY decided_at DESC LIMIT 1", (ref,)).fetchone()
    if not r:
        return None
    return {"label": "Page from another source: what it says is what its publisher said", "fingerprint": r["sha256"], "url": r["url"], "title": r["title"], "ok": True}


def post(d, kind, ref, headline, note="", publish=True):
    if kind not in KINDS:
        raise ValueError("kind must be submission or page")
    headline = intake.clean_text(headline, 120)
    if not headline:
        raise ValueError("A headline is needed.")
    note = intake.clean_text(note, 600)
    db = open_db(d)
    try:
        info = details(db, kind, ref)
        if not info:
            raise ValueError("No such %s." % kind)
        if not info["ok"]:
            raise ValueError("Publish the submission first: only reviewed items can be posted.")
        if db.execute("SELECT 1 FROM press WHERE kind=? AND ref=? AND status='posted'", (kind, str(ref))).fetchone():
            raise ValueError("Already posted.")
        cur = db.execute("INSERT INTO press(kind,ref,headline,note,posted_at,status) VALUES(?,?,?,?,?,'posted')", (kind, str(ref), headline, note, inv.now()))
        inv.event(db, "press_posted", "Posted to the press page: %s. Record fingerprint %s. The files and page copies stay private in the archive." % (headline, info["fingerprint"]), author="system")
        write_public(db, d)
        db.commit()
        if publish:
            inv.publish(db, d, "election", inv.load_config(d).get("publisher", "operator"))
        return cur.lastrowid
    finally:
        db.close()


def withdraw(d, pid, reason, publish=True):
    reason = intake.clean_text(reason, 300)
    if not reason:
        raise ValueError("A reason is needed.")
    db = open_db(d)
    try:
        r = db.execute("SELECT * FROM press WHERE id=? AND status='posted'", (int(pid),)).fetchone()
        if not r:
            raise ValueError("No such posted item.")
        db.execute("UPDATE press SET status='withdrawn', withdrawn_at=?, withdrawn_reason=? WHERE id=?", (inv.now(), reason, int(pid)))
        inv.event(db, "press_withdrawn", "Withdrawn from the press page: %s. Reason: %s. The record stays in the archive and in this history." % (r["headline"], reason), author="system")
        write_public(db, d)
        db.commit()
        if publish:
            inv.publish(db, d, "election", inv.load_config(d).get("publisher", "operator"))
    finally:
        db.close()


def read(d):
    db = open_db(d)
    try:
        out = []
        for r in db.execute("SELECT * FROM press ORDER BY id DESC"):
            o = dict(r)
            o["info"] = details(db, r["kind"], r["ref"]) or {}
            out.append(o)
        return out
    finally:
        db.close()


def write_public(db, d):
    rows = db.execute("SELECT * FROM press ORDER BY id").fetchall()
    buf = io.StringIO()
    w = csv.writer(buf, lineterminator="\n")
    w.writerow(["id", "kind", "headline", "note", "posted_at", "status", "withdrawn_at", "withdrawn_reason", "fingerprint"])
    for r in rows:
        info = details(db, r["kind"], r["ref"]) or {}
        w.writerow([R.csv_cell(x) for x in (r["id"], r["kind"], r["headline"], r["note"], r["posted_at"], r["status"], r["withdrawn_at"] or "", r["withdrawn_reason"] or "", info.get("fingerprint", ""))])
    data = buf.getvalue().encode("utf-8")
    os.makedirs(os.path.join(d, "public", "results"), exist_ok=True)
    with open(os.path.join(d, "public", "results", "press.csv"), "wb") as fh:
        fh.write(data)
    db.execute("INSERT OR REPLACE INTO datasets(name,path,sha256,rows,updated,note) VALUES(?,?,?,?,?,?)",
               ("press", "results/press.csv", inv.sha_bytes(data), len(rows), inv.now(), "Items posted to the press page, with fingerprints. Withdrawn items stay listed as withdrawn."))


def main(argv=None):
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    sub = ap.add_subparsers(dest="cmd", required=True)
    l = sub.add_parser("list"); l.add_argument("dir")
    p = sub.add_parser("post"); p.add_argument("dir"); p.add_argument("kind", choices=KINDS); p.add_argument("ref"); p.add_argument("--headline", required=True); p.add_argument("--note", default="")
    w = sub.add_parser("withdraw"); w.add_argument("dir"); w.add_argument("id", type=int); w.add_argument("--reason", required=True)
    a = ap.parse_args(argv)
    try:
        if a.cmd == "list":
            for r in read(a.dir):
                print("%d  %s  %s  [%s]  %s" % (r["id"], r["posted_at"][:10], r["kind"], r["status"], r["headline"]))
        elif a.cmd == "post":
            print("Posted as item %d." % post(a.dir, a.kind, a.ref, a.headline, a.note))
        else:
            withdraw(a.dir, a.id, a.reason)
            print("Withdrawn. The record stays in the archive.")
    except ValueError as e:
        print(str(e))
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
