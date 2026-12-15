#!/usr/bin/env python3
"""Polling unit directory snapshots: keep every list as published, show what changed between lists.

    py unitdir.py load WORKSPACE FILE.csv --label "INEC CVR locator, saved 2026-11-09 (Mundx copy)" [--taken 2026-11-09] [--url URL]
    py unitdir.py list WORKSPACE
    py unitdir.py diff WORKSPACE OLD_SHA_PREFIX NEW_SHA_PREFIX
    py unitdir.py ref WORKSPACE REFERENCE.csv --label "INEC 2021 distribution table" [--url URL]    (columns: state,count)
    py unitdir.py show WORKSPACE

A snapshot is a CSV with unit, ward, LGA, state (case and spacing are ignored) and, if present, a unit code column.
Each file is stored unchanged and fingerprinted (SHA-256); loading the same file twice does nothing.
Without a code column on both lists, units cannot be matched one by one (unit wording differs between lists), so the comparison is of unit counts per LGA, plus ward and LGA names that appear or disappear. With codes on both, units are matched by code. The page says so.
A difference between lists is not proof of when a unit was created, moved or renamed, and a copy made by someone else is a copy: check its fingerprint against the publisher's.
Reference counts (for example INEC's published state table) are compared with each snapshot's state totals; the difference is shown, not explained.
"""
import argparse
import csv
import hashlib
import io
import json
import os
import re
import sys
from collections import Counter

import investigator as inv
import results as R

SCHEMA = """CREATE TABLE IF NOT EXISTS dir_snapshots(sha256 TEXT PRIMARY KEY, label TEXT, taken TEXT, url TEXT, rows INTEGER, has_codes INTEGER, imported_at TEXT);
CREATE TABLE IF NOT EXISTS dir_rows(snap TEXT, state TEXT, lga TEXT, ward TEXT, unit TEXT, code TEXT);
CREATE INDEX IF NOT EXISTS dir_rows_snap ON dir_rows(snap);
CREATE TABLE IF NOT EXISTS dir_diffs(old TEXT, new TEXT, state TEXT, old_count INTEGER, new_count INTEGER, added INTEGER, removed INTEGER, lgas_added TEXT, lgas_removed TEXT, wards_added INTEGER, wards_removed INTEGER, at TEXT, PRIMARY KEY(old,new,state));
CREATE TABLE IF NOT EXISTS dir_changes(old TEXT, new TEXT, kind TEXT, state TEXT, lga TEXT, ward TEXT, unit TEXT, code TEXT);
CREATE TABLE IF NOT EXISTS dir_reference(label TEXT, url TEXT, state TEXT, count INTEGER, imported_at TEXT, PRIMARY KEY(label,state));"""
COLS = {"unit": ("polling unit", "polling_unit", "pu", "unit", "name", "pu name", "polling unit name", "location"), "ward": ("ward", "registration area", "ra"), "lga": ("lga", "lg", "local government", "local government area"),
        "state": ("state",), "code": ("code", "pu code", "polling unit code", "pu_code", "inec code")}


def open_db(d):
    db = R.open_results_db(d)
    db.executescript(SCHEMA)
    return db


def _n(s):
    return re.sub(r"\s+", " ", str(s or "").strip()).upper()


def parse(data):
    rd = csv.DictReader(io.StringIO(data.decode("utf-8-sig", "replace")))
    head = {re.sub(r"\s+", " ", (h or "").strip().lower()): h for h in (rd.fieldnames or [])}
    pick = {}
    for k, names in COLS.items():
        pick[k] = next((head[n] for n in names if n in head), None)
    missing = [k for k in ("unit", "ward", "lga", "state") if not pick[k]]
    if missing:
        raise SystemExit("columns not found: %s (have: %s)" % (", ".join(missing), ", ".join(head)))
    out = []
    for r in rd:
        out.append((_n(r[pick["state"]]), _n(r[pick["lga"]]), _n(r[pick["ward"]]), _n(r[pick["unit"]]), _n(r[pick["code"]]) if pick["code"] else ""))
    return out, bool(pick["code"])


