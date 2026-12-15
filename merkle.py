#!/usr/bin/env python3
"""Signed checkpoints over the public history, with Merkle proofs (RFC 6962 / RFC 9162 hashing).

The hash chain in changelog.jsonl shows that no line was changed. A signed checkpoint adds two things a chain cannot:
  1. anyone holding an older checkpoint can check, with a short proof, that the log today still contains everything it contained then (it only ever grew);
  2. anyone can check that one particular line is in the log without downloading the rest.
Checkpoints are only as good as the people who keep copies. Mirror public/checkpoints.jsonl somewhere CivicLens does not control.

    py merkle.py keygen                      prints a new signing seed ONCE. Put it in the environment variable CIVICLENS_SIGNING_KEY. It is never written to a file here.
    py merkle.py checkpoint WORKSPACE        appends a signed checkpoint if the log has grown
    py merkle.py verify WORKSPACE            checks every signature, every consecutive pair with a consistency proof, and the log itself against the newest checkpoint
    py merkle.py prove WORKSPACE N           inclusion proof for line N (0 based)
"""
import hashlib
import json
import os
import sys
import time

import ed25519

ENV = "CIVICLENS_SIGNING_KEY"


def _h(b):
    return hashlib.sha256(b).digest()


def leaf(data):
    return _h(b"\x00" + data)


def node(a, b):
    return _h(b"\x01" + a + b)


def _k(n):
    k = 1
    while k * 2 < n:
        k *= 2
    return k


def root(leaves):
    n = len(leaves)
    if n == 0:
        return _h(b"")
    if n == 1:
        return leaves[0]
    k = _k(n)
    return node(root(leaves[:k]), root(leaves[k:]))


def consistency(m, leaves):
    def sub(m, d, b):
        n = len(d)
        if m == n:
            return [] if b else [root(d)]
        k = _k(n)
        if m <= k:
            return sub(m, d[:k], b) + [root(d[k:])]
        return sub(m - k, d[k:], False) + [root(d[:k])]
    if m == 0 or m > len(leaves):
        raise ValueError("bad size")
    return sub(m, leaves, True)


def verify_consistency(first, second, r1, r2, proof):
    if first == second:
        return r1 == r2 and not proof
    if first == 0 or first > second:
        return False
    proof = list(proof)
    if first & (first - 1) == 0:
        proof.insert(0, r1)
    if not proof:
        return False
    fn, sn = first - 1, second - 1
    while fn & 1:
        fn >>= 1
        sn >>= 1
    fr = sr = proof[0]
    for c in proof[1:]:
        if sn == 0:
            return False
        if fn & 1 or fn == sn:
            fr, sr = node(c, fr), node(c, sr)
            while not fn & 1 and fn != 0:
                fn >>= 1
                sn >>= 1
        else:
            sr = node(sr, c)
        fn >>= 1
        sn >>= 1
    return fr == r1 and sr == r2 and sn == 0


def inclusion(i, leaves):
    n = len(leaves)
    if n == 1:
        return []
    k = _k(n)
    if i < k:
        return inclusion(i, leaves[:k]) + [root(leaves[k:])]
    return inclusion(i - k, leaves[k:]) + [root(leaves[:k])]


def verify_inclusion(i, n, lf, proof, r):
    fn, sn, h = i, n - 1, lf
    for p in proof:
        if sn == 0:
            return False
        if fn & 1 or fn == sn:
            h = node(p, h)
            while not fn & 1 and fn != 0:
                fn >>= 1
                sn >>= 1
        else:
            h = node(h, p)
        fn >>= 1
        sn >>= 1
    return sn == 0 and h == r


# ---------------------------------------------------------------- files
def _paths(d):
    p = os.path.join(d, "public")
    return os.path.join(p, "changelog.jsonl"), os.path.join(p, "checkpoints.jsonl")


def log_leaves(d):
    lp, _ = _paths(d)
    if not os.path.exists(lp):
        return []
    with open(lp, "rb") as fh:
        return [leaf(x.rstrip(b"\r\n")) for x in fh.read().split(b"\n") if x.strip()]


def checkpoints(d):
    _, cp = _paths(d)
    if not os.path.exists(cp):
        return []
    with open(cp, "r", encoding="utf-8") as fh:
        return [json.loads(x) for x in fh if x.strip()]


def _body(c):
    return json.dumps({k: c[k] for k in ("origin", "size", "root", "time", "prev", "public_key")}, sort_keys=True, separators=(",", ":")).encode()


def seed_from_env(env=None):
    v = (env if env is not None else os.environ).get(ENV, "").strip()
    if len(v) != 64:
        raise SystemExit("Set %s to the 64 hex characters from `merkle.py keygen` (an environment variable, never a file)." % ENV)
    return bytes.fromhex(v)


