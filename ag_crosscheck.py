"""Agents `reuse` and `crosscheck`.

reuse: the same photo, or a near copy (re-saved, re-sized), sent for two different polling units cannot show both. Every such photo is kept out of all published findings,
and if a finding was already published from it, a public line says that finding is withdrawn until a second, independent photo of that unit exists.
Near copies are found with a 1,024-bit visual fingerprint (imgfp.dhash) and a banded index, so the check stays fast with tens of thousands of photos.
The visual fingerprint is coarse (the page shrunk to 32 by 32), so two different sheets with the same printed layout can look alike to it, above all scans. A near copy is
therefore kept out only when the two photos' readings also agree in every cell both can read (at least 5 such cells), or when too few cells can be compared to tell them apart.
Two near-identical pictures for different units with different figures are different sheets, and nothing is kept out. Exact copies (same file) are kept out at once.
A wrong match only withholds a finding; it never publishes one.

crosscheck: for each polling unit, cell by cell, with digit ranges:
  * two witnesses' photos of the unit's result form against each other;
  * a witness's photo against the figures CivicLens holds from INEC's own published form for that unit (results.py).
A difference is published only when it is proven: no value of the unclear digits could make the two readings equal.
"""
import json
import os

import addup
import agents as A
import investigator as inv

FP_SCHEMA = """
CREATE TABLE IF NOT EXISTS photo_fp(file_sha256 TEXT, submission_id INTEGER, election TEXT, pu_code TEXT, dhash TEXT, width INTEGER, height INTEGER, at TEXT,
  PRIMARY KEY(file_sha256, submission_id));
CREATE TABLE IF NOT EXISTS photo_near(sha_a TEXT, sid_a INTEGER, sha_b TEXT, sid_b INTEGER, distance INTEGER, status TEXT, at TEXT, PRIMARY KEY(sha_a, sid_a, sha_b, sid_b));
"""
MIN_KNOWN = 5
BANDS = 16
MAP = {"REGISTERED": "registered", "ACCREDITED": "accredited", "TOTAL VALID VOTES": "valid", "REJECTED": "rejected", "TOTAL USED": "votes_cast"}


def _bands(h):
    return [(i, (h >> (64 * i)) & ((1 << 64) - 1)) for i in range(BANDS)]


def _index(db):
    idx, fps = {}, {}
    for r in db.execute("SELECT file_sha256, submission_id, election, pu_code, dhash FROM photo_fp WHERE dhash IS NOT NULL"):
        h = int(r[4], 16)
        fps[(r[0], r[1])] = (h, r[2], r[3])
        for b in _bands(h):
            idx.setdefault(b, set()).add((r[0], r[1]))
    return idx, fps


def _photos(db):
    for r in db.execute("SELECT c.submission_id, c.files, s.election, s.pu_code FROM captures c JOIN submissions s ON s.id=c.submission_id ORDER BY c.id"):
        for f in json.loads(r[1]):
            if f.get("kind") == "image" and f.get("role") in ("form", "close-up"):
                yield r[0], r[2], r[3], f


def _quarantine(db, d, sha, sid, reason, other, dist):
    if db.execute("SELECT 1 FROM agent_quarantine WHERE file_sha256=? AND submission_id=?", (sha, sid)).fetchone():
        return 0
    db.execute("INSERT INTO agent_quarantine(file_sha256,submission_id,reason,other_submission,distance,at) VALUES(?,?,?,?,?,?)", (sha, sid, reason, other, dist, inv.now()))
    pu = db.execute("SELECT election, pu_code FROM submissions WHERE id=?", (sid,)).fetchone()
    was = db.execute("SELECT COUNT(*) FROM ai_form_reads_latest WHERE submission_id=? AND published=1", (sid,)).fetchone()[0]
    was += db.execute("SELECT COUNT(*) FROM agent_published WHERE key LIKE ? OR key LIKE ?", ("%%:%d:%%" % sid, "%%:%d" % sid)).fetchone()[0]
    if was:
        A.publish(db, d, "reuse", "withdraw:%d:%s" % (sid, sha), "finding_withdrawn",
                  "Polling unit %s (%s): findings published earlier from the witness photo with fingerprint %s are withdrawn. The same photo, or a near copy of it, "
                  "was also sent for another polling unit, so it cannot be relied on for either. They will be restored only from a second, independent photo of the unit. %s." % (pu[1], pu[0], sha[:16], A.NOT_CAUSE.capitalize()))
    return 1


