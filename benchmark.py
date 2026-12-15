#!/usr/bin/env python3
"""Benchmark 0.1: measure what CivicLens gets right and wrong against answers a person has checked, and against irregularities known in advance.

    python benchmark.py reading DIR TRUTH.csv [--election NAME] [--publish]
    python benchmark.py rediscovery DIR KNOWN.csv [--election NAME] [--publish]
    python benchmark.py blind-make OUTDIR [--n 6000] [--seed N] [--fraction 0.02]
    python benchmark.py blind-score DIR SEALED_KEY.json FLAGGED.csv

reading:       TRUTH.csv has pu_code plus any of registered, accredited, valid, rejected, votes_cast and one column per party, typed by a person from the paper form (two people, ideally).
               The tool compares what the AI read (every pass, from the ledger) with that truth and reports, per field and in total: exact-match rate with a 95% interval, how often the two
               passes agreed and were WRONG (the dangerous case), how often a wrong reading was caught because the passes disagreed, forms not read at all, tokens and time per form.
rediscovery:   KNOWN.csv has pu_code (or scope), kind: irregularities documented by someone else (an observer, a court, a report). The tool reports, per kind, how many of them CivicLens's
               discrepancy list also contains, and how many of its other items were not on the list. Items missing from KNOWN.csv are not necessarily errors; they are listed for a person to look at.
blind-make:    writes a synthetic election dataset (dataset.csv) with hidden manipulations and a sealed key. Only a fingerprint of the key goes with the dataset. Give the dataset to the system under
               test; keep the key with someone else.
blind-score:   compares a list of flagged polling unit codes with the sealed key, checks the key against its fingerprint, and reports recall and precision per manipulation type.
Nothing is combined into one overall detection percentage. Every rate is shown with how many cases it rests on.
"""
import argparse
import csv
import hashlib
import json
import math
import os
import random
import sys
from collections import defaultdict

import investigator as inv
import reader as RD
import results as R

FIELDS = ("registered", "accredited", "valid", "rejected", "votes_cast")


def wilson(k, n, z=1.96):
    if n == 0:
        return None
    p = k / n
    den = 1 + z * z / n
    cen = (p + z * z / (2 * n)) / den
    half = z * math.sqrt(p * (1 - p) / n + z * z / (4 * n * n)) / den
    return [round(100 * max(0.0, cen - half), 1), round(100 * min(1.0, cen + half), 1)]


def rate(k, n):
    return {"k": k, "n": n, "percent": round(100.0 * k / n, 1) if n else None, "interval95": wilson(k, n)}


def _int(x):
    try:
        return int(str(x).replace(",", "").strip())
    except (TypeError, ValueError):
        return None


def read_truth(path):
    with open(path, "r", encoding="utf-8-sig", newline="") as fh:
        rows = list(csv.DictReader(fh))
    out = {}
    for r in rows:
        code = RD.norm_code(r.get("pu_code"))
        if not code:
            continue
        t = {}
        for k, v in r.items():
            if k and k != "pu_code" and _int(v) is not None:
                t[k.strip().lower() if k.strip().lower() in FIELDS else k.strip().upper()] = _int(v)
        out[code] = t
    return out


