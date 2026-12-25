#!/usr/bin/env python3
"""Agent `tabulate`: an independent count of every result form INEC publishes, the Nigerian counterpart of a full ballot-image audit.

    py tabulate.py run DIR          what the agent does each round (also: py agents.py run DIR)
    py tabulate.py show DIR CODE    every reading of one unit's uploaded forms

Input: every form copy kept from INEC's results portal (irev.py archive: a fingerprinted copy of each listed EC8A, every version, links fetched only from
the listed form hosts, robots.txt honoured). PDFs are turned into a page image (poppler). Reading is the same as for witness photos: two AI models blind,
a third only for disputed digits, digit-level "?" for anything unclear, plus the unit code, the printed parties and the figures in words.
Many forms are read at once (agents.tabulate.workers, default 16), so a national election's ~177,000 units fit in hours, not weeks, at the
operator's AI cost.

What it publishes (only after the AI accuracy gate; every line is arithmetic, never a statement about cause):
  * a form whose own figures do not add up, or whose figure and words differ (same checks as for witness photos);
  * a unit whose uploaded form was REPLACED on the portal with figures that differ from the earlier version (proven cell by cell);
  * every collated total (ward, LGA, state, national) that cannot be reconciled with the uploaded forms in that area, using the same bounds as the
    collation agent; with every unit's form read, the two bounds meet and any difference is exact;
  * the whole tabulation, unit by unit: public/agents/tabulation_<election>.csv (figures only; '?' where a digit is unclear).
A form whose printed unit code differs from the unit it is listed under is left out and recorded (a listing error is not a result).
"""
import argparse
import csv
import io
import json
import os
import sys

import agents as A
import ag_collation as COL
import ag_crosscheck as XC
import ai_reader as AI
import autoread as AR
import investigator as inv
import readqueue as RQ

TSCHEMA = """
CREATE TABLE IF NOT EXISTS machine_tally(form_sha256 TEXT PRIMARY KEY, election TEXT, pu_code TEXT, version INTEGER, read_at TEXT, status TEXT, record TEXT,
  checks TEXT, error TEXT);
CREATE TRIGGER IF NOT EXISTS machine_tally_no_update BEFORE UPDATE ON machine_tally BEGIN SELECT RAISE(ABORT,'machine_tally is write-once'); END;
"""
SRC = {"agent": "tabulate", "kind": "tabulation_bound", "key": "tab", "forms": "result form(s) uploaded by INEC, as read",
       "read": "Uploaded forms machine-read by independent AI models", "file": "tabulation_bounds.json"}
MIME = {".jpg": "image/jpeg", ".jpeg": "image/jpeg", ".png": "image/png", ".webp": "image/webp"}


def _file(d, sha):
    od = os.path.join(d, "archive", "objects")
    for ext in (".pdf", ".jpg", ".jpeg", ".png", ".webp", ".bin"):
        p = os.path.join(od, sha + ext)
        if os.path.exists(p):
            return p, ext
    return None, None


def pending(db, limit):
    try:
        rows = db.execute("SELECT election, pu_code, version, form_sha256 FROM irev_forms WHERE form_sha256 IS NOT NULL "
                          "AND form_sha256 NOT IN (SELECT form_sha256 FROM machine_tally) ORDER BY election, pu_code, version LIMIT ?", (limit,)).fetchall()
    except Exception:
        return []
    seen, out = set(), []
    for r in rows:
        if r[3] not in seen:
            seen.add(r[3]); out.append(dict(r))
    return out


def tally(db, election=None):
    """Readings of INEC's uploaded forms in the same shape as agents.readings(): latest readable version per unit, identity mismatches left out."""
    sql = "SELECT * FROM machine_tally WHERE status='read'" + (" AND election=?" if election else "") + " ORDER BY pu_code, version"
    out = {}
    for r in db.execute(sql, (election,) if election else ()):
        chk = json.loads(r["checks"] or "[]")
        if AR.identity_mismatch(chk):
            continue
        rec = json.loads(r["record"])
        out[(r["election"], r["pu_code"])] = {"election": r["election"], "pu_code": r["pu_code"], "version": r["version"], "sha": r["form_sha256"], "submission_id": None,
                                               "values": {k: v.get("FIGURE") for k, v in rec["values"].items()}, "checks": chk,
                                               "models": [x["model"] for x in rec["readers"]] + ([rec["arbiter"]["model"]] if rec.get("arbiter") else [])}
    return list(out.values())


