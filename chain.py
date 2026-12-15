#!/usr/bin/env python3
"""CivicLens collation chain check 0.1: do the numbers add up from the polling unit to the ward, the LGA, the state and the nation?

    python chain.py check DIR [--election NAME]            print every level with its status
    python chain.py confirm-total DIR --election NAME --level ward|lga|state|national [--state S --lga L --ward W] --by NAME
                                                            record that a person compared a total read by the AI with the form and agrees

The same two checks run at every level, for every place:
  1. units against the total published for the place: the sum of the polling unit forms against the ward, LGA, state or national total.
  2. children against the parent: the ward totals against the LGA total, the LGA totals against the state total, the state totals against the national total.
Plus: does each published total add up as printed (party votes to valid votes, valid plus rejected to votes cast).
A difference is only logged when the pieces are all there: every unit or child expected for the place has figures. Otherwise the place is shown as incomplete, because a missing
piece makes a smaller sum, which is expected. How many pieces are expected comes from the units INEC's portal lists for the place, or from the expected counts in sources.json.
Evidence level: Established when every figure behind the difference came from a person-confirmed or INEC-supplied figure; Preliminary when any rests on an unconfirmed AI reading.
A difference is a prompt to open the forms. It is not proof of anything and not a claim about anyone.
"""
import argparse
import json
import sys
from collections import defaultdict

import investigator as inv
import results as R

NUM = R.NUMERIC


def _low(s):
    return (s or "").strip().lower()


def _key(level, st, lga, ward):
    return (level, _low(st), _low(lga), _low(ward))


def table(d, db, election=None):
    import reader
    conf = inv.load_config(d)
    allr = R.read_all(d)
    totals = {}
    for r in db.execute("SELECT * FROM agg_totals a WHERE version=(SELECT MAX(version) FROM agg_totals WHERE election=a.election AND level=a.level AND state=a.state AND lga=a.lga AND ward=a.ward)").fetchall():
        x = dict(r)
        x["parties"] = json.loads(r["parties"])
        totals.setdefault(r["election"], {})[_key(r["level"], r["state"], r["lga"], r["ward"])] = x
    rows = []
    for el, tmap in sorted(totals.items()):
        if election and el != election:
            continue
        units = [u for u in allr.get(el, {}).get("units", []) if not u["withdrawn"]]
        listed = defaultdict(int)
        wards_of = defaultdict(set)
        lgas_of = defaultdict(set)
        states = set()
        for f in db.execute("SELECT f.state, f.lga, f.ward FROM irev_forms f WHERE f.election=? AND f.version=(SELECT MAX(version) FROM irev_forms WHERE election=f.election AND pu_code=f.pu_code)", (el,)).fetchall():
            s, l, w = _low(f["state"]), _low(f["lga"]), _low(f["ward"])
            listed[("ward", s, l, w)] += 1
            listed[("lga", s, l, "")] += 1
            listed[("state", s, "", "")] += 1
            listed[("national", "", "", "")] += 1
            wards_of[(s, l)].add(w)
            lgas_of[s].add(l)
            states.add(s)
        cfg = ((conf.get("results") or {}).get("elections") or {}).get(el, {}).get("expected_units") or {}
        if cfg.get("national") and not listed[("national", "", "", "")]:
            listed[("national", "", "", "")] = cfg["national"]
        for sname, n in (cfg.get("by_state") or {}).items():
            if not listed[("state", _low(sname), "", "")]:
                listed[("state", _low(sname), "", "")] = n

        def reading(t):
            a = db.execute("SELECT reading FROM agg_reads WHERE election=? AND level=? AND state=? AND lga=? AND ward=?", (el, t["level"], t["state"], t["lga"], t["ward"])).fetchone()
            return a["reading"] if a else "supplied"

        def sel(t):
            return [u for u in units if t["level"] == "national" or (_low(u["state"]) == _low(t["state"]) and (t["level"] == "state" or (_low(u["lga"]) == _low(t["lga"]) and (t["level"] == "lga" or _low(u["ward"]) == _low(t["ward"])))))]

        for k, t in sorted(tmap.items()):
            place = " / ".join(x for x in (t["state"], t["lga"], t["ward"]) if x) or "National"
            rd = reading(t)
            checks, status = R.check_unit({**{m: t[m] for m in NUM}, "parties": t["parties"]})
            if status == "differs":
                rows.append({"election": el, "kind": "chain_arith", "level": t["level"], "place": place, "scope": "%s|%s" % (t["level"], place), "status": "differs", "complete": True,
                             "diffs": [{"metric": c["label"], "detail": c["detail"]} for c in checks if c["status"] == "differs"], "established": rd != "agreed", "reading": rd, "shas": []})
            # 1. units against the total
            su = sel(t)
            exp = listed[(t["level"], _low(t["state"]), _low(t["lga"]), _low(t["ward"]))]
            cmpr = R.compare_totals(su, [t])[0]
            complete = None if not exp else (len(su) >= exp)
            st = "no units" if not su else ("matches" if cmpr["status"] == "matches" else "differs")
            if st == "differs" and complete is not True:
                st = "incomplete" if complete is False else "coverage unknown"
            est = rd != "agreed" and all(u["source"] != "inec-form-ai" for u in su)
            rows.append({"election": el, "kind": "chain_differs", "level": t["level"], "place": place, "scope": "units|%s|%s" % (t["level"], place), "part": "units", "counted": len(su), "expected": exp or None,
                         "status": st, "complete": complete, "diffs": [x for x in cmpr["diffs"] if x["difference"]], "established": est, "reading": rd,
                         "shas": sorted({u["form_sha256"] for u in su if u.get("form_sha256")})})
            # 2. children against the parent
            if t["level"] == "national":
                kids = [x for kk, x in tmap.items() if kk[0] == "state"]
                expected = len(states) or None
            elif t["level"] == "state":
                kids = [x for kk, x in tmap.items() if kk[0] == "lga" and kk[1] == _low(t["state"])]
                expected = len(lgas_of.get(_low(t["state"]), ())) or None
            elif t["level"] == "lga":
                kids = [x for kk, x in tmap.items() if kk[0] == "ward" and kk[1] == _low(t["state"]) and kk[2] == _low(t["lga"])]
                expected = len(wards_of.get((_low(t["state"]), _low(t["lga"])), ())) or None
            else:
                continue
            if not kids:
                continue
            diffs = []
            for m in NUM:
                if t[m] is None or any(x[m] is None for x in kids):
                    continue
                s = sum(x[m] for x in kids)
                if s != t[m]:
                    diffs.append({"metric": m.replace("_", " "), "units": s, "published": t[m], "difference": s - t[m]})
            for p in sorted(t["parties"]):
                s = sum(x["parties"].get(p, 0) for x in kids)
                if s != t["parties"][p]:
                    diffs.append({"metric": p, "units": s, "published": t["parties"][p], "difference": s - t["parties"][p]})
            complete = None if not expected else (len(kids) >= expected)
            st = "matches" if not diffs else ("differs" if complete is True else ("incomplete" if complete is False else "coverage unknown"))
            rows.append({"election": el, "kind": "chain_differs", "level": t["level"], "place": place, "scope": "children|%s|%s" % (t["level"], place), "part": "children", "counted": len(kids), "expected": expected,
                         "status": st, "complete": complete, "diffs": diffs, "established": rd != "agreed" and all(reading(x) != "agreed" for x in kids), "reading": rd, "shas": []})
    return rows


