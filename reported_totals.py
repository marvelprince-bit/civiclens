"""Ward, local government and state totals that INEC does not publish, rebuilt from other public sources and labelled as such.

INEC has said it will not put its ward (EC8B), local government (EC8C) and state (EC8D) sheets on IReV in 2027. The totals that are announced there are reported by news sites, live
blogs, broadcasts, parties and observers, and later by certified copies. This module keeps each such report with its source, and says how much it can be trusted:

  no public result found   nothing has been reported for the area
  reported                 one independent origin only
  corroborated             two or more independent origins give the same figures
  conflicting              independent origins give different figures (that is itself worth looking into)
                           a site that corrects its own figure is not a conflict: the newest stands, the older is kept as an earlier version
  official                 a document from INEC (an EC8B/C/D form or a certified copy)

Independence is not counted by outlets but by origins: reports from the same site, reports that quote each other, and reports whose wording is mostly the same count once.
Each report must quote its figures from a stored copy of the page (word for word). A reported total is passed to the same arithmetic as INEC's own totals (ag_collation): it is
checked against the polling unit forms collected so far, and the published line says who reported it and that it is not an INEC document.
"""
import hashlib
import json
import os
import re
import sys
import time
import urllib.parse

import agents as A
import figbind as FB
import investigate as IV
from evidence_workflow import require

SCHEMA = """
CREATE TABLE IF NOT EXISTS rt_reports(id INTEGER PRIMARY KEY AUTOINCREMENT, election TEXT, level TEXT, state TEXT, lga TEXT, ward TEXT, totals TEXT, source_kind TEXT, url TEXT, host TEXT,
  source_sha256 TEXT, quote TEXT, cites TEXT, shingles TEXT, added_at TEXT, added_by TEXT);
"""
KINDS = ("news", "livestream", "radio", "party", "observer", "social", "certified_copy", "inec_form")
OFFICIAL = ("certified_copy", "inec_form")
LEVELS = ("ward", "lga", "state", "national")
METRICS = ("registered", "accredited", "valid", "rejected", "votes_cast")


def open_db(d):
    db = A.open_db(d)
    db.executescript(SCHEMA)
    db.executescript("CREATE TRIGGER IF NOT EXISTS rt_reports_no_update BEFORE UPDATE ON rt_reports BEGIN SELECT RAISE(ABORT,'rt_reports is write-once'); END;"
                     "CREATE TRIGGER IF NOT EXISTS rt_reports_no_delete BEFORE DELETE ON rt_reports BEGIN SELECT RAISE(ABORT,'rt_reports is write-once'); END;")
    return db


def host_of(url):
    h = (urllib.parse.urlparse(url or "").hostname or "").lower()
    h = re.sub(r"^(www|m|amp|mobile)\.", "", h)
    parts = h.split(".")
    if len(parts) >= 3 and parts[-2] in ("com", "org", "gov", "co", "net", "edu") and len(parts[-1]) == 2:
        return ".".join(parts[-3:])
    return ".".join(parts[-2:]) if len(parts) >= 2 else h


def shingles(text, n=5):
    w = re.findall(r"[a-z0-9]+", (text or "").lower())
    return sorted({" ".join(w[i:i + n]) for i in range(max(len(w) - n + 1, 1))})


def similar(a, b):
    sa, sb = set(a), set(b)
    return len(sa & sb) / float(max(1, min(len(sa), len(sb))))


def norm_area(s):
    return re.sub(r"[^a-z0-9]+", " ", (s or "").lower()).strip()


