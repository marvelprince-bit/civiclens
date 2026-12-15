#!/usr/bin/env python3
"""Flag archive: every flag the statistical and form checks raise is kept for good, whether or not the next run raises it again.

    py flagarchive.py run WORKSPACE [--election NAME]
    py flagarchive.py find WORKSPACE [--pu CODE] [--code A1] [--election NAME] [--csv OUT.csv]
    py flagarchive.py summary WORKSPACE

Why it exists: the checks in ec8a_audit.py are recomputed from the ledger each time. A flag that stopped appearing because a result was corrected would otherwise leave no trace.
Here a flag is written once (first seen), its last sighting is updated, and it is never deleted. The dataset-wide tests (S1, S2, S4) are recorded on every run, including runs where
they found nothing, so the absence is on record too. Each run gets a fingerprint over everything it raised.

A flag is a lead, not a finding: honest clerical slips raise the same flags as manipulation. Per-form rows stay private. Only counts per check go to public/results/flag_archive_counts.csv.
"""
import argparse
import csv
import hashlib
import json
import os
import sys
from collections import Counter

import ec8a_audit as A
import investigator as inv
import results as R

SCHEMA = """
CREATE TABLE IF NOT EXISTS flag_archive(key TEXT PRIMARY KEY, election TEXT, pu_code TEXT, version INTEGER, code TEXT, tier1 INTEGER, detail TEXT, source TEXT,
  first_seen TEXT, last_seen TEXT, sightings INTEGER, still_raised INTEGER);
CREATE TABLE IF NOT EXISTS signal_archive(run_at TEXT, election TEXT, test TEXT, forms INTEGER, result TEXT, significant INTEGER);
CREATE TABLE IF NOT EXISTS flag_runs(run_at TEXT, election TEXT, forms INTEGER, flags INTEGER, new_flags INTEGER, no_longer_raised INTEGER, fingerprint TEXT);
"""


def open_db(d):
    db = R.open_results_db(d)
    db.executescript(SCHEMA)
    return db


def _forms(db, election):
    rows = db.execute("""SELECT p.* FROM pu_results p JOIN (SELECT election e, pu_code c, MAX(version) v FROM pu_results WHERE election=? GROUP BY election, pu_code) m
                         ON p.election=m.e AND p.pu_code=m.c AND p.version=m.v""", (election,)).fetchall()
    forms, skipped = [], 0
    for r in rows:
        try:
            votes = {k: int(v) for k, v in (json.loads(r["parties"] or "{}")).items() if v is not None}
            vals = [r[k] for k in ("registered", "accredited", "valid", "rejected", "votes_cast")]
            if not votes or any(v is None for v in vals):
                skipped += 1
                continue
        except (ValueError, TypeError):
            skipped += 1
            continue
        forms.append({"pu_code": r["pu_code"], "state": "", "lga": "", "ward": "", "registered": r["registered"], "accredited": r["accredited"], "valid": r["valid"],
                      "rejected": r["rejected"], "cast": r["votes_cast"], "votes": votes, "valid_words": None, "stamp": None, "signature": None, "upload_ts": None,
                      "image_sha256": r["form_sha256"], "bvas_accredited": None, "row": r["version"], "_version": r["version"], "_source": r["source"]})
    return forms, skipped