def items(d, db):
    import disc
    out = []
    for r in table(d, db):
        if r["status"] != "differs":
            continue
        det = {"place": r["place"], "level": r["level"], "compared": r.get("part", "the total itself"), "pieces_counted": r.get("counted"), "pieces_expected": r.get("expected"),
               "differences": r["diffs"], "total_read_by": r["reading"]}
        out.append(disc.item(r["election"], r["kind"], r["scope"], det, "Established" if r["established"] else "Preliminary", r["shas"]))
    return out


def confirm_total(d, election, level, state, lga, ward, by):
    import reader
    by = (by or "").strip()[:40]
    state, lga, ward = R.clean(state or ""), R.clean(lga or ""), R.clean(ward or "")
    if not by:
        raise SystemExit("--by NAME is needed so the confirmation can be traced.")
    db = reader.open_db(d)
    try:
        a = db.execute("SELECT * FROM agg_reads WHERE election=? AND level=? AND state=? AND lga=? AND ward=?", (election, level, state, lga, ward)).fetchone()
        if not a:
            raise SystemExit("No AI reading is recorded for that place.")
        db.execute("UPDATE agg_reads SET reading='confirmed', updated_at=? WHERE election=? AND level=? AND state=? AND lga=? AND ward=?", (inv.now(), election, level, state, lga, ward))
        inv.event(db, "figures_confirmed", "The %s total for %s was compared with the form by %s and confirmed." % (level, " / ".join(x for x in (state, lga, ward) if x) or "the nation", by), author="system")
        db.commit()
    finally:
        db.close()
    import disc
    disc.refresh(d)


def main(argv=None):
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    sub = ap.add_subparsers(dest="cmd", required=True)
    c = sub.add_parser("check"); c.add_argument("dir"); c.add_argument("--election")
    t = sub.add_parser("confirm-total"); t.add_argument("dir"); t.add_argument("--election", required=True); t.add_argument("--level", required=True, choices=R.LEVELS)
    t.add_argument("--state", default=""); t.add_argument("--lga", default=""); t.add_argument("--ward", default=""); t.add_argument("--by", required=True)
    a = ap.parse_args(argv)
    if a.cmd == "check":
        import reader
        db = reader.open_db(a.dir)
        try:
            for r in table(a.dir, db, a.election):
                print("%s | %s %s | %s | %s of %s counted | %s" % (r["election"], r["level"], r["place"], r.get("part", "total"), r.get("counted", "-"), r.get("expected") or "?", r["status"]))
        finally:
            db.close()
    else:
        confirm_total(a.dir, a.election, a.level, a.state, a.lga, a.ward, a.by)
        print("recorded")
    return 0


if __name__ == "__main__":
    sys.exit(main())
