#!/usr/bin/env python3
"""CivicLens EC8A audit 0.1.

Form-level and dataset-level checks on polling-unit result sheets that have
already been coded into a CSV. Standard library only. Findings are review
flags, never fraud determinations.

    python ec8a_audit.py template
    python ec8a_audit.py audit forms.csv --label "..." --out report.json --flagged flagged.csv --html report.html
    python ec8a_audit.py verify report.json
    python ec8a_audit.py plant --n 6000 --seed 1 --out plant_report.json
    python ec8a_audit.py demo-data demo_forms.csv
"""
import argparse
import csv
import datetime as dt
import hashlib
import json
import math
import random
import sys
from collections import Counter, defaultdict
from math import gcd

SCHEMA = "civiclens-ec8a-0.1"
REQUIRED = ["pu_code", "state", "registered", "accredited", "cast", "valid", "rejected"]
OPTIONAL = ["lga", "ward", "valid_words", "stamp", "signature", "upload_ts",
            "image_sha256", "bvas_accredited"]
INT_FIELDS = ["registered", "accredited", "cast", "valid", "rejected"]

CHECKS = {
    "A1": "Party votes do not sum to valid votes",
    "A2": "Valid plus rejected does not equal votes cast",
    "A3": "Votes cast exceed accredited voters",
    "A4": "Accredited voters exceed registered voters",
    "A6": "Valid votes in digits differ from valid votes in words",
    "A7": "Votes cast exceed registered voters",
    "D1": "Form not stamped",
    "D2": "Form not signed",
    "D3": "Same image hash used for different polling units",
    "D4": "Identical result vector at different polling units",
    "D5": "Uploaded before polls closed",
    "D6": "Polling unit code appears more than once",
    "X1": "Accredited count differs from BVAS count",
}
TIER1 = {"A1", "A2", "A3", "A4", "A6", "A7", "D3", "D4", "D6", "X1"}
TIER2 = {"D1", "D2", "D5"}

ALT = {
    "A1": ("Transcription or coding error; clerical slip at the polling unit.", "Original paper form and the coder's record."),
    "A2": ("Clerical slip or correction notice not reflected in the coded figures.", "Original form, correction notices."),
    "A3": ("Counting or accreditation recording error; late accreditation not logged.", "BVAS accreditation log and presiding officer account."),
    "A4": ("Register figure on the form is wrong or the unit was merged or split.", "Register extract for the unit; unit allocation records."),
    "A6": ("Coder misread the words, or the officer corrected one field only.", "Original form, second independent coding."),
    "A7": ("Wrong register figure or coding error.", "Register extract for the unit."),
    "D1": ("Stamp missing for procedural reasons or illegible in the photo.", "Higher resolution image or the paper original."),
    "D2": ("Signature missing or illegible in the photo.", "Paper original; party agent copies."),
    "D3": ("Upload error or re-use of a test image.", "Upload logs; original paper forms for both units."),
    "D4": ("Coincidence is unlikely above the size threshold but possible; data entry copy-paste.", "Paper originals for both units."),
    "D5": ("Device clock error or pre-closing upload of a test form.", "Device logs and INEC upload metadata."),
    "D6": ("Duplicate row in the coding sheet.", "Coding sheet audit."),
    "X1": ("Manual accreditation allowed by law, or BVAS sync gap.", "BVAS logs and the officer's incident record."),
}

DATASET_NOTES = {
    "S1": "Share of units with exactly integer-percent turnout, tested against the share expected given each unit's register size.",
    "S2": "Heaping: excess of party vote counts at multiples of 5 relative to neighbouring values (counts of 20 or more). Counting in bundles can also cause it.",
    "S4": "Within-state correlation between turnout and the leading party's share; legitimate mobilisation and geography can also produce it.",
}


# ---------------------------------------------------------------- statistics
def normal_sf(z):
    return 0.5 * math.erfc(z / math.sqrt(2))


def _gamma_q(a, x):
    """Regularised upper incomplete gamma Q(a, x)."""
    if x <= 0:
        return 1.0
    if x < a + 1:
        ap, s = a, 1.0 / a
        d = s
        for _ in range(2000):
            ap += 1
            d *= x / ap
            s += d
            if abs(d) < abs(s) * 1e-16:
                break
        return 1.0 - s * math.exp(-x + a * math.log(x) - math.lgamma(a))
    tiny = 1e-300
    b = x + 1 - a
    c = 1 / tiny
    d = 1 / b
    h = d
    for i in range(1, 2000):
        an = -i * (i - a)
        b += 2
        d = an * d + b
        d = tiny if abs(d) < tiny else d
        c = b + an / c
        c = tiny if abs(c) < tiny else c
        d = 1 / d
        delta = d * c
        h *= delta
        if abs(delta - 1) < 1e-16:
            break
    return math.exp(-x + a * math.log(x) - math.lgamma(a)) * h