def load(d, path, label, taken="", url=""):
    data = open(path, "rb").read()
    sha = hashlib.sha256(data).hexdigest()
    db = open_db(d)
    try:
        if db.execute("SELECT 1 FROM dir_snapshots WHERE sha256=?", (sha,)).fetchone():
            return {"sha256": sha, "new": False}
        rows, codes = parse(data)
        try:
            inv.store_object(d, data, ".csv")
        except Exception:
            pass
        db.executemany("INSERT INTO dir_rows VALUES(?,?,?,?,?,?)", [(sha,) + r for r in rows])
        db.execute("INSERT INTO dir_snapshots VALUES(?,?,?,?,?,?,?)", (sha, label[:200], taken[:20], url[:300], len(rows), 1 if codes else 0, inv.now()))
        try:
            inv.event(db, "directory_loaded", "Polling unit list kept: %s, %d rows, SHA-256 %s" % (label, len(rows), sha[:16]))
        except Exception:
            pass
        db.commit()
        return {"sha256": sha, "new": True, "rows": len(rows), "has_codes": codes}
    finally:
        db.close()


def _find(db, prefix):
    r = db.execute("SELECT sha256 FROM dir_snapshots WHERE sha256 LIKE ?", (prefix + "%",)).fetchall()
    if len(r) != 1:
        raise SystemExit("snapshot prefix %r matches %d snapshots" % (prefix, len(r)))
    return r[0][0]


def _k(s):
    return re.sub(r"[^A-Z0-9]", "", s)


ORIG = {}


def _rows(db, sha, codes):
    """Counts of units keyed by letters and digits only, so spacing and hyphens (ANIOCHA - SOUTH versus ANIOCHASOUTH) are not counted as changes. Originals are kept for display."""
    c = Counter()
    for r in db.execute("SELECT state,lga,ward,unit,code FROM dir_rows WHERE snap=?", (sha,)):
        if codes:
            o = (r[0], r[1], r[2], r[3], r[4])
            k = (_k(o[0]), _k(o[1]), _k(o[2]), _k(o[3]), o[4])
        else:   # no codes: unit text is worded differently from list to list, so compare counts per LGA, never unit names
            o = (r[0], r[1], "", "", "")
            k = (_k(o[0]), _k(o[1]), "", "", "")
        ORIG.setdefault(k, o)
        c[k] += 1
    return c


def _wards(db, sha):
    return {(_k(r[0]), _k(r[1]), _k(r[2])) for r in db.execute("SELECT DISTINCT state,lga,ward FROM dir_rows WHERE snap=?", (sha,))}


def _changed(a, b):
    """With unit codes: same code, different state, LGA, ward or name. Returns {code: (old_key, new_key)}."""
    ma, mb = {k[4]: k for k in a}, {k[4]: k for k in b}
    return {c: (ma[c], mb[c]) for c in ma if c in mb and ma[c] != mb[c]}


