#!/usr/bin/env python3
"""CivicLens promise and recommendation tracker 0.1: official commitments and outside recommendations, each compared with what documents show.

    python commitments.py load DIR FILE.csv
    python commitments.py show DIR

CSV columns: body, reference, commitment, commitment_url, status, evidence_url, as_of, note, document
  body: who made it or who it is addressed to (for example INEC, or an observer mission).   reference: its number or short name.
  commitment: one short sentence in your own words (never a long quote).   commitment_url: where it was made.
  status: implemented, partly_implemented, not_implemented, no_document_found, unclear. "no_document_found" means CivicLens found no document either way; it is not a finding that nothing was done.
  evidence_url: the document the status rests on (required for every status except no_document_found and unclear).
A status change is a new version; the old one stays visible. Nobody is accused: the page lists a commitment, a status and the document behind it.
"""
import argparse
import json
import sys

import results as R
import versioned as V

STATUS = {"implemented": "Documents show it was implemented", "partly_implemented": "Documents show it was partly implemented", "not_implemented": "Documents show it was not implemented",
          "no_document_found": "No document found either way", "unclear": "Documents are unclear"}
NEEDS_EVIDENCE = ("implemented", "partly_implemented", "not_implemented")
KEYS = ("body", "reference")
VALS = ("commitment", "commitment_url", "status", "evidence_url", "as_of", "note")


def parse_row(raw, default_election=None):
    g = lambda k: (raw.get(k) or "").strip()
    body, ref = V.txt(g("body"), 80), V.txt(g("reference"), 60)
    if not body or not ref:
        raise ValueError("body and reference are both needed")
    st = g("status").lower()
    if st not in STATUS:
        raise ValueError("status must be one of %s" % ", ".join(STATUS))
    text = V.txt(g("commitment"), 300)
    if not text:
        raise ValueError("no commitment sentence")
    ev = V.link(g("evidence_url"))
    if st in NEEDS_EVIDENCE and not ev:
        raise ValueError("status %s needs an evidence_url" % st)
    return {"body": body, "reference": ref, "commitment": text, "commitment_url": V.link(g("commitment_url")), "status": st, "evidence_url": ev,
            "as_of": V.txt(g("as_of"), 40), "note": V.txt(g("note"), 200), "document": g("document")}


def _desc(r, cur):
    return "%s %s: status is now \"%s\" (was \"%s\")." % (r["body"], r["reference"], STATUS[r["status"]].lower(), STATUS[cur["status"]].lower() if cur else "none")


SPEC = V.Spec("commitments", "commitments", KEYS, VALS, (), V.schema_for("commitments", KEYS, VALS), "commitments.csv",
              "Official commitments and outside recommendations, each with a status that rests on a named document.", "commitments_new", "commitments_changed", "commitments_loaded",
              "Promise tracker", _desc)


def load(d, path, election=None, base=None, publish=True):
    return V.load(d, path, SPEC, parse_row, election, base, publish)


def read(d):
    return V.read(d, SPEC)


def summary(d):
    out = {k: 0 for k in STATUS}
    for r in read(d):
        out[r["status"]] += 1
    return out


def main(argv=None):
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    sub = ap.add_subparsers(dest="cmd", required=True)
    l = sub.add_parser("load"); l.add_argument("dir"); l.add_argument("file")
    s = sub.add_parser("show"); s.add_argument("dir")
    a = ap.parse_args(argv)
    if a.cmd == "load":
        print(json.dumps(load(a.dir, a.file), indent=1))
    else:
        for r in read(a.dir):
            print("%s | %s | %s" % (r["body"], r["reference"], r["status"]))
    return 0


if __name__ == "__main__":
    sys.exit(main())
