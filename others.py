#!/usr/bin/env python3
"""CivicLens figures reported by others 0.1: numbers published by parties, observer groups, media and anyone else, kept as evidence and shown next to INEC's.

    python others.py load DIR FILE.csv [--election NAME]     load figures (one row per figure)
    python others.py show DIR [--election NAME]              what is held, by source, with INEC's figure for the same place where there is one

CSV columns (header row required):
  source_name, source_type, source_url, as_of, election, level, state, lga, ward, pu_code, metric, party, value, note, document
  source_type: party, observer, media, candidate, official, other
  level: national, state, lga, ward, pu          (fill state / lga / ward / pu_code as the level needs)
  metric: registered, accredited, valid, rejected, votes_cast, party_votes, forms_uploaded, units_reporting      (party_votes needs party)
  as_of: the date or time the source gave for the figure, as they wrote it.   document: optional path of a saved copy (page, PDF, screenshot).

What happens. Each figure is recorded with who reported it, the link they gave and when CivicLens first saw it. A saved document is kept write-once
in the private archive with its fingerprint; only the fingerprint is published. A changed figure from the same source is a new version and the old one
stays. Nothing here is verified and nothing is added to INEC's figures: the public pages say 'reported by X, not verified by CivicLens' and place
INEC's figure for the same place next to it. Party names are alphabetical. Only counts for places are accepted, never anything about a person.
Not built: reading figures out of web pages or images automatically. A person enters them or exports them from the source.
"""
import argparse
import csv
import hashlib
import io
import json
import os
import re
import sys
import urllib.parse

import investigator as inv
import privacy
import results as R

TYPES = {"party": "Political party", "observer": "Observer group", "media": "Media", "candidate": "Candidate's campaign", "official": "Other official body", "other": "Other"}
LEVELS = ("national", "state", "lga", "ward", "pu")
METRICS = ("registered", "accredited", "valid", "rejected", "votes_cast", "party_votes", "forms_uploaded", "units_reporting")
DOC_EXT = {".pdf", ".png", ".jpg", ".jpeg", ".webp", ".html", ".htm", ".txt", ".csv", ".json"}
MAX_DOC = 50 * 1024 * 1024
CODE = re.compile(r"^\d{1,2}/\d{1,2}/\d{1,2}/\d{1,4}$")
SCHEMA = """
CREATE TABLE IF NOT EXISTS others(election TEXT, source_name TEXT, source_type TEXT, source_url TEXT, level TEXT, state TEXT, lga TEXT, ward TEXT, pu_code TEXT,
  metric TEXT, party TEXT, version INTEGER, value INTEGER, as_of TEXT, seen_at TEXT, doc_sha256 TEXT, note TEXT,
  PRIMARY KEY(election, source_name, level, state, lga, ward, pu_code, metric, party, version));
"""


def open_db(d):
    db = R.open_results_db(d)
    db.executescript(SCHEMA)
    return db


def txt(s, n):
    return privacy.redact(re.sub(r"\s+", " ", (s or "").strip()))[:n]


def link(u):
    u = (u or "").strip()
    p = urllib.parse.urlparse(u)
    return u[:300] if p.scheme in ("http", "https") and p.netloc and not re.search(r"\s", u) else ""


def parse_row(raw, default_election):
    g = lambda k: (raw.get(k) or "").strip()
    name, typ, lvl, met = txt(g("source_name"), 80), g("source_type").lower() or "other", g("level").lower(), g("metric").lower()
    if not name:
        raise ValueError("no source_name")
    if typ not in TYPES:
        raise ValueError("source_type must be one of %s" % ", ".join(TYPES))
    if lvl not in LEVELS:
        raise ValueError("level must be one of %s" % ", ".join(LEVELS))
    if met not in METRICS:
        raise ValueError("metric must be one of %s" % ", ".join(METRICS))
    el = R.clean(g("election") or default_election or "", 60)
    if not el:
        raise ValueError("no election")
    st, lga, ward, code = txt(g("state"), 60), txt(g("lga"), 60), txt(g("ward"), 60), g("pu_code")
    need = {"national": [], "state": [st], "lga": [st, lga], "ward": [st, lga, ward], "pu": [code]}[lvl]
    if not all(need):
        raise ValueError("level %s needs its place fields" % lvl)
    if lvl == "pu" and not CODE.match(code):
        raise ValueError("pu_code is not like 13/02/03/005")
    if lvl != "pu":
        code = ""
    if lvl == "national":
        st = lga = ward = ""
    elif lvl == "state":
        lga = ward = ""
    elif lvl == "lga":
        ward = ""
    party = txt(g("party"), 20).upper()
    if met == "party_votes" and not party:
        raise ValueError("party_votes needs party")
    if met != "party_votes":
        party = ""
    try:
        val = int(g("value").replace(",", ""))
    except ValueError:
        raise ValueError("value is not a whole number")
    if not 0 <= val <= 10 ** 9:
        raise ValueError("value out of range")
    return {"election": el, "source_name": name, "source_type": typ, "source_url": link(g("source_url")), "level": lvl, "state": st, "lga": lga, "ward": ward, "pu_code": code,
            "metric": met, "party": party, "value": val, "as_of": txt(g("as_of"), 40), "note": txt(g("note"), 200), "document": g("document")}