def chi2_sf(x, df):
    return _gamma_q(df / 2.0, x / 2.0)


def pearson(xs, ys):
    n = len(xs)
    mx, my = sum(xs) / n, sum(ys) / n
    sxx = sum((x - mx) ** 2 for x in xs)
    syy = sum((y - my) ** 2 for y in ys)
    if sxx == 0 or syy == 0:
        return 0.0
    return sum((x - mx) * (y - my) for x, y in zip(xs, ys)) / math.sqrt(sxx * syy)


def _betacf(a, b, x):
    tiny = 1e-300
    qab, qap, qam = a + b, a + 1.0, a - 1.0
    c, d = 1.0, 1.0 - qab * x / qap
    d = tiny if abs(d) < tiny else d
    d = 1.0 / d
    h = d
    for m in range(1, 300):
        m2 = 2 * m
        aa = m * (b - m) * x / ((qam + m2) * (a + m2))
        d = 1.0 + aa * d
        d = tiny if abs(d) < tiny else d
        c = 1.0 + aa / c
        c = tiny if abs(c) < tiny else c
        d = 1.0 / d
        h *= d * c
        aa = -(a + m) * (qab + m) * x / ((a + m2) * (qap + m2))
        d = 1.0 + aa * d
        d = tiny if abs(d) < tiny else d
        c = 1.0 + aa / c
        c = tiny if abs(c) < tiny else c
        d = 1.0 / d
        de = d * c
        h *= de
        if abs(de - 1.0) < 3e-16:
            break
    return h


def _betainc(a, b, x):
    if x <= 0:
        return 0.0
    if x >= 1:
        return 1.0
    lbeta = math.lgamma(a + b) - math.lgamma(a) - math.lgamma(b)
    front = math.exp(lbeta + a * math.log(x) + b * math.log(1.0 - x))
    if x < (a + 1.0) / (a + b + 2.0):
        return front * _betacf(a, b, x) / a
    return 1.0 - front * _betacf(b, a, 1.0 - x) / b


def corr_p(r, n):
    """Two-sided p for a Pearson correlation from the exact Student t distribution with n-2 degrees of freedom (the Fisher z shortcut ran too small at the state sizes used here)."""
    if n < 4:
        return 1.0
    r = max(-0.999999, min(0.999999, r))
    df = n - 2
    t2 = r * r * df / (1.0 - r * r)
    return _betainc(df / 2.0, 0.5, df / (df + t2))


def wilson(k, n, z=1.96):
    if n == 0:
        return (0.0, 0.0)
    p = k / n
    den = 1 + z * z / n
    cen = (p + z * z / (2 * n)) / den
    half = z * math.sqrt(p * (1 - p) / n + z * z / (4 * n * n)) / den
    return (max(0.0, cen - half), min(1.0, cen + half))


# ---------------------------------------------------------------- loading
def _to_int(s):
    t = str(s).strip().replace(",", "")
    if not t.isdigit():
        raise ValueError("not a non-negative integer: %r" % s)
    return int(t)


def _to_bool(s):
    t = str(s).strip().lower()
    if t in ("1", "yes", "y", "true", "t"):
        return True
    if t in ("0", "no", "n", "false", "f"):
        return False
    return None


def sha256_file(path):
    h = hashlib.sha256()
    with open(path, "rb") as fh:
        for chunk in iter(lambda: fh.read(1 << 20), b""):
            h.update(chunk)
    return h.hexdigest()


def load_forms(path):
    """Return (forms, party_cols, errors, warnings). Bad rows are reported, never dropped silently."""
    forms, errors = [], []
    warnings = Counter()
    with open(path, newline="", encoding="utf-8-sig") as fh:
        rd = csv.DictReader(fh)
        header = rd.fieldnames or []
        missing = [c for c in REQUIRED if c not in header]
        party_cols = [h for h in header if h.startswith("votes_")]
        if missing or len(party_cols) < 2:
            raise ValueError("missing required columns %s or fewer than two votes_* columns" % missing)
        for rownum, row in enumerate(rd, start=2):
            try:
                f = {k: _to_int(row[k]) for k in INT_FIELDS}
                f["pu_code"] = row["pu_code"].strip()
                f["state"] = row["state"].strip()
                if not f["pu_code"] or not f["state"]:
                    raise ValueError("empty pu_code or state")
                f["votes"] = {c[6:]: _to_int(row[c]) for c in party_cols}
            except (ValueError, KeyError, TypeError) as e:
                errors.append({"row": rownum, "reason": str(e)})
                continue
            f["row"] = rownum
            for k in ("lga", "ward"):
                f[k] = (row.get(k) or "").strip()
            vw = (row.get("valid_words") or "").strip()
            try:
                f["valid_words"] = _to_int(vw) if vw else None
            except ValueError:
                f["valid_words"] = None
                warnings["valid_words unparseable"] += 1
            f["stamp"] = _to_bool(row.get("stamp", ""))
            f["signature"] = _to_bool(row.get("signature", ""))
            ts = (row.get("upload_ts") or "").strip()
            f["upload_ts"] = None
            if ts:
                try:
                    f["upload_ts"] = dt.datetime.fromisoformat(ts)
                except ValueError:
                    warnings["upload_ts unparseable"] += 1
            f["image_sha256"] = (row.get("image_sha256") or "").strip().lower() or None
            bv = (row.get("bvas_accredited") or "").strip()
            try:
                f["bvas_accredited"] = _to_int(bv) if bv else None
            except ValueError:
                f["bvas_accredited"] = None
                warnings["bvas_accredited unparseable"] += 1
            forms.append(f)
    return forms, [c[6:] for c in party_cols], errors, dict(warnings)