def add_report(db, d, spec, added_by):
    """spec: election, level, state, lga, ward, totals {metric or 'votes for PARTY': number}, source_kind, url, source_sha256, quote, cites (optional url this report credits)."""
    for k in ("election", "level", "url", "source_sha256", "quote", "source_kind"):
        require(str(spec.get(k) or "").strip(), "missing: " + k)
    require(spec["level"] in LEVELS and spec["source_kind"] in KINDS, "unknown level or source kind")
    require(spec["level"] == "national" or spec.get("state"), "a state is needed")
    require(spec["level"] not in ("lga", "ward") or spec.get("lga"), "a local government is needed")
    require(spec["level"] != "ward" or spec.get("ward"), "a ward is needed")
    tot = spec.get("totals") or {}
    require(tot, "no figures given")
    ok, why = _verify(d, spec)
    require(ok, why)
    for k, v in tot.items():
        require(isinstance(v, (int, float)) and v >= 0, "figure %s is not a non-negative number" % k)
        require(IV.number_printed(float(v), spec["quote"]), "the figure %s=%s is not printed in the quoted words" % (k, v))
    names = [k[len("votes for "):] for k in tot if k.startswith("votes for ")]
    got = FB.bind(spec["quote"], names)
    for k, v in tot.items():
        vals = got.get(k[len("votes for "):] if k.startswith("votes for ") else k, set())
        require(int(v) in vals, "the quoted words do not give %s to %s" % (v, k))
        require(len(vals) == 1, "the quoted words give more than one figure for %s, so they cover more than one place" % k)
    db.execute("INSERT INTO rt_reports(election,level,state,lga,ward,totals,source_kind,url,host,source_sha256,quote,cites,shingles,added_at,added_by) VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
               (spec["election"], spec["level"], spec.get("state") or "", spec.get("lga") or "", spec.get("ward") or "", json.dumps(tot, sort_keys=True), spec["source_kind"], spec["url"],
                host_of(spec["url"]), spec["source_sha256"], spec["quote"][:1500], spec.get("cites") or "", json.dumps(shingles(spec["quote"])), IV.now(), added_by))
    return db.execute("SELECT last_insert_rowid()").fetchone()[0]


def _verify(d, spec):
    """The quote must be word for word in a stored copy with that fingerprint."""
    p, ext = IV.object_path(d, spec["source_sha256"], None, None)
    if not p:
        return False, "the source page is not in the archive"
    data = open(p, "rb").read()
    if hashlib.sha256(data).hexdigest() != spec["source_sha256"]:
        return False, "the stored copy does not match its fingerprint"
    quote, page = IV.norm_space(spec["quote"]), IV.norm_space(IV.doc_text(ext, data, p))
    if quote not in page:
        return False, "the quoted words are not in the stored copy"
    # A shortened model quote such as "APC won 12" can hide what 12 counts.
    if any(k.startswith("votes for ") for k in spec.get("totals",{})):
        for m in re.finditer(re.escape(quote),page):
            left = FB.BREAK.split(page[max(0,m.start()-500):m.start()])[-1]
            right = FB.BREAK.split(page[m.end():m.end()+500])[0]
            context = left + quote + right
            if not (FB.UNIT_COUNT.search(context) or FB.ORDER.search(context)):
                break
            names = [k[10:] for k in spec["totals"] if k.startswith("votes for ")]
            bound = FB.bind(context,names)
            if all(spec["totals"]["votes for "+name] in bound.get(name,set()) for name in names):
                break
        else:
            return False, "surrounding words do not support these party votes"
    return True, "ok"


def same_origin(a, b):
    if a["host"] == b["host"]:
        return True
    if (a["cites"] and host_of(a["cites"]) == b["host"]) or (b["cites"] and host_of(b["cites"]) == a["host"]):
        return True
    return similar(json.loads(a["shingles"]), json.loads(b["shingles"])) >= 0.6


def origins(rows):
    """Groups reports into independent origins (union of same-site, quoting and near-copy)."""
    groups = []
    for r in rows:
        hit = [g for g in groups if any(same_origin(r, x) for x in g)]
        merged = [r]
        for g in hit:
            merged += g
            groups.remove(g)
        groups.append(merged)
    return groups


def _supported(r):
    """Recheck old party assignments without rewriting the original report."""
    totals = json.loads(r["totals"])
    parties = {k[10:]:v for k,v in totals.items() if k.startswith("votes for ")}
    if not parties:
        return True
    linked = FB.bind(r["quote"],parties)
    return all(linked.get(name) == {value} for name,value in parties.items())


