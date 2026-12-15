"""Agent `coverage`: what a parallel-vote-tabulation team's statisticians and dispatchers did, done automatically. It never estimates who got how many votes.

1. Coverage: for each election and each state, how many polling units in INEC's list have at least one witness photo, and the share of registered voters they hold.
2. A random sample, drawn once per election, stratified by state in proportion to the number of units. The seed is published with the method, so anyone can redraw it
   and see it was not chosen by hand. The units of the sample still without a photo are published as "photos needed here" (public/agents/needed_<election>.csv),
   for the operator's call to witnesses.
3. The rate of failed arithmetic checks among sampled units that have a machine-read photo, with its 95% range (Wilson). Because the sample is random, that rate
   describes all units in the list, not only those someone chose to photograph. Units photographed outside the sample are counted separately and labelled as not random.
   The rate is published (once a day at most) only after the AI accuracy gate is passed and at least `min_sample_reads` sampled units are read.
Config: "agents": {"coverage": {"sample_size": 1500, "min_sample_reads": 30, "seed": "optional text; default: election name and the day the sample is drawn"}}
"""
import csv
import hashlib
import io
import json
import math

import agents as A
import autoread as AR
import ag_collation as COL
import capture as CP
import investigator as inv

SSCHEMA = """
CREATE TABLE IF NOT EXISTS coverage_sample(election TEXT, pu_code TEXT, state TEXT, seed TEXT, drawn_at TEXT, PRIMARY KEY(election, pu_code));
CREATE TRIGGER IF NOT EXISTS coverage_sample_no_update BEFORE UPDATE ON coverage_sample BEGIN SELECT RAISE(ABORT,'the sample is fixed once drawn'); END;
CREATE TRIGGER IF NOT EXISTS coverage_sample_no_delete BEFORE DELETE ON coverage_sample BEGIN SELECT RAISE(ABORT,'the sample is fixed once drawn'); END;
"""


def wilson(k, n, z=1.959964):
    if n == 0:
        return None, None
    p = k / n
    den = 1 + z * z / n
    c = (p + z * z / (2 * n)) / den
    h = z * math.sqrt(p * (1 - p) / n + z * z / (4 * n * n)) / den
    return max(0.0, c - h), min(1.0, c + h)


def draw(units, size, seed):
    """Stratified by state, proportional to unit counts (largest remainder), ordered within each state by SHA-256(seed + unit code)."""
    by = {}
    for code, a in units.items():
        by.setdefault(a[0], []).append(code)
    total = len(units)
    size = min(size, total)
    quota = {s: size * len(v) / total for s, v in by.items()}
    alloc = {s: int(q) for s, q in quota.items()}
    for s in sorted(quota, key=lambda s: (-(quota[s] - alloc[s]), s))[: size - sum(alloc.values())]:
        alloc[s] += 1
    out = []
    for s, codes in sorted(by.items()):
        codes.sort(key=lambda c: hashlib.sha256((seed + "|" + c).encode()).hexdigest())
        out += [(c, s) for c in codes[: alloc[s]]]
    return out


def _failed(r, parties):
    form = {"words": r.get("words") or {}, "parties_printed": r.get("parties_printed") or []}
    return any(c["status"] == "fails" for c in AR.checks({k: {"FIGURE": v} for k, v in r["values"].items()}, parties, form))


