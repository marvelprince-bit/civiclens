#!/usr/bin/env python3
"""CivicLens incident counts 0.1: counts of incidents reported by observer groups and others, kept as evidence and shown by source.

    python incidents.py load DIR FILE.csv [--election NAME]
    python incidents.py show DIR [--election NAME]

CSV columns: source_name, source_type, source_url, as_of, election, state, lga, category, count, note, document
  state, lga: leave both empty for a national count; lga needs state.   category: vote_buying, violence, intimidation, ballot_snatching, bvas_failure, late_materials,
  result_sheet_issue, accreditation_problem, polling_unit_closed_early, other.   count: a whole number of incidents the source reports.
Counts only. No names of people, no photos, no descriptions of individuals: a note is redacted and kept short. Counts from different sources are NEVER added together,
because two groups may have seen the same incident. Each source is shown on its own line, as that source reported it and not verified by CivicLens.
"""
import argparse
import json
import sys

import investigator as inv
import results as R
import versioned as V

CATEGORIES = {"vote_buying": "Vote buying", "violence": "Violence", "intimidation": "Intimidation", "ballot_snatching": "Ballot box snatching", "bvas_failure": "BVAS failure",
              "late_materials": "Late arrival of materials", "result_sheet_issue": "Problem with result sheets", "accreditation_problem": "Accreditation problem",
              "polling_unit_closed_early": "Polling unit closed early", "other": "Other"}
TYPES = {"party": "Political party", "observer": "Observer group", "media": "Media", "official": "Official body", "other": "Other"}
KEYS = ("election", "source_name", "state", "lga", "category")
VALS = ("source_type", "source_url", "count", "as_of", "note")


def parse_row(raw, default_election):
    g = lambda k: (raw.get(k) or "").strip()
    name, typ, cat = V.txt(g("source_name"), 80), g("source_type").lower() or "other", g("category").lower()
    if not name:
        raise ValueError("no source_name")
    if typ not in TYPES:
        raise ValueError("source_type must be one of %s" % ", ".join(TYPES))
    if cat not in CATEGORIES:
        raise ValueError("category must be one of %s" % ", ".join(CATEGORIES))
    el = R.clean(g("election") or default_election or "", 60)
    if not el:
        raise ValueError("no election")
    st, lga = V.txt(g("state"), 60), V.txt(g("lga"), 60)
    if lga and not st:
        raise ValueError("lga needs state")
    try:
        n = int(g("count").replace(",", ""))
    except ValueError:
        raise ValueError("count is not a whole number")
    if not 0 <= n <= 10 ** 7:
        raise ValueError("count out of range")
    return {"election": el, "source_name": name, "source_type": typ, "source_url": V.link(g("source_url")), "state": st, "lga": lga, "category": cat, "count": n,
            "as_of": V.txt(g("as_of"), 40), "note": V.txt(g("note"), 160), "document": g("document")}


def _desc(r, cur):
    return "%s now reports %s %s incidents%s (was %s). Reported by the source, not verified." % (r["source_name"], format(r["count"], ","), CATEGORIES[r["category"]].lower(),
                                                                                                (" in " + (r["lga"] + ", " if r["lga"] else "") + r["state"]) if r["state"] else " nationally", format(cur["count"], ","))


SPEC = V.Spec("incidents", "incident_counts", KEYS, VALS, ("count",), V.schema_for("incident_counts", KEYS, VALS, ("count",)), "incidents.csv",
              "Incident counts reported by observers and others, by source. Reported by the source, not verified by CivicLens. Never summed across sources.",
              "incidents_new", "incidents_changed", "incidents_loaded", "Incident counts", _desc)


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
            print("%s | %s | %s | %s | %s | %s" % (r["election"], r["source_name"], r["state"] or "national", r["lga"], r["category"], r["count"]))
    return 0


if __name__ == "__main__":
    sys.exit(main())