# ---------------------------------------------------------------- checks
def check_form(f, polls_close=None):
    out = []
    s = sum(f["votes"].values())
    if s != f["valid"]:
        out.append(("A1", "party votes sum %d, valid %d" % (s, f["valid"])))
    if f["valid"] + f["rejected"] != f["cast"]:
        out.append(("A2", "valid %d + rejected %d != cast %d" % (f["valid"], f["rejected"], f["cast"])))
    if f["cast"] > f["accredited"]:
        out.append(("A3", "cast %d > accredited %d" % (f["cast"], f["accredited"])))
    if f["accredited"] > f["registered"]:
        out.append(("A4", "accredited %d > registered %d" % (f["accredited"], f["registered"])))
    if f["cast"] > f["registered"]:
        out.append(("A7", "cast %d > registered %d" % (f["cast"], f["registered"])))
    if f.get("valid_words") is not None and f["valid_words"] != f["valid"]:
        out.append(("A6", "digits %d, words %d" % (f["valid"], f["valid_words"])))
    if f.get("stamp") is False:
        out.append(("D1", "no stamp"))
    if f.get("signature") is False:
        out.append(("D2", "no signature"))
    if polls_close and f.get("upload_ts") and f["upload_ts"] < polls_close:
        out.append(("D5", "uploaded %s before close %s" % (f["upload_ts"].isoformat(), polls_close.isoformat())))
    if f.get("bvas_accredited") is not None and f["bvas_accredited"] != f["accredited"]:
        out.append(("X1", "accredited %d, BVAS %d" % (f["accredited"], f["bvas_accredited"])))
    return out


def cross_form_checks(forms, party_order, min_cast=100):
    flags = defaultdict(list)
    by_code = defaultdict(list)
    for i, f in enumerate(forms):
        by_code[f["pu_code"]].append(i)
    for code, idx in by_code.items():
        if len(idx) > 1:
            for i in idx:
                flags[i].append(("D6", "pu_code %s appears %d times" % (code, len(idx))))
    by_hash = defaultdict(list)
    for i, f in enumerate(forms):
        if f.get("image_sha256"):
            by_hash[f["image_sha256"]].append(i)
    for h, idx in by_hash.items():
        if len({forms[i]["pu_code"] for i in idx}) > 1:
            for i in idx:
                flags[i].append(("D3", "image %s... shared by %d forms" % (h[:12], len(idx))))
    by_vec = defaultdict(list)
    for i, f in enumerate(forms):
        if f["cast"] >= min_cast:
            by_vec[(tuple(f["votes"][p] for p in party_order), f["rejected"])].append(i)
    for vec, idx in by_vec.items():
        if len({forms[i]["pu_code"] for i in idx}) > 1:
            for i in idx:
                flags[i].append(("D4", "identical vector at %d units" % len(idx)))
    return flags


def test_integer_turnout(forms):
    obs, exp, var, n = 0, 0.0, 0.0, 0
    for f in forms:
        r, c = f["registered"], f["cast"]
        if r < 100 or c == 0:
            continue
        p = gcd(100, r) / r
        n += 1
        exp += p
        var += p * (1 - p)
        if (100 * c) % r == 0:
            obs += 1
    if n < 100 or exp < 5:
        return {"test": "S1", "status": "insufficient data", "n": n, "p": None}
    z = (obs - exp) / math.sqrt(var)
    return {"test": "S1", "n": n, "observed": obs, "expected": round(exp, 2), "z": round(z, 3), "p": normal_sf(z)}