def reading(d, truth_path, election=None):
    truth = read_truth(truth_path)
    db = RD.open_db(d)
    try:
        q = "SELECT * FROM form_reads" + (" WHERE election=?" if election else "")
        reads = defaultdict(list)
        for r in db.execute(q, (election,) if election else ()).fetchall():
            code = RD.norm_code(r["pu_code"])
            if code in truth:
                reads[(r["election"], code, r["form_sha256"])].append(dict(r))
        status = {(r["election"], RD.norm_code(r["pu_code"]), r["form_sha256"]): r["reading"] for r in db.execute("SELECT * FROM form_status").fetchall()}
        per_field = defaultdict(lambda: [0, 0])
        forms = {"truth_forms": len(truth), "with_any_read": 0, "not_read": 0, "agreed": 0, "agreed_and_all_correct": 0, "agreed_but_wrong": 0, "disagreed": 0, "disagreed_and_would_have_been_wrong": 0,
                 "unreadable_or_other": 0}
        tok_in = tok_out = n_reads = 0
        covered = set()
        for (el, code, sha), rs in reads.items():
            covered.add(code)
            ok = [x for x in rs if x["ok"] and x["json"]]
            for x in rs:
                tok_in += x["tokens_in"] or 0
                tok_out += x["tokens_out"] or 0
                n_reads += 1
            stt = status.get((el, code, sha))
            t = truth[code]
            if not ok:
                forms["unreadable_or_other"] += 1
                continue
            js = [json.loads(x["json"]) for x in ok]
            first = js[0]
            vals = dict(first["figures"])
            vals.update(first["parties"])
            correct_all = True
            for k, tv in t.items():
                got = vals.get(k)
                per_field[k][1] += 1
                if got == tv:
                    per_field[k][0] += 1
                else:
                    correct_all = False
            if stt == "agreed":
                forms["agreed"] += 1
                forms["agreed_and_all_correct" if correct_all else "agreed_but_wrong"] += 1
            elif stt == "disagree":
                forms["disagreed"] += 1
                if not correct_all:
                    forms["disagreed_and_would_have_been_wrong"] += 1
            elif stt in ("unreadable", "other_form"):
                forms["unreadable_or_other"] += 1
        forms["with_any_read"] = len(covered)
        forms["not_read"] = len(truth) - len(covered)
        ms = db.execute("SELECT AVG(ms) a, COUNT(*) n FROM provider_calls WHERE ok=1").fetchone() if db.execute("SELECT name FROM sqlite_master WHERE name='provider_calls'").fetchone() else None
    finally:
        db.close()
    a = forms["agreed"]
    out = {"kind": "reading", "election": election, "generated_at": inv.now(), "forms": forms,
           "agreed_but_wrong_rate": rate(forms["agreed_but_wrong"], a),
           "wrong_readings_caught_by_disagreement": rate(forms["disagreed_and_would_have_been_wrong"], forms["disagreed_and_would_have_been_wrong"] + forms["agreed_but_wrong"]),
           "coverage": rate(forms["with_any_read"], forms["truth_forms"]),
           "per_field_exact_match": {k: rate(v[0], v[1]) for k, v in sorted(per_field.items())},
           "cost": {"reads": n_reads, "tokens_in": tok_in, "tokens_out": tok_out, "tokens_per_form": round((tok_in + tok_out) / max(1, forms["with_any_read"]), 1),
                    "mean_ms_per_call": round(ms["a"], 0) if ms and ms["a"] else None},
           "note": "Rates are shown with the number of cases they rest on and a 95% interval. There is no single overall accuracy figure. Only forms with person-typed truth are counted, so the sample may not represent all forms."}
    return out


def rediscovery(d, known_path, election=None):
    import disc
    with open(known_path, "r", encoding="utf-8-sig", newline="") as fh:
        known = [r for r in csv.DictReader(fh)]
    found = disc.read(d)
    if election:
        found = [x for x in found if x["election"] == election]

    def codes(x):
        s = set()
        for key in ("pu_code", "pu_codes"):
            v = x["detail"].get(key) if isinstance(x["detail"], dict) else None
            for c in ([v] if isinstance(v, str) else (v or [])):
                n = RD.norm_code(c)
                if n:
                    s.add(n)
        n = RD.norm_code(x.get("scope") or "")
        if n:
            s.add(n)
        return s
    by_kind = defaultdict(lambda: {"known": 0, "found": 0})
    matched_found = set()
    missed = []
    for k in known:
        kind = (k.get("kind") or "other").strip()
        c = RD.norm_code(k.get("pu_code") or k.get("scope"))
        by_kind[kind]["known"] += 1
        hit = [i for i, x in enumerate(found) if c and c in codes(x)]
        if hit:
            by_kind[kind]["found"] += 1
            matched_found.update(hit)
        else:
            missed.append({"kind": kind, "scope": k.get("pu_code") or k.get("scope")})
    extra = [{"kind": x["kind"], "scope": x["scope"], "level": x["level"]} for i, x in enumerate(found) if i not in matched_found]
    return {"kind": "rediscovery", "election": election, "generated_at": inv.now(),
            "per_kind": {k: dict(v, recall=rate(v["found"], v["known"])) for k, v in sorted(by_kind.items())},
            "known_but_not_found": missed[:200], "found_but_not_on_the_known_list": extra[:200], "found_total": len(found),
            "note": "Known list is whatever the source documented, so it is incomplete. Items found but not on it are not errors; a person should look at them. No overall percentage is given."}


