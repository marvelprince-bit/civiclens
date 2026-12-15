#!/usr/bin/env python3
"""CivicLens register audit 0.1: pre-election checks on voter register aggregates by LGA.

Input CSV columns: state,lga,registered_prev,added,removed,registered_now
Optional columns:  deceased_removed, adult_pop
Standard library only. Flags are review leads, not fraud findings.

    python register_audit.py audit register.csv --label "..." --out register_report.json
    python register_audit.py audit register.csv --years 3.5 --adult-death-rate 0.008   # enables mortality benchmark
    python register_audit.py demo register_demo.csv
"""
import argparse
import csv
import hashlib
import json
import random
import statistics
import sys
from collections import defaultdict

from ec8a_audit import canonical, sha256_file

SCHEMA = "civiclens-register-0.1"
REQUIRED = ["state", "lga", "registered_prev", "added", "removed", "registered_now"]
CHECKS = {
    "R1": "Previous register + additions - removals does not equal current register",
    "R2": "Registered voters exceed projected adult population",
    "R3": "Register growth is an extreme outlier within the state",
    "R4": "Registered-to-adult-population ratio is an extreme outlier nationally",
}
ALT = {
    "R1": ("Boundary changes, transfers between LGAs, or category definitions that differ from the columns supplied.", "INEC reconciliation table with transfers shown."),
    "R2": ("Projection is out of date or undercounts a fast-growing area; migration.", "Latest population estimate and its method."),
    "R3": ("Real settlement growth, new polling units, registration drives, displaced populations returning.", "Registration centre records and unit allocation documents for the LGA."),
    "R4": ("Population projection error for that LGA.", "Alternative population estimates (NPC, WorldPop)."),
}


def mad_z(values, x):
    med = statistics.median(values)
    mad = statistics.median(abs(v - med) for v in values)
    if mad == 0:
        return 0.0
    return (x - med) / (1.4826 * mad)


def _int(s):
    t = str(s).strip().replace(",", "")
    if not t.isdigit():
        raise ValueError(s)
    return int(t)


def load(path):
    rows, errors = [], []
    with open(path, newline="", encoding="utf-8-sig") as fh:
        rd = csv.DictReader(fh)
        miss = [c for c in REQUIRED if c not in (rd.fieldnames or [])]
        if miss:
            raise ValueError("missing columns %s" % miss)
        for n, r in enumerate(rd, start=2):
            try:
                d = {k: _int(r[k]) for k in REQUIRED[2:]}
                d["state"], d["lga"] = r["state"].strip(), r["lga"].strip()
                if not d["state"] or not d["lga"] or d["registered_prev"] == 0:
                    raise ValueError("empty name or zero base")
                for k in ("deceased_removed", "adult_pop"):
                    v = (r.get(k) or "").strip()
                    d[k] = _int(v) if v else None
                rows.append(d)
            except (ValueError, KeyError) as e:
                errors.append({"row": n, "reason": str(e)})
    return rows, errors


