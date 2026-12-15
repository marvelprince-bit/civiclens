#!/usr/bin/env python3
"""Independent timestamps (RFC 3161) for the signed checkpoints.

    py anchor.py stamp WORKSPACE            send the newest checkpoint's fingerprint to every configured timestamp authority and keep what they return
    py anchor.py list WORKSPACE
    py anchor.py verify WORKSPACE ID CA_FILE.pem    check one stored token with OpenSSL against the authority's certificate you downloaded from its own site

Why: a checkpoint signed by us proves what we recorded, not when. A timestamp authority run by someone else signs "this fingerprint existed at this time" with its own key,
so anyone can show, in court, that a record is older than any later change, without trusting us. We stamp checkpoints (each covers every record before it), not each file.
Set up: "anchor": {"tsa_urls": ["https://freetsa.org/tsr"]} in sources.json (use authorities you trust; two or more is better). Nothing is sent but a 32 byte fingerprint.
Tokens are stored unchanged (write-once). OpenSSL must be installed to check them; without it a token is kept and marked "not checked".
"""
import argparse
import hashlib
import json
import os
import secrets
import shutil
import subprocess
import sys
import tempfile
import urllib.request

import investigator as inv
import merkle
import results as R

SCHEMA = """CREATE TABLE IF NOT EXISTS anchors(id INTEGER PRIMARY KEY AUTOINCREMENT, checkpoint_size INTEGER, checkpoint_digest TEXT, tsa_url TEXT, token_sha256 TEXT, token_ext TEXT, at TEXT, granted INTEGER, note TEXT);"""
SHA256_ALG = bytes.fromhex("300d060960864801650304020105 00".replace(" ", ""))


def request(digest_hex, nonce=None):
    """DER TimeStampReq for a SHA-256 digest, certificate requested."""
    dg = bytes.fromhex(digest_hex)
    if len(dg) != 32:
        raise ValueError("SHA-256 digest needed")
    imprint = b"\x30\x31" + SHA256_ALG + b"\x04\x20" + dg
    n = nonce if nonce is not None else secrets.token_bytes(8)
    n = bytes([n[0] & 0x7F]) + n[1:]
    body = b"\x02\x01\x01" + imprint + b"\x02\x08" + n + b"\x01\x01\xff"
    return b"\x30" + bytes([len(body)]) + body


def digest_of_checkpoint(d):
    _, cp = merkle._paths(d)
    if not os.path.exists(cp):
        return None, None
    lines = [x for x in open(cp, "rb").read().split(b"\n") if x.strip()]
    if not lines:
        return None, None
    c = json.loads(lines[-1])
    return c["size"], hashlib.sha256(lines[-1]).hexdigest()


def _openssl(args, timeout=30):
    exe = shutil.which("openssl")
    if not exe:
        return None, "openssl is not installed"
    p = subprocess.run([exe] + args, capture_output=True, text=True, timeout=timeout)
    return p, ""


def _granted(token):
    with tempfile.TemporaryDirectory() as t:
        f = os.path.join(t, "r.tsr")
        open(f, "wb").write(token)
        p, why = _openssl(["ts", "-reply", "-in", f, "-text"])
        if p is None:
            return None, why
        return ("Status: Granted" in p.stdout), (p.stdout[:200] if p.returncode else "")


def stamp(d, post=None):
    c = inv.load_config(d).get("anchor") or {}
    urls = c.get("tsa_urls") or []
    size, dg = digest_of_checkpoint(d)
    if not urls:
        return {"skipped": "no timestamp authority is configured (anchor.tsa_urls)"}
    if not dg:
        return {"skipped": "no signed checkpoint yet"}
    db = R.open_results_db(d)
    db.executescript(SCHEMA)
    out = []
    try:
        for u in urls:
            if db.execute("SELECT 1 FROM anchors WHERE checkpoint_digest=? AND tsa_url=? AND granted=1", (dg, u)).fetchone():
                continue
            req = request(dg)
            try:
                if post:
                    tok = post(u, req)
                else:
                    r = urllib.request.Request(u, data=req, headers={"Content-Type": "application/timestamp-query"})
                    tok = urllib.request.urlopen(r, timeout=30).read()
            except Exception as e:
                db.execute("INSERT INTO anchors(checkpoint_size,checkpoint_digest,tsa_url,token_sha256,token_ext,at,granted,note) VALUES(?,?,?,?,?,?,0,?)", (size, dg, u, "", "", inv.now(), "failed: %s" % str(e)[:150]))
                out.append({"url": u, "ok": False})
                continue
            h, _ = inv.store_object(d, tok, ".tsr")
            g, note = _granted(tok)
            db.execute("INSERT INTO anchors(checkpoint_size,checkpoint_digest,tsa_url,token_sha256,token_ext,at,granted,note) VALUES(?,?,?,?,?,?,?,?)", (size, dg, u, h, ".tsr", inv.now(), 1 if g else 0, "" if g else (note or "not checked")))
            out.append({"url": u, "ok": bool(g), "token_sha256": h})
        db.commit()
    finally:
        db.close()
    return {"checkpoint_size": size, "digest": dg, "results": out}


def read(d, size=None):
    if not os.path.exists(os.path.join(d, "ledger.sqlite")):
        return []
    db = R.open_results_db(d)
    db.executescript(SCHEMA)
    try:
        q = "SELECT * FROM anchors" + (" WHERE checkpoint_size>=? AND granted=1" if size is not None else "") + " ORDER BY id"
        return [dict(r) for r in db.execute(q, (size,) if size is not None else ())]
    finally:
        db.close()


def verify(d, aid, cafile):
    rows = [r for r in read(d) if r["id"] == int(aid)]
    if not rows or not rows[0]["token_sha256"]:
        return {"ok": False, "why": "no such stored token"}
    r = rows[0]
    tok = os.path.join(d, "archive", "objects", r["token_sha256"] + r["token_ext"])
    p, why = _openssl(["ts", "-verify", "-digest", r["checkpoint_digest"], "-in", tok, "-CAfile", cafile])
    if p is None:
        return {"ok": False, "why": why}
    return {"ok": p.returncode == 0, "why": (p.stdout + p.stderr).strip()[:300], "digest": r["checkpoint_digest"], "tsa": r["tsa_url"]}


def main(argv=None):
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    sub = ap.add_subparsers(dest="cmd", required=True)
    sub.add_parser("stamp").add_argument("dir")
    sub.add_parser("list").add_argument("dir")
    v = sub.add_parser("verify"); v.add_argument("dir"); v.add_argument("id"); v.add_argument("ca")
    x = ap.parse_args(argv)
    if x.cmd == "stamp":
        print(json.dumps(stamp(x.dir), indent=1))
    elif x.cmd == "verify":
        r = verify(x.dir, x.id, x.ca)
        print(json.dumps(r, indent=1))
        return 0 if r["ok"] else 1
    else:
        for r in read(x.dir):
            print("%d | size %s | %s | %s | %s" % (r["id"], r["checkpoint_size"], r["tsa_url"], "granted" if r["granted"] else "NOT granted", r["note"]))
    return 0


if __name__ == "__main__":
    sys.exit(main())
