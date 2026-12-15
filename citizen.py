#!/usr/bin/env python3
"""Citizen copy comparison: read the public's photo of the form posted at a polling unit and compare it with the figures from INEC's portal.

    py citizen.py run WORKSPACE [--limit N]
    py citizen.py show WORKSPACE [--result differs]

Why: comparing copies can identify discrepancies. A public submission is not necessarily an independently acquired or authentic copy.
What it does: for each published submission in a category that means "a photo of the posted form" (intake.COPY_CATEGORIES), an AI provider reads the photo with the same reader used for INEC's forms,
and the figures are compared field by field (registered, accredited, valid, rejected, votes cast, each party) with the latest figures held for that unit.
Results: match, differs, no_portal_figures (nothing to compare with), unreadable. A difference is recorded as flag C1 in the flag archive. It is a lead from a single machine reading: the photo may be
of a different form, the machine may misread a digit, or the portal may have been corrected. A person checks it. Nothing here says which copy is right. The photo's origin is not verified.
Photos go only to providers you have marked accept_images.
"""
import argparse
import json
import os
import sys

import intake
import hashlib
import investigator as inv
import reader as RD
import results as R

SCHEMA = """CREATE TABLE IF NOT EXISTS citizen_reads(submission_id INTEGER, file_sha256 TEXT, election TEXT, pu_code TEXT, read_at TEXT, ok INTEGER, json TEXT, error TEXT, PRIMARY KEY(submission_id, file_sha256));
CREATE TABLE IF NOT EXISTS citizen_compare(election TEXT, pu_code TEXT, submission_id INTEGER, file_sha256 TEXT, compared_at TEXT, result TEXT, differences TEXT, portal_version INTEGER,
  PRIMARY KEY(submission_id, file_sha256));
CREATE TABLE IF NOT EXISTS citizen_compare_history(submission_id INTEGER, file_sha256 TEXT, portal_token TEXT, compared_at TEXT, result TEXT, differences TEXT, portal_version INTEGER, PRIMARY KEY(submission_id,file_sha256,portal_token));"""
FIG = RD.FIG


def open_db(d):
    db = R.open_results_db(d)
    db.executescript(SCHEMA)
    return db


def compare(read, row):
    """read: validated reader output. row: a pu_results row. Returns (result, differences text)."""
    if read.get("form_type") != "EC8A":
        return "unreadable", "not a polling unit EC8A form"
    if not RD.same_code(read.get("header", {}).get("pu_code"), row["pu_code"]):
        return "unreadable", "polling unit identity is missing or does not match"
    mine = dict(read["figures"])
    theirs = {k: row[k] for k in FIG}
    mp, tp = read["parties"], json.loads(row["parties"] or "{}")
    pairs = [(k,mine.get(k),theirs.get(k)) for k in FIG] + [("party:"+k,mp.get(k),tp.get(k)) for k in sorted(set(mp)|set(tp))]
    diffs = ["%s portal %s, photo %s" % (k,b,a) for k,a,b in pairs if a is not None and b is not None and a != b]
    if diffs:
        return "differs", "; ".join(diffs)[:600]
    if not mp or not tp or set(mp) != set(tp) or any(a is None or b is None for _,a,b in pairs):
        return "unreadable", "partial agreement only; required figures or party rows missing"
    return "match", "all available required fields agree; authenticity and independence unverified"


def portal_state(db, election, code):
    row = db.execute("SELECT * FROM pu_results WHERE election=? AND pu_code=? ORDER BY version DESC LIMIT 1", (election,code)).fetchone()
    listing = None
    if db.execute("SELECT 1 FROM sqlite_master WHERE name='irev_forms'").fetchone():
        listing = db.execute("SELECT version, form_sha256 FROM irev_forms WHERE election=? AND pu_code=? ORDER BY version DESC LIMIT 1", (election,code)).fetchone()
    withdrawn = R.last_event(db,election,code) == "withdrawn"
    token = hashlib.sha256(json.dumps([dict(row) if row else None,dict(listing) if listing else None,withdrawn],sort_keys=True).encode()).hexdigest()
    if withdrawn or (listing and (not row or not listing['form_sha256'] or row['form_sha256'] != listing['form_sha256'])):
        row = None
    return row, token