def register(db, d, sid, election, pu, sha, path, max_bits=12, values=None):
    """Fingerprints one photo and quarantines it (and its matches) if it was also sent for another unit. Returns the number of new quarantines."""
    db.executescript(FP_SCHEMA)
    if db.execute("SELECT 1 FROM photo_fp WHERE file_sha256=? AND submission_id=?", (sha, sid)).fetchone():
        return settle(db, d, {(sid, sha): values} if values is not None else None)
    n = 0
    for r in db.execute("SELECT submission_id, pu_code FROM photo_fp WHERE file_sha256=? AND submission_id<>?", (sha, sid)).fetchall():
        if r[1] != pu:
            n += _quarantine(db, d, sha, sid, "the same file was sent for unit %s" % r[1], r[0], 0)
            n += _quarantine(db, d, sha, r[0], "the same file was sent for unit %s" % pu, sid, 0)
    h = w = ht = None
    try:
        import imgfp
        h, w, ht = imgfp.dhash(open(path, "rb").read())
    except Exception:
        pass
    if h is not None:
        idx, fps = _index(db)
        cand = set()
        for b in _bands(h):
            cand |= idx.get(b, set())
        for key in cand:
            oh, oel, opu = fps[key]
            dist = bin(h ^ oh).count("1")
            if key[0] != sha and opu != pu and oel == election and dist <= max_bits:
                db.execute("INSERT OR IGNORE INTO photo_near VALUES(?,?,?,?,?,?,?)", (sha, sid, key[0], key[1], dist, "pending", inv.now()))
    db.execute("INSERT INTO photo_fp VALUES(?,?,?,?,?,?,?,?)", (sha, sid, election, pu, format(h, "0256x") if h is not None else None, w, ht, inv.now()))
    return n + settle(db, d, {(sid, sha): values} if values is not None else None)


def settle(db, d, extra=None):
    """Decides pending near-copy pairs once both photos have a machine reading."""
    R = {(r["submission_id"], r["sha"]): r["values"] for r in A.readings(db, include_quarantined=True)}
    R.update(extra or {})
    n = 0
    for p in db.execute("SELECT * FROM photo_near WHERE status='pending'").fetchall():
        va, vb = R.get((p["sid_a"], p["sha_a"])), R.get((p["sid_b"], p["sha_b"]))
        if va is None or vb is None:
            continue
        ds, total = diffs(va, vb)
        known = sum(1 for k in set(va) & set(vb) if isinstance(va[k], int) and isinstance(vb[k], int))
        if total:
            status = "cleared: the figures differ, so these are different sheets"
        else:
            status = "kept out: same figures" if known >= MIN_KNOWN else "kept out: too few readable cells to tell them apart"
            pu_a = db.execute("SELECT pu_code FROM submissions WHERE id=?", (p["sid_a"],)).fetchone()[0]
            pu_b = db.execute("SELECT pu_code FROM submissions WHERE id=?", (p["sid_b"],)).fetchone()[0]
            n += _quarantine(db, d, p["sha_a"], p["sid_a"], "a near copy (%d of 1,024 bits differ, %s) was sent for unit %s" % (p["distance"], status, pu_b), p["sid_b"], p["distance"])
            n += _quarantine(db, d, p["sha_b"], p["sid_b"], "a near copy (%d of 1,024 bits differ, %s) was sent for unit %s" % (p["distance"], status, pu_a), p["sid_a"], p["distance"])
        db.execute("UPDATE photo_near SET status=?, at=? WHERE sha_a=? AND sid_a=? AND sha_b=? AND sid_b=?", (status, inv.now(), p["sha_a"], p["sid_a"], p["sha_b"], p["sid_b"]))
    return n


def reuse(d, db, env):
    db.executescript(FP_SCHEMA)
    mx = int(A.acfg(d, "reuse").get("max_distance_bits", 12))
    seen = {(r[0], r[1]) for r in db.execute("SELECT file_sha256, submission_id FROM photo_fp")}
    done = q = 0
    for sid, el, pu, f in list(_photos(db)):
        if (f["sha256"], sid) in seen:
            continue
        q += register(db, d, sid, el, pu, f["sha256"], os.path.join(d, "archive", "objects", f["sha256"] + f["ext"]), mx)
        done += 1
    q += settle(db, d)
    pend = db.execute("SELECT COUNT(*) FROM photo_near WHERE status='pending'").fetchone()[0]
    return {"fingerprinted": done, "quarantined": q, "near_copies_waiting_for_readings": pend}


