#!/usr/bin/env python3
"""Witnesses who agree to stand behind their photos. Opt-in, sealed, separate from the photos, released only with the witness's consent.

    py witness.py keygen                                         a key pair: the public key goes on the capture server (CIVICLENS_WITNESS_PUBLIC_KEY),
                                                                  the private key stays OFF the server (CIVICLENS_WITNESS_PRIVATE_KEY on the reviewer's own computer)
    py witness.py list DIR                                       which captures have a willing witness (no details)
    py witness.py open DIR SUBMISSION_ID --reason "why"           decrypt one witness's details (needs the private key); every opening is logged privately

Why: a photo of a result form only counts in a tribunal if a person can say on oath that they took it, when and where, and that it is unaltered.
Most witnesses stay anonymous. Those who tick "I am willing to make a sworn statement" leave a name and a phone number. The capture server encrypts them
at once to the public key (X25519, HKDF-SHA256, AES-256-GCM, bound to the submission) and stores only the sealed text, so a stolen server database
reveals no witness. The details never enter the public history, the receipt, or a court pack. Withdrawal is possible at any time with the receipt code,
and `open` refuses a withdrawn witness. Contact the witness and ask before giving their details to anyone.
"""
import argparse
import base64
import json
import os
import re
import secrets
import sys

from cryptography.hazmat.primitives import hashes, serialization
from cryptography.hazmat.primitives.asymmetric.x25519 import X25519PrivateKey, X25519PublicKey
from cryptography.hazmat.primitives.ciphers.aead import AESGCM
from cryptography.hazmat.primitives.kdf.hkdf import HKDF

PUB_ENV = "CIVICLENS_WITNESS_PUBLIC_KEY"
PRIV_ENV = "CIVICLENS_WITNESS_PRIVATE_KEY"
ROLES = {"voter": "Voter at this polling unit", "agent": "Party agent", "observer": "Accredited observer", "journalist": "Journalist", "official": "Election official", "other": "Other"}
SCHEMA = """
CREATE TABLE IF NOT EXISTS witnesses(submission_id INTEGER PRIMARY KEY, created_at TEXT NOT NULL, key_id TEXT NOT NULL, sealed TEXT NOT NULL);
CREATE TRIGGER IF NOT EXISTS witnesses_no_update BEFORE UPDATE ON witnesses BEGIN SELECT RAISE(ABORT,'witness records are write-once'); END;
CREATE TRIGGER IF NOT EXISTS witnesses_no_delete BEFORE DELETE ON witnesses BEGIN SELECT RAISE(ABORT,'witness records are write-once'); END;
CREATE TABLE IF NOT EXISTS witness_withdrawals(submission_id INTEGER PRIMARY KEY, at TEXT NOT NULL);
CREATE TABLE IF NOT EXISTS witness_access(id INTEGER PRIMARY KEY AUTOINCREMENT, submission_id INTEGER, at TEXT, reason TEXT, outcome TEXT);
"""
H32 = re.compile(r"[0-9a-f]{64}")
HEX = bytes.fromhex


def keygen():
    k = X25519PrivateKey.generate()
    priv = k.private_bytes(serialization.Encoding.Raw, serialization.PrivateFormat.Raw, serialization.NoEncryption()).hex()
    pub = k.public_key().public_bytes(serialization.Encoding.Raw, serialization.PublicFormat.Raw).hex()
    return priv, pub


def public_key(env=None):
    v = ((env if env is not None else os.environ).get(PUB_ENV) or "").strip().lower()
    return v if H32.fullmatch(v) else None


def _kdf(shared, eph, pub):
    return HKDF(algorithm=hashes.SHA256(), length=32, salt=None, info=b"civiclens-witness-v1" + eph + pub).derive(shared)


def seal(obj, pub_hex, bind):
    pub = HEX(pub_hex)
    e = X25519PrivateKey.generate()
    eph = e.public_key().public_bytes(serialization.Encoding.Raw, serialization.PublicFormat.Raw)
    key = _kdf(e.exchange(X25519PublicKey.from_public_bytes(pub)), eph, pub)
    nonce = secrets.token_bytes(12)
    ct = AESGCM(key).encrypt(nonce, json.dumps(obj, sort_keys=True).encode(), bind.encode())
    return json.dumps({"v": 1, "eph": eph.hex(), "nonce": nonce.hex(), "ct": base64.b64encode(ct).decode(), "key_id": pub_hex[:16]})


def unseal(sealed, priv_hex, bind):
    s = json.loads(sealed)
    k = X25519PrivateKey.from_private_bytes(HEX(priv_hex))
    pub = k.public_key().public_bytes(serialization.Encoding.Raw, serialization.PublicFormat.Raw)
    eph = HEX(s["eph"])
    key = _kdf(k.exchange(X25519PublicKey.from_public_bytes(eph)), eph, pub)
    return json.loads(AESGCM(key).decrypt(HEX(s["nonce"]), base64.b64decode(s["ct"]), bind.encode()))


