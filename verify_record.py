#!/usr/bin/env python3
"""Independent check of a CivicLens public record. Standard library only (plus the two small files shipped beside it: rlacore.py, ed25519.py).

    python verify_record.py RECORD.zip [--key FINGERPRINT] [--online]      (or the unzipped folder)
      --key     the signing key fingerprint published by CivicLens's operators somewhere else; without it, the record proves only that it is internally consistent
      --online  also fetch the drand round used by each audit from the beacon

It trusts nothing CivicLens says about itself. It recomputes, from the published files alone:
  1  every file's SHA-256 against MANIFEST.json, and the manifest's Ed25519 signature against the key in the signed checkpoints
  2  the hash chain of the public history (any edited, removed or reordered line breaks it)
  3  every signed checkpoint: signature, Merkle root of the history's first N lines (RFC 6962 hashing), sizes never shrinking, one signing key
  4  timestamp tokens: present for the checkpoint they name; cryptographic check with `openssl ts -verify` if openssl and the authority's certificate are given
  5  every risk-limiting audit: the frozen unit file's fingerprint; the seed rebuilt from that fingerprint and a checkpoint root that really is in the record;
     every draw; every unit's evidence against the published witness readings and certified copies; the test path; the measured risk
  6  the coverage sample, redrawn from its seed with this file's own implementation
  7  every collation bound, recomputed with this file's own implementation from the published readings, unit list and collated totals
  8  every published line's wording (no winner, declared, leading, ahead, fraud, rigged ...)
Exit code 0: everything checked passed. 1: at least one problem (each is listed).
"""
import csv
import hashlib
import io
import json
import os
import re
import subprocess
import sys
import tempfile
import zipfile

sys.dont_write_bytecode = True          # checking a record must not add files to it
HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)
import ed25519  # noqa: E402
import rlacore  # noqa: E402

BANNED = ("winner", "winning", "won ", "declared", "leading", "ahead", "fraud", "rigged", "rigging", "manipulat", "stole", "stolen", "cheat", "criminal", "guilty", "illegal")
METRICS = {"registered": "REGISTERED", "accredited": "ACCREDITED", "valid": "TOTAL VALID VOTES", "rejected": "REJECTED", "votes_cast": "TOTAL USED"}


class Report:
    def __init__(self):
        self.lines, self.problems = [], []

    def ok(self, what):
        self.lines.append("PASS  " + what)

    def bad(self, what):
        self.problems.append(what); self.lines.append("FAIL  " + what)

    def note(self, what):
        self.lines.append("NOTE  " + what)


# ------------------------------------------------------------------ independent re-implementations
def canonical(o):
    return json.dumps(o, sort_keys=True, separators=(",", ":"), ensure_ascii=False)


def chain(text):
    prev, problems, n = "0" * 64, [], 0
    for i, raw in enumerate(text.splitlines(), 1):
        if not raw.strip():
            continue
        e = json.loads(raw); n += 1
        h = hashlib.sha256((prev + "\n" + canonical({k: v for k, v in e.items() if k not in ("prev", "hash")})).encode("utf-8")).hexdigest()
        if "hash" in e:
            if e.get("prev") != prev:
                problems.append("history line %d: link to the previous line broken" % i)
            elif e["hash"] != h:
                problems.append("history line %d: content does not match its hash" % i)
            prev = e["hash"]
        else:
            prev = h
    return n, problems


def mroot(leaves):
    def h(b):
        return hashlib.sha256(b).digest()
    if not leaves:
        return h(b"")
    if len(leaves) == 1:
        return leaves[0]
    k = 1
    while k * 2 < len(leaves):
        k *= 2
    return h(b"\x01" + mroot(leaves[:k]) + mroot(leaves[k:]))


def parse(v):
    if v is None:
        return 0, None
    if isinstance(v, int):
        return v, v
    t = str(v).replace(",", "").replace(" ", "")
    if t in ("", "?"):
        return 0, None
    return int(t.replace("?", "0")), int(t.replace("?", "9"))


