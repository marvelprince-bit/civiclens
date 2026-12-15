"""Agent `gaps`: the register of what cannot be checked, after Testigo Digital's "auditability gaps" and "no comparator" labels and its A to E transparency scale.

For every polling unit in INEC's list, per election, the links CivicLens holds: a witness photo of the posted form, a form uploaded by INEC and read, INEC figures
loaded, a certified true copy entered for the audit, and the collated ward total the unit feeds into. A comparison that lacks one side is labelled
"no comparator"; a chain that is broken is an open gap until a document closes it. Gaps are never closed by assumption.

Grades per area (ward, LGA, state) and for the country:
  A  every unit has an uploaded form read, at least 10% also have a posted-form photo or a certified copy, and every collated total is reproduced within bounds
  B  at least 95% of units have an uploaded form read, and every collated total checked is reproduced within bounds
  C  at least 80% of units have an uploaded form read, or no collated total to compare with
  D  under 80%, or a collated total that cannot be reconciled with the forms
  E  no unit-level document for the area
As Testigo Digital stresses for its own scale: D or E does not mean an irregularity. It means the result cannot be independently reconstructed with the
evidence available. Output: public/agents/gaps_<election>.json.
"""
import json
import os

import agents as A
import ag_collation as COL
import ag_crosscheck as XC
import investigator as inv


def grade(n_units, uploaded, witnessed, contradicted, has_total):
    if n_units == 0 or (uploaded == 0 and witnessed == 0):
        return "E"
    cov = uploaded / n_units
    if contradicted or cov < 0.80:
        return "D"
    if not has_total:
        return "C"
    if cov >= 1.0 and witnessed / n_units >= 0.10:
        return "A"
    if cov >= 0.95:
        return "B"
    return "C"


def gaps(d, db, env):
    try:
        import tabulate as TB
        db.executescript(TB.TSCHEMA)
        up = {(r["election"], r["pu_code"]) for r in TB.tally(db)}
    except Exception:
        up = set()
    wit = {(r["election"], r["pu_code"]) for r in A.readings(db)}
    caps = {(r[0], r[1]) for r in db.execute("SELECT s.election, s.pu_code FROM captures c JOIN submissions s ON s.id=c.submission_id")}
    inec = set(XC.latest_inec(db))
    contradicted = set()
    for (k,) in db.execute("SELECT key FROM agent_published WHERE key LIKE 'col:%' OR key LIKE 'tab:%'"):
        p = k.split(":")
        contradicted.add((p[1], p[2], p[3], p[4], p[5]))
    aggs = COL.latest_aggs(db) or []
    totals = {(g["election"], g["level"], g["state"], g["lga"], g["ward"]) for g in aggs}
    elections = sorted({e for e, _ in up | caps | inec} | {g[0] for g in totals})
    res = {}
    for el in elections:
        units = COL.unit_areas(db, el)
        if not units:
            continue
        ctc = set()
        p = os.path.join(d, "public", "agents", "rla", "ctc_%s.csv" % el)
        if os.path.exists(p):
            import csv
            ctc = {r["code"] for r in csv.DictReader(open(p, encoding="utf-8-sig"))}
        open_gaps, groups = [], {}
        for code, a in sorted(units.items()):
            has = {"uploaded_form_read": (el, code) in up, "posted_form_photo": (el, code) in caps, "posted_form_read": (el, code) in wit,
                   "inec_figures": (el, code) in inec, "certified_copy": code in ctc,
                   "ward_total": (el, "ward", a[0], a[1], a[2]) in totals}
            if not has["uploaded_form_read"] and not has["inec_figures"]:
                open_gaps.append({"pu_code": code, "gap": "no document from INEC for this unit"})
            if has["posted_form_read"] and not (has["uploaded_form_read"] or has["inec_figures"] or has["certified_copy"]):
                open_gaps.append({"pu_code": code, "gap": "no comparator: a posted-form photo with no INEC document to compare it with"})
            if (has["uploaded_form_read"] or has["inec_figures"]) and not has["ward_total"]:
                open_gaps.append({"pu_code": code, "gap": "no comparator: no collated ward total loaded for the unit's ward"})
            for lvl, key in (("ward", (a[0], a[1], a[2])), ("lga", (a[0], a[1], "")), ("state", (a[0], "", "")), ("national", ("", "", ""))):
                g = groups.setdefault((lvl,) + key, {"units": 0, "uploaded": 0, "witnessed": 0})
                g["units"] += 1
                g["uploaded"] += has["uploaded_form_read"] or has["inec_figures"]
                g["witnessed"] += has["posted_form_read"] or has["certified_copy"]
        areas = []
        for (lvl, st, lga, ward), g in sorted(groups.items()):
            agg_key = (el, lvl, st if lvl != "national" else "", lga, ward)
            con = any(c[0] == el and c[1] == lvl and c[2] == agg_key[2] and c[3] == lga and c[4] == ward for c in contradicted)
            has_total = any(t[0] == el and t[1] == lvl and t[2].upper() == (agg_key[2] or "").upper() and t[3].upper() == lga.upper() and t[4].upper() == ward.upper()
                            for t in totals) if lvl != "national" else any(t[0] == el and t[1] == "national" for t in totals)
            areas.append({"level": lvl, "state": st, "lga": lga, "ward": ward, **g, "collated_total_loaded": has_total, "collated_total_contradicted": con,
                          "grade": grade(g["units"], g["uploaded"], g["witnessed"], con, has_total)})
        nat = [a for a in areas if a["level"] == "national"]
        out = {"generated_at": inv.now(), "election": el, "national_grade": nat[0]["grade"] if nat else None, "open_gaps": open_gaps[:20000],
               "open_gap_count": len(open_gaps), "areas": areas, "scale": __doc__.split("Grades per area")[1].split("Output:")[0].strip()}
        A.write_public(d, "gaps_%s.json" % el, out)
        res[el] = {"grade": out["national_grade"], "open_gaps": len(open_gaps)}
    return res
