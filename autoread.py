#!/usr/bin/env python3
"""Election mode: every captured result form (EC8A) is read by AI, checked, and, once the accuracy gate is passed, the arithmetic findings are published. No human step.

    py autoread.py run DIR [--once] [--every 20]     read new captures continuously (a service on the server)
    py autoread.py show DIR SUBMISSION_ID            what the models read and what the checks found

Needs in sources.json:
    "ai_reader": {"readers": [provider, provider], "arbiter": provider, "gate": {...},
                  "send_capture_photos_to_ai": true,              the operator's decision that witnesses' photos of the form may go to these AI services
                  "parties": ["A", "AA", ...]}                    the party list printed on the form for this election
Only photos marked "whole form" or "close-up" are sent; context photos and videos never are. The capture page tells witnesses this when it is switched on.

Checks on each form, all with digit ranges (a check fails only if no value of the unreadable digits could make it pass):
  party votes add up to the form's total valid votes; total valid + rejected = total used; total used <= accredited; accredited <= registered;
  ballots issued = unused + spoiled + used (where the form has these lines).
Results are kept write-once. A failed check is published only when the accuracy gate (ai_reader.py benchmark) has been passed; before that, results are
recorded and counted but not published. Published lines state the arithmetic, the fingerprint of the witness's photo and the models, and nothing about cause.
"""
import argparse
import json
import os
import sys
import time

import addup
import ai_reader as AI
import capture as CP
import investigator as inv
from evidence_workflow import require

DEFAULT_PARTIES = ["A", "AA", "AAC", "ADC", "ADP", "APC", "APGA", "APM", "APP", "BP", "LP", "NNPP", "NRM", "PDP", "PRP", "SDP", "YPP", "ZLP"]
ACCOUNT = ["REGISTERED", "ACCREDITED", "BALLOTS ISSUED", "UNUSED", "SPOILED", "REJECTED", "TOTAL VALID VOTES", "TOTAL USED"]
SCHEMA = """
CREATE TABLE IF NOT EXISTS ai_form_reads(id INTEGER PRIMARY KEY AUTOINCREMENT, submission_id INTEGER, file_sha256 TEXT, election TEXT, pu_code TEXT, read_at TEXT,
  status TEXT, record TEXT, checks TEXT, cleared INTEGER, published INTEGER, error TEXT, UNIQUE(submission_id, file_sha256));
CREATE TRIGGER IF NOT EXISTS ai_form_reads_no_update BEFORE UPDATE ON ai_form_reads BEGIN SELECT RAISE(ABORT,'ai readings are write-once'); END;
CREATE TRIGGER IF NOT EXISTS ai_form_reads_no_delete BEFORE DELETE ON ai_form_reads BEGIN SELECT RAISE(ABORT,'ai readings are write-once'); END;
"""


def task_for(parties):
    rows = list(parties) + [r for r in ACCOUNT]
    return {"title": "Polling unit result form (EC8A): votes for each party, then the ballot accounting lines", "rows": rows, "cols": ["FIGURE"], "total": "TOTAL VALID VOTES"}


def _v(vals, row):
    return vals.get(row, {}).get("FIGURE")


def _le(name, small, big):
    s, b = addup.parse(small), addup.parse(big)
    if s[1] is not None and b[1] is not None and s[0] == s[1] and b[0] == b[1]:
        return {"check": name, "status": "passes" if s[0] <= b[0] else "fails", "values": [small, big], "proven_despite_unreadable": False}
    if b[1] is not None and s[0] > b[1]:
        return {"check": name, "status": "fails", "values": [small, big], "proven_despite_unreadable": True, "gap_at_least": s[0] - b[1]}
    return {"check": name, "status": "undetermined", "values": [small, big]}


def _eq(name, parts, total):
    r = addup._column([(str(i), p) for i, p in enumerate(parts)], total)
    st = {"adds up": "passes", "does not add up": "fails", "undetermined": "undetermined"}[r["status"]]
    out = {"check": name, "status": st, "detail": r}
    return out


def checks(values, parties):
    v = lambda r: _v(values, r)
    out = [_eq("party votes add up to total valid votes", [v(p) for p in parties], v("TOTAL VALID VOTES")),
           _eq("total valid + rejected = total used", [v("TOTAL VALID VOTES"), v("REJECTED")], v("TOTAL USED")),
           _le("total used is not more than accredited", v("TOTAL USED"), v("ACCREDITED")),
           _le("accredited is not more than registered", v("ACCREDITED"), v("REGISTERED"))]
    if v("BALLOTS ISSUED") is not None:
        out.append(_eq("ballots issued = unused + spoiled + used", [v("UNUSED"), v("SPOILED"), v("TOTAL USED")], v("BALLOTS ISSUED")))
    return out


def _pending(db, roles=("form", "close-up")):
    rows = db.execute("SELECT c.submission_id, c.files, s.election, s.pu_code, s.fingerprint FROM captures c JOIN submissions s ON s.id=c.submission_id ORDER BY c.id").fetchall()
    done = {(r[0], r[1]) for r in db.execute("SELECT submission_id, file_sha256 FROM ai_form_reads")}
    for r in rows:
        files = json.loads(r["files"])
        form = [f for f in files if f["role"] == "form" and f["kind"] == "image"]
        for f in form[:1]:
            if (r["submission_id"], f["sha256"]) not in done:
                yield dict(r), f