def area_rows(db, election, level, state, lga, ward):
    return [dict(r) for r in db.execute("SELECT * FROM rt_reports WHERE election=? AND level=? ORDER BY id", (election, level))
            if norm_area(r["state"]) == norm_area(state) and norm_area(r["lga"]) == norm_area(lga) and norm_area(r["ward"]) == norm_area(ward) and _supported(r)]


def figure_sets(rows):
    """Distinct figure sets, each with the reports that gave it. Two reports agree when every figure they both give is equal and they share at least one figure."""
    sets = []
    for r in rows:
        t = json.loads(r["totals"])
        for s in sets:
            common = set(s["totals"]) & set(t)
            if common and all(s["totals"][k] == t[k] for k in common):
                s["totals"].update(t); s["rows"].append(r); break
        else:
            sets.append({"totals": dict(t), "rows": [r]})
    return sets


def current(rows):
    """(rows that stand, earlier versions). When a site changes a figure it reported for an area, its newest report stands and the older one is kept as an earlier version, not counted as a
    disagreement. Reports are never deleted. A different kind of source on the same site (a party statement, an INEC sheet) is not replaced."""
    keep, old = [], []
    for r in sorted(rows, key=lambda x: x["id"]):
        t = json.loads(r["totals"])
        for x in list(keep):
            tx = json.loads(x["totals"])
            if x["host"] == r["host"] and x["source_kind"] == r["source_kind"] and x["source_kind"] not in OFFICIAL and not x["host"].endswith("-sheet") and any(tx[k] != t[k] for k in set(tx) & set(t)):
                keep.remove(x); old.append(x)
        keep.append(r)
    return keep, old


def independent(a, b):
    """Two outlets, neither crediting the other. Similar wording does not make two DIFFERENT figures one origin."""
    if a["host"] == b["host"] and a["source_kind"] == b["source_kind"]:
        return False
    return not ((a["cites"] and host_of(a["cites"]) == b["host"]) or (b["cites"] and host_of(b["cites"]) == a["host"]))


def by_area(db, election=None):
    """All reports grouped by area in one read: {(election, level, state, lga, ward): rows}. For callers that go through every ward."""
    out = {}
    for r in db.execute("SELECT * FROM rt_reports" + (" WHERE election=?" if election else "") + " ORDER BY id", (election,) if election else ()):
        if not _supported(r):
            continue
        r = dict(r)
        out.setdefault((r["election"], r["level"], norm_area(r["state"]), norm_area(r["lga"]), norm_area(r["ward"])), []).append(r)
    return out


def status(db, election, level, state="", lga="", ward="", index=None):
    rows = area_rows(db, election, level, state, lga, ward) if index is None else index.get((election, level, norm_area(state), norm_area(lga), norm_area(ward)), [])
    if not rows:
        return {"status": "no public result found", "origins": 0, "sets": [], "earlier": []}
    rows, earlier = current(rows)
    sets = figure_sets(rows)
    official = any(r["source_kind"] in OFFICIAL for r in rows)
    ng = [len(origins(s["rows"])) for s in sets]
    if any(independent(a, b) for i, x in enumerate(sets) for y in sets[i + 1:] for a in x["rows"] for b in y["rows"]):
        st = "conflicting"
    elif official:
        st = "official"
    elif ng[0] >= 2:
        st = "corroborated"
    else:
        st = "reported"
    return {"status": st, "origins": max(ng), "sets": sets, "earlier": [{"totals": json.loads(r["totals"]), "source": r["url"], "source_sha256": r["source_sha256"], "added_at": r["added_at"]} for r in earlier]}


def label(s):
    kinds = sorted({r["source_kind"] for r in s["rows"]})
    hosts = sorted({r["host"] for r in s["rows"]})
    n = len(origins(s["rows"]))
    return "reported by %s (%d independent origin%s; %s; not an INEC document)" % (", ".join(hosts)[:120], n, "" if n == 1 else "s", "/".join(kinds))


