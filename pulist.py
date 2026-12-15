#!/usr/bin/env python3
"""CivicLens polling unit list 0.1: every version of INEC's list of polling units kept, with each change between versions logged.

    python pulist.py load DIR FILE.csv --label "INEC list, Nov 2026" [--as-of 2026-11-30] [--source-url URL] [--document FILE] [--election NAME]
    python pulist.py show DIR [--limit N]
    python pulist.py changes DIR

CSV columns: state, lga, ward, pu_code, name, registered   (registered is optional: the number of registered voters INEC lists for the unit)
Each load is a snapshot, identified by the fingerprint of its content, and snapshots are never edited or removed. Compared with the previous snapshot, a unit can be: added, removed,
renamed, moved (to another ward, LGA or state) or have its registered number changed. Every change is logged with before and after. A change is a change in INEC's list. It is not
a claim about why it changed: new units are created, wards are redrawn and names are corrected for ordinary reasons. If a unit that has a form is not in the latest list, the
discrepancy log shows it. The list holds no voter-level data.
"""
import argparse
import csv
import hashlib
import io
import json
import os
import re
import sys

import investigator as inv
import results as R
import versioned as V

CODE = re.compile(r"^\d{1,2}/\d{1,2}/\d{1,2}/\d{1,4}$")
SCHEMA = """
CREATE TABLE IF NOT EXISTS pu_snapshots(snap_id TEXT PRIMARY KEY, election TEXT, label TEXT, loaded_at TEXT, as_of TEXT, source_url TEXT, doc_sha256 TEXT, rows INTEGER);
CREATE TABLE IF NOT EXISTS pu_list(snap_id TEXT, pu_code TEXT, state TEXT, lga TEXT, ward TEXT, name TEXT, registered INTEGER, PRIMARY KEY(snap_id, pu_code));
CREATE TABLE IF NOT EXISTS pu_changes(snap_id TEXT, prev_snap_id TEXT, pu_code TEXT, change TEXT, before TEXT, after TEXT);
"""
CHANGES = {"added": "Added to the list", "removed": "Removed from the list", "renamed": "Name changed", "moved": "Moved to another ward, LGA or state", "registered_changed": "Registered number changed"}


def open_db(d):
    db = R.open_results_db(d)
    db.executescript(SCHEMA)
    return db


def norm(s):
    return re.sub(r"\s+", " ", (s or "").strip().lower())


def parse(path):
    rows, rejects, seen = [], [], set()
    with open(path, "r", encoding="utf-8-sig", newline="") as fh:
        for i, raw in enumerate(csv.DictReader(fh), 2):
            g = lambda k: (raw.get(k) or "").strip()
            code = g("pu_code")
            if not CODE.match(code):
                rejects.append("line %d: pu_code is not like 13/02/03/005" % i)
                continue
            if code in seen:
                rejects.append("line %d: %s appears twice in this file" % (i, code))
                continue
            reg = g("registered").replace(",", "")
            if reg and not reg.isdigit():
                rejects.append("line %d: registered is not a whole number" % i)
                continue
            seen.add(code)
            rows.append({"pu_code": code, "state": R.clean(g("state"), 60), "lga": R.clean(g("lga"), 60), "ward": R.clean(g("ward"), 60), "name": V.txt(g("name"), 120), "registered": int(reg) if reg else None})
    return rows, rejects


def load(d, path, label, as_of="", source_url="", document=None, election="", publish=True):
    rows, rejects = parse(path)
    if not rows:
        raise SystemExit("No usable rows. %s" % "; ".join(rejects[:3]))
    canon = json.dumps(sorted([[r["pu_code"], r["state"], r["lga"], r["ward"], r["name"], r["registered"]] for r in rows]), ensure_ascii=False).encode()
    snap = hashlib.sha256(canon).hexdigest()
    db = open_db(d)
    st = {"snapshot": snap[:16], "rows": len(rows), "rejected": rejects, "changes": {}, "new_snapshot": False}
    try:
        if db.execute("SELECT 1 FROM pu_snapshots WHERE snap_id=?", (snap,)).fetchone():
            return st
        sha = None
        if document:
            with open(document, "rb") as fh:
                sha, _ = inv.store_object(d, fh.read(), os.path.splitext(document)[1].lower() or ".bin")
        prev = db.execute("SELECT snap_id FROM pu_snapshots WHERE election=? ORDER BY loaded_at DESC, rowid DESC LIMIT 1", (election,)).fetchone()
        db.execute("INSERT INTO pu_snapshots VALUES(?,?,?,?,?,?,?,?)", (snap, election, V.txt(label, 100), inv.now(), V.txt(as_of, 40), V.link(source_url), sha, len(rows)))
        db.executemany("INSERT INTO pu_list VALUES(?,?,?,?,?,?,?)", [(snap, r["pu_code"], r["state"], r["lga"], r["ward"], r["name"], r["registered"]) for r in rows])
        st["new_snapshot"] = True
        if prev:
            old = {r["pu_code"]: r for r in db.execute("SELECT * FROM pu_list WHERE snap_id=?", (prev["snap_id"],)).fetchall()}
            new = {r["pu_code"]: r for r in rows}
            ch = []
            for c in sorted(set(old) | set(new)):
                o, n = old.get(c), new.get(c)
                if o is None:
                    ch.append((c, "added", "", "%s, %s, %s: %s" % (n["ward"], n["lga"], n["state"], n["name"])))
                elif n is None:
                    ch.append((c, "removed", "%s, %s, %s: %s" % (o["ward"], o["lga"], o["state"], o["name"]), ""))
                else:
                    if norm(o["name"]) != norm(n["name"]):
                        ch.append((c, "renamed", o["name"], n["name"]))
                    if (norm(o["state"]), norm(o["lga"]), norm(o["ward"])) != (norm(n["state"]), norm(n["lga"]), norm(n["ward"])):
                        ch.append((c, "moved", "%s, %s, %s" % (o["ward"], o["lga"], o["state"]), "%s, %s, %s" % (n["ward"], n["lga"], n["state"])))
                    if o["registered"] is not None and n["registered"] is not None and o["registered"] != n["registered"]:
                        ch.append((c, "registered_changed", str(o["registered"]), str(n["registered"])))
            db.executemany("INSERT INTO pu_changes VALUES(?,?,?,?,?,?)", [(snap, prev["snap_id"]) + x for x in ch])
            for x in ch:
                st["changes"][x[1]] = st["changes"].get(x[1], 0) + 1
            inv.event(db, "pulist_changed", "Polling unit list '%s' compared with the one before it: %s. These are changes in INEC's list, not findings about why." % (
                V.txt(label, 100), ", ".join("%d %s" % (v, k.replace("_", " ")) for k, v in sorted(st["changes"].items())) or "no changes"), author="system")
        else:
            inv.event(db, "pulist_loaded", "First polling unit list loaded: '%s', %d units." % (V.txt(label, 100), len(rows)), author="system")
        write_csv(db, d)
        db.commit()
        if publish:
            inv.publish(db, d, "election", inv.load_config(d).get("publisher", "operator"))
    finally:
        db.close()
    return st