def run(d, limit=None, backend=None):
    import review_archive as AR
    conf = inv.load_config(d)
    db = open_db(d)
    st = {"read": 0, "match": 0, "differs": 0, "no_portal_figures": 0, "unreadable": 0}
    try:
        if not db.execute("SELECT 1 FROM sqlite_master WHERE name='submissions'").fetchone():
            return st
        be = backend
        for s in db.execute("SELECT * FROM submissions WHERE status='published' AND category IN (%s) ORDER BY id" % ",".join("?" * len(intake.COPY_CATEGORIES)), intake.COPY_CATEGORIES).fetchall():
            for f in json.loads(s["files"]):
                if f["kind"] != "image":
                    continue
                row, token = portal_state(db,s["election"],s["pu_code"])
                if db.execute("SELECT 1 FROM citizen_compare_history WHERE submission_id=? AND file_sha256=? AND portal_token=?", (s["id"],f["sha256"],token)).fetchone():
                    continue
                if limit is not None and st["read"] >= limit:
                    return st
                try:
                    cached = db.execute("SELECT json FROM citizen_reads WHERE submission_id=? AND file_sha256=? AND ok=1", (s["id"],f["sha256"])).fetchone()
                    if cached:
                        j = json.loads(cached['json'])
                    else:
                        if be is None:
                            be = RD.get_backend(conf, d)
                        with open(os.path.join(d, "archive", "objects", f["sha256"] + f["ext"]), "rb") as fh:
                            data = fh.read()
                        if hashlib.sha256(data).hexdigest() != f['sha256']:
                            raise ValueError('photo hash mismatch')
                        img, mime = RD.prepare_image(data, f["ext"])
                        text, _, _ = be.read(img, mime, 0)
                        AR.record(d,"citizen_read","before_parse",text,provider=be.name+":"+be.model,context={"source_sha256":f["sha256"],"submission_id":s["id"]})
                        j = RD.parse_reply(text)
                        db.execute("INSERT OR REPLACE INTO citizen_reads VALUES(?,?,?,?,?,1,?,NULL)", (s["id"], f["sha256"], s["election"], s["pu_code"], inv.now(), json.dumps(j)))
                    if not row:
                        res, diff, ver = "no_portal_figures", "no current comparable portal figures", None
                    else:
                        res, diff = compare(j, row)
                        ver = row["version"]
                except AR.ArchiveError: raise
                except (Exception, SystemExit) as e:
                    db.execute("INSERT OR REPLACE INTO citizen_reads VALUES(?,?,?,?,?,0,NULL,?)", (s["id"], f["sha256"], s["election"], s["pu_code"], inv.now(), str(e)[:200]))
                    res, diff, ver = "unreadable", str(e)[:200], None
                now=inv.now()
                db.execute("INSERT OR REPLACE INTO citizen_compare VALUES(?,?,?,?,?,?,?,?)", (s["election"], s["pu_code"], s["id"], f["sha256"], now, res, diff, ver))
                db.execute("INSERT INTO citizen_compare_history VALUES(?,?,?,?,?,?,?)", (s['id'],f['sha256'],token,now,res,diff,ver))
                st["read"] += 1
                st[res] += 1
                db.commit()
        return st
    finally:
        db.close()


def read(d, result=None):
    db = open_db(d)
    try:
        q = "SELECT * FROM citizen_compare" + (" WHERE result=?" if result else "") + " ORDER BY compared_at"
        return [dict(r) for r in db.execute(q, (result,) if result else ()).fetchall()]
    finally:
        db.close()


def main(argv=None):
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    sub = ap.add_subparsers(dest="cmd", required=True)
    a = sub.add_parser("run"); a.add_argument("dir"); a.add_argument("--limit", type=int)
    b = sub.add_parser("show"); b.add_argument("dir"); b.add_argument("--result")
    x = ap.parse_args(argv)
    if x.cmd == "run":
        print(json.dumps(run(x.dir, x.limit), indent=1))
    else:
        for r in read(x.dir, x.result):
            print("%s | %s | %s | %s" % (r["pu_code"], r["result"], r["differences"], r["submission_id"]))
    return 0


if __name__ == "__main__":
    sys.exit(main())