def clean(w):
    """Validates what the witness typed. Raises ValueError with a message the witness can read."""
    if not isinstance(w, dict):
        raise ValueError("invalid witness details")
    if w.get("took_photos_myself") is not True or w.get("consent") is not True:
        raise ValueError("To register as a witness, confirm that you took these photos yourself and agree to be contacted.")
    name = re.sub(r"\s+", " ", str(w.get("name") or "")).strip()
    if not 2 <= len(name) <= 100:
        raise ValueError("Write your full name as it appears on your ID.")
    phone = re.sub(r"[^\d+]", "", str(w.get("phone") or ""))
    if not re.fullmatch(r"\+?\d{7,15}", phone):
        raise ValueError("Write a phone number we can reach you on.")
    email = str(w.get("email") or "").strip()
    if email and (len(email) > 120 or not re.fullmatch(r"[^@\s]+@[^@\s]+\.[^@\s]+", email)):
        raise ValueError("That email address does not look right.")
    role = w.get("role") or "other"
    if role not in ROLES:
        raise ValueError("Choose who you are at this polling unit.")
    return {"name": name, "phone": phone, "email": email or None, "role": role, "took_photos_myself": True, "consent": True,
            "consent_text": "I took these photos myself and I am willing to make a sworn statement about them. CivicLens may contact me, and will ask me before giving my details to a lawyer or a court."}


def record(db, sid, w, pub_hex, now):
    """Called inside the capture's transaction (capture.open_db has created the tables), so the witness is stored with the capture or not at all."""
    db.execute("INSERT INTO witnesses(submission_id,created_at,key_id,sealed) VALUES(?,?,?,?)", (sid, now, pub_hex[:16], seal(clean(w), pub_hex, "submission:%d" % sid)))


def status(db, sid):
    db.executescript(SCHEMA)
    if not db.execute("SELECT 1 FROM witnesses WHERE submission_id=?", (sid,)).fetchone():
        return None
    return "withdrawn" if db.execute("SELECT 1 FROM witness_withdrawals WHERE submission_id=?", (sid,)).fetchone() else "registered"


def withdraw(db, sid, now):
    db.executescript(SCHEMA)
    if status(db, sid) == "registered":
        db.execute("INSERT INTO witness_withdrawals(submission_id,at) VALUES(?,?)", (sid, now))
        return True
    return False


def open_one(d, sid, reason, env=None):
    import capture as CP
    import investigator as inv
    env = env if env is not None else os.environ
    priv = (env.get(PRIV_ENV) or "").strip().lower()
    if not H32.fullmatch(priv):
        raise SystemExit("Set %s on this computer (never on the capture server)." % PRIV_ENV)
    if not reason or len(reason.strip()) < 5:
        raise SystemExit("Give the reason for opening (it is logged).")
    db = CP.open_db(d)
    try:
        db.executescript(SCHEMA)
        st = status(db, sid)
        if st is None:
            out = None
        elif st == "withdrawn":
            db.execute("INSERT INTO witness_access(submission_id,at,reason,outcome) VALUES(?,?,?,?)", (sid, inv.now(), reason.strip(), "refused: withdrawn"))
            db.commit()
            raise SystemExit("The witness withdrew. Their details are not opened.")
        else:
            r = db.execute("SELECT sealed FROM witnesses WHERE submission_id=?", (sid,)).fetchone()
            out = unseal(r[0], priv, "submission:%d" % sid)
            db.execute("INSERT INTO witness_access(submission_id,at,reason,outcome) VALUES(?,?,?,?)", (sid, inv.now(), reason.strip(), "opened"))
            db.commit()
        return out
    finally:
        db.close()


def main(argv=None):
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    s = ap.add_subparsers(dest="cmd", required=True)
    s.add_parser("keygen")
    l = s.add_parser("list"); l.add_argument("dir")
    o = s.add_parser("open"); o.add_argument("dir"); o.add_argument("id", type=int); o.add_argument("--reason", required=True)
    a = ap.parse_args(argv)
    if a.cmd == "keygen":
        priv, pub = keygen()
        print("Private key (keep OFF the server; set %s only on the reviewer's computer):\n%s\nPublic key (set %s on the capture server):\n%s" % (PRIV_ENV, priv, PUB_ENV, pub))
    elif a.cmd == "list":
        import capture as CP
        db = CP.open_db(a.dir)
        try:
            db.executescript(SCHEMA)
            rows = db.execute("SELECT w.submission_id, w.created_at, s.pu_code, CASE WHEN x.submission_id IS NULL THEN 'registered' ELSE 'withdrawn' END "
                              "FROM witnesses w JOIN submissions s ON s.id=w.submission_id LEFT JOIN witness_withdrawals x ON x.submission_id=w.submission_id ORDER BY w.submission_id").fetchall()
        finally:
            db.close()
        for r in rows:
            print("%6d  %s  %-14s %s" % tuple(r))
        print("%d captures with a witness" % len(rows))
    else:
        r = open_one(a.dir, a.id, a.reason)
        print(json.dumps(r, indent=1) if r else "No witness registered for that capture.")
    return 0


if __name__ == "__main__":
    sys.exit(main())