def as_aggs(db):
    """Reported totals in the shape of INEC's collated totals, so the same bounds arithmetic applies. Each carries an 'origin' label that replaces 'as CivicLens holds it from INEC'."""
    out = []
    seen = set()
    index = by_area(db)
    for r in db.execute("SELECT DISTINCT election, level, state, lga, ward FROM rt_reports ORDER BY id"):
        k = (r["election"], r["level"], norm_area(r["state"]), norm_area(r["lga"]), norm_area(r["ward"]))
        if k in seen:
            continue
        seen.add(k)
        st = status(db, r["election"], r["level"], r["state"], r["lga"], r["ward"], index)
        for i, s in enumerate(st["sets"], 1):
            t = s["totals"]
            parties = {m[len("votes for "):]: v for m, v in t.items() if m.startswith("votes for ")}
            row = {"election": r["election"], "level": r["level"], "state": r["state"], "lga": r["lga"], "ward": r["ward"], "version": i, "parties": json.dumps(parties),
                   "origin": label(s) + ("" if st["status"] != "conflicting" else "; other independent reports give different figures"),
                   "form_url": s["rows"][0]["url"], "published_at": None, "seen_at": s["rows"][0]["added_at"]}
            for m in METRICS:
                row[m] = t.get(m)
            row["valid"] = t.get("valid")
            out.append(row)
    return out


def coverage(db, d, election):
    """For each ward in INEC's polling unit list: its status. Written as counts and a list of wards with no public result found (area names only)."""
    import ag_collation
    areas = ag_collation.unit_areas(db, election)
    wards = sorted({(ag_collation._norm(a[0]), ag_collation._norm(a[1]), ag_collation._norm(a[2])) for a in areas.values() if a[2]})
    counts, missing = {}, []
    index = by_area(db, election)
    for st, lg, wd in wards:
        s = status(db, election, "ward", st, lg, wd, index)["status"]
        counts[s] = counts.get(s, 0) + 1
        if s == "no public result found":
            missing.append("%s / %s / %s" % (st, lg, wd))
    out = {"generated_at": IV.now(), "election": election, "wards_in_polling_unit_list": len(wards), "ward_status_counts": counts, "wards_with_no_public_result_found": missing[:5000],
           "note": "A ward with no public result found has not had its total reported anywhere CivicLens could archive; that is a gap in what is public, not a finding about the ward."}
    A.write_public_root(d, "reported_totals_coverage.json", out)
    return out


def conflicts(db, election):
    """Areas where independent origins report different figures: listed, not interpreted."""
    out = []
    index = by_area(db, election)
    for r in db.execute("SELECT DISTINCT level, state, lga, ward FROM rt_reports WHERE election=?", (election,)):
        st = status(db, election, r["level"], r["state"], r["lga"], r["ward"], index)
        if st["status"] == "conflicting":
            out.append({"level": r["level"], "state": r["state"], "lga": r["lga"], "ward": r["ward"], "figure_sets": [{"totals": s["totals"], "sources": sorted({x["url"] for x in s["rows"]})} for s in st["sets"]]})
    return out


def main(argv=None):
    import argparse
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("data")
    s = ap.add_subparsers(dest="cmd", required=True)
    a = s.add_parser("add"); a.add_argument("spec_json"); a.add_argument("--by", required=True)
    c = s.add_parser("coverage"); c.add_argument("election")
    k = s.add_parser("conflicts"); k.add_argument("election")
    args = ap.parse_args(argv)
    db = open_db(args.data)
    try:
        if args.cmd == "add":
            print(add_report(db, args.data, json.load(open(args.spec_json, encoding="utf-8")), args.by))
        elif args.cmd == "coverage":
            print(json.dumps(coverage(db, args.data, args.election)["ward_status_counts"]))
        else:
            print(json.dumps(conflicts(db, args.election), indent=1))
        db.commit()
    except Exception as e:
        db.rollback()
        print("refused:", e)
        return 1
    finally:
        db.close()
    return 0


if __name__ == "__main__":
    sys.exit(main())
