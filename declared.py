#!/usr/bin/env python3
"""CivicLens INEC declarations 0.1: what INEC announced at each level, with the date, kept as a record and set beside the forms loaded here.

    python declared.py load DIR FILE.csv [--election NAME]
    python declared.py show DIR [--election NAME]

CSV columns: election, level, state, lga, ward, office, declared_at, statement, party, votes, source_url, note, document
  level: pu, ward, lga, state, national.  office: for example Presidential, Governorship, Senate, House of Representatives, State Assembly.
  declared_at: the date (YYYY-MM-DD), optionally followed by a time, as INEC gave it.   statement: INEC's own words, short.   party and votes: optional, exactly as INEC stated.
This is a record of what INEC announced, with the document it came from. CivicLens does not make or confirm any declaration and adds no verdict. The declaration date also starts the
legal clocks shown on the Key dates page. Totals that INEC published as figures are loaded with results.py import-totals and are compared on the Collation chain page.
"""
import argparse
import json
import re
import sys
from datetime import datetime

import investigator as inv
import results as R
import versioned as V

LEVELS = ("pu", "ward", "lga", "state", "national")
KEYS = ("election", "level", "state", "lga", "ward", "office")
VALS = ("declared_at", "statement", "party", "votes", "source_url", "note")


def parse_when(s):
    s = (s or "").strip()
    m = re.match(r"^(\d{4}-\d{2}-\d{2})(?:[ T](\d{2}:\d{2}))?$", s)
    if not m:
        raise ValueError("declared_at must look like 2027-01-19 or 2027-01-19 14:30")
    try:
        datetime.strptime(m.group(1), "%Y-%m-%d")
    except ValueError:
        raise ValueError("declared_at is not a real date")
    return m.group(1) + ((" " + m.group(2)) if m.group(2) else "")


def parse_row(raw, default_election):
    g = lambda k: (raw.get(k) or "").strip()
    lvl = g("level").lower()
    if lvl not in LEVELS:
        raise ValueError("level must be one of %s" % ", ".join(LEVELS))
    el = R.clean(g("election") or default_election or "", 60)
    if not el:
        raise ValueError("no election")
    office = V.txt(g("office"), 60)
    if not office:
        raise ValueError("no office")
    st, lga, ward = V.txt(g("state"), 60), V.txt(g("lga"), 60), V.txt(g("ward"), 60)
    need = {"national": [], "state": [st], "lga": [st, lga], "ward": [st, lga, ward], "pu": [st, lga, ward]}[lvl]
    if not all(need):
        raise ValueError("level %s needs its place fields" % lvl)
    if lvl == "national":
        st = lga = ward = ""
    elif lvl == "state":
        lga = ward = ""
    elif lvl == "lga":
        ward = ""
    votes = g("votes").replace(",", "")
    if votes and not votes.isdigit():
        raise ValueError("votes is not a whole number")
    return {"election": el, "level": lvl, "state": st, "lga": lga, "ward": ward, "office": office, "declared_at": parse_when(g("declared_at")), "statement": V.txt(g("statement"), 300),
            "party": V.txt(g("party"), 20).upper(), "votes": int(votes) if votes else None, "source_url": V.link(g("source_url")), "note": V.txt(g("note"), 160), "document": g("document")}


def _desc(r, cur):
    return "INEC's record of its %s declaration for %s %s changed (declared %s then, %s now). Shown as INEC stated it." % (
        r["level"], r["office"], r["state"] or "national", cur["declared_at"], r["declared_at"])


SPEC = V.Spec("declared", "declarations", KEYS, VALS, ("votes",), V.schema_for("declarations", KEYS, VALS, ("votes",)), "declared.csv",
              "What INEC announced at each level, with the date and source. A record of INEC's statement, not a finding by CivicLens.",
              "declaration_recorded", "declaration_changed", "declaration_loaded", "INEC declarations", _desc)


def load(d, path, election=None, base=None, publish=True):
    return V.load(d, path, SPEC, parse_row, election, base, publish)


def read(d, election=None):
    return V.read(d, SPEC, "election=?" if election else "", (election,) if election else ())


def main(argv=None):
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    sub = ap.add_subparsers(dest="cmd", required=True)
    l = sub.add_parser("load"); l.add_argument("dir"); l.add_argument("file"); l.add_argument("--election")
    s = sub.add_parser("show"); s.add_argument("dir"); s.add_argument("--election")
    a = ap.parse_args(argv)
    if a.cmd == "load":
        print(json.dumps(load(a.dir, a.file, a.election), indent=1))
    else:
        for r in read(a.dir, a.election):
            print("%s | %s | %s %s | %s | %s" % (r["election"], r["office"], r["level"], r["state"] or "national", r["declared_at"], r["statement"][:80]))
    return 0


if __name__ == "__main__":
    sys.exit(main())