def _mime(ext):
    return {".jpg": "image/jpeg", ".png": "image/png", ".webp": "image/webp"}.get(ext)


def once(d, env=None):
    cfg = inv.load_config(d).get("ai_reader") or {}
    if not cfg.get("readers"):
        return {"skipped": "no ai_reader configured"}
    require(cfg.get("send_capture_photos_to_ai") is True, "send_capture_photos_to_ai is not switched on; witnesses' photos are not sent to AI services")
    parties = cfg.get("parties") or DEFAULT_PARTIES
    task = task_for(parties)
    cleared = bool(AI.gate_status(d).get("passed"))
    import agents as AG
    import ag_crosscheck as XC
    db = AG.open_db(d)
    max_bits = int(AG.acfg(d, "reuse").get("max_distance_bits", 12))
    n = {"read": 0, "failed": 0, "published": 0, "cleared": cleared}
    try:
        for cap, f in list(_pending(db)):
            mime = _mime(f["ext"])
            path = os.path.join(d, "archive", "objects", f["sha256"] + f["ext"])
            if not mime or not os.path.exists(path):
                db.execute("INSERT INTO ai_form_reads(submission_id,file_sha256,election,pu_code,read_at,status,error,cleared,published) VALUES(?,?,?,?,?,?,?,?,0)",
                           (cap["submission_id"], f["sha256"], cap["election"], cap["pu_code"], inv.now(), "skipped", "format not readable by the AI services (%s)" % f["ext"], int(cleared)))
                db.commit(); continue
            try:
                rec = AI.run(open(path, "rb").read(), mime, task, cfg, env, table_checks=False)
            except Exception as e:
                db.execute("INSERT INTO ai_form_reads(submission_id,file_sha256,election,pu_code,read_at,status,error,cleared,published) VALUES(?,?,?,?,?,?,?,?,0)",
                           (cap["submission_id"], f["sha256"], cap["election"], cap["pu_code"], inv.now(), "failed", str(e)[:300], int(cleared)))
                db.commit(); n["failed"] += 1; continue
            ch = checks(rec["values"], parties)
            failed = [c for c in ch if c["status"] == "fails"]
            XC.register(db, d, cap["submission_id"], cap["election"], cap["pu_code"], f["sha256"], path, max_bits, {k: v.get("FIGURE") for k, v in rec["values"].items()})
            reused = cap["submission_id"] in AG.quarantined(db)
            pub = 1 if (cleared and failed and not reused and not AG.halted(d)) else 0
            db.execute("INSERT INTO ai_form_reads(submission_id,file_sha256,election,pu_code,read_at,status,record,checks,cleared,published) VALUES(?,?,?,?,?,?,?,?,?,?)",
                       (cap["submission_id"], f["sha256"], cap["election"], cap["pu_code"], inv.now(), "read", json.dumps(rec), json.dumps(ch), int(cleared), pub))
            if pub:
                models = ", ".join(x["model"] for x in rec["readers"]) + ((" (tie-break: %s)" % rec["arbiter"]["model"]) if rec["arbiter"] else "")
                for c in failed:
                    det = c.get("detail") or {}
                    if det.get("proven_despite_unreadable") or c.get("proven_despite_unreadable"):
                        what = "cannot be satisfied by any reading of the unclear digits (gap at least %s)" % (det.get("gap_at_least") or c.get("gap_at_least"))
                    elif det:
                        what = "parts %s, total %s, difference %+d" % (det.get("sum"), det.get("total"), det.get("gap", 0))
                    else:
                        what = "%s against %s" % tuple(c["values"])
                    AG.publish(db, d, "ai-reader", "fc:%d:%s:%s" % (cap["submission_id"], f["sha256"][:16], c["check"]), "form_check",
                               "Polling unit %s (%s), result form photographed by a witness (fingerprint %s): check '%s' fails: %s. Machine-read by two independent AI models (%s); "
                               "not a statement about cause." % (cap["pu_code"], cap["election"], f["sha256"][:16], c["check"], what, models))
                n["published"] += 1
            db.commit()
            n["read"] += 1
    finally:
        db.close()
    return n


def show(d, sid):
    import agents as AG
    db = AG.open_db(d)
    try:
        rows = [dict(r) for r in db.execute("SELECT * FROM ai_form_reads WHERE submission_id=?", (int(sid),))]
    finally:
        db.close()
    for r in rows:
        r["record"] = json.loads(r["record"]) if r["record"] else None
        r["checks"] = json.loads(r["checks"]) if r["checks"] else None
        if r["record"]:
            for x in r["record"]["readers"]:
                x.pop("raw", None)
    return rows


def main(argv=None):
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    s = ap.add_subparsers(dest="cmd", required=True)
    r = s.add_parser("run"); r.add_argument("dir"); r.add_argument("--once", action="store_true"); r.add_argument("--every", type=int, default=20)
    w = s.add_parser("show"); w.add_argument("dir"); w.add_argument("id", type=int)
    a = ap.parse_args(argv)
    if a.cmd == "show":
        print(json.dumps(show(a.dir, a.id), indent=1, default=str))
        return 0
    while True:
        try:
            res = once(a.dir)
            if res.get("read") or res.get("failed"):
                print(json.dumps(res), flush=True)
        except Exception as e:
            print("autoread: %s" % e, file=sys.stderr, flush=True)
        if a.once:
            return 0
        time.sleep(a.every)


if __name__ == "__main__":
    sys.exit(main())