def write_csv(db, d):
    snaps = {r["snap_id"]: r for r in db.execute("SELECT * FROM pu_snapshots").fetchall()}
    buf = io.StringIO()
    w = csv.writer(buf, lineterminator="\n")
    w.writerow(["snapshot", "compared_with", "as_of", "pu_code", "change", "before", "after"])
    n = 0
    for r in db.execute("SELECT * FROM pu_changes ORDER BY rowid").fetchall():
        w.writerow([snaps[r["snap_id"]]["label"], snaps[r["prev_snap_id"]]["label"], snaps[r["snap_id"]]["as_of"], r["pu_code"], r["change"], R.csv_cell(r["before"]), R.csv_cell(r["after"])])
        n += 1
    data = buf.getvalue().encode("utf-8")
    os.makedirs(os.path.join(d, "public", "results"), exist_ok=True)
    with open(os.path.join(d, "public", "results", "pu_list_changes.csv"), "wb") as fh:
        fh.write(data)
    db.execute("INSERT OR REPLACE INTO datasets(name,path,sha256,rows,updated,note) VALUES(?,?,?,?,?,?)", ("pu_list_changes", "results/pu_list_changes.csv", hashlib.sha256(data).hexdigest(), n, inv.now(),
               "Every change between versions of INEC's polling unit list. A change in the list, not a finding about why it changed."))


def read(d, limit=None):
    if not os.path.exists(os.path.join(d, "ledger.sqlite")):
        return {"snapshots": [], "changes": []}
    db = open_db(d)
    try:
        snaps = [dict(r) for r in db.execute("SELECT * FROM pu_snapshots ORDER BY loaded_at, rowid").fetchall()]
        ch = [dict(r) for r in db.execute("SELECT c.*, s.label, s.as_of FROM pu_changes c JOIN pu_snapshots s ON s.snap_id=c.snap_id ORDER BY c.rowid" + (" LIMIT %d" % limit if limit else "")).fetchall()]
        return {"snapshots": snaps, "changes": ch}
    finally:
        db.close()


def latest_codes(db, election):
    """The unit codes in the newest snapshot that applies to this election, and its label; (None, None) if no list is loaded."""
    s = db.execute("SELECT snap_id, label, as_of FROM pu_snapshots WHERE election IN (?, '') ORDER BY loaded_at DESC, rowid DESC LIMIT 1", (election,)).fetchone()
    if not s:
        return None, None
    return {r[0] for r in db.execute("SELECT pu_code FROM pu_list WHERE snap_id=?", (s["snap_id"],)).fetchall()}, s["label"]


def main(argv=None):
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    sub = ap.add_subparsers(dest="cmd", required=True)
    l = sub.add_parser("load"); l.add_argument("dir"); l.add_argument("file"); l.add_argument("--label", required=True); l.add_argument("--as-of", default=""); l.add_argument("--source-url", default="")
    l.add_argument("--document"); l.add_argument("--election", default="")
    s = sub.add_parser("show"); s.add_argument("dir"); s.add_argument("--limit", type=int, default=50)
    c = sub.add_parser("changes"); c.add_argument("dir")
    a = ap.parse_args(argv)
    if a.cmd == "load":
        print(json.dumps(load(a.dir, a.file, a.label, a.as_of, a.source_url, a.document, a.election), indent=1))
    elif a.cmd == "show":
        for s_ in read(a.dir)["snapshots"]:
            print("%s | %s | as of %s | %d units" % (s_["snap_id"][:12], s_["label"], s_["as_of"] or "n/a", s_["rows"]))
    else:
        for x in read(a.dir)["changes"]:
            print("%s | %s | %s | %s -> %s" % (x["label"], x["pu_code"], x["change"], x["before"], x["after"]))
    return 0


if __name__ == "__main__":
    sys.exit(main())
