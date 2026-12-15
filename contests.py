#!/usr/bin/env python3
"""The 2027 contests: every office on the ballot, by state, and which capture election each belongs to.

    py contests.py show DIR                         totals and per-state counts
    py contests.py load DIR FILE.csv                names of senatorial districts, federal and state constituencies from INEC's list
    py contests.py write DIR                        public/agents/contests_2027.json

Built in (and checked by the tests): 1 presidential contest; governorship in the 28 states not on an off-cycle calendar (Anambra, Bayelsa, Edo, Ekiti, Imo, Kogi, Ondo and
Osun elect governors at other times, and the FCT has none); 109 senatorial districts (3 per state, 1 for the FCT); 360 federal constituencies (per-state numbers below,
which add up to 360). That is 498 contests for President, Governor, Senate and House.
State House of Assembly constituencies are NOT built in: INEC restored 27 state constituencies in Benue, Delta, Jigawa and Kogi and created two in Delta in 2026, so their
number is taken only from INEC's own list, loaded with `load` (CSV columns: office, state, code, name; office is senate, house or state_assembly).
"""
import argparse
import csv
import json
import os
import sys

import investigator as inv

HOUSE = {"Abia": 8, "Adamawa": 8, "Akwa Ibom": 10, "Anambra": 11, "Bauchi": 12, "Bayelsa": 5, "Benue": 11, "Borno": 10, "Cross River": 8, "Delta": 10, "Ebonyi": 6,
         "Edo": 9, "Ekiti": 6, "Enugu": 8, "FCT": 2, "Gombe": 6, "Imo": 10, "Jigawa": 11, "Kaduna": 16, "Kano": 24, "Katsina": 15, "Kebbi": 8, "Kogi": 9, "Kwara": 6,
         "Lagos": 24, "Nasarawa": 5, "Niger": 10, "Ogun": 9, "Ondo": 9, "Osun": 9, "Oyo": 14, "Plateau": 8, "Rivers": 13, "Sokoto": 11, "Taraba": 6, "Yobe": 6, "Zamfara": 7}
OFF_CYCLE = {"Anambra", "Bayelsa", "Edo", "Ekiti", "Imo", "Kogi", "Ondo", "Osun"}
ELECTION = {"presidential": "pres2027", "senate": "sen2027", "house": "rep2027", "governorship": "gov2027", "state_assembly": "sha2027"}
DATES = {"presidential": "2027-01-16", "senate": "2027-01-16", "house": "2027-01-16", "governorship": "2027-02-06", "state_assembly": "2027-02-06"}
CSCHEMA = "CREATE TABLE IF NOT EXISTS contest_names(office TEXT, state TEXT, code TEXT, name TEXT, loaded_at TEXT, source TEXT, PRIMARY KEY(office, state, code));"


def senate(state):
    return 1 if state == "FCT" else 3


def governorship(state):
    return state != "FCT" and state not in OFF_CYCLE


def counts():
    states = sorted(HOUSE)
    out = {"presidential": 1, "governorship": sum(1 for s in states if governorship(s)), "senate": sum(senate(s) for s in states), "house": sum(HOUSE.values())}
    out["total_without_state_assembly"] = sum(out.values())
    return out


def directory(d):
    names = {}
    try:
        db = inv.open_db(d); db.executescript(CSCHEMA)
        for r in db.execute("SELECT office, state, code, name FROM contest_names ORDER BY office, state, code"):
            names.setdefault((r[0], r[1]), []).append({"code": r[2], "name": r[3]})
        db.close()
    except Exception:
        pass
    states = []
    for s in sorted(HOUSE):
        sa = names.get(("state_assembly", s), [])
        states.append({"state": s, "governorship": governorship(s), "senate_districts": senate(s), "federal_constituencies": HOUSE[s],
                       "state_constituencies": len(sa) if sa else None,
                       "names": {o: names.get((o, s), []) for o in ("senate", "house", "state_assembly") if names.get((o, s))}})
    c = counts()
    sa_total = sum(x["state_constituencies"] or 0 for x in states)
    return {"generated_at": inv.now(), "elections": {o: {"capture_election": ELECTION[o], "date": DATES[o]} for o in ELECTION}, "counts": c,
            "state_assembly_constituencies_loaded": sa_total or None, "states": states,
            "note": "State Assembly constituencies are counted only from INEC's own list once loaded. Off-cycle governorship states: " + ", ".join(sorted(OFF_CYCLE)) + "."}


def load(d, path, source=""):
    db = inv.open_db(d); db.executescript(CSCHEMA)
    n = bad = 0
    try:
        for row in csv.DictReader(open(path, encoding="utf-8-sig")):
            office, state = (row.get("office") or "").strip().lower(), (row.get("state") or "").strip()
            state = {"Federal Capital Territory": "FCT", "Abuja": "FCT"}.get(state, state)
            if office not in ("senate", "house", "state_assembly") or state not in HOUSE or not (row.get("code") or "").strip():
                bad += 1; continue
            db.execute("INSERT OR REPLACE INTO contest_names VALUES(?,?,?,?,?,?)", (office, state, row["code"].strip(), (row.get("name") or "").strip(), inv.now(), source or path))
            n += 1
        db.commit()
        per = {}
        for o, s, k in db.execute("SELECT office, state, COUNT(*) FROM contest_names GROUP BY office, state"):
            per[(o, s)] = k
    finally:
        db.close()
    warn = ["%s %s: %d loaded, %d expected" % (o, s, k, senate(s) if o == "senate" else HOUSE[s]) for (o, s), k in sorted(per.items())
            if o in ("senate", "house") and k != (senate(s) if o == "senate" else HOUSE[s])]
    return {"loaded": n, "refused": bad, "count_differences": warn}


def write(d):
    p = os.path.join(d, "public", "agents")
    os.makedirs(p, exist_ok=True)
    json.dump(directory(d), open(os.path.join(p, "contests_2027.json"), "w", encoding="utf-8"), indent=1)
    return os.path.join(p, "contests_2027.json")


def main(argv=None):
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    s = ap.add_subparsers(dest="cmd", required=True)
    s.add_parser("show").add_argument("dir")
    l = s.add_parser("load"); l.add_argument("dir"); l.add_argument("file"); l.add_argument("--source", default="")
    s.add_parser("write").add_argument("dir")
    a = ap.parse_args(argv)
    if a.cmd == "show":
        print(json.dumps(directory(a.dir)["counts"], indent=1))
    elif a.cmd == "load":
        print(json.dumps(load(a.dir, a.file, a.source), indent=1))
    else:
        print(write(a.dir))
    return 0


if __name__ == "__main__":
    sys.exit(main())