def diff(d, old_prefix, new_prefix):
    db = open_db(d)
    try:
        old, new = _find(db, old_prefix), _find(db, new_prefix)
        both_codes = all(db.execute("SELECT has_codes FROM dir_snapshots WHERE sha256=?", (x,)).fetchone()[0] for x in (old, new))
        a, b = _rows(db, old, both_codes), _rows(db, new, both_codes)
        added, removed = b - a, a - b   # without codes these are per-LGA count differences, not units
        changed = {}
        if both_codes:
            changed = _changed(a, b)
            moved = set(changed)
            added = Counter({k: n for k, n in added.items() if k[4] not in moved})
            removed = Counter({k: n for k, n in removed.items() if k[4] not in moved})
        db.execute("DELETE FROM dir_diffs WHERE old=? AND new=?", (old, new))
        db.execute("DELETE FROM dir_changes WHERE old=? AND new=?", (old, new))
        for kind, cnt in (("added", added), ("removed", removed)):
            db.executemany("INSERT INTO dir_changes VALUES(?,?,?,?,?,?,?,?)", [(old, new, kind) + ORIG.get(k, k) for k, n in cnt.items() for _ in range(n)])
        db.executemany("INSERT INTO dir_changes VALUES(?,?,?,?,?,?,?,?)", [(old, new, "changed", ORIG.get(n, n)[0], ORIG.get(n, n)[1], ORIG.get(n, n)[2], "%s -> %s" % (ORIG.get(o, o)[3], ORIG.get(n, n)[3]) + ("" if (o[1], o[2]) == (n[1], n[2]) else " | was %s / %s" % (ORIG.get(o, o)[1], ORIG.get(o, o)[2])), c) for c, (o, n) in changed.items()])
        so, sn = Counter(), Counter()
        lo, ln = {}, {}
        wo, wn = _wards(db, old), _wards(db, new)
        for k, n in a.items():
            so[k[0]] += n; lo.setdefault(k[0], set()).add(k[1])
        for k, n in b.items():
            sn[k[0]] += n; ln.setdefault(k[0], set()).add(k[1])
        name = {}
        for k in list(a) + list(b):
            name.setdefault(k[0], ORIG.get(k, k)[0])
        ad, rm = Counter(), Counter()
        for k, n in added.items():
            ad[k[0]] += n
        for k, n in removed.items():
            rm[k[0]] += n
        out = []
        for s in sorted(set(so) | set(sn)):
            la = sorted(ln.get(s, set()) - lo.get(s, set()))
            lr = sorted(lo.get(s, set()) - ln.get(s, set()))
            s0 = s
            wa = len({w for w in wn if w[0] == s} - {w for w in wo if w[0] == s})
            wr = len({w for w in wo if w[0] == s} - {w for w in wn if w[0] == s})
            db.execute("INSERT INTO dir_diffs VALUES(?,?,?,?,?,?,?,?,?,?,?,?)", (old, new, name.get(s, s), so[s], sn[s], ad[s], rm[s], "; ".join(la), "; ".join(lr), wa, wr, inv.now()))
            out.append({"state": name.get(s, s), "old": so[s], "new": sn[s], "added": ad[s], "removed": rm[s]})
        db.commit()
        _csv(d, db)
        return {"keyed_by": "code" if both_codes else "names", "added": sum(added.values()), "removed": sum(removed.values()), "changed": len(changed), "states": out}
    finally:
        db.close()


def load_reference(d, path, label, url=""):
    db = open_db(d)
    try:
        n = 0
        for r in csv.DictReader(open(path, encoding="utf-8-sig")):
            h = {k.strip().lower(): v for k, v in r.items()}
            db.execute("INSERT OR REPLACE INTO dir_reference VALUES(?,?,?,?,?)", (label[:200], url[:300], _n(h["state"]), int(str(h["count"]).replace(",", "")), inv.now()))
            n += 1
        db.commit()
        return {"states": n}
    finally:
        db.close()


def _csv(d, db):
    p = os.path.join(d, "public", "results")
    os.makedirs(p, exist_ok=True)
    with open(os.path.join(p, "unit_directory_counts.csv"), "w", newline="", encoding="utf-8") as fh:
        w = csv.writer(fh)
        w.writerow(["older_list_sha256", "newer_list_sha256", "state", "older_count", "newer_count", "added_count_or_units", "removed_count_or_units", "wards_added", "wards_removed"])
        for r in db.execute("SELECT * FROM dir_diffs ORDER BY old,new,state"):
            w.writerow([r["old"], r["new"], r["state"], r["old_count"], r["new_count"], r["added"], r["removed"], r["wards_added"], r["wards_removed"]])


def read(d):
    if not os.path.exists(os.path.join(d, "ledger.sqlite")):
        return {"snaps": [], "diffs": [], "ref": []}
    db = open_db(d)
    try:
        snaps = [dict(r) for r in db.execute("SELECT * FROM dir_snapshots ORDER BY taken, imported_at")]
        for s in snaps:
            s["states"] = {r[0]: r[1] for r in db.execute("SELECT state, COUNT(*) FROM dir_rows WHERE snap=? GROUP BY state", (s["sha256"],))}
        return {"snaps": snaps, "diffs": [dict(r) for r in db.execute("SELECT * FROM dir_diffs ORDER BY old,new,state")], "ref": [dict(r) for r in db.execute("SELECT * FROM dir_reference ORDER BY label,state")]}
    finally:
        db.close()