def run(d, election=None):
    db = open_db(d)
    try:
        els = [election] if election else [x[0] for x in db.execute("SELECT DISTINCT election FROM pu_results").fetchall()]
        out = []
        for el in els:
            forms, skipped = _forms(db, el)
            if not forms:
                out.append(_gaps_only(db, el))
                continue
            order = [p for p, _ in Counter({p: sum(f["votes"].get(p, 0) for f in forms) for p in {p for f in forms for p in f["votes"]}}).most_common()]
            flags, tests = A.analyze(forms, order, None)
            now = inv.now()
            keys, new = set(), 0
            for i, items in flags.items():
                f = forms[i]
                for code, detail in items:
                    k = hashlib.sha256(("%s|%s|%s|%s|%s" % (el, f["pu_code"], f["_version"], code, detail)).encode()).hexdigest()
                    keys.add(k)
                    cur = db.execute("UPDATE flag_archive SET last_seen=?, sightings=sightings+1, still_raised=1 WHERE key=?", (now, k))
                    if cur.rowcount == 0:
                        new += 1
                        db.execute("INSERT INTO flag_archive VALUES(?,?,?,?,?,?,?,?,?,?,?,?)", (k, el, f["pu_code"], f["_version"], code, int(code in A.TIER1), str(detail)[:300], f["_source"], now, now, 1, 1))
            gaps = _gaps(db, el) + _citizen(db, el)
            for code, kind, detail in gaps:
                k = hashlib.sha256(("%s|%s|%s|%s" % (el, code, kind, detail)).encode()).hexdigest()
                keys.add(k)
                cur = db.execute("UPDATE flag_archive SET last_seen=?, sightings=sightings+1, still_raised=1 WHERE key=?", (now, k))
                if cur.rowcount == 0:
                    new += 1
                    db.execute("INSERT INTO flag_archive VALUES(?,?,?,?,?,?,?,?,?,?,?,?)", (k, el, code, 0, kind, 0, detail, "coverage", now, now, 1, 1))
            gone = db.execute("SELECT key FROM flag_archive WHERE election=? AND still_raised=1", (el,)).fetchall()
            lost = [g["key"] for g in gone if g["key"] not in keys]
            for k in lost:
                db.execute("UPDATE flag_archive SET still_raised=0 WHERE key=?", (k,))
            sig = A.dataset_signals(tests)
            for t in ("S1", "S2", "S4"):
                db.execute("INSERT INTO signal_archive VALUES(?,?,?,?,?,?)", (now, el, t, len(forms), json.dumps(tests[t], default=str, sort_keys=True), int(t in sig)))
            fp = hashlib.sha256("\n".join(sorted(keys)).encode()).hexdigest()
            db.execute("INSERT INTO flag_runs VALUES(?,?,?,?,?,?,?)", (now, el, len(forms), len(keys), new, len(lost), fp))
            out.append({"election": el, "forms": len(forms), "skipped_incomplete": skipped, "flags_raised": len(keys), "new": new, "no_longer_raised_but_kept": len(lost), "dataset_signals": sig, "fingerprint": fp})
        db.commit()
        _counts(d, db)
        return out
    finally:
        db.close()


def _gaps_only(db, election):
    """An election with a polling unit list but no figures yet: every unit is a G1 gap, and that is recorded too."""
    now = inv.now()
    new = 0
    keys = set()
    for code, kind, detail in _gaps(db, election) + _citizen(db, election):
        k = hashlib.sha256(("%s|%s|%s|%s" % (election, code, kind, detail)).encode()).hexdigest()
        keys.add(k)
        cur = db.execute("UPDATE flag_archive SET last_seen=?, sightings=sightings+1, still_raised=1 WHERE key=?", (now, k))
        if cur.rowcount == 0:
            new += 1
            db.execute("INSERT INTO flag_archive VALUES(?,?,?,?,?,?,?,?,?,?,?,?)", (k, election, code, 0, kind, 0, detail, "coverage", now, now, 1, 1))
    lost = [g["key"] for g in db.execute("SELECT key FROM flag_archive WHERE election=? AND still_raised=1", (election,)).fetchall() if g["key"] not in keys]
    for k in lost:
        db.execute("UPDATE flag_archive SET still_raised=0 WHERE key=?", (k,))
    fp = hashlib.sha256("\n".join(sorted(keys)).encode()).hexdigest()
    db.execute("INSERT INTO flag_runs VALUES(?,?,?,?,?,?,?)", (now, election, 0, len(keys), new, len(lost), fp))
    return {"election": election, "forms": 0, "flags_raised": len(keys), "new": new, "no_longer_raised_but_kept": len(lost), "dataset_signals": [], "fingerprint": fp}


def _citizen(db, election):
    """C1: the public photo of the posted form reads differently from the portal figures. A lead from one machine reading, never a finding."""
    if not db.execute("SELECT 1 FROM sqlite_master WHERE name='citizen_compare'").fetchone():
        return []
    import citizen
    if not db.execute("SELECT 1 FROM sqlite_master WHERE name='citizen_compare_history'").fetchone():
        return []  # Old comparisons lack current-version binding; re-run citizen.py.
    out=[]
    for r in db.execute("SELECT * FROM citizen_compare WHERE election=? AND result='differs'", (election,)).fetchall():
        _,token=citizen.portal_state(db,election,r['pu_code'])
        if db.execute("SELECT 1 FROM citizen_compare_history WHERE submission_id=? AND file_sha256=? AND portal_token=? AND result='differs' AND compared_at=?",(r['submission_id'],r['file_sha256'],token,r['compared_at'])).fetchone():
            out.append((r['pu_code'],'C1','public photo and portal differ: '+r['differences']))
    return out