def checkpoint(d, env=None, now=None, origin="civiclens"):
    leaves = log_leaves(d)
    if not leaves:
        return None
    seed = seed_from_env(env)
    old = checkpoints(d)
    r = root(leaves).hex()
    if old and old[-1]["size"] == len(leaves) and old[-1]["root"] == r:
        return None
    pub = ed25519.public_key(seed).hex()
    if old and old[-1]["public_key"] != pub:
        raise SystemExit("The signing key differs from the key on the last checkpoint. A key change must be announced by a person; it is not done automatically.")
    c = {"origin": origin, "size": len(leaves), "root": r, "time": now or time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime()), "prev": old[-1]["root"] if old else "", "public_key": pub}
    c["signature"] = ed25519.sign(seed, _body(c)).hex()
    _, cp = _paths(d)
    os.makedirs(os.path.dirname(cp), exist_ok=True)
    with open(cp, "a", encoding="utf-8") as fh:
        fh.write(json.dumps(c, sort_keys=True) + "\n")
    return c


def verify(d):
    leaves, cps = log_leaves(d), checkpoints(d)
    problems = []
    for i, c in enumerate(cps):
        if not ed25519.verify(bytes.fromhex(c["public_key"]), _body(c), bytes.fromhex(c["signature"])):
            problems.append("checkpoint %d: signature does not verify" % i)
        if c["size"] > len(leaves):
            problems.append("checkpoint %d: log is now shorter than it was (%d < %d)" % (i, len(leaves), c["size"]))
            continue
        if root(leaves[: c["size"]]).hex() != c["root"]:
            problems.append("checkpoint %d: the first %d lines of the log no longer give the signed root (history was changed)" % (i, c["size"]))
        if i:
            p = cps[i - 1]
            if p["public_key"] != c["public_key"]:
                problems.append("checkpoint %d: signing key changed from the previous one" % i)
            if c["size"] < p["size"]:
                problems.append("checkpoint %d: smaller than the one before" % i)
            elif c["size"] <= len(leaves):
                pr = consistency(p["size"], leaves[: c["size"]])
                if not verify_consistency(p["size"], c["size"], bytes.fromhex(p["root"]), bytes.fromhex(c["root"]), pr):
                    problems.append("checkpoint %d: not an extension of checkpoint %d" % (i, i - 1))
    return {"ok": not problems, "checkpoints": len(cps), "log_lines": len(leaves), "problems": problems,
            "unsigned_tail_lines": (len(leaves) - cps[-1]["size"]) if cps else len(leaves)}


def page(d, base, title, wrap, E):
    cps = checkpoints(d)
    v = verify(d) if cps else None
    intro = ("<h1>Signed checkpoints</h1><div class=box>Every so often CivicLens signs a short summary of its whole public history: how many entries it has and one fingerprint that depends on all of them. "
             "Anyone who saves a checkpoint can later prove, with a short mathematical proof, that today's history still contains everything it contained then and that nothing was removed or rewritten. "
             "This is only as strong as the number of people who keep copies. Save this page, or the checkpoints file, somewhere CivicLens does not control. "
             "A checkpoint shows that history was not changed. It does not show that what the history says is true.</div>")
    if not cps:
        return {"checkpoints.html": wrap("Signed checkpoints", "Signed summaries of the public history.", intro + "<p>No checkpoint has been signed yet.</p>", "", base, "checkpoints.html", title)}
    rows = "".join("<tr><td class=n>%s</td><td class=n>%d</td><td class=mono>%s</td><td class=mono>%s</td></tr>" % (E(c["time"]), c["size"], E(c["root"]), E(c["signature"][:32] + "...")) for c in reversed(cps))
    st = "<p><b>Checked just now:</b> %s (%d checkpoints, %d log entries, %d entries newer than the latest checkpoint).%s</p>" % (
        "all signatures and extensions verify" if v["ok"] else "PROBLEMS FOUND", v["checkpoints"], v["log_lines"], v["unsigned_tail_lines"], "" if v["ok"] else "<ul>" + "".join("<li>%s</li>" % E(x) for x in v["problems"]) + "</ul>")
    key = "<p>Public signing key: <span class=mono>%s</span>. A change of key is announced by a person and is never automatic.</p>" % E(cps[-1]["public_key"])
    return {"checkpoints.html": wrap("Signed checkpoints", "Signed summaries of the public history.", intro + st + key + "<div class=sc><table><tr><th class=n>Signed</th><th class=n>Entries</th><th>Root</th><th>Signature</th></tr>" + rows + "</table></div>", "", base, "checkpoints.html", title)}


def main(argv=None):
    a = list(argv if argv is not None else sys.argv[1:])
    if not a:
        print(__doc__)
        return 0
    if a[0] == "keygen":
        seed = os.urandom(32)
        print("SIGNING SEED (keep secret, shown once): %s" % seed.hex())
        print("PUBLIC KEY (publish): %s" % ed25519.public_key(seed).hex())
        return 0
    d = a[1]
    if a[0] == "checkpoint":
        c = checkpoint(d)
        print(json.dumps(c, indent=1) if c else "No new entries; nothing signed.")
        return 0
    if a[0] == "verify":
        v = verify(d)
        print(json.dumps(v, indent=1))
        return 0 if v["ok"] else 1
    if a[0] == "prove":
        leaves = log_leaves(d)
        i = int(a[2])
        print(json.dumps({"index": i, "size": len(leaves), "root": root(leaves).hex(), "proof": [x.hex() for x in inclusion(i, leaves)]}, indent=1))
        return 0
    print(__doc__)
    return 2


if __name__ == "__main__":
    sys.exit(main())