def page(d, base, title, wrap, E):
    x = read(d)
    notes = ("<h1>Polling unit lists</h1><div class=box>Every polling unit list we have is kept exactly as received, with its SHA-256 fingerprint, and compared with the others. "
             "<b>A difference between two lists does not show when a unit was created, moved or renamed, or who decided it.</b> Without unit codes on both lists, units are not matched one by one: counts per LGA are compared, and a renamed LGA appears as one removed and one added. "
             "A list copied by a third party is a copy: compare its fingerprint with the publisher's. If a list is not here, it has not been examined.</div>")
    sn = "".join("<tr><td>%s</td><td>%s</td><td>%s</td><td class=mono>%s</td><td>%s</td></tr>" % (E(s["label"]), E(s["taken"]), "{:,}".format(s["rows"]), E(s["sha256"]), "yes" if s["has_codes"] else "no") for s in x["snaps"])
    t1 = ("<h2>Lists kept</h2><div class=sc><table><tr><th>List</th><th>Taken</th><th>Units</th><th>SHA-256</th><th>Has unit codes</th></tr>" + sn + "</table></div>") if sn else "<p>No list loaded yet.</p>"
    dd = "".join("<tr><td class=mono>%s</td><td class=mono>%s</td><td>%s</td><td>%s</td><td>%s</td><td>+%s</td><td>-%s</td><td>%s</td></tr>" % (E(r["old"][:12]), E(r["new"][:12]), E(r["state"]), r["old_count"], r["new_count"], r["added"], r["removed"], E((r["lgas_added"] + (" / was: " + r["lgas_removed"] if r["lgas_removed"] else "")))[:200])
                 for r in x["diffs"] if r["added"] or r["removed"] or r["old_count"] != r["new_count"])
    t2 = ("<h2>What differs between lists</h2><div class=sc><table><tr><th>Older</th><th>Newer</th><th>State</th><th>Before</th><th>After</th><th>Added</th><th>Removed</th><th>LGA names new / old</th></tr>" + dd + "</table></div>") if dd else ""
    by = {}
    for r in x["ref"]:
        by.setdefault(r["label"], {})[r["state"]] = r["count"]
    t3 = ""
    for lab, m in by.items():
        for s in x["snaps"]:
            rows = "".join("<tr><td>%s</td><td>%s</td><td>%s</td><td>%+d</td></tr>" % (E(st), "{:,}".format(c), "{:,}".format(s["states"].get(st, 0)), s["states"].get(st, 0) - c) for st, c in sorted(m.items()) if s["states"].get(st, 0) != c)
            t3 += "<h2>%s against %s</h2>%s" % (E(lab), E(s["label"]), ("<div class=sc><table><tr><th>State</th><th>Reference</th><th>List</th><th>Difference</th></tr>" + rows + "</table></div>") if rows else "<p>No state totals differ for the states in the reference.</p>")
    return {"unitdir.html": wrap("Polling unit lists", "Lists kept and compared.", notes + t1 + t2 + t3, "", base, "unitdir.html", title)}


def main(argv=None):
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    sub = ap.add_subparsers(dest="cmd", required=True)
    a = sub.add_parser("load"); a.add_argument("dir"); a.add_argument("file"); a.add_argument("--label", required=True); a.add_argument("--taken", default=""); a.add_argument("--url", default="")
    sub.add_parser("list").add_argument("dir")
    sub.add_parser("show").add_argument("dir")
    b = sub.add_parser("diff"); b.add_argument("dir"); b.add_argument("old"); b.add_argument("new")
    c = sub.add_parser("ref"); c.add_argument("dir"); c.add_argument("file"); c.add_argument("--label", required=True); c.add_argument("--url", default="")
    x = ap.parse_args(argv)
    if x.cmd == "load":
        print(json.dumps(load(x.dir, x.file, x.label, x.taken, x.url), indent=1))
    elif x.cmd == "diff":
        r = diff(x.dir, x.old, x.new)
        print("keyed by %s: added %d, removed %d" % (r["keyed_by"], r["added"], r["removed"]))
        for s in r["states"]:
            if s["added"] or s["removed"]:
                print("  %s: %d -> %d (+%d -%d)" % (s["state"], s["old"], s["new"], s["added"], s["removed"]))
    elif x.cmd == "ref":
        print(json.dumps(load_reference(x.dir, x.file, x.label, x.url)))
    else:
        for s in read(x.dir)["snaps"]:
            print("%s  %s  %s units  %s" % (s["sha256"][:12], s["taken"], s["rows"], s["label"]))
    return 0


if __name__ == "__main__":
    sys.exit(main())