def audit(rows, errors, label, input_sha, years=None, death_rate=None, z_cut=4.0, min_group=8):
    flags = defaultdict(list)
    growth = [(r["registered_now"] - r["registered_prev"]) / r["registered_prev"] for r in rows]
    by_state = defaultdict(list)
    for i, r in enumerate(rows):
        by_state[r["state"]].append(i)
    for i, r in enumerate(rows):
        if r["registered_prev"] + r["added"] - r["removed"] != r["registered_now"]:
            flags[i].append(("R1", "off by %d" % (r["registered_prev"] + r["added"] - r["removed"] - r["registered_now"])))
        if r["adult_pop"] and r["registered_now"] > r["adult_pop"]:
            flags[i].append(("R2", "registered %d > adult population %d" % (r["registered_now"], r["adult_pop"])))
    # Deviation from the state median, scaled by a national robust spread. Estimating the spread within a
    # state of 10 to 20 LGAs gives fat tails and false flags; the national pool is stable.
    dev = {}
    for st, idx in by_state.items():
        med = statistics.median(growth[j] for j in idx)
        for i in idx:
            dev[i] = growth[i] - med
    nat_mad = statistics.median(abs(v) for v in dev.values()) if dev else 0
    if nat_mad > 0:
        for i, v in dev.items():
            z = v / (1.4826 * nat_mad)
            if z > z_cut:
                flags[i].append(("R3", "growth %.1f%%, %.1f robust SD above state median" % (100 * growth[i], z)))
    cov_idx = [i for i, r in enumerate(rows) if r["adult_pop"]]
    if len(cov_idx) >= min_group:
        cov = {i: rows[i]["registered_now"] / rows[i]["adult_pop"] for i in cov_idx}
        vals = list(cov.values())
        for i in cov_idx:
            z = mad_z(vals, cov[i])
            if z > z_cut:
                flags[i].append(("R4", "coverage %.2f, robust z %.1f" % (cov[i], z)))
    tot = {k: sum(r[k] for r in rows) for k in ("registered_prev", "added", "removed", "registered_now")}
    national = {"totals": tot, "roll_forward_gap": tot["registered_prev"] + tot["added"] - tot["removed"] - tot["registered_now"]}
    dec = [r["deceased_removed"] for r in rows if r["deceased_removed"] is not None]
    if dec and years and death_rate:
        exp = sum(r["registered_prev"] for r in rows if r["deceased_removed"] is not None) * years * death_rate
        national["mortality_benchmark"] = {
            "deceased_removed": sum(dec), "expected_deaths_among_registrants": round(exp),
            "ratio": round(sum(dec) / exp, 4) if exp else None,
            "assumptions": {"years": years, "annual_adult_death_rate": death_rate},
            "note": "The expected figure rests on the stated rate, which is an assumption; use a demographer's age-adjusted figure. "
                    "Low removal may reflect slow death reporting, not manipulation."}
    counts = defaultdict(int)
    for items in flags.values():
        for c in {c for c, _ in items}:
            counts[c] += 1
    listed = [{"state": rows[i]["state"], "lga": rows[i]["lga"], "codes": sorted({c for c, _ in it}),
               "details": [d for _, d in it]} for i, it in sorted(flags.items())]
    queue = [{"code": c, "description": CHECKS[c], "lgas": n, "status": "REVIEW REQUIRED",
              "alternative_explanation": ALT[c][0], "required_evidence": ALT[c][1],
              "publication": "Descriptive aggregate only; no fraud determination"} for c, n in sorted(counts.items())]
    rep = {"schema": SCHEMA, "dataset": label, "input_sha256": input_sha,
           "config": {"robust_z_cut": z_cut, "min_group": min_group, "years": years, "adult_death_rate": death_rate},
           "coverage": {"lgas_loaded": len(rows), "rows_rejected": len(errors), "rejected_rows": errors[:200],
                        "lgas_with_adult_pop": len(cov_idx), "lgas_with_deceased_count": len(dec)},
           "national": national, "check_counts": {c: counts.get(c, 0) for c in CHECKS},
           "flagged_lgas": listed, "review_queue": queue,
           "cannot_detect": ["Duplicate or fictitious individual records that do not move LGA-level aggregates.",
                             "Records inflated in step with real population growth.",
                             "Anything below LGA level; request ward and polling-unit aggregates.",
                             "Whether any individual registrant is eligible; this tool never looks at individuals."],
           "interpretation": "Outliers are leads for requesting documents, not findings of wrongdoing."}
    rep["sha256"] = hashlib.sha256(canonical(rep).encode("utf-8")).hexdigest()
    return rep


def make_demo(path, seed=7, plant=True):
    rng = random.Random(seed)
    rows = []
    for s in range(1, 37):
        for l in range(rng.randint(10, 30)):
            prev = rng.randint(40_000, 400_000)
            g = rng.gauss(0.11, 0.02)
            cov = rng.gauss(0.85, 0.05)
            planted = plant and rng.random() < 0.015
            if planted:
                g += 0.25
            now = int(prev * (1 + g))
            removed = int(prev * rng.uniform(0.01, 0.03))
            rows.append([f"STATE{s:02d}", f"LGA{s:02d}_{l:02d}", prev, now - prev + removed, removed, now,
                         int(removed * 0.0004), int(prev * 1.11 / cov)])
    with open(path, "w", newline="") as fh:
        w = csv.writer(fh)
        w.writerow(REQUIRED + ["deceased_removed", "adult_pop"])
        w.writerows(rows)


def main(argv=None):
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    sub = ap.add_subparsers(dest="cmd", required=True)
    a = sub.add_parser("audit"); a.add_argument("csv"); a.add_argument("--label", default="UNLABELLED")
    a.add_argument("--out", default="register_report.json")
    a.add_argument("--years", type=float); a.add_argument("--adult-death-rate", type=float)
    d = sub.add_parser("demo"); d.add_argument("out")
    args = ap.parse_args(argv)
    if args.cmd == "demo":
        make_demo(args.out)
        print("Wrote SYNTHETIC demo register to", args.out)
        return 0
    rows, errors = load(args.csv)
    if not rows:
        print("No valid rows", file=sys.stderr)
        return 2
    rep = audit(rows, errors, args.label, sha256_file(args.csv), args.years, args.adult_death_rate)
    with open(args.out, "w", encoding="utf-8") as fh:
        json.dump(rep, fh, indent=2)
    print("%d LGAs, %d rejected, flags %s. SHA-256 %s" % (len(rows), len(errors), rep["check_counts"], rep["sha256"]))
    return 0


if __name__ == "__main__":
    sys.exit(main())