def load(d, path, election=None, base=None, publish=True):
    base = base or os.path.dirname(os.path.abspath(path))
    with open(path, "r", encoding="utf-8-sig", newline="") as fh:
        rows = list(csv.DictReader(fh))
    db = open_db(d)
    st = {"rows": len(rows), "new": 0, "changed": 0, "unchanged": 0, "documents_kept": 0, "rejected": []}
    sources = set()
    try:
        for i, raw in enumerate(rows, 2):
            try:
                r = parse_row(raw, election)
            except ValueError as e:
                st["rejected"].append("line %d: %s" % (i, e))
                continue
            sha = None
            if r["document"]:
                p = r["document"] if os.path.isabs(r["document"]) else os.path.join(base, r["document"])
                ext = os.path.splitext(p)[1].lower()
                if ext not in DOC_EXT or not os.path.isfile(p) or os.path.getsize(p) > MAX_DOC:
                    st["rejected"].append("line %d: document missing, too large or of a type not kept" % i)
                    continue
                with open(p, "rb") as fh:
                    sha, _ = inv.store_object(d, fh.read(), ext)
                st["documents_kept"] += 1
            key = (r["election"], r["source_name"], r["level"], r["state"], r["lga"], r["ward"], r["pu_code"], r["metric"], r["party"])
            cur = db.execute("SELECT * FROM others WHERE election=? AND source_name=? AND level=? AND state=? AND lga=? AND ward=? AND pu_code=? AND metric=? AND party=? "
                             "ORDER BY version DESC LIMIT 1", key).fetchone()
            if cur and (cur["value"], cur["as_of"], cur["doc_sha256"] or "") == (r["value"], r["as_of"], sha or cur["doc_sha256"] or ""):
                st["unchanged"] += 1
                continue
            v = cur["version"] + 1 if cur else 1
            db.execute("INSERT INTO others(election,source_name,source_type,source_url,level,state,lga,ward,pu_code,metric,party,version,value,as_of,seen_at,doc_sha256,note) "
                       "VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)", key[:1] + (r["source_name"], r["source_type"], r["source_url"]) + key[2:] +
                       (v, r["value"], r["as_of"], inv.now(), sha or (cur["doc_sha256"] if cur else None), r["note"]))
            sources.add((r["election"], r["source_name"]))
            if cur:
                st["changed"] += 1
                inv.event(db, "others_changed", "%s reported a different figure for %s (%s%s): %s then, %s now. Reported by the source, not verified." % (
                    r["source_name"], r["metric"].replace("_", " "), r["level"], (" " + (r["pu_code"] or r["ward"] or r["lga"] or r["state"])) if r["level"] != "national" else "",
                    format(cur["value"], ","), format(r["value"], ",")), author="system")
            else:
                st["new"] += 1
        for el, name in sorted(sources):
            inv.event(db, "others_loaded", "Figures from %s loaded for %s. Reported by the source, not verified by CivicLens." % (name, el), author="system")
        write_csv(db, d)
        db.commit()
        if publish and (st["new"] or st["changed"]):
            inv.publish(db, d, "election", inv.load_config(d).get("publisher", "operator"))
    finally:
        db.close()
    return st


