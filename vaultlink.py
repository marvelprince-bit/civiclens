#!/usr/bin/env python3
"""Connects the encrypted evidence vault (evidence_workflow.py / transcribe.py) to the public, signed and timestamped history, and builds court packs from vault records.

    py vaultlink.py anchor WORKSPACE VAULT [--checkpoint] [--stamp]
    py vaultlink.py pack WORKSPACE VAULT REF OUT_DIR [--include-files]
    py vaultlink.py verify PACK_DIR

anchor: reads the vault (CIVICLENS_PILOT_KEY, and an admin or auditor CIVICLENS_PILOT_TOKEN), checks its chain, and writes one line to the public history:
  "Evidence vault anchored: N events, chain head H, content root R."
  H is the vault's own hash-chain head. R is a Merkle root over the SHA-256 of every vault event's plain content, so later anyone can be shown that one event
  (a document's intake, a reading, a decision) was in the vault at that time, without the vault key and without seeing any other event.
  --checkpoint signs a new checkpoint (needs CIVICLENS_SIGNING_KEY); --stamp then asks the configured timestamp authorities to stamp it (anchor.py).
  Nothing private goes into the public history: only counts and hashes.

pack: REF is a document or capture ID (e.g. EV-001), a transcription task ID (its decision, the two readings, the task and the document are included), or an event ID.
  The pack holds those events in plain form, each with its Merkle proof to R, the vault chain rows (hashes only) up to the anchor so H can be recomputed,
  the public history line with R and H, its proof to a signed checkpoint, any timestamp tokens, a draft certificate and verify_vault_pack.py, which checks all of it offline.
  Original files are included only with --include-files (a certified copy obtained under FOI can be; a citizen's photo is a lawyer's decision).
What a pack shows: these exact records were in the vault no later than the anchor's time and have not changed. It does not show a document is genuine or what it means.
"""
import argparse
import hashlib
import json
import os
import re
import shutil
import sys

import anchor as A
import courtpack as C
import investigator as inv
import merkle
from evidence_workflow import canon, require, sha
from transcribe import Vault

LINE = re.compile(r"Evidence vault anchored: (\d+) events, chain head ([0-9a-f]{64}), content root ([0-9a-f]{64})\.")

VERIFY = r'''#!/usr/bin/env python3
"""Offline check of this vault court pack. Needs only Python 3 and lib/merkle.py, lib/ed25519.py. Run: py verify_vault_pack.py"""
import hashlib, json, os, sys
HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, os.path.join(HERE, "lib"))
import merkle, ed25519
ok = True
def say(good, msg):
    global ok
    ok = ok and good
    print(("PASS  " if good else "FAIL  ") + msg)
def canon(v): return json.dumps(v, sort_keys=True, separators=(",", ":"), ensure_ascii=True, allow_nan=False).encode()
def sha(b): return hashlib.sha256(b).hexdigest()
man = json.load(open(os.path.join(HERE, "manifest.json")))
for name, h in sorted(man["files"].items()):
    p = os.path.join(HERE, name)
    say(os.path.exists(p) and sha(open(p, "rb").read()) == h, "file unchanged: " + name)
vp = json.load(open(os.path.join(HERE, "vault_proof.json")))
an = vp["anchor"]
root = bytes.fromhex(an["root"])
prev = "0" * 64
for i, (seq, eid, p, digest, ctsha) in enumerate(vp["chain"], 1):
    good = seq == i and p == prev and digest == sha(canon([i, eid, p, ctsha]))
    if not good:
        say(False, "vault chain row %d" % i); break
    prev = digest
say(prev == an["head"] and len(vp["chain"]) == an["events"], "the vault chain rows recompute to head %s... over %d events" % (an["head"][:16], an["events"]))
for item in vp["events"]:
    e = item["event"]
    lf = merkle.leaf(canon(e))
    say(merkle.verify_inclusion(item["index"], an["events"], lf, [bytes.fromhex(x) for x in item["proof"]], root), "event %s (%s) is inside content root" % (e["id"][:12], e["kind"]))
    say(vp["chain"][item["index"]][1] == e["id"], "event %s sits at position %d of the vault chain" % (e["id"][:12], item["index"] + 1))
pf = json.load(open(os.path.join(HERE, "proof.json")))
line = pf["log_line"]
say(an["root"] in line and an["head"] in line and (" %d events" % an["events"]) in line, "the public history line names this root, head and size")
lf = merkle.leaf(line.encode())
cp = pf["checkpoint"]
say(merkle.verify_inclusion(pf["index"], cp["size"], lf, [bytes.fromhex(x) for x in pf["proof"]], bytes.fromhex(cp["root"])), "the line is inside the checkpoint's Merkle root")
say(ed25519.verify(bytes.fromhex(cp["public_key"]), merkle._body(cp), bytes.fromhex(cp["signature"])), "the checkpoint signature verifies with public key " + cp["public_key"][:16] + "...")
for name in sorted(os.listdir(os.path.join(HERE, "originals"))) if os.path.isdir(os.path.join(HERE, "originals")) else []:
    h = sha(open(os.path.join(HERE, "originals", name), "rb").read())
    say(any(item["event"]["data"].get("sha256") == h for item in vp["events"]), "original file %s matches the fingerprint in its vault record" % name)
print()
for a in pf.get("timestamp_tokens", []):
    print("Independent timestamp from %s: check with OpenSSL against that authority's certificate:\n  openssl ts -verify -digest %s -in %s -CAfile <authority_certificate.pem>" % (a["tsa_url"], a["digest"], a["file"]))
print("\nRESULT: " + ("all checks passed" if ok else "SOME CHECKS FAILED"))
sys.exit(0 if ok else 1)
'''