def coverage(d, db, env):
    db.executescript(SSCHEMA)
    c = A.acfg(d, "coverage")
    parties = (A.config(d).get("ai_reader") or {}).get("parties") or AR.DEFAULT_PARTIES
    gate = A.gate_ok(d)
    elections = sorted(set(CP.cfg(d)["elections"]) | {r[0] for r in db.execute("SELECT DISTINCT election FROM submissions WHERE election IS NOT NULL")})
    q = A.quarantined(db)
    summary = {}
    for el in elections:
        units = COL.unit_areas(db, el)
        if not units:
            continue
        photographed = {r[0] for r in db.execute("SELECT s.pu_code FROM captures c JOIN submissions s ON s.id=c.submission_id WHERE s.election=? AND s.id NOT IN (%s)"
                                                    % (",".join(str(x) for x in q) or "0"), (el,))}
        if not db.execute("SELECT 1 FROM coverage_sample WHERE election=?", (el,)).fetchone():
            seed = c.get("seed") or "civiclens|%s|%s" % (el, inv.now()[:10])
            pick = draw(units, int(c.get("sample_size", 1500)), seed)
            A.write_public(d, "sample_frame_%s.csv" % el, "code,state\n" + "".join("%s,%s\n" % (code, a[0]) for code, a in sorted(units.items())))
            at = inv.now()
            db.executemany("INSERT INTO coverage_sample VALUES(?,?,?,?,?)", [(el, code, s, seed, at) for code, s in pick])
            A.publish(db, d, "coverage", "sample:%s" % el, "sample_drawn",
                      "Random sample for %s: %d polling units drawn from INEC's list of %d, stratified by state in proportion to the number of units. Seed: \"%s\"; each state's units "
                      "are ordered by SHA-256 of the seed, a bar and the unit code, and the first ones taken (method in public/agents/coverage_%s.json), so anyone can redraw it. %s."
                      % (el, len(pick), len(units), seed, el, A.NOT_CAUSE.capitalize()))
        sample = {r[0]: r[1] for r in db.execute("SELECT pu_code, state FROM coverage_sample WHERE election=?", (el,))}
        seed = db.execute("SELECT seed FROM coverage_sample WHERE election=? LIMIT 1", (el,)).fetchone()[0]
        reads = {}
        for r in A.readings(db, el):
            reads.setdefault(r["pu_code"], []).append(r)
        def failed_unit(code):
            return any(_failed(r, parties) for r in reads[code])
        s_read = [u for u in sample if u in reads]
        s_fail = [u for u in s_read if failed_unit(u)]
        o_read = [u for u in reads if u not in sample and u in units]
        o_fail = [u for u in o_read if failed_unit(u)]
        lo, hi = wilson(len(s_fail), len(s_read))
        size = len(sample)
        response = len(s_read) / size if size else 0.0
        worst_lo = len(s_fail) / size if size else None                       # every sampled unit without a reading passes
        worst_hi = (len(s_fail) + size - len(s_read)) / size if size else None  # every sampled unit without a reading fails
        states = {}
        for code, a in units.items():
            s = states.setdefault(a[0], {"units": 0, "photographed": 0, "registered": 0, "registered_photographed": 0, "sample": 0, "sample_photographed": 0})
            s["units"] += 1; s["registered"] += a[3] or 0
            if code in photographed:
                s["photographed"] += 1; s["registered_photographed"] += a[3] or 0
            if code in sample:
                s["sample"] += 1; s["sample_photographed"] += code in photographed
        res = {"election": el, "generated_at": inv.now(), "units_in_list": len(units), "units_photographed": len(photographed & set(units)),
               "sample": {"size": len(sample), "seed": seed, "method": "stratified by state, proportional to unit counts (largest remainder); within a state, units ordered by SHA-256(seed + '|' + unit code)",
                          "photographed": len([u for u in sample if u in photographed]), "machine_read": len(s_read), "with_a_failed_check": len(s_fail),
                          "rate": (len(s_fail) / len(s_read)) if s_read else None, "rate_95_range": [lo, hi],
                          "response_rate": round(response, 4), "worst_case_bounds_whatever_the_missing_units_show": [worst_lo, worst_hi],
                          "nonresponse_note": "The 95% range assumes the sampled units without a reading are like those with one. Photos may be missing for reasons linked to "
                                              "the result (insecurity, intimidation), so the worst-case bounds, which make no assumption, are always given beside it."},
               "outside_sample_not_random": {"machine_read": len(o_read), "with_a_failed_check": len(o_fail)},
               "accuracy_gate_passed": gate, "by_state": states,
               "note": "Counts of arithmetic checks on result forms; not an estimate of votes, and not a statement about cause."}
        A.write_public(d, "coverage_%s.json" % el, res)
        out = io.StringIO(); w = csv.writer(out)
        w.writerow(["state", "lga", "ward", "pu_code"])
        for code in sorted(sample, key=lambda x: (units.get(x, ("",))[0], x)):
            if code not in photographed:
                a = units.get(code, ("", "", "", None)); w.writerow([a[0], a[1], a[2], code])
        A.write_public(d, "needed_%s.csv" % el, out.getvalue())
        if gate and len(s_read) >= int(c.get("min_sample_reads", 30)) and response >= float(c.get("min_response", 0.8)):
            A.publish(db, d, "coverage", "rate:%s:%s" % (el, inv.now()[:10]), "sample_rate",
                      "%s, random sample of %d polling units, %d (%.0f%%) with a machine-read witness photo: %d of them (%.1f%%) have at least one arithmetic check on the form that fails; "
                      "95%% range %.1f%% to %.1f%% if the units without a photo are like those with one. With no assumption about the %d units without a photo, the rate for the "
                      "whole sample lies between %.1f%% and %.1f%%. Counts of checks, not of votes; %s."
                      % (el, size, len(s_read), 100 * response, len(s_fail), 100.0 * len(s_fail) / len(s_read), 100 * lo, 100 * hi, size - len(s_read), 100 * worst_lo, 100 * worst_hi, A.NOT_CAUSE))
        summary[el] = {"units": len(units), "photographed": res["units_photographed"], "sample_read": len(s_read), "sample_failed": len(s_fail)}
    import contests
    contests.write(d)
    return summary