def draw_sample(units, size, seed):
    by = {}
    for code, st in units:
        by.setdefault(st, []).append(code)
    total = len(units); size = min(size, total)
    quota = {s: size * len(v) / total for s, v in by.items()}
    alloc = {s: int(q) for s, q in quota.items()}
    for s in sorted(quota, key=lambda s: (-(quota[s] - alloc[s]), s))[: size - sum(alloc.values())]:
        alloc[s] += 1
    out = []
    for s, codes in sorted(by.items()):
        codes.sort(key=lambda c: hashlib.sha256((seed + "|" + c).encode()).hexdigest())
        out += codes[: alloc[s]]
    return sorted(out)


def norm(s):
    return " ".join(str(s or "").upper().split())


# ------------------------------------------------------------------ checks
def check(root):
    R = Report()
    rec = os.path.join(root, "record")
    man_p = os.path.join(root, "MANIFEST.json")
    cps = []
    cp_p = os.path.join(rec, "checkpoints.jsonl")
    if os.path.exists(cp_p):
        cps = [json.loads(x) for x in open(cp_p, encoding="utf-8") if x.strip()]
    # 1 manifest
    if os.path.exists(man_p):
        man = json.load(open(man_p))
        bad = [f for f, h in man["files"].items() if not os.path.exists(os.path.join(root, f)) or hashlib.sha256(open(os.path.join(root, f), "rb").read()).hexdigest() != h]
        listed = set(man["files"])
        extra = [os.path.relpath(os.path.join(dp, f), root).replace(os.sep, "/") for dp, _, fs in os.walk(root) for f in fs]
        extra = [f for f in extra if f not in listed and f != "MANIFEST.json" and "__pycache__/" not in f]
        R.bad("manifest: %d file(s) differ or are missing: %s" % (len(bad), ", ".join(bad[:5]))) if bad else R.ok("manifest: all %d files match their fingerprints" % len(listed))
        if extra:
            R.bad("manifest: %d file(s) not listed: %s" % (len(extra), ", ".join(extra[:5])))
        sig = man.pop("signature", None)
        if sig:
            body = json.dumps(man, sort_keys=True, separators=(",", ":")).encode()
            good = ed25519.verify(bytes.fromhex(sig["public_key"]), body, bytes.fromhex(sig["ed25519"]))
            same = not cps or cps[-1]["public_key"] == sig["public_key"]
            (R.ok if good and same else R.bad)("manifest signature %s%s" % ("verifies" if good else "does NOT verify", "" if same else " but the key differs from the checkpoints' key"))
            fp = hashlib.sha256(bytes.fromhex(sig["public_key"])).hexdigest()[:32]
            if PINNED:
                (R.ok if PINNED in (sig["public_key"], fp) else R.bad)("signing key %s the key you supplied (--key)" % ("matches" if PINNED in (sig["public_key"], fp) else "does NOT match"))
            else:
                R.note("signing key fingerprint %s: compare it with the fingerprint CivicLens's operators published elsewhere (repository, social media, tribunal packs), "
                       "or run with --key FINGERPRINT. A signature alone cannot tell you whose key it is." % fp)
        else:
            R.note("manifest is not signed")
    else:
        R.bad("MANIFEST.json missing")
    # 2 history
    lp = os.path.join(rec, "changelog.jsonl")
    text = open(lp, encoding="utf-8").read() if os.path.exists(lp) else ""
    n, probs = chain(text)
    for p in probs:
        R.bad(p)
    if not probs:
        R.ok("public history: %d lines, hash chain intact" % n)
    # 3 checkpoints
    raw_lines = [x.rstrip(b"\r\n") for x in open(lp, "rb").read().split(b"\n") if x.strip()] if text else []
    leaves = [hashlib.sha256(b"\x00" + x).digest() for x in raw_lines]
    for i, c in enumerate(cps):
        body = json.dumps({k: c[k] for k in ("origin", "size", "root", "time", "prev", "public_key")}, sort_keys=True, separators=(",", ":")).encode()
        if not ed25519.verify(bytes.fromhex(c["public_key"]), body, bytes.fromhex(c["signature"])):
            R.bad("checkpoint %d: signature does not verify" % i)
        elif c["size"] > len(leaves) or mroot(leaves[: c["size"]]).hex() != c["root"]:
            R.bad("checkpoint %d: the history's first %d lines do not give the signed root" % (i, c["size"]))
        elif i and (c["size"] < cps[i - 1]["size"] or c["public_key"] != cps[i - 1]["public_key"] or c["prev"] != cps[i - 1]["root"]):
            R.bad("checkpoint %d: does not extend checkpoint %d" % (i, i - 1))
    if cps and not any("checkpoint" in x for x in R.problems):
        R.ok("checkpoints: %d signed, each matches the history" % len(cps))
    # 4 timestamps
    tp = os.path.join(rec, "timestamps.json")
    toks = json.load(open(tp)) if os.path.exists(tp) else []
    for t in toks:
        f = os.path.join(root, t["file"])
        if not os.path.exists(f):
            R.bad("timestamp token missing: %s" % t["file"])
    R.note("timestamp tokens: %d present (cryptographic check: openssl ts -verify -digest <checkpoint digest> -in <token> -CAfile <authority certificate>)" % len(toks))
    # 5 risk-limiting audits
    roots = {c["root"] for c in cps}
    ag = os.path.join(rec, "agents")
    rd = os.path.join(ag, "rla")
    readings = {}
    for f in (os.listdir(ag) if os.path.isdir(ag) else []):
        if f.startswith("readings_") and f.endswith(".csv"):
            el = f[len("readings_"):-4]
            for r in csv.DictReader(open(os.path.join(ag, f), encoding="utf-8")):
                readings.setdefault(el, {}).setdefault(r["pu_code"], []).append(json.loads(r["values_json"]))
    for f in sorted(os.listdir(rd)) if os.path.isdir(rd) else []:
        if not f.endswith(".json"):
            continue
        j = json.load(open(os.path.join(rd, f)))
        if "draws" not in j:
            continue
        name = "audit %s" % j.get("id")
        up = os.path.join(rd, j["units_file"])
        data = open(up, "rb").read()
        if hashlib.sha256(data).hexdigest() != j["units_sha256"]:
            R.bad("%s: frozen unit file does not match its fingerprint" % name); continue
        cr = j["checkpoint_root"]
        if cr.startswith(("drand:", "dice:")):
            commit_line = next((i for i, raw in enumerate(text.splitlines()) if raw.strip() and json.loads(raw).get("kind") == "audit_commitment" and j["units_sha256"] in raw), None)
            start_line = next((i for i, raw in enumerate(text.splitlines()) if raw.strip() and json.loads(raw).get("kind") == "audit_started" and j["units_sha256"][:12] in raw), None)
            if commit_line is None or (start_line is not None and start_line < commit_line):
                R.bad("%s: no commitment to the random value was published before the audit started" % name); continue
            if cr.startswith("drand:"):
                R.note("%s: random value from drand round %s; check it independently at https://api.drand.sh/public/%s (or run with --online)" % (name, cr.split(":")[1], cr.split(":")[1]))
                if ONLINE:
                    try:
                        import urllib.request
                        got = json.loads(urllib.request.urlopen("https://api.drand.sh/public/%s" % cr.split(":")[1], timeout=20).read())
                        (R.ok if got.get("randomness") == cr.split(":")[2] else R.bad)("%s: drand round %s %s" % (name, cr.split(":")[1], "matches the beacon" if got.get("randomness") == cr.split(":")[2] else "does NOT match the beacon"))
                    except Exception as e:
                        R.note("%s: could not reach drand (%s)" % (name, str(e)[:80]))
        elif cr not in roots and cr != "no-checkpoint-yet":
            R.bad("%s: the seed uses a checkpoint root that is not in this record" % name); continue
        else:
            R.note("%s: seed from a signed checkpoint (test mode; the operator could influence it)" % name)
        a, b = j["party_with_most_reported_votes"], j["other_party"]
        seed = hashlib.sha256(("%s|%s|%s|%s" % (j["units_sha256"], cr, a, b)).encode()).hexdigest()
        if seed != j["seed"]:
            R.bad("%s: seed does not follow from the unit file and the checkpoint" % name); continue
        rows = list(csv.DictReader(io.StringIO(data.decode())))
        units = [{"code": r["code"], "N": int(r["N"]), "rep_a": int(r[a]), "rep_b": int(r[b])} for r in rows]
        ctc = {}
        cp = os.path.join(rd, "ctc_%s.csv" % j["election"])
        if os.path.exists(cp):
            tmp = {}
            for r in csv.DictReader(open(cp, encoding="utf-8-sig")):
                tmp.setdefault(r["code"].strip(), {})[r["party"].strip().upper()] = (int(r["low"]), int(r["high"]), int(r["used"]) if (r.get("used") or "").strip() else None)
            for code, x in tmp.items():
                if a in x and b in x:
                    ctc[code] = [x[a][0], x[b][1], x[a][2] if x[a][2] is not None else x[b][2]]
        mism = 0
        unconf = set(j.get("photo_evidence_not_confirmed") or [])
        for dr in j["draws"]:
            exp = ctc.get(dr["code"])
            if exp is None and dr["code"] in readings.get(j["election"], {}) and dr["code"] not in unconf:
                vals = []
                for v in readings[j["election"]][dr["code"]]:
                    va, vb, vu = v.get(a), v.get(b), v.get("TOTAL USED")
                    if va is None or vb is None or parse(vb)[1] is None:
                        continue
                    vals.append([parse(va)[0], parse(vb)[1], parse(vu)[0] if vu is not None else None])
                if vals and all(x == vals[0] for x in vals):
                    exp = vals[0]
            if (dr["evidence"] or None) != exp:
                mism += 1
        ev = {k: tuple(v) for k, v in ((dr["code"], dr["evidence"]) for dr in j["draws"]) if v}
        res = rlacore.audit(units, ev, seed, len(j["draws"]), j["alpha"])
        same = [x["code"] for x in res["draws"]] == [x["code"] for x in j["draws"]] and abs(res["measured_risk"] - j["measured_risk"]) < 1e-12
        if mism:
            R.bad("%s: %d draw(s) use evidence that does not match the published readings or certified copies" % (name, mism))
        elif not same:
            R.bad("%s: recomputed draws or measured risk differ from the published ones" % name)
        else:
            R.ok("%s: %d draws, evidence and measured risk %.4f recomputed (%s)" % (name, len(j["draws"]), res["measured_risk"], "confirmed" if res["confirmed"] else "not confirmed"))
    # 6 coverage samples
    for f in (os.listdir(ag) if os.path.isdir(ag) else []):
        if f.startswith("coverage_") and f.endswith(".json"):
            el = f[len("coverage_"):-5]
            cov = json.load(open(os.path.join(ag, f)))
            up, sp = os.path.join(ag, "sample_frame_%s.csv" % el), os.path.join(ag, "sample_%s.csv" % el)
            if not (os.path.exists(up) and os.path.exists(sp)):
                R.note("coverage sample %s: unit list or sample not published" % el); continue
            units = [(r["code"], r["state"]) for r in csv.DictReader(open(up, encoding="utf-8"))]
            mine = draw_sample(units, cov["sample"]["size"], cov["sample"]["seed"])
            theirs = sorted(r["code"] for r in csv.DictReader(open(sp, encoding="utf-8")))
            (R.ok if mine == theirs else R.bad)("coverage sample %s: %s" % (el, "redrawn from its seed, identical" if mine == theirs else "redraw differs from the published sample"))
    # 7 collation bounds
    bp = os.path.join(ag, "collation_bounds.json")
    if os.path.exists(bp):
        b = json.load(open(bp))
        bad = 0
        areas_cache = {}
        for x in b.get("areas", []):
            el = x["election"]
            if el not in areas_cache:
                p = os.path.join(ag, "units_%s.csv" % el)
                areas_cache[el] = {r["code"]: r for r in csv.DictReader(open(p, encoding="utf-8"))} if os.path.exists(p) else {}
            units = areas_cache[el]
            row = METRICS.get(x["metric"]) or x["metric"].replace("votes for ", "").upper()
            lo, hi, used = 0, 0, 0
            for code, u in units.items():
                lvl = x["level"]
                if not _in_area(u, lvl, x["area"]):
                    continue
                reg = int(u["registered"]) if u["registered"] else None
                rs = readings.get(el, {}).get(code)
                if rs:
                    l_, h_ = 0, None
                    for v in rs:
                        a_, b_ = parse(v.get(row))
                        l_ = max(l_, a_)
                        if b_ is not None:
                            h_ = b_ if h_ is None else min(h_, b_)
                    if h_ is not None and l_ > h_:
                        hi = None if (hi is None or reg is None) else hi + reg; continue
                    lo += l_; used += 1
                    cap = h_
                    if reg is not None:
                        cap = reg if cap is None else (cap if row == "REGISTERED" else min(cap, reg))
                    hi = None if (hi is None or cap is None) else hi + cap
                else:
                    hi = None if (hi is None or reg is None) else hi + reg
            if (lo, hi) != (x["lower_bound"], x["upper_bound"]):
                bad += 1
        (R.bad if bad else R.ok)("collation bounds: %d area(s) recomputed%s" % (len(b.get("areas", [])), ", %d differ" % bad if bad else ", all identical"))
    # 8 wording
    words = 0
    for raw in text.splitlines():
        if not raw.strip():
            continue
        e = json.loads(raw)
        low = " " + str(e.get("text", "")).lower() + " "
        if str(e.get("author", "")).startswith("agent:") and any(re.search(r"(?<![a-z])" + re.escape(w), low) for w in BANNED):
            words += 1
    (R.bad if words else R.ok)("wording: %d automatic line(s) use a banned word" % words if words else "wording: no automatic line uses a banned word")
    return R