CERT = """DRAFT CERTIFICATE ABOUT ELECTRONIC EVIDENCE (for your lawyer to review, correct and have signed; not legal advice)

I, ______________________ (name), of ______________________ (address), occupying the position of ______________________ in relation to the CivicLens system, state:

1. The records in events.json were created in the CivicLens evidence vault in the ordinary course of its use, at the times shown in each record, and are reproduced here unaltered.
   {doc_line}
2. The vault is an append-only, encrypted store in which every record is linked to the previous one by a SHA-256 hash chain. On {anchored_at} (UTC) the state of the vault ({events} records,
   chain head {head}, content root {root}) was written to CivicLens's public history, which is covered by signed checkpoint number {cp_index} (public key published at ______________________ ).
3. During the period from ______ to ______ the system was used regularly to store and process such material, was operating properly, and any period in which it was not operating properly did not affect
   the accuracy of these records. [Complete from your logs; do not sign if you cannot truthfully say this.]
4. The readings in this pack were made by two persons working separately, and settled by a third person, as recorded in the events. [Name them only if your lawyer advises.]
5. I produced the attached pack with the command: py vaultlink.py pack ... on ______ (date).

Signed: ______________________   Date: ______________   Place: ______________________
"""


def _open(vault, env=None):
    env = env if env is not None else os.environ
    key = env.get("CIVICLENS_PILOT_KEY", "").encode()
    require(key, "set CIVICLENS_PILOT_KEY")
    return Vault(vault, key, env.get("CIVICLENS_PILOT_TOKEN"))


def _content(events):
    leaves = [merkle.leaf(canon(e)) for e in events]
    return leaves, merkle.root(leaves).hex()


def anchor(d, vault, env=None, checkpoint=False, stamp=False, publisher=None):
    env = env if env is not None else os.environ
    w = _open(vault, env)
    try:
        v = w.verify()
        s = w._state()
    finally:
        w.close()
    n, head = len(s["events"]), s["head"]
    _, root = _content(s["events"])
    publisher = publisher or inv.load_config(d).get("publisher", "operator")
    db = inv.open_db(d)
    try:
        inv.event(db, "vault_anchor", "Evidence vault anchored: %d events, chain head %s, content root %s." % (n, head, root), author=publisher)
        db.commit()
        inv.publish(db, d, "election", publisher)
    finally:
        db.close()
    out = {"events": n, "head": head, "root": root, "objects": v["objects"]}
    if checkpoint:
        out["checkpoint"] = merkle.checkpoint(d, env)
    if stamp:
        out["timestamps"] = A.stamp(d)
    return out