# ------------------------------------------------------------------ crosscheck
def apart(a, b):
    """True only if no value of the unclear digits makes a and b equal."""
    if a is None or b is None:
        return False
    (la, ha), (lb, hb) = addup.parse(a), addup.parse(b)
    if ha is None or hb is None:
        return False
    if la == ha and lb == hb:
        return la != lb
    if ha < lb or hb < la:
        return True
    sa, sb = str(a), str(b)
    if len(sa) == len(sb):
        return any(x != "?" and y != "?" and x != y for x, y in zip(sa, sb))
    return False


def inec_values(row, parties):
    v = {}
    for k, col in MAP.items():
        v[k] = row[col]
    for p, x in (parties or {}).items():
        v[p.upper()] = x
    return v


def latest_inec(db):
    out = {}
    try:
        rows = db.execute("SELECT * FROM pu_results r WHERE version=(SELECT MAX(version) FROM pu_results x WHERE x.election=r.election AND x.pu_code=r.pu_code)").fetchall()
    except Exception:
        return out
    for r in rows:
        out[(r["election"], r["pu_code"])] = dict(r, parties=json.loads(r["parties"] or "{}"))
    return out


def diffs(va, vb, limit=10):
    out = []
    for k in sorted(set(va) & set(vb)):
        if apart(va[k], vb[k]):
            out.append((k, va[k], vb[k]))
    return out[:limit], len(out)


def confirm_diffs(d, db, env, ds, sides):
    """Keeps only the differences confirmed on every machine-read side by models that took no part in that side's reading.
    sides: [(image sha, 0 for the left value or 1 for the right, models that read it)]."""
    keep, why = [], []
    for k, x, y in ds:
        ok = True
        for sha, i, models in sides:
            g, w = A.confirm(d, db, env, sha, {k: (x, y)[i]}, models)
            if not g:
                ok = False; why.append(w)
        if ok:
            keep.append((k, x, y))
    return keep, "; ".join(why)


def _doc(r):
    who = {"party_agent": "an accredited party agent's", "observer": "an accredited observer's", "journalist": "an accredited journalist's"}.get(r.get("capacity"), "a witness's")
    return "%s %s (fingerprint %s)" % (who, "photo of a signed copy" if r.get("how_seen") == "handed" else "photo of the posted form", r["sha"][:16])


def _models(r):
    return ", ".join(r["models"])