def _gaps(db, election):
    """Coverage gaps as flags, so a blind spot is on record and cannot pass as 'nothing found'. G1: nothing at all for the unit. G2: only one copy exists, so a forged form could not be caught by comparison.
    These say what has not been looked at. They say nothing about what happened at the unit."""
    units = [r["pu_code"] for r in db.execute("SELECT pu_code FROM pu_units WHERE election=?", (election,)).fetchall()]
    have_form = {r[0] for r in db.execute("SELECT DISTINCT pu_code FROM irev_forms WHERE election=?", (election,)).fetchall()} if db.execute("SELECT 1 FROM sqlite_master WHERE name='irev_forms'").fetchone() else set()
    have_fig = {r[0] for r in db.execute("SELECT DISTINCT pu_code FROM pu_results WHERE election=?", (election,)).fetchall()}
    photo = set()
    if db.execute("SELECT 1 FROM sqlite_master WHERE name='submissions'").fetchone():
        import intake
        photo = {r[0] for r in db.execute("SELECT pu_code FROM submissions WHERE election=? AND status='published' AND category IN (%s) AND files LIKE '%%\"kind\": \"image\"%%'" % ",".join("?" * len(intake.COPY_CATEGORIES)),
                                          (election,) + tuple(intake.COPY_CATEGORIES)).fetchall()}
    out = []
    for c in units:
        f = c in have_form or c in have_fig
        if not f and c not in photo:
            out.append((c, "G1", "no result form or figures exist for this unit; it has not been examined"))
        elif (c in have_form or c in have_fig) != (c in photo) and not (c in have_form and c in photo):
            out.append((c, "G2", "only one copy exists for this unit, so the form cannot be compared with another copy"))
    return out


def _counts(d, db):
    rows = db.execute("SELECT election, code, tier1, COUNT(*) n, SUM(still_raised) raised FROM flag_archive GROUP BY election, code ORDER BY election, code").fetchall()
    p = os.path.join(d, "public", "results")
    os.makedirs(p, exist_ok=True)
    with open(os.path.join(p, "flag_archive_counts.csv"), "w", newline="", encoding="utf-8") as fh:
        w = csv.writer(fh)
        w.writerow(["election", "check", "counted_toward_tier1", "kept_in_archive", "raised_in_latest_run"])
        for r in rows:
            w.writerow([r["election"], r["code"], r["tier1"], r["n"], r["raised"] or 0])


def find(d, pu=None, code=None, election=None):
    db = open_db(d)
    try:
        q, a = "SELECT * FROM flag_archive WHERE 1=1", []
        for col, v in (("pu_code", pu), ("code", code), ("election", election)):
            if v:
                q += " AND %s=?" % col
                a.append(v)
        return [dict(r) for r in db.execute(q + " ORDER BY first_seen, pu_code, code", a).fetchall()]
    finally:
        db.close()


def summary(d):
    db = open_db(d)
    try:
        return {"flags_kept": db.execute("SELECT COUNT(*) FROM flag_archive").fetchone()[0],
                "no_longer_raised": db.execute("SELECT COUNT(*) FROM flag_archive WHERE still_raised=0").fetchone()[0],
                "runs": db.execute("SELECT COUNT(*) FROM flag_runs").fetchone()[0],
                "signal_records": db.execute("SELECT COUNT(*) FROM signal_archive").fetchone()[0]}
    finally:
        db.close()


def main(argv=None):
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    sub = ap.add_subparsers(dest="cmd", required=True)
    a = sub.add_parser("run"); a.add_argument("dir"); a.add_argument("--election")
    b = sub.add_parser("find"); b.add_argument("dir"); b.add_argument("--pu"); b.add_argument("--code"); b.add_argument("--election"); b.add_argument("--csv")
    c = sub.add_parser("summary"); c.add_argument("dir")
    x = ap.parse_args(argv)
    if x.cmd == "run":
        print(json.dumps(run(x.dir, x.election), indent=1))
    elif x.cmd == "summary":
        print(json.dumps(summary(x.dir), indent=1))
    else:
        rows = find(x.dir, x.pu, x.code, x.election)
        if x.csv:
            with open(x.csv, "w", newline="", encoding="utf-8") as fh:
                w = csv.DictWriter(fh, fieldnames=list(rows[0]) if rows else ["none"])
                w.writeheader()
                w.writerows(rows)
            print("%d rows written to %s" % (len(rows), x.csv))
        else:
            print(json.dumps(rows, indent=1))
    return 0


if __name__ == "__main__":
    sys.exit(main())