def write_csv(db, d):
    rows = db.execute("SELECT * FROM others ORDER BY election, source_name, level, state, lga, ward, pu_code, metric, party, version").fetchall()
    buf = io.StringIO()
    w = csv.writer(buf, lineterminator="\n")
    cols = ["election", "source_name", "source_type", "source_url", "level", "state", "lga", "ward", "pu_code", "metric", "party", "version", "value", "as_of", "first_seen", "document_sha256", "note"]
    w.writerow(cols)
    for r in rows:
        w.writerow([R.csv_cell(x) for x in (r["election"], r["source_name"], r["source_type"], r["source_url"], r["level"], r["state"], r["lga"], r["ward"], r["pu_code"], r["metric"],
                                           r["party"], r["version"], r["value"], r["as_of"], r["seen_at"], r["doc_sha256"] or "", r["note"])])
    data = buf.getvalue().encode("utf-8")
    os.makedirs(os.path.join(d, "public", "results"), exist_ok=True)
    with open(os.path.join(d, "public", "results", "others.csv"), "wb") as fh:
        fh.write(data)
    db.execute("INSERT OR REPLACE INTO datasets(name,path,sha256,rows,updated,note) VALUES(?,?,?,?,?,?)",
               ("others", "results/others.csv", hashlib.sha256(data).hexdigest(), len(rows), inv.now(),
                "Figures reported by parties, observers, media and others, with their sources. Reported by the source, not verified by CivicLens."))


def inec_value(units, r):
    """INEC's figure for the same place from the forms loaded here: (value or None, units counted). Only INEC figures that need no machine reading or that a person confirmed, not withdrawn."""
    us = [u for u in units if not u["withdrawn"] and (u.get("source") or "inec") in ("inec", "inec-form-confirmed")]
    lv = r["level"]
    if lv == "pu":
        us = [u for u in us if u["pu_code"] == r["pu_code"]]
    elif lv == "ward":
        us = [u for u in us if (u["state"], u["lga"], u["ward"]) == (r["state"], r["lga"], r["ward"])]
    elif lv == "lga":
        us = [u for u in us if (u["state"], u["lga"]) == (r["state"], r["lga"])]
    elif lv == "state":
        us = [u for u in us if u["state"] == r["state"]]
    m = r["metric"]
    if m == "forms_uploaded":
        return None, 0
    if m == "units_reporting":
        return (len(us), len(us)) if us else (None, 0)
    if m == "party_votes":
        vs = [(u["parties"] or {}).get(r["party"]) for u in us]
        vs = [v for v in vs if v is not None]
    else:
        vs = [u.get(m) for u in us if u.get(m) is not None]
    return (sum(vs), len(vs)) if vs else (None, 0)


def read(d, election=None):
    """Latest version of each reported figure, with INEC's figure for the same place. Sorted by election, source, place, metric, party."""
    if not os.path.exists(os.path.join(d, "ledger.sqlite")):
        return []
    db = open_db(d)
    try:
        q = ("SELECT * FROM others o WHERE version=(SELECT MAX(version) FROM others WHERE election=o.election AND source_name=o.source_name AND level=o.level AND state=o.state "
             "AND lga=o.lga AND ward=o.ward AND pu_code=o.pu_code AND metric=o.metric AND party=o.party)")
        args = ()
        if election:
            q += " AND election=?"
            args = (election,)
        rows = [dict(r) for r in db.execute(q + " ORDER BY election, source_name, level, state, lga, ward, pu_code, metric, party", args).fetchall()]
        for r in rows:
            r["earlier"] = [dict(x) for x in db.execute("SELECT version,value,as_of,seen_at FROM others WHERE election=? AND source_name=? AND level=? AND state=? AND lga=? AND ward=? "
                                                         "AND pu_code=? AND metric=? AND party=? AND version<? ORDER BY version", (r["election"], r["source_name"], r["level"], r["state"],
                                                          r["lga"], r["ward"], r["pu_code"], r["metric"], r["party"], r["version"])).fetchall()]
    finally:
        db.close()
    units = {k: v["units"] for k, v in R.read_all(d).items()}
    for r in rows:
        val, n = inec_value(units.get(r["election"], []), r)
        r["inec"], r["inec_units"] = val, n
    return rows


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
            print("%s | %s (%s) | %s %s | %s%s = %s | as of %s | INEC loaded: %s (%d units)" % (r["election"], r["source_name"], r["source_type"], r["level"],
                  r["pu_code"] or r["ward"] or r["lga"] or r["state"] or "national", r["metric"], (" " + r["party"]) if r["party"] else "", format(r["value"], ","), r["as_of"] or "n/a",
                  "none" if r["inec"] is None else format(r["inec"], ","), r["inec_units"]))
    return 0


if __name__ == "__main__":
    sys.exit(main())