def crosscheck(d, db, env):
    gate = A.gate_ok(d)
    R = A.readings(db)
    inec = latest_inec(db)
    try:
        import tabulate as TB
        db.executescript(TB.TSCHEMA)
        uploaded = {(r["election"], r["pu_code"]): r for r in TB.tally(db)}
    except Exception:
        uploaded = {}
    by = {}
    for r in R:
        by.setdefault((r["election"], r["pu_code"]), []).append(r)
    n = {"units": len(by), "witness_pairs_differ": 0, "witness_vs_inec_differ": 0, "published": 0, "held_until_gate": 0}
    for (el, pu), rs in sorted(by.items()):
        rs = sorted(rs, key=lambda r: (r["submission_id"], r["sha"]))
        for i in range(len(rs)):
            for j in range(i + 1, len(rs)):
                a, b = rs[i], rs[j]
                if a["sha"] == b["sha"] or a["submission_id"] == b["submission_id"]:
                    continue
                ds, total = diffs(a["values"], b["values"])
                if not ds:
                    continue
                if gate:
                    ds, why = confirm_diffs(d, db, env, ds, [(a["sha"], 0, a["models"]), (b["sha"], 1, b["models"])])
                    if not ds:
                        A.hold(db, "crosscheck", "ww:%d:%d" % (a["submission_id"], b["submission_id"]), "witness_photos_differ", "two witness photos of %s differ as read" % pu, "not confirmed: " + why)
                        continue
                    total = len(ds)
                n["witness_pairs_differ"] += 1
                key = "ww:%d:%d" % (a["submission_id"], b["submission_id"])
                both_agents = a.get("capacity") == "party_agent" and b.get("capacity") == "party_agent"
                extra = (" Both are accredited party agents' copies%s." % (" from agents of two different parties" if (a.get("party") and b.get("party") and a["party"] != b["party"]) else "")) if both_agents else ""
                text = ("Polling unit %s (%s): %s and %s show different figures for the unit's result in %d place(s): %s.%s "
                        "Each difference holds for every possible value of any unclear digit. Machine-read by independent AI models (%s; %s). Two different sheets, or a correction made at the unit, "
                        "can explain a difference; %s." % (pu, el, _doc(a), _doc(b), total, "; ".join("%s %s against %s" % (k, A.fmt(x), A.fmt(y)) for k, x, y in ds), extra,
                                                         _models(a), _models(b), A.NOT_CAUSE))
                if gate:
                    n["published"] += A.publish(db, d, "crosscheck", key, "witness_photos_differ", text)
                else:
                    A.hold(db, "crosscheck", key, "witness_photos_differ", text, "accuracy gate not passed"); n["held_until_gate"] += 1
        up = uploaded.get((el, pu))
        if up:
            for a in rs:
                ds, total = diffs(a["values"], up["values"])
                if not ds:
                    continue
                if gate:
                    ds, why = confirm_diffs(d, db, env, ds, [(a["sha"], 0, a["models"]), (up["sha"], 1, up["models"])])
                    if not ds:
                        A.hold(db, "crosscheck", "wu:%d:%s:%s" % (a["submission_id"], el, up["sha"][:16]), "posted_form_differs_from_upload", "posted and uploaded forms of %s differ as read" % pu, "not confirmed: " + why)
                        continue
                    total = len(ds)
                n["witness_vs_uploaded_differ"] = n.get("witness_vs_uploaded_differ", 0) + 1
                key = "wu:%d:%s:%s" % (a["submission_id"], el, up["sha"][:16])
                text = ("Polling unit %s (%s): the witness's photo of the result form posted at the unit (fingerprint %s) and the form INEC uploaded for the unit "
                        "(version %d, fingerprint %s) differ in %d place(s): %s (posted form against uploaded form). Each difference holds for every possible value of any unclear digit. "
                        "Both machine-read by independent AI models (%s; %s). The certified true copy of the EC8A settles what the form says; %s."
                        % (pu, el, a["sha"][:16], up["version"], up["sha"][:16], total, "; ".join("%s %s against %s" % (k, A.fmt(x), A.fmt(y)) for k, x, y in ds),
                           _models(a), ", ".join(up["models"]), A.NOT_CAUSE))
                if gate:
                    n["published"] += A.publish(db, d, "crosscheck", key, "posted_form_differs_from_upload", text)
                else:
                    A.hold(db, "crosscheck", key, "posted_form_differs_from_upload", text, "accuracy gate not passed"); n["held_until_gate"] += 1
        row = inec.get((el, pu))
        if not row:
            continue
        iv = inec_values(row, row["parties"])
        for a in rs:
            ds, total = diffs(a["values"], iv)
            if not ds:
                continue
            if gate:
                ds, why = confirm_diffs(d, db, env, ds, [(a["sha"], 0, a["models"])])
                if not ds:
                    A.hold(db, "crosscheck", "wi:%d:%s:%d" % (a["submission_id"], el, row["version"]), "photo_differs_from_inec_form", "photo of %s differs from INEC's figures as read" % pu, "not confirmed: " + why)
                    continue
                total = len(ds)
            n["witness_vs_inec_differ"] += 1
            key = "wi:%d:%s:%d" % (a["submission_id"], el, row["version"])
            text = ("Polling unit %s (%s): the witness's photo of the result form posted at the unit (fingerprint %s) and the figures CivicLens holds from INEC's published form "
                    "for the unit (version %d, form fingerprint %s) differ in %d place(s): %s (photo against INEC form). Each difference holds for every possible value of any unclear digit. "
                    "Photo machine-read by independent AI models (%s). The certified true copy of the EC8A settles what the form says; %s."
                    % (pu, el, a["sha"][:16], row["version"], (row.get("form_sha256") or "not kept")[:16], total,
                       "; ".join("%s %s against %s" % (k, A.fmt(x), A.fmt(y)) for k, x, y in ds), _models(a), A.NOT_CAUSE))
            if gate:
                n["published"] += A.publish(db, d, "crosscheck", key, "photo_differs_from_inec_form", text)
            else:
                A.hold(db, "crosscheck", key, "photo_differs_from_inec_form", text, "accuracy gate not passed"); n["held_until_gate"] += 1
    return n