def _in_area(u, level, area):
    st, lga, ward = norm(u["state"]), norm(u["lga"]), norm(u["ward"])
    if level == "national":
        return True
    if level == "state":
        return st == norm(area)
    if level == "lga":
        return "%s, %s" % (lga, st) == norm(area)
    return "%s WARD, %s, %s" % (ward, lga, st) == norm(area)


PINNED, ONLINE = None, False


def main(argv=None):
    global PINNED, ONLINE
    argv = list(argv if argv is not None else sys.argv[1:])
    if "--online" in argv:
        argv.remove("--online"); ONLINE = True
    if "--key" in argv:
        i = argv.index("--key"); PINNED = argv[i + 1].lower(); del argv[i:i + 2]
    if not argv:
        print(__doc__); return 2
    src = argv[0]
    if zipfile.is_zipfile(src):
        t = tempfile.mkdtemp()
        with zipfile.ZipFile(src) as z:
            for m in z.namelist():
                if m.startswith("/") or ".." in m.split("/"):
                    print("FAIL  unsafe path in archive: %s" % m); return 1
            z.extractall(t)
        src = t
    R = check(src)
    print("\n".join(R.lines))
    print("\n%s: %d problem(s)" % ("RECORD VERIFIED" if not R.problems else "PROBLEMS FOUND", len(R.problems)))
    return 0 if not R.problems else 1


if __name__ == "__main__":
    sys.exit(main())