# ------------------------------------------------------------------ blind synthetic test
def blind_make(outdir, n=6000, seed=None, fraction=0.02):
    import ec8a_audit as A
    seed = seed if seed is not None else random.SystemRandom().randrange(1, 10 ** 9)
    forms = A.make_world(n, seed, noise=True, bvas=True)
    rng = random.Random(seed ^ 0x5EA1)
    kinds = ["add_votes", "copy_result", "round_digits"]
    plants = {}
    idx = rng.sample(range(len(forms)), max(1, int(len(forms) * fraction)))
    for i in idx:
        k = rng.choice(kinds)
        f = forms[i]
        if k == "add_votes":
            p = rng.choice(list(f["votes"]))
            f["votes"][p] += rng.randint(20, 80)
        elif k == "copy_result":
            j = rng.randrange(len(forms))
            if j != i:
                f["votes"] = dict(forms[j]["votes"])
        else:
            for p in f["votes"]:
                f["votes"][p] = int(round(f["votes"][p] / 5.0) * 5)
        plants[f["pu_code"]] = k
    os.makedirs(outdir, exist_ok=True)
    cols = ["pu_code", "state", "lga", "ward", "registered", "accredited", "cast", "valid", "rejected"]
    parties = sorted(forms[0]["votes"])
    with open(os.path.join(outdir, "dataset.csv"), "w", newline="", encoding="utf-8") as fh:
        w = csv.writer(fh)
        w.writerow(cols + parties)
        for f in forms:
            w.writerow([f[c] for c in cols] + [f["votes"][p] for p in parties])
    key = {"seed": seed, "n": n, "fraction": fraction, "plants": plants}
    blob = json.dumps(key, sort_keys=True).encode()
    with open(os.path.join(outdir, "SEALED_KEY.json"), "wb") as fh:
        fh.write(blob)
    fp = hashlib.sha256(blob).hexdigest()
    with open(os.path.join(outdir, "key_fingerprint.txt"), "w") as fh:
        fh.write(fp + "\n")
    return {"dataset": os.path.join(outdir, "dataset.csv"), "key_fingerprint": fp, "planted": len(plants),
            "note": "Give dataset.csv and key_fingerprint.txt to the system under test. Keep SEALED_KEY.json with someone else until scoring."}


def blind_score(fingerprint_path, key_path, flagged_path):
    blob = open(key_path, "rb").read()
    fp = open(fingerprint_path).read().strip()
    if hashlib.sha256(blob).hexdigest() != fp:
        raise SystemExit("The key does not match the fingerprint that was published with the dataset. The key may have been changed.")
    key = json.loads(blob)
    with open(flagged_path, "r", encoding="utf-8-sig", newline="") as fh:
        flagged = {(r.get("pu_code") or "").strip() for r in csv.DictReader(fh)}
    by = defaultdict(lambda: [0, 0])
    for code, kind in key["plants"].items():
        by[kind][1] += 1
        by[kind][0] += code in flagged
    tp = sum(v[0] for v in by.values())
    return {"kind": "blind-score", "planted": len(key["plants"]), "flagged": len(flagged),
            "per_manipulation": {k: rate(v[0], v[1]) for k, v in sorted(by.items())},
            "flagged_not_planted": len(flagged) - tp,
            "precision": rate(tp, len(flagged)),
            "note": "Recall is per manipulation type. Flagged forms that were not planted may be honest clerical slips the generator adds on purpose, so precision here measures what the flags mean, not their number."}


def publish(d, rep, name):
    p = os.path.join(d, "public", "validation")
    os.makedirs(p, exist_ok=True)
    fn = os.path.join(p, "%s_%s.json" % (name, rep["generated_at"][:19].replace(":", "")))
    with open(fn, "w", encoding="utf-8") as fh:
        json.dump(rep, fh, indent=1, ensure_ascii=False)
    return fn


def main(argv=None):
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    sub = ap.add_subparsers(dest="cmd", required=True)
    a = sub.add_parser("reading"); a.add_argument("dir"); a.add_argument("truth"); a.add_argument("--election"); a.add_argument("--publish", action="store_true")
    b = sub.add_parser("rediscovery"); b.add_argument("dir"); b.add_argument("known"); b.add_argument("--election"); b.add_argument("--publish", action="store_true")
    c = sub.add_parser("blind-make"); c.add_argument("outdir"); c.add_argument("--n", type=int, default=6000); c.add_argument("--seed", type=int); c.add_argument("--fraction", type=float, default=0.02)
    e = sub.add_parser("blind-score"); e.add_argument("dir"); e.add_argument("key"); e.add_argument("flagged")
    x = ap.parse_args(argv)
    if x.cmd == "reading":
        rep = reading(x.dir, x.truth, x.election)
    elif x.cmd == "rediscovery":
        rep = rediscovery(x.dir, x.known, x.election)
    elif x.cmd == "blind-make":
        print(json.dumps(blind_make(x.outdir, x.n, x.seed, x.fraction), indent=1))
        return 0
    else:
        rep = blind_score(os.path.join(os.path.dirname(os.path.abspath(x.key)), "key_fingerprint.txt"), x.key, x.flagged)
        print(json.dumps(rep, indent=1))
        return 0
    print(json.dumps(rep, indent=1))
    if getattr(x, "publish", False):
        print("published:", publish(x.dir, rep, rep["kind"]))
    return 0


if __name__ == "__main__":
    sys.exit(main())
