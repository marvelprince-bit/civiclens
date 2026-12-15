#!/usr/bin/env python3
"""Public election record and its independent check, after ElectionGuard's principle that anyone, using only what is published, can check every computed
result (ElectionGuard specification, Benaloh and Naehrig, Microsoft Research; principles adopted, no code reused; ElectionGuard's encrypted-ballot
cryptography does not apply here, because CivicLens never touches ballots).

    py record.py export DIR OUT.zip         the whole public record plus the verifier, with a signed manifest
    py verify_record.py OUT.zip             anyone, anywhere, standard library only: re-checks everything below

The agent `record` writes, every round, the inputs a verifier needs that are not already public files:
    public/agents/units_<election>.csv        INEC's polling unit list as loaded (code, state, LGA, ward, registered voters)
    public/agents/collated_<election>.csv     the collated totals CivicLens holds from INEC
    public/agents/readings_<election>.csv     every witness photo's machine reading (figures only, only once the AI accuracy gate is passed)
    public/agents/sample_<election>.csv       the coverage sample as drawn
What the verifier re-checks: every file against the signed manifest; the hash chain of the public history; every checkpoint's signature and Merkle root;
the timestamp tokens (when openssl is available); every risk-limiting audit (seed from the frozen unit file and a real checkpoint, the draws, the evidence
against the published readings and certified copies, the test path and the measured risk); the coverage sample (redrawn from its seed); every collation
bound (recomputed from the published readings, unit list and totals); and the wording of every published line.
"""
import argparse
import csv
import hashlib
import io
import json
import os
import shutil
import sys
import zipfile

import agents as A
import ag_collation as COL
import investigator as inv

HERE = os.path.dirname(os.path.abspath(__file__))
VERIFIER_FILES = ["verify_record.py", "rlacore.py", "ed25519.py"]


def _csv(rows, header):
    b = io.StringIO(); w = csv.writer(b); w.writerow(header); w.writerows(rows)
    return b.getvalue()


def record(d, db, env):
    """Agent: keeps the verifier's input files current."""
    n = {}
    elections = sorted({r[0] for r in db.execute("SELECT DISTINCT election FROM submissions WHERE election IS NOT NULL")} |
                       set((A.config(d).get("capture") or {}).get("elections") or {}) | {"pres2027"})
    gate = A.gate_ok(d)
    aggs = COL.latest_aggs(db) or []
    for el in elections:
        units = COL.unit_areas(db, el)
        if units:
            A.write_public(d, "units_%s.csv" % el, _csv([[c] + list(a[:3]) + ["" if a[3] is None else a[3]] for c, a in sorted(units.items())],
                                                        ["code", "state", "lga", "ward", "registered"]))
        rows = [[g["level"], g["state"], g["lga"], g["ward"], g["version"]] + ["" if g[m] is None else g[m] for m in COL.METRICS] + [g["parties"] or "{}"]
                for g in aggs if g["election"] == el]
        if rows:
            A.write_public(d, "collated_%s.csv" % el, _csv(rows, ["level", "state", "lga", "ward", "version"] + list(COL.METRICS) + ["parties_json"]))
        if gate:
            R = [r for r in A.readings(db, el)]
            A.write_public(d, "readings_%s.csv" % el, _csv([[r["pu_code"], r["sha"], json.dumps(r["values"], sort_keys=True), " ".join(r["models"])] for r in
                                                            sorted(R, key=lambda x: (x["pu_code"], x["sha"]))], ["pu_code", "photo_sha256", "values_json", "models"]))
        try:
            s = db.execute("SELECT pu_code, state, seed FROM coverage_sample WHERE election=? ORDER BY state, pu_code", (el,)).fetchall()
        except Exception:
            s = []
        if s:
            A.write_public(d, "sample_%s.csv" % el, _csv([[r[0], r[1]] for r in s], ["code", "state"]))
        n[el] = len(units)
    return n


def export(d, out, env=None):
    env = env if env is not None else os.environ
    tmp = out + ".building"
    shutil.rmtree(tmp, ignore_errors=True)
    os.makedirs(tmp)
    pub = os.path.join(d, "public")
    files = {}
    for root, _, names in os.walk(pub):
        for nm in names:
            if nm.endswith(".tmp"):
                continue
            src = os.path.join(root, nm)
            rel = os.path.join("record", os.path.relpath(src, pub)).replace(os.sep, "/")
            os.makedirs(os.path.dirname(os.path.join(tmp, rel)), exist_ok=True)
            shutil.copyfile(src, os.path.join(tmp, rel))
    try:
        import anchor
        tok = []
        for a in anchor.read(d):
            if a.get("granted") and a.get("token_sha256"):
                p = os.path.join(d, "archive", "objects", a["token_sha256"] + (a.get("token_ext") or ".tsr"))
                if os.path.exists(p):
                    rel = "record/timestamps/%s.tsr" % a["token_sha256"]
                    os.makedirs(os.path.join(tmp, "record", "timestamps"), exist_ok=True)
                    shutil.copyfile(p, os.path.join(tmp, rel))
                    tok.append({"checkpoint_size": a["checkpoint_size"], "checkpoint_digest": a["checkpoint_digest"], "tsa_url": a["tsa_url"], "file": rel})
        open(os.path.join(tmp, "record", "timestamps.json"), "w").write(json.dumps(tok, indent=1))
    except Exception:
        pass
    os.makedirs(os.path.join(tmp, "verifier"))
    for f in VERIFIER_FILES:
        shutil.copyfile(os.path.join(HERE, f), os.path.join(tmp, "verifier", f))
    for root, _, names in os.walk(tmp):
        for nm in names:
            p = os.path.join(root, nm)
            files[os.path.relpath(p, tmp).replace(os.sep, "/")] = hashlib.sha256(open(p, "rb").read()).hexdigest()
    man = {"created_at": inv.now(), "files": dict(sorted(files.items())), "note": "Check with: python verifier/verify_record.py <this folder or zip>"}
    body = json.dumps(man, sort_keys=True, separators=(",", ":")).encode()
    v = env.get("CIVICLENS_SIGNING_KEY", "").strip()
    if len(v) == 64:
        import ed25519
        seed = bytes.fromhex(v)
        man["signature"] = {"public_key": ed25519.public_key(seed).hex(), "ed25519": ed25519.sign(seed, body).hex()}
    open(os.path.join(tmp, "MANIFEST.json"), "w").write(json.dumps(man, indent=1, sort_keys=True))
    with zipfile.ZipFile(out, "w", zipfile.ZIP_DEFLATED) as z:
        for root, _, names in os.walk(tmp):
            for nm in sorted(names):
                p = os.path.join(root, nm)
                z.write(p, os.path.relpath(p, tmp))
    shutil.rmtree(tmp, ignore_errors=True)
    return {"file": out, "files": len(files) + 1, "sha256": hashlib.sha256(open(out, "rb").read()).hexdigest(), "signed": "signature" in man}


def main(argv=None):
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    s = ap.add_subparsers(dest="cmd", required=True)
    e = s.add_parser("export"); e.add_argument("dir"); e.add_argument("out")
    a = ap.parse_args(argv)
    db = A.open_db(a.dir)
    try:
        import rla
        rla.audit(a.dir, db, os.environ)          # audits and their inputs refreshed together, so the export is consistent
        record(a.dir, db, os.environ); db.commit()
    finally:
        db.close()
    print(json.dumps(export(a.dir, a.out), indent=1))
    return 0


if __name__ == "__main__":
    sys.exit(main())