def _anchors(d):
    lp, _ = merkle._paths(d)
    if not os.path.exists(lp):
        return []
    res = []
    lines = [x.rstrip(b"\r\n") for x in open(lp, "rb").read().split(b"\n") if x.strip()]
    for i, raw in enumerate(lines):
        t = raw.decode("utf-8")
        m = LINE.search(t)
        if m:
            try:
                ts = json.loads(t).get("ts")
            except ValueError:
                ts = None
            res.append({"line_index": i, "line": t, "events": int(m.group(1)), "head": m.group(2), "root": m.group(3), "ts": ts})
    return res


def _related(t, s, ref):
    ev = s["events"]
    pos = {e["id"]: i for i, e in enumerate(ev)}
    if ref in pos:
        return [pos[ref]]
    if ref in t["tasks"]:
        require(ref in t["decisions"], "this task has no decision yet")
        k = t["tasks"][ref]
        idx = [pos[t["decisions"][ref]["id"]]] + [pos[x["id"]] for x in t["readings"][ref].values()]
        idx += [i for i, e in enumerate(ev) if e["kind"] == "ttask" and e["data"]["task"] == ref]
        idx += [i for i, e in enumerate(ev) if e["kind"] in ("document", "intake") and e["data"].get("submission") == k["document"]]
        return sorted(set(idx))
    idx = [i for i, e in enumerate(ev) if e["kind"] in ("document", "intake") and e["data"].get("submission") == ref]
    require(idx, "no document, capture, task or event called %r" % ref)
    return idx