def tabulate(d, db, env):
    db.executescript(TSCHEMA)
    cfg = A.config(d).get("ai_reader") or {}
    tc = A.acfg(d, "tabulate")
    if not cfg.get("readers"):
        return {"skipped": "no ai_reader configured"}
    parties = cfg.get("parties") or AR.DEFAULT_PARTIES
    task = AR.task_for(parties)
    rows_ = list(parties) + ["TOTAL VALID VOTES", "REJECTED", "TOTAL USED", "ACCREDITED", "REGISTERED"]
    gate = A.gate_ok(d)
    n = {"read": 0, "failed": 0, "published": 0, "held_until_gate": 0}

    def work(item):
        p, ext = _file(d, item["form_sha256"])
        if not p:
            raise ValueError("form copy not found")
        data = open(p, "rb").read()
        mime = MIME.get(ext)
        if ext == ".pdf":
            data, mime = AI.pdf_first_page_png(data), "image/png"
        if not mime:
            raise ValueError("format not readable (%s)" % ext)
        again = (queue.get(item["form_sha256"]) or {}).get("provisional")          # a backup already read it: only the configured pair can settle it, so no backup is paid for twice
        return AI.read_form(dict(cfg, backups=[]) if again else cfg, env, data, mime, task, rows_ if cfg.get("read_form_details", True) else None)

    cfg = dict(cfg, _data=d)
    RQ.move_old(db, "uploaded", "machine_tally", "form_sha256")
    queue = RQ.state(db, "uploaded")
    todo = [r for r in pending(db, -1) if RQ.due(queue.get(r["form_sha256"]))][: int(tc.get("max_per_round", 2000))]
    for item, rec, err in AI.parallel(todo, work, int(tc.get("workers", 16))):
        if err is not None:
            n["failed"] += 1
            if not RQ.failed(db, "uploaded", item["form_sha256"], err, queue.get(item["form_sha256"])):
                continue
            db.execute("INSERT INTO machine_tally VALUES(?,?,?,?,?,?,?,?,?)", (item["form_sha256"], item["election"], item["pu_code"], item["version"], inv.now(), "failed", None, None, str(err)[:300]))
            continue
        if rec["substituted"]:
            RQ.log(db, "uploaded", item["form_sha256"], "provisional", record=rec)
            n["provisional"] = n.get("provisional", 0) + 1; continue
        ch = AR.checks(rec["values"], parties, rec.get("form"), item["pu_code"])
        db.execute("INSERT INTO machine_tally VALUES(?,?,?,?,?,?,?,?,?)", (item["form_sha256"], item["election"], item["pu_code"], item["version"], inv.now(), "read", json.dumps(rec), json.dumps(ch), None))
        n["read"] += 1
        if AR.identity_mismatch(ch):
            continue
        models = ", ".join(x["model"] for x in rec["readers"])
        failing = [c for c in ch if c["status"] == "fails" and c["check"] != AR.IDENTITY]
        good, held = AR.confirmed_failures(d, db, env, item["form_sha256"], rec["values"], failing, parties, AR.models_of(rec)) if (gate and failing) else (failing, [])
        for c, why in held:
            A.hold(db, "tabulate", "tf:%s:%s" % (item["form_sha256"][:16], c["check"]), "uploaded_form_check",
                   "Polling unit %s (%s), uploaded form %s: check '%s' fails as read" % (item["pu_code"], item["election"], item["form_sha256"][:16], c["check"]), "not confirmed: " + why)
            n["held_unconfirmed"] = n.get("held_unconfirmed", 0) + 1
        for c in (x for x, *_ in good) if gate and failing else failing:
            det = c.get("detail") or {}
            what = ("the figure reads %s and the words read %s" % tuple(c["values"]) if c["check"].startswith("figure and words") else
                    "parts %s, total %s, difference %+d" % (det.get("sum"), det.get("total"), det.get("gap", 0)) if "gap" in det else
                    "cannot be satisfied by any reading of the unclear digits" if det.get("proven_despite_unreadable") or c.get("proven_despite_unreadable") else
                    "%s against %s" % tuple(c.get("values") or ("?", "?")))
            key = "tf:%s:%s" % (item["form_sha256"][:16], c["check"])
            text = ("Polling unit %s (%s), result form uploaded by INEC (version %d, fingerprint %s): check '%s' fails: %s. Machine-read by independent AI models (%s); %s."
                    % (item["pu_code"], item["election"], item["version"], item["form_sha256"][:16], c["check"], what, models, A.NOT_CAUSE))
            if gate:
                n["published"] += A.publish(db, d, "tabulate", key, "uploaded_form_check", text)
            else:
                A.hold(db, "tabulate", key, "uploaded_form_check", text, "accuracy gate not passed"); n["held_until_gate"] += 1
    db.commit()
    # replaced uploads whose figures changed
    vers = {}
    for r in db.execute("SELECT * FROM machine_tally WHERE status='read' ORDER BY version"):
        if AR.identity_mismatch(json.loads(r["checks"] or "[]")):
            continue
        vers.setdefault((r["election"], r["pu_code"]), []).append(r)
    for (el, pu), vs in vers.items():
        for a, b in zip(vs, vs[1:]):
            va = {k: v.get("FIGURE") for k, v in json.loads(a["record"])["values"].items()}
            vb = {k: v.get("FIGURE") for k, v in json.loads(b["record"])["values"].items()}
            ds, total = XC.diffs(va, vb)
            if not ds:
                continue
            key = "tv:%s:%s:%d:%d" % (el, pu, a["version"], b["version"])
            text = ("Polling unit %s (%s): the result form on INEC's portal was replaced (version %d, fingerprint %s, then version %d, fingerprint %s), and the two forms' figures "
                    "differ in %d place(s): %s (earlier against later). Each difference holds for every possible value of any unclear digit; %s."
                    % (pu, el, a["version"], a["form_sha256"][:16], b["version"], b["form_sha256"][:16], total,
                       "; ".join("%s %s against %s" % (k, A.fmt(x), A.fmt(y)) for k, x, y in ds), A.NOT_CAUSE))
            if gate:
                n["published"] += A.publish(db, d, "tabulate", key, "replaced_upload_differs", text)
            else:
                A.hold(db, "tabulate", key, "replaced_upload_differs", text, "accuracy gate not passed"); n["held_until_gate"] += 1
    # independent tabulation against every collated total
    T = tally(db)
    byel = {}
    for r in T:
        byel.setdefault(r["election"], {}).setdefault(r["pu_code"], []).append(r)
    aggs = COL.latest_aggs(db)
    if aggs:
        db.executescript(COL.CSCHEMA)
        res = COL.check_totals(d, db, aggs, byel, SRC, env)
        n["published"] += res["published"]; n["held_until_gate"] += res["held_until_gate"]; n["totals_contradicted"] = res["contradictions"]
    if gate:
        for el in byel:
            buf = io.StringIO(); w = csv.writer(buf)
            cols = list(parties) + ["TOTAL VALID VOTES", "REJECTED", "TOTAL USED", "ACCREDITED", "REGISTERED"]
            w.writerow(["pu_code", "version", "form_sha256", "models"] + cols)
            for r in sorted((x for x in T if x["election"] == el), key=lambda x: x["pu_code"]):
                w.writerow([r["pu_code"], r["version"], r["sha"], " ".join(r["models"])] + ["" if r["values"].get(c) is None else r["values"].get(c) for c in cols])
            A.write_public(d, "tabulation_%s.csv" % el, buf.getvalue())
    n["units_tabulated"] = len(T)
    return n


def main(argv=None):
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    s = ap.add_subparsers(dest="cmd", required=True)
    s.add_parser("run").add_argument("dir")
    w = s.add_parser("show"); w.add_argument("dir"); w.add_argument("code")
    a = ap.parse_args(argv)
    db = A.open_db(a.dir); db.executescript(TSCHEMA)
    try:
        if a.cmd == "run":
            print(json.dumps(tabulate(a.dir, db, os.environ), indent=1)); db.commit()
        else:
            for r in db.execute("SELECT form_sha256, version, status, checks, error FROM machine_tally WHERE pu_code=? ORDER BY version", (a.code,)):
                print(dict(r))
    finally:
        db.close()
    return 0


if __name__ == "__main__":
    sys.exit(main())
