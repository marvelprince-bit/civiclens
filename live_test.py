#!/usr/bin/env python3
"""Live test of the capture page with real phones. TEST ONLY: it makes its own test keys and keeps them in the test folder.

    py live_test.py start TESTDIR [--port 8090]     make the test workspace and keys (first time), start the capture server with sealing and checkpoints
    py live_test.py report TESTDIR                  what arrived: captures, witnesses, public history, checkpoints; builds tribunal packs and checks them

Then, in a second window, give it an HTTPS address phones can reach:
    cloudflared tunnel --url http://localhost:8090
and open the https://....trycloudflare.com address it prints on your phones.

Never use the test folder, its keys or its election name for the real election: real keys live only in environment variables (see V22_CAPTURE.md and V23_TRIBUNAL_WITNESS.md).
"""
import argparse
import json
import os
import secrets
import subprocess
import sys

import capture as CP
import merkle as M
import witness as WT

ELECTION = "livetest"


def _keys(d):
    p = os.path.join(d, "TEST_KEYS_ONLY_FOR_TESTING.json")
    if os.path.exists(p):
        return json.load(open(p))
    priv, pub = WT.keygen()
    k = {"note": "TEST ONLY. Never use these keys for a real election.", CP.KEY_ENV: secrets.token_hex(32), M.ENV: secrets.token_hex(32), WT.PUB_ENV: pub, WT.PRIV_ENV: priv}
    json.dump(k, open(p, "w"), indent=1)
    return k


def setup(d):
    os.makedirs(d, exist_ok=True)
    sp = os.path.join(d, "sources.json")
    if not os.path.exists(sp):
        json.dump({"publisher": "CivicLens live test", "sources": [],
                   "capture": {"elections": {ELECTION: "LIVE TEST ONLY (not a real election)"}, "seal_every_seconds": 30, "checkpoint_every_seconds": 120}}, open(sp, "w"), indent=1)
    return _keys(d)


def start(d, port):
    k = setup(d)
    env = dict(os.environ, **{x: k[x] for x in (CP.KEY_ENV, M.ENV, WT.PUB_ENV)})
    srv = CP.Server(("127.0.0.1", port), d, env=env)
    print("CivicLens LIVE TEST running on http://localhost:%d" % port)
    print("1. On this computer, open http://localhost:%d to try it." % port)
    print("2. For phones, open a SECOND PowerShell window and run:  cloudflared tunnel --url http://localhost:%d" % port)
    print("   then open the https://....trycloudflare.com address it prints, on each phone.")
    print("3. Stop with Ctrl+C, then run:  py live_test.py report %s" % d)
    try:
        srv.serve_forever()
    except KeyboardInterrupt:
        srv.sealer.once()
        print("stopped; public history sealed")


def report(d):
    import tribunal as TB
    k = setup(d)
    env = dict(os.environ, **{x: k[x] for x in (CP.KEY_ENV, M.ENV)})
    import threading
    s = CP.Sealer(d, threading.Lock(), env)
    s.last_cp = 0
    s.once()
    db = CP.open_db(d)
    try:
        caps = [dict(r) for r in db.execute("SELECT c.submission_id, c.received_at, c.phone_time, c.clock_skew_seconds, c.how_seen, c.files, c.server_quality, s.pu_code "
                                            "FROM captures c JOIN submissions s ON s.id=c.submission_id ORDER BY c.id")]
        wit = {r[0]: WT.status(db, r[0]) for r in db.execute("SELECT submission_id FROM witnesses")}
    finally:
        db.close()
    lp, cpp = M._paths(d)
    lines = sum(1 for x in open(lp, "rb") if x.strip()) if os.path.exists(lp) else 0
    cps = M.checkpoints(d)
    print("Captures: %d" % len(caps))
    for c in caps:
        files = json.loads(c["files"]); q = json.loads(c["server_quality"] or "{}")
        warn = sorted({w for v in q.values() for w in v.get("warnings", [])})
        print("  #%d %s  received %s  phone clock off by %s s  %d file(s)  witness: %s  quality: %s" % (
            c["submission_id"], c["pu_code"], c["received_at"], "?" if c["clock_skew_seconds"] is None else round(c["clock_skew_seconds"]), len(files),
            wit.get(c["submission_id"]) or "none", ", ".join(warn) or "no warnings"))
    print("Public history: %d lines; signed checkpoints: %d; verify: %s" % (lines, len(cps), "ok" if not M.verify(d).get("problems") else M.verify(d)["problems"][:3]))
    if caps:
        out = os.path.join(d, "tribunal_test_bundle")
        n = 1
        while os.path.exists(out):
            n += 1; out = os.path.join(d, "tribunal_test_bundle_%d" % n)
        r = TB.bundle(d, ELECTION, out, include_files=True)
        ok = 0
        for root, _, fs in os.walk(out):
            if "verify_pack.py" in fs:
                p = subprocess.run([sys.executable, os.path.join(root, "verify_pack.py")], capture_output=True, text=True)
                ok += p.returncode == 0
        print("Tribunal packs: %d built in %s; offline checks passed: %d of %d" % (r["packs"], out, ok, r["packs"]))
        first = next((c["submission_id"] for c in caps if wit.get(c["submission_id"]) == "registered"), None)
        if first:
            w = WT.open_one(d, first, "live test check", {WT.PRIV_ENV: k[WT.PRIV_ENV]})
            print("Witness details for #%d open with the test private key: %s (%s)" % (first, w["name"], w["role"]))


def main(argv=None):
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    s = ap.add_subparsers(dest="cmd", required=True)
    a = s.add_parser("start"); a.add_argument("dir"); a.add_argument("--port", type=int, default=8090)
    b = s.add_parser("report"); b.add_argument("dir")
    x = ap.parse_args(argv)
    if x.cmd == "start":
        start(x.dir, x.port)
    else:
        report(x.dir)
    return 0


if __name__ == "__main__":
    sys.exit(main())