def test_heaping(forms, min_count=20):
    """Excess of vote counts at multiples of 5 relative to their immediate neighbours.

    A plain last-digit uniformity test is miscalibrated because count distributions slope downward
    (low digits are over-represented even in perfect data). Comparing each multiple of 5 with the
    four values around it cancels a locally linear slope.
    """
    hist = Counter()
    for f in forms:
        for v in f["votes"].values():
            if v >= min_count:
                hist[v] += 1
    n = sum(hist.values())
    if n < 500:
        return {"test": "S2", "status": "insufficient data", "n": n, "p": None}
    top = max(hist)
    d = var = 0.0
    for m in range(((min_count + 2) // 5 + 1) * 5, top - 1, 5):
        nb = hist[m - 2] + hist[m - 1] + hist[m + 1] + hist[m + 2]
        d += hist[m] - nb / 4.0
        var += hist[m] + nb / 16.0
    if var <= 0:
        return {"test": "S2", "status": "insufficient data", "n": n, "p": None}
    z = d / math.sqrt(var)
    return {"test": "S2", "n": n, "excess_at_multiples_of_5": round(d, 2), "z": round(z, 3), "p": normal_sf(z)}


def test_turnout_leader(forms, min_n=30):
    by_state = defaultdict(list)
    for f in forms:
        if f["valid"] > 0 and f["registered"] > 0:
            by_state[f["state"]].append(f)
    rows = []
    for st, fs in sorted(by_state.items()):
        if len(fs) < min_n:
            continue
        tot = Counter()
        for f in fs:
            tot.update(f["votes"])
        lead = tot.most_common(1)[0][0]
        xs = [f["cast"] / f["registered"] for f in fs]
        ys = [f["votes"][lead] / f["valid"] for f in fs]
        r = pearson(xs, ys)
        rows.append({"state": st, "n": len(fs), "leader": lead, "r": round(r, 4), "p": corr_p(r, len(fs))})
    k = len(rows)
    for row in rows:
        row["p_adjusted"] = min(1.0, row["p"] * k)
    return {"test": "S4", "states_tested": k, "rows": rows,
            "min_p_adjusted": min([r["p_adjusted"] for r in rows], default=None)}


def analyze(forms, party_order, polls_close=None):
    flags = defaultdict(list)
    for i, f in enumerate(forms):
        for code, detail in check_form(f, polls_close):
            flags[i].append((code, detail))
    for i, items in cross_form_checks(forms, party_order).items():
        flags[i].extend(items)
    tests = {"S1": test_integer_turnout(forms), "S2": test_heaping(forms), "S4": test_turnout_leader(forms)}
    return flags, tests


def dataset_signals(tests, alpha=0.01):
    out = []
    for key in ("S1", "S2"):
        p = tests[key].get("p")
        if p is not None and p < alpha:
            out.append(key)
    m = tests["S4"].get("min_p_adjusted")
    if m is not None and m < alpha:
        out.append("S4")
    return out


# ---------------------------------------------------------------- report
def canonical(obj):
    return json.dumps(obj, sort_keys=True, separators=(",", ":"), ensure_ascii=False)


def build_report(forms, party_order, errors, warnings, label, input_sha, polls_close=None, max_listed=5000):
    flags, tests = analyze(forms, party_order, polls_close)
    counts = Counter()
    for items in flags.values():
        for code in {c for c, _ in items}:
            counts[code] += 1
    tier1_idx = [i for i, items in flags.items() if any(c in TIER1 for c, _ in items)]
    states = defaultdict(lambda: [0, 0])
    for i, f in enumerate(forms):
        states[f["state"]][0] += 1
    for i in tier1_idx:
        states[forms[i]["state"]][1] += 1
    nat_n = len(forms)
    nat_k = len(tier1_idx)
    state_rows = []
    for st, (n, k) in sorted(states.items()):
        lo, hi = wilson(k, n)
        state_rows.append({"state": st, "forms": n, "tier1_flagged": k, "rate_pct": round(100 * k / n, 2),
                           "ci95_pct": [round(100 * lo, 2), round(100 * hi, 2)]})
    present = {c: sum(1 for f in forms if f.get(c) is not None) for c in
               ("valid_words", "stamp", "signature", "upload_ts", "image_sha256", "bvas_accredited")}
    unavailable = [name for name, c in (("A6 digits vs words", "valid_words"), ("D1 stamp", "stamp"),
                                        ("D2 signature", "signature"), ("D5 upload timing", "upload_ts"),
                                        ("D3 image reuse", "image_sha256"), ("X1 BVAS cross-check", "bvas_accredited"))
                   if present[c] == 0]
    listed = []
    for i in sorted(tier1_idx)[:max_listed]:
        f = forms[i]
        listed.append({"pu_code": f["pu_code"], "state": f["state"], "lga": f["lga"], "ward": f["ward"],
                       "codes": sorted({c for c, _ in flags[i]}), "details": [d for _, d in flags[i]][:6]})
    queue = []
    for code in sorted(counts):
        alt, need = ALT[code]
        queue.append({"code": code, "description": CHECKS[code], "forms": counts[code], "status": "REVIEW REQUIRED",
                      "alternative_explanation": alt, "required_evidence": need,
                      "publication": "Descriptive aggregate only; no fraud determination"})
    report = {
        "schema": SCHEMA, "dataset": label, "input_sha256": input_sha,
        "config": {"polls_close": polls_close.isoformat() if polls_close else None},
        "coverage": {"forms_loaded": nat_n, "rows_rejected": len(errors), "rejected_rows": errors[:200],
                     "warnings": warnings, "field_counts": present, "checks_unavailable": unavailable},
        "form_check_counts": {c: counts.get(c, 0) for c in CHECKS},
        "tier1_flagged_forms": nat_k, "tier1_flag_rate_pct": round(100 * nat_k / nat_n, 2) if nat_n else None,
        "state_table": state_rows,
        "dataset_tests": tests, "dataset_test_notes": DATASET_NOTES,
        "flagged_forms": listed, "flagged_forms_truncated": len(tier1_idx) > max_listed,
        "review_queue": queue,
        "cannot_detect": [
            "Stuffing that keeps every figure on the form internally consistent and matches BVAS (or where BVAS is not available).",
            "Fabricated forms with consistent arithmetic and unique images.",
            "Manipulation before the polling unit (registration, voter suppression, intimidation).",
            "Anything outside the forms supplied; the audit reports on the file given, not on the election.",
        ],
        "interpretation": "Flags are review items. Clerical errors produce many of them. Tier 1 means arithmetic impossibility, "
                          "duplication or cross-source mismatch; it does not mean fraud.",
    }
    report["sha256"] = hashlib.sha256(canonical(report).encode("utf-8")).hexdigest()
    return report, flags


def verify_report(path):
    with open(path, encoding="utf-8") as fh:
        rep = json.load(fh)
    claimed = rep.pop("sha256", None)
    ok = claimed == hashlib.sha256(canonical(rep).encode("utf-8")).hexdigest()
    return ok, claimed


def write_flagged_csv(path, forms, flags):
    with open(path, "w", newline="", encoding="utf-8") as fh:
        w = csv.writer(fh)
        w.writerow(["pu_code", "state", "lga", "ward", "tier", "codes", "details"])
        for i in sorted(flags):
            codes = sorted({c for c, _ in flags[i]})
            tier = 1 if any(c in TIER1 for c in codes) else 2
            f = forms[i]
            w.writerow([f["pu_code"], f["state"], f["lga"], f["ward"], tier, " ".join(codes),
                        " | ".join(d for _, d in flags[i])])


def write_html(path, rep):
    esc = lambda s: str(s).replace("&", "&amp;").replace("<", "&lt;")
    rows = "".join("<tr><td>%s</td><td>%s</td><td>%s</td><td>%.2f%%</td><td>%.2f to %.2f%%</td></tr>" % (
        esc(r["state"]), "{:,}".format(r["forms"]), "{:,}".format(r["tier1_flagged"]), r["rate_pct"],
        r["ci95_pct"][0], r["ci95_pct"][1]) for r in rep["state_table"])
    codes = "".join("<tr><td>%s</td><td>%s</td><td>%s</td></tr>" % (c, esc(CHECKS[c]), "{:,}".format(n))
                    for c, n in rep["form_check_counts"].items())
    tests = ""
    for k in ("S1", "S2"):
        t = rep["dataset_tests"][k]
        tests += "<tr><td>%s</td><td>%s</td><td>%s</td></tr>" % (k, esc(DATASET_NOTES[k]),
                                                                 "n/a" if t["p"] is None else "%.4f" % t["p"])
    s4 = rep["dataset_tests"]["S4"]
    tests += "<tr><td>S4</td><td>%s</td><td>%s</td></tr>" % (
        esc(DATASET_NOTES["S4"]), "n/a" if s4["min_p_adjusted"] is None else "%.4f" % s4["min_p_adjusted"])
    banner = "<p><b>SYNTHETIC DATA. Not real election results.</b></p>" if "SYNTH" in rep["dataset"].upper() else ""
    unavailable = ", ".join(rep["coverage"]["checks_unavailable"]) or "none"
    cannot = "".join("<li>%s</li>" % esc(x) for x in rep["cannot_detect"])
    html = ("<!doctype html><meta charset=utf-8><title>EC8A audit</title><style>body{font:16px system-ui;max-width:1000px;"
            "margin:24px auto;padding:0 16px;color:#18313b}table{border-collapse:collapse;width:100%%;margin:12px 0}"
            "td,th{border:1px solid #dbe4e7;padding:6px 8px;text-align:left}th{background:#102e37;color:#fff}</style>"
            "<h1>CivicLens EC8A audit</h1>%s<p>%s. Forms loaded: %s. Tier 1 flagged: %s (%.2f%%).</p>"
            "<p><b>Interpretation:</b> %s</p><h2>Checks</h2><table><tr><th>Code</th><th>Check</th><th>Forms</th></tr>%s</table>"
            "<h2>Dataset tests (p-values, review leads only)</h2><table><tr><th>Test</th><th>What it examines</th><th>p</th></tr>%s</table>"
            "<h2>By state</h2><table><tr><th>State</th><th>Forms</th><th>Tier 1 flagged</th><th>Rate</th><th>95%% interval</th></tr>%s</table>"
            "<h2>Checks not available for this file</h2><p>%s</p><h2>What this audit cannot detect</h2><ul>%s</ul>"
            "<p>Report SHA-256: %s</p>") % (
        banner, esc(rep["dataset"]), "{:,}".format(rep["coverage"]["forms_loaded"]), "{:,}".format(rep["tier1_flagged_forms"]),
        rep["tier1_flag_rate_pct"] or 0, esc(rep["interpretation"]), codes, tests, rows, esc(unavailable), cannot, rep["sha256"])
    with open(path, "w", encoding="utf-8") as fh:
        fh.write(html)


# ---------------------------------------------------------------- simulation
PARTIES = ["APC", "PDP", "LP", "NNPP", "OTHERS"]
SIM_CLOSE = dt.datetime(2000, 1, 1, 14, 30)


def make_world(n, seed, noise=True, bvas=True):
    rng = random.Random(seed)
    states = ["STATE%02d" % i for i in range(1, 13)]
    base = {}
    for s in states:
        w = [rng.random() ** 2 + 0.05 for _ in PARTIES]
        t = sum(w)
        base[s] = [x / t for x in w]
    forms = []
    for i in range(n):
        st = rng.choice(states)
        reg = int(min(2000, max(150, rng.lognormvariate(6.3, 0.5))))
        turn = min(0.9, max(0.08, rng.betavariate(5, 9)))
        acc = int(round(reg * turn))
        cast = acc - min(acc, int(rng.expovariate(1 / 1.5)))
        rej = int(round(cast * rng.uniform(0.01, 0.05)))
        valid = cast - rej
        w = [b * rng.lognormvariate(0, 0.25) for b in base[st]]
        draws = Counter(rng.choices(range(len(PARTIES)), weights=w, k=valid))
        votes = {PARTIES[j]: draws.get(j, 0) for j in range(len(PARTIES))}
        f = {"pu_code": "PU%06d" % i, "state": st, "lga": "LGA%d" % (i % 40), "ward": "W%d" % (i % 200),
             "registered": reg, "accredited": acc, "cast": cast, "valid": valid, "rejected": rej, "votes": votes,
             "valid_words": valid, "stamp": True, "signature": True,
             "upload_ts": SIM_CLOSE + dt.timedelta(minutes=rng.randint(60, 600)),
             "image_sha256": hashlib.sha256(("%d-%d" % (seed, i)).encode()).hexdigest(),
             "bvas_accredited": acc if bvas else None, "_ben": PARTIES[base[st].index(max(base[st]))], "row": i + 2}
        if noise:
            if rng.random() < 0.015:
                p = rng.choice(PARTIES)
                f["votes"][p] += rng.randint(1, 3)
            if rng.random() < 0.04:
                f["stamp"] = False
            if rng.random() < 0.03:
                f["signature"] = False
            if bvas and rng.random() < 0.01:
                f["bvas_accredited"] = acc + rng.choice([-2, -1, 1, 2])
        forms.append(f)
    return forms


def _rescale(votes, total):
    keys = list(votes)
    s = sum(votes.values())
    if s == 0:
        out = {k: 0 for k in keys}
        out[keys[0]] = total
        return out
    raw = {k: votes[k] * total / s for k in keys}
    fl = {k: int(raw[k]) for k in keys}
    rem = total - sum(fl.values())
    for k in sorted(keys, key=lambda k: raw[k] - fl[k], reverse=True)[:rem]:
        fl[k] += 1
    return fl


def inject(kind, forms, frac, rng):
    """Mutate forms in place; return the set of indices actually modified."""
    n = len(forms)
    want = max(1, int(frac * n))
    done = set()
    if kind == "I5":
        pool = [i for i, f in enumerate(forms) if gcd(100, f["registered"]) >= 10]
    else:
        pool = list(range(n))
    rng.shuffle(pool)
    for i in pool:
        if len(done) >= want:
            break
        f = forms[i]
        ben = f["_ben"]
        if kind == "I1":      # add votes without touching accreditation
            k = rng.randint(30, 120)
            f["votes"][ben] += k; f["valid"] += k; f["cast"] += k
        elif kind == "I2":    # consistent stuffing: everything raised together, BVAS untouched
            k = min(rng.randint(30, 120), f["registered"] - f["accredited"])
            if k <= 0:
                continue
            f["votes"][ben] += k; f["valid"] += k; f["cast"] += k; f["accredited"] += k
            if f["valid_words"] is not None:
                f["valid_words"] = f["valid"]
        elif kind == "I3":    # edit digits only; words left as originally written
            k = rng.randint(10, 80)
            f["votes"][ben] += k; f["valid"] += k; f["cast"] += k
            f["accredited"] = max(f["accredited"], f["cast"])
            if f["accredited"] > f["registered"]:
                continue
        elif kind == "I4":    # copy another unit's results; half also copy the image
            for _ in range(20):
                j = rng.randrange(n)
                if j != i and j not in done and forms[j]["cast"] >= 100 and forms[j]["cast"] <= f["accredited"]:
                    s = forms[j]
                    f["votes"] = dict(s["votes"]); f["valid"] = s["valid"]; f["rejected"] = s["rejected"]
                    f["cast"] = s["cast"]; f["valid_words"] = s["valid"]
                    if rng.random() < 0.5:
                        f["image_sha256"] = s["image_sha256"]
                    break
            else:
                continue
        elif kind == "I5":    # fabricate exact integer-percent turnout
            r = f["registered"]; step = r // gcd(100, r)
            c = max(step, int(round(f["cast"] / step)) * step)
            if c > r:
                continue
            f["accredited"] = c; f["cast"] = c
            f["rejected"] = min(f["rejected"], c // 20); f["valid"] = c - f["rejected"]
            f["votes"] = _rescale(f["votes"], f["valid"]); f["valid_words"] = f["valid"]
        elif kind == "I6":    # fabricate vote counts with round last digits
            f["votes"] = {p: int(round(v / 5.0)) * 5 for p, v in f["votes"].items()}
            f["valid"] = sum(f["votes"].values()); f["cast"] = f["valid"] + f["rejected"]
            f["accredited"] = max(f["accredited"], f["cast"]); f["valid_words"] = f["valid"]
            if f["accredited"] > f["registered"]:
                continue
        else:
            raise ValueError(kind)
        done.add(i)
    return done


SCENARIOS = {
    "I1": "Add votes, accreditation untouched",
    "I2": "Consistent stuffing (all figures raised together)",
    "I3": "Digits edited, words not",
    "I4": "Results copied from another unit",
    "I5": "Fabricated exact-integer turnout",
    "I6": "Fabricated round last digits",
}


def _party_order(forms):
    return list(forms[0]["votes"])


def _strip_bvas(forms):
    out = []
    for f in forms:
        g = dict(f); g["bvas_accredited"] = None; out.append(g)
    return out


def _copy(forms):
    return [dict(f, votes=dict(f["votes"])) for f in forms]


def run_plant(n=6000, seed=1, fractions=(0.02, 0.05, 0.10, 0.20), calib_sims=200, calib_n=1500, progress=None):
    res = {"n": n, "seed": seed, "scenarios": {}, "calibration": None}
    base = {fr: make_world(n, seed, noise=True) for fr in fractions}
    for kind, desc in SCENARIOS.items():
        rows = []
        for fr in fractions:
            forms = _copy(base[fr])
            rng = random.Random(hash((seed, kind, fr)) & 0xFFFFFFFF)
            idx = inject(kind, forms, fr, rng)
            row = {"fraction": fr, "injected": len(idx)}
            for label, fs in (("with_bvas", forms), ("without_bvas", _strip_bvas(forms))):
                flags, tests = analyze(fs, _party_order(fs), SIM_CLOSE)
                t1 = {i for i, items in flags.items() if any(c in TIER1 for c, _ in items)}
                hit = len(t1 & idx)
                row[label] = {"recall_pct": round(100 * hit / len(idx), 1) if idx else None,
                              "precision_pct": round(100 * hit / len(t1), 1) if t1 else None,
                              "dataset_signals": dataset_signals(tests)}
            rows.append(row)
        res["scenarios"][kind] = {"description": desc, "rows": rows}
        if progress:
            progress(kind)
    fp = {"tier1_flags_on_perfect_forms": 0, "S1_p_lt_0.01": 0, "S2_p_lt_0.01": 0, "S4_adj_p_lt_0.01": 0,
          "S1_p_lt_0.05": 0, "S2_p_lt_0.05": 0, "sims": calib_sims, "forms_per_sim": calib_n}
    for s in range(calib_sims):
        forms = make_world(calib_n, 10_000 + s, noise=False)
        flags, tests = analyze(forms, _party_order(forms), SIM_CLOSE)
        fp["tier1_flags_on_perfect_forms"] += sum(1 for items in flags.values() if any(c in TIER1 for c, _ in items))
        for k in ("S1", "S2"):
            p = tests[k].get("p")
            if p is not None:
                fp["%s_p_lt_0.01" % k] += p < 0.01
                if k in ("S1", "S2"):
                    fp["%s_p_lt_0.05" % k] += p < 0.05
        m = tests["S4"].get("min_p_adjusted")
        fp["S4_adj_p_lt_0.01"] += (m is not None and m < 0.01)
    res["calibration"] = fp
    res["notes"] = [
        "Synthetic data. Results show how the detectors behave on the manipulations they were designed around, not real-world power.",
        "The noisy world contains clerical slips (1.5% arithmetic, 1% BVAS mismatch), so precision is below 100% by construction.",
        "Recall counts Tier 1 flags only. Missing stamps and signatures (Tier 2) are not counted.",
        "Calibration uses perfect synthetic forms: any Tier 1 flag there would be a false positive, and p-value rates should sit near their nominal levels.",
    ]
    return res


def print_plant(res):
    print("Planted-fraud test (synthetic): %d forms, seed %d" % (res["n"], res["seed"]))
    for kind, sc in res["scenarios"].items():
        print("\n%s: %s" % (kind, sc["description"]))
        print("  frac  injected | recall no-BVAS / BVAS | precision no-BVAS / BVAS | dataset signals (no-BVAS)")
        for r in sc["rows"]:
            a, b = r["without_bvas"], r["with_bvas"]
            print("  %4.0f%% %8d | %6s%% / %6s%% | %8s%% / %6s%% | %s" % (
                100 * r["fraction"], r["injected"], a["recall_pct"], b["recall_pct"], a["precision_pct"], b["precision_pct"],
                ",".join(a["dataset_signals"]) or "none"))
    c = res["calibration"]
    print("\nCalibration on %d perfect worlds of %d forms:" % (c["sims"], c["forms_per_sim"]))
    for k, v in c.items():
        if k not in ("sims", "forms_per_sim"):
            print("  %s: %s" % (k, v))
    for n in res["notes"]:
        print("Note: " + n)


def write_forms_csv(path, forms):
    party = list(forms[0]["votes"])
    with open(path, "w", newline="", encoding="utf-8") as fh:
        w = csv.writer(fh)
        w.writerow(REQUIRED + OPTIONAL + ["votes_" + p for p in party])
        for f in forms:
            w.writerow([f["pu_code"], f["state"], f["registered"], f["accredited"], f["cast"], f["valid"], f["rejected"],
                        f["lga"], f["ward"], "" if f["valid_words"] is None else f["valid_words"],
                        "" if f["stamp"] is None else int(f["stamp"]), "" if f["signature"] is None else int(f["signature"]),
                        f["upload_ts"].isoformat() if f["upload_ts"] else "", f["image_sha256"] or "",
                        "" if f["bvas_accredited"] is None else f["bvas_accredited"]] + [f["votes"][p] for p in party])


# ---------------------------------------------------------------- CLI
def main(argv=None):
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    sub = ap.add_subparsers(dest="cmd", required=True)
    sub.add_parser("template")
    a = sub.add_parser("audit")
    a.add_argument("csv"); a.add_argument("--label", default="UNLABELLED DATASET")
    a.add_argument("--out", default="ec8a_report.json"); a.add_argument("--flagged"); a.add_argument("--html")
    a.add_argument("--polls-close", help="ISO local time polls closed, for the early-upload check")
    v = sub.add_parser("verify"); v.add_argument("report")
    p = sub.add_parser("plant")
    p.add_argument("--n", type=int, default=6000); p.add_argument("--seed", type=int, default=1)
    p.add_argument("--sims", type=int, default=200); p.add_argument("--out")
    d = sub.add_parser("demo-data"); d.add_argument("out")
    d.add_argument("--n", type=int, default=3000); d.add_argument("--seed", type=int, default=7)
    args = ap.parse_args(argv)

    if args.cmd == "template":
        print(",".join(REQUIRED + OPTIONAL + ["votes_APC", "votes_PDP", "votes_LP", "votes_NNPP", "votes_OTHERS"]))
    elif args.cmd == "audit":
        close = dt.datetime.fromisoformat(args.polls_close) if args.polls_close else None
        forms, party, errors, warnings = load_forms(args.csv)
        if not forms:
            print("No valid rows. %d rows rejected." % len(errors), file=sys.stderr)
            return 2
        rep, flags = build_report(forms, party, errors, warnings, args.label, sha256_file(args.csv), close)
        with open(args.out, "w", encoding="utf-8") as fh:
            json.dump(rep, fh, indent=2, ensure_ascii=False)
        if args.flagged:
            write_flagged_csv(args.flagged, forms, flags)
        if args.html:
            write_html(args.html, rep)
        print("%d forms, %d rows rejected, %d Tier 1 flagged (%.2f%%). Report SHA-256 %s" % (
            len(forms), len(errors), rep["tier1_flagged_forms"], rep["tier1_flag_rate_pct"], rep["sha256"]))
    elif args.cmd == "verify":
        ok, claimed = verify_report(args.report)
        print("OK: internally consistent (not a signature)" if ok else "FAILED: contents do not match recorded checksum")
        return 0 if ok else 1
    elif args.cmd == "plant":
        res = run_plant(args.n, args.seed, calib_sims=args.sims)
        print_plant(res)
        if args.out:
            with open(args.out, "w", encoding="utf-8") as fh:
                json.dump(res, fh, indent=2)
    elif args.cmd == "demo-data":
        forms = make_world(args.n, args.seed, noise=True)
        inject("I4", forms, 0.01, random.Random(args.seed))
        inject("I1", forms, 0.01, random.Random(args.seed + 1))
        write_forms_csv(args.out, forms)
        print("Wrote SYNTHETIC demo data to %s (%d forms)" % (args.out, len(forms)))
    return 0


if __name__ == "__main__":
    sys.exit(main())