def pack(d, vault, ref, out, include_files=False, env=None):
    w = _open(vault, env)
    try:
        w.verify()
        s, t = w._tstate()
        rows = [(r[0], r[1], r[2], r[3], sha(bytes(r[4]))) for r in w.db.execute("SELECT seq,id,prev,digest,payload FROM events ORDER BY seq")]
        want = _related(t, s, ref)
        cands = [a for a in _anchors(d) if a["events"] > max(want)]
        good = None
        for a in cands:
            n = a["events"]
            if n <= len(rows) and rows[n - 1][3] == a["head"] and _content(s["events"][:n])[1] == a["root"]:
                good = a
                break
        require(good is not None, "no public anchor covers these records yet; run: py vaultlink.py anchor WORKSPACE VAULT --checkpoint")
        n = good["events"]
        leaves, _ = _content(s["events"][:n])
        cps = merkle.checkpoints(d)
        cp_i = next((i for i, c in enumerate(cps) if c["size"] > good["line_index"]), None)
        require(cp_i is not None, "no signed checkpoint covers the anchor line yet; run: py merkle.py checkpoint WORKSPACE")
        cp = cps[cp_i]
        lp, cpp = merkle._paths(d)
        cp_digest = [hashlib.sha256(x).hexdigest() for x in open(cpp, "rb").read().split(b"\n") if x.strip()][cp_i]
        log_leaves = merkle.log_leaves(d)[: cp["size"]]
        os.makedirs(out, exist_ok=False)
        items = [{"index": i, "event": s["events"][i], "proof": [x.hex() for x in merkle.inclusion(i, leaves)]} for i in want]
        json.dump({"ref": ref, "anchor": {k: good[k] for k in ("events", "head", "root", "ts")}, "events": items, "chain": [list(r) for r in rows[:n]]},
                  open(os.path.join(out, "vault_proof.json"), "w"), indent=1, sort_keys=True)
        json.dump([x["event"] for x in items], open(os.path.join(out, "events.json"), "w"), indent=1, sort_keys=True)
        tokens = []
        for a in A.read(d, cp["size"]):
            if a["checkpoint_digest"] == cp_digest and a["token_sha256"]:
                src = os.path.join(d, "archive", "objects", a["token_sha256"] + a["token_ext"])
                if os.path.exists(src):
                    name = "timestamps/%s%s" % (a["token_sha256"][:16], a["token_ext"])
                    os.makedirs(os.path.join(out, "timestamps"), exist_ok=True)
                    shutil.copyfile(src, os.path.join(out, name))
                    tokens.append({"tsa_url": a["tsa_url"], "digest": cp_digest, "file": name})
        json.dump({"index": good["line_index"], "log_line": good["line"], "leaf_hash": merkle.leaf(good["line"].encode()).hex(), "checkpoint": cp,
                   "checkpoint_digest_sha256": cp_digest, "proof": [x.hex() for x in merkle.inclusion(good["line_index"], log_leaves)], "timestamp_tokens": tokens},
                  open(os.path.join(out, "proof.json"), "w"), indent=1, sort_keys=True)
        docs = [x["event"]["data"] for x in items if x["event"]["kind"] in ("document", "intake")]
        doc_line = ("The document %s has SHA-256 %s." % (docs[0]["submission"], docs[0]["sha256"])) if docs else ""
        open(os.path.join(out, "certificate_DRAFT.txt"), "w", encoding="utf-8").write(
            CERT.format(doc_line=doc_line, anchored_at=good["ts"], events=n, head=good["head"], root=good["root"], cp_index=cp_i))
        here = os.path.dirname(os.path.abspath(__file__))
        os.makedirs(os.path.join(out, "lib"))
        for m in ("merkle.py", "ed25519.py"):
            shutil.copyfile(os.path.join(here, m), os.path.join(out, "lib", m))
        open(os.path.join(out, "verify_vault_pack.py"), "w", encoding="utf-8").write(VERIFY)
        if include_files:
            os.makedirs(os.path.join(out, "originals"))
            for dd in docs:
                b = w.crypt.decrypt(w.db.execute("SELECT ciphertext FROM objects WHERE sha=?", (dd["sha256"],)).fetchone()[0])
                require(sha(b) == dd["sha256"], "object corruption")
                ext = {"application/pdf": ".pdf", "image/png": ".png", "image/jpeg": ".jpg", "image/webp": ".webp"}.get(dd["mime"], "")
                open(os.path.join(out, "originals", dd["sha256"] + ext), "wb").write(b)
        open(os.path.join(out, "README.txt"), "w", encoding="utf-8").write(__doc__.split("pack:")[1].split("What a pack")[0].strip() + "\n\nTo check: py verify_vault_pack.py\nOriginal files included: %s\n" % ("yes" if include_files else "no (fingerprints only)"))
        man = {}
        for root_, _, fs in os.walk(out):
            for f in fs:
                p = os.path.join(root_, f)
                rel = os.path.relpath(p, out).replace("\\", "/")
                if rel != "manifest.json" and "__pycache__" not in rel:
                    man[rel] = hashlib.sha256(open(p, "rb").read()).hexdigest()
        json.dump({"built_at": inv.now(), "files": man}, open(os.path.join(out, "manifest.json"), "w"), indent=1, sort_keys=True)
        return {"out": out, "events": len(items), "anchor_events": n, "checkpoint": cp_i, "timestamps": len(tokens), "files_included": include_files}
    finally:
        w.close()


def main(argv=None):
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    sub = ap.add_subparsers(dest="cmd", required=True)
    a = sub.add_parser("anchor"); a.add_argument("workspace"); a.add_argument("vault"); a.add_argument("--checkpoint", action="store_true"); a.add_argument("--stamp", action="store_true")
    p = sub.add_parser("pack"); p.add_argument("workspace"); p.add_argument("vault"); p.add_argument("ref"); p.add_argument("out"); p.add_argument("--include-files", action="store_true")
    v = sub.add_parser("verify"); v.add_argument("pack")
    x = ap.parse_args(argv)
    if x.cmd == "anchor":
        print(json.dumps(anchor(x.workspace, x.vault, checkpoint=x.checkpoint, stamp=x.stamp), indent=1, default=str))
    elif x.cmd == "pack":
        print(json.dumps(pack(x.workspace, x.vault, x.ref, x.out, x.include_files), indent=1))
    else:
        import subprocess
        return subprocess.call([sys.executable, os.path.join(x.pack, "verify_vault_pack.py")])
    return 0


if __name__ == "__main__":
    sys.exit(main())
