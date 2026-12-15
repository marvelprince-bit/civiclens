#!/usr/bin/env python3
"""CivicLens key dates 0.1: election days, the register date, declarations, petition filings, and the legal deadlines that follow from them.

    python dates.py load DIR FILE.csv [--election NAME]
    python dates.py show DIR [--today YYYY-MM-DD]

CSV columns: election, kind, area, on_date, source_name, source_url, confirmed, note, document
  kind: election_day, register_final, petition_filed, tribunal_judgment, other
  area: what it applies to, for example 'Presidential' or 'Governorship, Lagos' or the name of the tribunal.   on_date: YYYY-MM-DD.   confirmed: yes if checked against INEC or the court's own notice.
For petition_filed give the tribunal or court in area and the date it was filed (a public court record). No names of petitioners are kept here; the link points to the record.

Computed deadlines (clearly labelled computed): from each INEC declaration loaded with declared.py, and from each petition filed and judgment delivered, CivicLens counts calendar days
by the rules in RULES below. The count is plain arithmetic, starting the day after the event. Courts count time in their own ways (public holidays, how the day of the event is treated), so a
lawyer must confirm any date before anyone relies on it. The rules are cited so a lawyer can check them in one place.
"""
import argparse
import json
import sys
from datetime import date, datetime, timedelta

import investigator as inv
import results as R
import versioned as V

KINDS = {"election_day": "Election day", "register_final": "Final voter register due", "petition_filed": "Election petition filed", "tribunal_judgment": "Tribunal judgment delivered", "other": "Other"}
CONSTITUTION = "Constitution of the Federal Republic of Nigeria 1999 (as amended)"
RULES = {
    "petition_deadline": {"from": "declaration", "days": 21, "what": "Last day to file an election petition", "cite": CONSTITUTION + ", s.285(5): within 21 days after the date of the declaration of result"},
    "tribunal_judgment_deadline": {"from": "petition_filed", "days": 180, "what": "Last day for the tribunal to deliver judgment", "cite": CONSTITUTION + ", s.285(6): within 180 days from the date of filing the petition"},
    "appeal_notice": {"from": "tribunal_judgment", "days": 21, "what": "Notice of appeal from the tribunal", "cite": "Election Judicial Proceedings Practice Directions 2022 (as reported; check the current direction): within 21 days"},
    "appeal_deadline": {"from": "tribunal_judgment", "days": 60, "what": "Last day for the appeal to be heard and decided", "cite": CONSTITUTION + ", s.285(7): within 60 days from the date of delivery of the tribunal's judgment"},
}
KEYS = ("election", "kind", "area")
VALS = ("on_date", "source_name", "source_url", "confirmed", "note")


def parse_day(s):
    try:
        return datetime.strptime((s or "").strip(), "%Y-%m-%d").date()
    except ValueError:
        raise ValueError("on_date must be a real date like 2027-01-16")


def parse_row(raw, default_election):
    g = lambda k: (raw.get(k) or "").strip()
    kind = g("kind").lower()
    if kind not in KINDS:
        raise ValueError("kind must be one of %s" % ", ".join(KINDS))
    el = R.clean(g("election") or default_election or "", 60)
    area = V.txt(g("area"), 100)
    if not el or not area:
        raise ValueError("election and area are needed")
    conf = g("confirmed").lower() or "no"
    if conf not in ("yes", "no"):
        raise ValueError("confirmed must be yes or no")
    return {"election": el, "kind": kind, "area": area, "on_date": parse_day(g("on_date")).isoformat(), "source_name": V.txt(g("source_name"), 80), "source_url": V.link(g("source_url")),
            "confirmed": conf, "note": V.txt(g("note"), 200), "document": g("document")}


def _desc(r, cur):
    return "The date for %s (%s, %s) changed from %s to %s." % (KINDS[r["kind"]].lower(), r["election"], r["area"], cur["on_date"], r["on_date"])


SPEC = V.Spec("key_dates", "key_dates", KEYS, VALS, (), V.schema_for("key_dates", KEYS, VALS), "key_dates.csv", "Election days, register date, petition filings and judgments, with sources. Computed deadlines are shown on the site, not stored.",
              "dates_new", "dates_changed", "dates_loaded", "Key dates", _desc)


def load(d, path, election=None, base=None, publish=True):
    return V.load(d, path, SPEC, parse_row, election, base, publish)


def timeline(d, today=None):
    """Stored dates plus computed deadlines, soonest first, with days left from today."""
    today = today or date.today()
    items = []
    for r in V.read(d, SPEC):
        items.append({"election": r["election"], "kind": r["kind"], "label": KINDS[r["kind"]], "area": r["area"], "on": parse_day(r["on_date"]), "computed": False, "confirmed": r["confirmed"] == "yes",
                      "source_name": r["source_name"], "source_url": r["source_url"], "note": r["note"], "cite": ""})
        if r["kind"] in ("petition_filed", "tribunal_judgment"):
            for k, rule in RULES.items():
                if rule["from"] == r["kind"]:
                    items.append(_calc(k, rule, r["election"], r["area"], parse_day(r["on_date"]), "the date the %s on %s" % ("petition was filed" if r["kind"] == "petition_filed" else "judgment was delivered", r["on_date"])))
    try:
        import declared
        for x in declared.read(d):
            if x["level"] in ("national", "state", "lga"):
                rule = RULES["petition_deadline"]
                items.append(_calc("petition_deadline", rule, x["election"], "%s, %s" % (x["office"], x["state"] or "national"), parse_day(x["declared_at"][:10]),
                                   "INEC's declaration on %s" % x["declared_at"][:10]))
    except Exception:
        pass
    for it in items:
        it["days_left"] = (it["on"] - today).days
    return sorted(items, key=lambda i: (i["on"], i["label"], i["area"]))


def _calc(k, rule, election, area, start, basis):
    return {"election": election, "kind": k, "label": rule["what"], "area": area, "on": start + timedelta(days=rule["days"]), "computed": True, "confirmed": False, "source_name": "Computed by CivicLens",
            "source_url": "", "note": "%d days after %s. Counted as calendar days from the day after. A lawyer must confirm the date." % (rule["days"], basis), "cite": rule["cite"]}


def main(argv=None):
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    sub = ap.add_subparsers(dest="cmd", required=True)
    l = sub.add_parser("load"); l.add_argument("dir"); l.add_argument("file"); l.add_argument("--election")
    s = sub.add_parser("show"); s.add_argument("dir"); s.add_argument("--today")
    a = ap.parse_args(argv)
    if a.cmd == "load":
        print(json.dumps(load(a.dir, a.file, a.election), indent=1))
    else:
        for it in timeline(a.dir, parse_day(a.today) if a.today else None):
            print("%s | %s | %s | %s | %s days | %s" % (it["on"], it["label"], it["area"], it["election"], it["days_left"], "computed" if it["computed"] else ("confirmed" if it["confirmed"] else "not confirmed")))
    return 0


if __name__ == "__main__":
    sys.exit(main())
